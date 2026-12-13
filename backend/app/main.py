"""FastAPI entry point.

Runs the automation as a backend service. One application run = one
session in the store = one background thread with a visible Chrome
window.

    uvicorn app.main:app --reload        (from backend/)
    python -m app.main                   (same, using .env host/port)

API:

    GET  /health                        service + config summary
    POST /auth/signup                   create an account
    POST /auth/login                    email + password → JWT token
    GET  /auth/me                       the authenticated user
    GET  /me/profile                    candidate profile (own only)
    PUT  /me/profile                    create/update candidate profile
    GET  /me/resume                     stored resume PDF metadata
    POST /me/resume                     upload resume PDF (stored BYTEA)
    GET  /me/resume/pdf                 download the current resume PDF
    DELETE /me/resume/current           delete the current resume PDF
    GET  /me/resume/extracted           structured resume data
    PUT  /me/resume/extracted           store/replace extracted resume
    POST /me/resume/parse               re-run the automatic resume parse
    GET  /me/evaluations                AI eligibility evaluations (own)
    GET  /me/applications               application history (own)
    GET  /me/applications/{sid}         one history entry (own)
    POST /applications                  start a run for a job URL (auth)
    POST /applications/batch            queue up to 10 URLs (auth)
    GET  /applications                  list sessions (own)
    GET  /applications/{id}             session detail incl. event log
    POST /applications/{id}/resume      continue after a manual pause
    POST /applications/{id}/cancel      cancel a run

CHANGED — no legacy mode: the database is REQUIRED (startup fails with
a clear error when DATABASE_URL is missing or unreachable) and every
run belongs to the logged-in user — their profile, parsed resume and
PDF come from their own PostgreSQL rows. Sessions are mirrored into
application_history, so after a backend restart a finished run is still
visible (read-only) via GET /applications/{id}.

The tool never submits the application itself: when the Submit button is
detected the run stops and waits for your final review.
"""

import queue
import threading
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

from app.core.config import (
    APP_NAME,
    HEADLESS_BROWSER,
    HOST,
    MANUAL_PAUSE_TIMEOUT_SECONDS,
    MAX_APPLICATION_PAGES,
    OLLAMA_MODEL,
    PORT,
)
from app.core.logging_utils import get_logger, setup_logging
from app.core.security import get_current_user
from app.db import engine as database
from app.db import repository as db_service
from app.db.engine import init_db
from app.db.models import User
from app.routers import auth as auth_router
from app.routers import user_data
from app.routers import browser_router  # NEW — remote browser control (VNC/noVNC)
from app.services.runner import run_job_application
from app.automation.application.exceptions import ApplicationCancelled
from app.services.session_store import (
    CANCELLED,
    COMPLETED,
    QUEUED,
    RUNNING,
    UnknownSessionError,
    owns_session,
    store,
)

setup_logging()
logger = get_logger("api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Fail fast: no DATABASE_URL or an unreachable database is fatal.
    init_db()
    logger.info(
        "%s ready — %s:%s | model=%s | headless=%s | db=connected",
        APP_NAME, HOST, PORT, OLLAMA_MODEL, HEADLESS_BROWSER,
    )
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Intern Assist Backend",
    description=(
        "Reads a job page, checks eligibility with a local AI model, "
        "then fills the application form. Never submits by itself. "
        "Per-user data (profiles, resumes, evaluations, history) lives "
        "in PostgreSQL (Neon or local) and is protected by JWT auth."
    ),
    version="0.4.0",
)

# The frontend (Vite dev server / static build) calls this API from a
# different origin (e.g. http://localhost:5173) — allow it. Config is in
# frontend/.env as VITE_API_URL.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router.router)
app.include_router(user_data.router)
# NEW — Remote Browser Control: live VNC view + WebSocket bridge +
# noVNC static hosting (see app/routers/browser_router.py).
app.include_router(browser_router.router)


# ---------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------
class ApplicationCreate(BaseModel):
    url: str

    @field_validator("url")
    @classmethod
    def _must_be_http_url(cls, value: str) -> str:
        value = value.strip()
        if not value.lower().startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        return value


class ApplicationBatchCreate(BaseModel):
    """POST /applications/batch: queue up to 10 job URLs; they are
    processed strictly one after another."""
    urls: list[str] = Field(..., min_length=1, max_length=10)

    @field_validator("urls")
    @classmethod
    def _validate_urls(cls, value: list[str]) -> list[str]:
        cleaned = []
        for url in value:
            url = url.strip()
            if not url:
                continue
            if not url.lower().startswith(("http://", "https://")):
                raise ValueError(
                    f"URL must start with http:// or https://: {url[:80]}")
            cleaned.append(url)
        if not cleaned:
            raise ValueError("Provide at least one job URL.")
        return cleaned


# ---------------------------------------------------------------
# Background worker (one thread per application run)
# ---------------------------------------------------------------
def _run_in_background(url: str, session_id: str,
                       user_id: str) -> None:
    try:
        summary = run_job_application(url, session_id=session_id,
                                      user_id=user_id)
        logger.info("Session %s finished: %s", session_id, summary)
    except ApplicationCancelled as exc:
        logger.info("Session %s stopped: %s", session_id, exc)
    except Exception as exc:  # noqa: BLE001 — the session already recorded it
        logger.exception("Session %s failed: %s", session_id, exc)
    else:
        # run_job_application leaves the success message on the session;
        # mark it completed here so the store has one canonical state.
        try:
            if store.get_session(session_id)["status"] != COMPLETED:
                store.update_session(
                    session_id,
                    status=COMPLETED,
                    message="Run finished — form ready for your final review.",
                )
        except UnknownSessionError:
            pass


