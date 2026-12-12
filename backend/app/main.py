"""FastAPI entry point.

Runs the automation as a backend service. One application run = one
session in the store = one background thread with a visible Chrome
window.

    uvicorn app.main:app --reload        (from backend/)
    python -m app.main                   (same, using .env host/port)

API:

    GET  /health                        service + config summary
    POST /auth/signup                   create an account (Neon)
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
    GET  /me/evaluations                AI eligibility evaluations (own)
    GET  /me/applications               application history (own)
    GET  /me/applications/{sid}         one history entry (own)
    POST /applications                  start a run for a job URL
    POST /applications/batch            NEW — queue up to 10 URLs, processed
                                        one after another
    GET  /applications                  list sessions (own ones when authed)
    GET  /applications/{id}             session detail incl. event log
    POST /applications/{id}/resume      continue after a manual-action pause
    POST /applications/{id}/cancel      cancel a run

The tool never submits the application itself: when the Submit button is
detected the run stops and waits for your final review.

CHANGED (Neon integration): startup verifies the Neon connection and
creates the schema (DB_AUTO_CREATE); auth routers are mounted; the
/application endpoints accept a bearer token and enforce ownership —
a session started by a logged-in user can only be listed/resumed/
cancelled by that same user. Without a token (or without DATABASE_URL)
everything keeps working exactly as before.
"""

import queue
import threading
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

from app import database
from app import runner
from app.auth import get_optional_user
from app.config import (
    APP_NAME,
    HEADLESS_BROWSER,
    HOST,
    MANUAL_PAUSE_TIMEOUT_SECONDS,
    MAX_APPLICATION_PAGES,
    OLLAMA_MODEL,
    PORT,
    ensure_data_dir,
)
from app.logging_utils import get_logger, setup_logging
from app.models import User
from app.routers import auth as auth_router
from app.routers import user_data
from app.session_store import (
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
    ensure_data_dir()
    # NEW — Neon: verify the connection and create tables when
    # DB_AUTO_CREATE is on. Failure is not fatal (legacy mode).
    database.init_db()
    logger.info(
        "%s ready — %s:%s | model=%s | headless=%s | db=%s",
        APP_NAME, HOST, PORT, OLLAMA_MODEL, HEADLESS_BROWSER,
        "connected" if database.is_available() else "off (legacy mode)",
    )
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Intern Assist Backend",
    description=(
        "Reads a job page, checks eligibility with a local AI model, "
        "then fills the application form. Never submits by itself. "
        "Per-user data (profiles, resumes, evaluations, history) lives "
        "in Neon PostgreSQL and is protected by JWT auth."
    ),
    version="0.3.0",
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

# NEW — auth + per-user data endpoints.
app.include_router(auth_router.router)
app.include_router(user_data.router)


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
    """NEW — POST /applications/batch: queue up to 10 job URLs; they are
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
                       user_id: str | None = None) -> None:
    try:
        summary = runner.run_job_application(url, session_id=session_id,
                                             user_id=user_id)
        logger.info("Session %s finished: %s", session_id, summary)
    except runner.ApplicationCancelled as exc:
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
        # NEW
        "database": "connected" if database.is_available() else "unavailable",
        "auth": "jwt-bearer (POST /auth/login)",
    }


@app.post("/applications", status_code=202)
def create_application(payload: ApplicationCreate,
                       user: User | None = Depends(get_optional_user)):
    """Start filling the application form for a job URL. Returns 202 with
    the new session; the browser opens and progress is visible under
    GET /applications/{id}.

    With a bearer token the run (and its data) belongs to that user;
    without one it is an anonymous legacy run."""
    user_id = str(user.id) if user else None
    session = store.create_session(str(payload.url).strip(), user_id=user_id)
    thread = threading.Thread(
        target=_run_in_background,
        args=(session["url"], session["id"], user_id),
        daemon=True,
        name=f"application-{session['id']}",
    )
    thread.start()
    logger.info("Started session %s for %s", session["id"], session["url"])
    return {"session": session}


# ---------------------------------------------------------------
# NEW — sequential queue (POST /applications/batch)
#
# Up to 10 URLs per batch; ONE worker thread processes them strictly
# one after another. A queued run can be cancelled like any other —
# the worker skips CANCELLED sessions when it reaches them.
# ---------------------------------------------------------------

_run_queue: "queue.Queue[tuple[str, str, str | None]]" = queue.Queue()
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
            # Runs synchronously here — that is the whole point: the
            # next queued session only starts when this one is done.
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


@app.post("/applications/batch", status_code=202)
def create_application_batch(payload: ApplicationBatchCreate,
                             user: User | None = Depends(get_optional_user)):
    """Queue up to 10 job URLs. Sessions are created in ``queued``
    state and processed one after another by a single worker thread —
    the next run starts only after the previous one finishes. Returns
    202 with all created sessions; progress is visible via
    GET /applications/{id} for each."""
    user_id = str(user.id) if user else None
    sessions = []
    for url in payload.urls:
        session = store.create_session(url, user_id=user_id, status=QUEUED)
        sessions.append(session)
        _run_queue.put((session["id"], session["url"], user_id))
    _ensure_queue_worker()
    logger.info("Queued %d session(s) for user %s",
                len(sessions), user_id or "anonymous")
    return {"sessions": sessions, "queued": len(sessions)}


def _require_access(session_id: str,
                    user: User | None) -> dict:
    """Common gate: 404 for unknown sessions, 401/403 when an owned
    session is accessed by someone who is not its owner."""
    try:
        session = store.get_session(session_id)
    except UnknownSessionError:
        raise HTTPException(404, f"Unknown session: {session_id}")
    if not owns_session(session, str(user.id) if user else None):
        if user is None:
            raise HTTPException(
                401, "This run belongs to a registered user — log in to "
                     "access it.")
        raise HTTPException(
            403, "This run belongs to a different user.")
    return session


@app.get("/applications")
def list_applications(user: User | None = Depends(get_optional_user)):
    """All anonymous sessions plus your own when authenticated
    (with a token only *your* sessions are returned)."""
    if user is not None:
        return {"sessions": store.list_sessions(
            user_id=str(user.id), owned_only=True)}
    return {"sessions": store.list_sessions()}


@app.get("/applications/{session_id}")
def get_application(session_id: str,
                    user: User | None = Depends(get_optional_user)):
    session = _require_access(session_id, user)
    return {"session": session}


@app.post("/applications/{session_id}/resume")
def resume_application(session_id: str,
                       user: User | None = Depends(get_optional_user)):
    """Continue a run that is paused in ``awaiting_manual_action`` —
    call this after filling manual fields or doing the final review."""
    _require_access(session_id, user)
    try:
        return {"session": store.resume_session(session_id)}
    except UnknownSessionError:
        raise HTTPException(404, f"Unknown session: {session_id}")
    except ValueError as exc:
        raise HTTPException(409, str(exc))


@app.post("/applications/{session_id}/cancel")
def cancel_application(session_id: str,
                       user: User | None = Depends(get_optional_user)):
    _require_access(session_id, user)
    try:
        return {"session": store.cancel_session(session_id)}
    except UnknownSessionError:
        raise HTTPException(404, f"Unknown session: {session_id}")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT)