# ---------------------------------------------------------------
# Sequential queue (POST /applications/batch)
#
# Up to 10 URLs per batch; ONE worker thread processes them strictly
# one after another. A queued run can be cancelled like any other —
# the worker skips CANCELLED sessions when it reaches them.
# ---------------------------------------------------------------

_run_queue: "queue.Queue[tuple[str, str, str]]" = queue.Queue()
_queue_worker_started = False
_queue_worker_lock = threading.Lock()


def _queue_worker() -> None:
    while True:
        session_id, url, user_id = _run_queue.get()
        try:
            try:
                current = store.get_session(session_id)
            except UnknownSessionError:
                continue
            if current["status"] == CANCELLED:
                continue  # user cancelled while it was waiting
            store.update_session(
                session_id,
                status=RUNNING,
                message="Run started from the queue.",
            )
            # Runs synchronously here — the next queued session only
            # starts when this one is done.
            _run_in_background(url, session_id, user_id)
        finally:
            _run_queue.task_done()


def _ensure_queue_worker() -> None:
    global _queue_worker_started
    with _queue_worker_lock:
        if not _queue_worker_started:
            thread = threading.Thread(target=_queue_worker, daemon=True,
                                      name="application-queue-worker")
            thread.start()
            _queue_worker_started = True


# ---------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------
@app.get("/health")
def health():
    return {
        "status": "ok",
        "app": APP_NAME,
        "ollama_model": OLLAMA_MODEL,
        "headless_browser": HEADLESS_BROWSER,
        "max_application_pages": MAX_APPLICATION_PAGES,
        "manual_pause_timeout_seconds": MANUAL_PAUSE_TIMEOUT_SECONDS,
        "database": "connected" if database.is_available() else "unavailable",
        "auth": "jwt-bearer (POST /auth/login)",
    }


@app.post("/applications", status_code=202)
def create_application(payload: ApplicationCreate,
                       user: User = Depends(get_current_user)):
    """Start filling the application form for a job URL. Returns 202 with
    the new session; the browser opens and progress is visible under
    GET /applications/{id}. Requires a logged-in user — the run reads
    that user's profile/resume from PostgreSQL and belongs to them."""
    user_id = str(user.id)
    session = store.create_session(str(payload.url).strip(), user_id=user_id)
    thread = threading.Thread(
        target=_run_in_background,
        args=(session["url"], session["id"], user_id),
        daemon=True,
        name=f"application-{session['id']}",
    )
    thread.start()
    logger.info("Started session %s for user %s (%s)",
                session["id"], user_id, session["url"])
    return {"session": session}


@app.post("/applications/batch", status_code=202)
def create_application_batch(payload: ApplicationBatchCreate,
                             user: User = Depends(get_current_user)):
    """Queue up to 10 job URLs. Sessions are created in ``queued``
    state and processed one after another by a single worker thread —
    the next run starts only after the previous one finishes."""
    user_id = str(user.id)
    sessions = []
    for url in payload.urls:
        session = store.create_session(url, user_id=user_id, status=QUEUED)
        sessions.append(session)
        _run_queue.put((session["id"], session["url"], user_id))
    _ensure_queue_worker()
    logger.info("Queued %d session(s) for user %s", len(sessions), user_id)
    return {"sessions": sessions, "queued": len(sessions)}


def _require_access(session_id: str, user: User) -> dict:
    """Common gate: 404 for unknown sessions (with a database-backed
    fallback for sessions lost to a backend restart), 403 when an
    owned session is accessed by someone who is not its owner."""
    try:
        return store.get_session(session_id)
    except UnknownSessionError:
        pass
    # Not live any more (restart / finished long ago) — serve the
    # persistent history mirror read-only so the UI can still show it
    # instead of polling 404s forever.
    row = db_service.get_application_history_row(session_id)
    if row is not None:
        if not owns_session({"user_id": str(row.user_id) if row.user_id
                             else None}, str(user.id)):
            raise HTTPException(403, "This run belongs to a different user.")
        return db_service.history_row_to_session(row)
    raise HTTPException(404, f"Unknown session: {session_id}")


@app.get("/applications")
def list_applications(user: User = Depends(get_current_user)):
    """Your sessions (live ones plus persisted history)."""
    sessions = store.list_sessions(user_id=str(user.id), owned_only=True)
    seen = {s["id"] for s in sessions}
    for row in db_service.list_application_history(str(user.id)):
        if row.session_id not in seen:
            sessions.append(db_service.history_row_to_session(row))
    return {"sessions": sessions}


@app.get("/applications/{session_id}")
def get_application(session_id: str,
                    user: User = Depends(get_current_user)):
    return {"session": _require_access(session_id, user)}


@app.post("/applications/{session_id}/resume")
def resume_application(session_id: str,
                       user: User = Depends(get_current_user)):
    """Continue a run that is paused in ``awaiting_manual_action`` —
    call this after filling manual fields or doing the final review."""
    _require_access(session_id, user)
    try:
        return {"session": store.resume_session(session_id)}
    except UnknownSessionError:
        raise HTTPException(
            404, f"Unknown session: {session_id} (it is not live any more — "
                 "archived runs cannot be resumed).")
    except ValueError as exc:
        raise HTTPException(409, str(exc))


@app.post("/applications/{session_id}/cancel")
def cancel_application(session_id: str,
                       user: User = Depends(get_current_user)):
    _require_access(session_id, user)
    try:
        return {"session": store.cancel_session(session_id)}
    except UnknownSessionError:
        raise HTTPException(
            404, f"Unknown session: {session_id} (it is not live any more — "
                 "archived runs cannot be cancelled).")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT)
