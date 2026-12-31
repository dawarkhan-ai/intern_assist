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
    GET  /me/resume/text                extract raw PDF text for auto-fill
    DELETE /me/resume/current           delete the current resume PDF
    GET  /me/evaluations                AI eligibility evaluations (own)
    GET  /me/applications               application history (own)
    GET  /me/applications/{sid}         one history entry (own)
    POST /applications                  start a run for a job URL (auth)
    POST /applications/batch            queue up to 10 URLs (auth)
    GET  /applications                  list sessions (own)
    GET  /applications/{id}             session detail incl. event log
    POST /applications/{id}/resume      continue after a manual pause
    POST /applications/{id}/cancel      cancel a run
    GET  /applications/{id}/ai/next     AI bridge: next pending
                                        inference task for the browser
    POST /applications/{id}/ai/answer   AI bridge: browser's answer

CHANGED — no legacy mode: the database is REQUIRED (startup fails with
a clear error when DATABASE_URL is missing or unreachable) and every
run belongs to the logged-in user — their profile and resume PDF come
from their own PostgreSQL rows. Sessions are mirrored into
application_history, so after a backend restart a finished run is still
visible (read-only) via GET /applications/{id}.

The tool never submits the application itself: when the Submit button is
detected the run stops and waits for your final review.
"""

import queue
import threading
import time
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
from app.routers import browser_router  # remote browser control (VNC/noVNC)
from app.services import ai_broker  # AI bridge (browser inference)
from app.services.job_discovery import JobDiscoveryError, discover_jobs
from app.services.runner import run_job_application, run_job_eligibility_check
from app.automation.application.exceptions import ApplicationCancelled
from app.services.session_store import (
    AWAITING_MANUAL_ACTION,
    CANCELLED,
    QUEUED,
    RUNNING,
    TERMINAL_STATUSES,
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
    _fail_interrupted_runs()
    logger.info(
        "%s ready — %s:%s | ai=browser-bridge | headless=%s | db=connected",
        APP_NAME, HOST, PORT, HEADLESS_BROWSER,
    )
    yield


def _fail_interrupted_runs() -> None:
    """Mark runs that died with the previous backend process as failed.

    Sessions live in MEMORY: a backend restart kills their worker threads
    and browsers, but the database mirror keeps the last live status
    ('running' / 'awaiting_manual_action') FOREVER. The UI then keeps
    polling a zombie run that never finishes (resume/cancel answer 404
    "not live any more"), which looks exactly like the run being stuck in
    "waiting" — the user's only way out used to be restarting everything
    again. Sweeping once at startup makes the history honest and the
    user can start a fresh run right away.
    """
    try:
        failed = db_service.fail_stale_history_sessions()
        if failed:
            logger.info(
                "Marked %d interrupted run(s) as failed "
                "(they died with the previous backend process).", failed)
    except Exception as exc:  # noqa: BLE001 — startup must not die on this
        logger.warning("Stale-run sweep failed: %s", exc)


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
# Remote Browser Control: live VNC view + WebSocket bridge +
# noVNC static hosting (see app/routers/browser_router.py).
app.include_router(browser_router.router)


# ---------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------
class ApplicationCreate(BaseModel):
    url: str
    eligibility_model: str | None = None
    field_matching_model: str | None = None
    skip_eligibility: bool = True

    @field_validator("url")
    @classmethod
    def _must_be_http_url(cls, value: str) -> str:
        value = value.strip()
        if not value.lower().startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        return value


class JobQueueBatchCreate(BaseModel):
    """POST /jobs/batch: Job Queue stage — checks eligibility for up to
    10 job URLs sequentially before passing eligible ones to the
    Application Queue."""
    urls: list[str] = Field(..., min_length=1, max_length=10)
    eligibility_model: str | None = None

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


class JobDiscoverRequest(BaseModel):
    """POST /jobs/discover: fetch open jobs from free global job APIs
    (Remotive, Arbeitnow, Jobicy) by keyword and/or location."""
    provider: str = "all"
    query: str | None = None
    location: str | None = None
    limit: int = Field(default=25, ge=1, le=100)


class ApplicationBatchCreate(BaseModel):
    """POST /applications/batch: queue up to 10 job URLs; they are
    processed strictly one after another."""
    urls: list[str] = Field(..., min_length=1, max_length=10)
    eligibility_model: str | None = None
    field_matching_model: str | None = None
    skip_eligibility: bool = True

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


class AIBridgeAnswer(BaseModel):
    """POST /applications/{id}/ai/answer — the browser's raw Ollama
    reply for one bridge task (the backend parses it exactly like a
    direct Ollama response)."""
    task_id: str
    answer: str


# ---------------------------------------------------------------
# Background worker (one thread per application run)
# ---------------------------------------------------------------
def _run_job_check_in_background(url: str, session_id: str,
                                  user_id: str,
                                  eligibility_model: str | None = None) -> None:
    try:
        summary = run_job_eligibility_check(
            url,
            session_id=session_id,
            user_id=user_id,
            eligibility_model=eligibility_model,
        )
        logger.info("Job Queue session %s finished: %s", session_id, summary)
    except ApplicationCancelled as exc:
        logger.info("Job Queue session %s stopped: %s", session_id, exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Job Queue session %s failed: %s", session_id, exc)


def _run_in_background(url: str, session_id: str,
                       user_id: str,
                       eligibility_model: str | None = None,
                       field_matching_model: str | None = None,
                       skip_eligibility: bool = True) -> None:
    try:
        summary = run_job_application(
            url,
            session_id=session_id,
            user_id=user_id,
            eligibility_model=eligibility_model,
            field_matching_model=field_matching_model,
            skip_eligibility=skip_eligibility,
        )
        logger.info("Session %s finished: %s", session_id, summary)
    except ApplicationCancelled as exc:
        logger.info("Session %s stopped: %s", session_id, exc)
    except Exception as exc:  # noqa: BLE001 — the session already recorded it
        logger.exception("Session %s failed: %s", session_id, exc)


# ---------------------------------------------------------------
# Sequential queue (POST /applications/batch)
#
# Up to 10 URLs per batch. ACTIVE automation stays strictly one-at-a-time:
# the worker waits until the current run is no longer automating before it
# starts the next one. A queued run can be cancelled like any other —
# the worker skips CANCELLED sessions when it reaches them.
#
# A run paused in ``awaiting_manual_action`` does NOT block the queue:
# it waits for the HUMAN, not the machine, so the queue moves on as soon
# as the current run is paused for manual action (or terminal). Resuming
# the paused run later simply means two runs can be alive at once; their
# browsers, displays and data are fully independent.
# ---------------------------------------------------------------

_QueueItem = tuple[str, str, str, str | None, str | None, bool, str]
_run_queue: "queue.Queue[_QueueItem]" = queue.Queue()
_job_check_queue: "queue.Queue[_QueueItem]" = queue.Queue()
_queue_worker_started = False
_queue_worker_lock = threading.Lock()

_QUEUE_POLL_S = 0.5  # how often the worker re-checks the current run


def _wait_until_run_idle(session_id: str) -> None:
    """Block the queue while ``session_id`` is ACTIVELY automating.

    Returns as soon as the run is terminal OR paused in
    ``awaiting_manual_action`` — at that point it needs the user's hands
    (manual answers / final review), and holding back every other queued
    run for the whole manual timeout was the "new run never starts, says
    waiting" bug.
    """
    while True:
        try:
            session = store.get_session(session_id)
        except UnknownSessionError:
            return  # gone (archived) — nothing to wait for
        status = session["status"]
        if status in TERMINAL_STATUSES or status == AWAITING_MANUAL_ACTION:
            return
        time.sleep(_QUEUE_POLL_S)


def _queue_worker(work_queue: "queue.Queue[_QueueItem]") -> None:
    while True:
        session_id, url, user_id, elig_model, fm_model, skip_elig, stage = work_queue.get()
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
                message=(
                    "Eligibility check started from Job Queue."
                    if stage == "job_queue"
                    else "Run started from Application Queue."
                ),
            )
            if stage == "job_queue":
                thread = threading.Thread(
                    target=_run_job_check_in_background,
                    args=(url, session_id, user_id, elig_model),
                    daemon=True,
                    name=f"job-check-{session_id}",
                )
            else:
                thread = threading.Thread(
                    target=_run_in_background,
                    args=(url, session_id, user_id, elig_model, fm_model, skip_elig),
                    daemon=True,
                    name=f"application-{session_id}",
                )
            thread.start()
            _wait_until_run_idle(session_id)
        finally:
            work_queue.task_done()


def _ensure_queue_worker() -> None:
    global _queue_worker_started
    with _queue_worker_lock:
        if not _queue_worker_started:
            threading.Thread(target=_queue_worker, args=(_run_queue,), daemon=True,
                             name="application-queue-worker").start()
            # Eligibility scraping can overlap application form runs. AI
            # requests are still serialized across tabs by the frontend's
            # origin-wide Web Lock, so Ollama only runs one model at a time.
            for index in range(3):
                threading.Thread(
                    target=_queue_worker, args=(_job_check_queue,), daemon=True,
                    name=f"job-check-queue-worker-{index + 1}",
                ).start()
            _queue_worker_started = True


# ---------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------
@app.get("/health")
def health():
    return {
        "status": "ok",
        "app": APP_NAME,
        "ai_inference": "browser (user's local Ollama via the AI bridge)",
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
    that user's profile/resume from PostgreSQL and belongs to them.

    The run goes through the SAME one-at-a-time queue as
    /applications/batch: starting it directly (its own thread) used to
    run a SECOND browser while a queued run was still automating —
    exactly what the queue exists to prevent."""
    user_id = str(user.id)
    session = store.create_session(str(payload.url).strip(), user_id=user_id,
                                    status=QUEUED)
    _run_queue.put((
        session["id"],
        session["url"],
        user_id,
        payload.eligibility_model,
        payload.field_matching_model,
        payload.skip_eligibility,
        "application_queue",
    ))
    _ensure_queue_worker()
    logger.info("Queued session %s for user %s (%s)",
                session["id"], user_id, session["url"])
    return {"session": session}


@app.post("/jobs/discover")
def discover_jobs_endpoint(payload: JobDiscoverRequest,
                           user: User = Depends(get_current_user)):
    """Discover open jobs via free global job APIs (Remotive, Arbeitnow,
    Jobicy)."""
    try:
        return discover_jobs(
            payload.provider,
            query=payload.query,
            location=payload.location,
            limit=payload.limit,
        )
    except JobDiscoveryError as exc:
        raise HTTPException(400, str(exc))


@app.post("/jobs/batch", status_code=202)
def create_job_queue_batch(payload: JobQueueBatchCreate,
                           user: User = Depends(get_current_user)):
    """Job Queue stage: queue up to 10 job URLs for AI eligibility
    checking before passing eligible jobs to the Application Queue."""
    user_id = str(user.id)
    sessions = []
    for url in payload.urls:
        session = store.create_session(url, user_id=user_id, status=QUEUED)
        sessions.append(session)
        _job_check_queue.put((
            session["id"],
            session["url"],
            user_id,
            payload.eligibility_model,
            None,
            False,
            "job_queue",
        ))
    _ensure_queue_worker()
    logger.info("Queued %d job eligibility check(s) for user %s", len(sessions), user_id)
    return {"sessions": sessions, "queued": len(sessions)}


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
        _run_queue.put((
            session["id"],
            session["url"],
            user_id,
            payload.eligibility_model,
            payload.field_matching_model,
            payload.skip_eligibility,
            "application_queue",
        ))
    _ensure_queue_worker()
    logger.info("Queued %d session(s) for user %s", len(sessions), user_id)
    return {"sessions": sessions, "queued": len(sessions)}


def _require_access(session_id: str, user: User) -> dict:
    """Common gate: 404 for unknown sessions (with a database-backed
    fallback for sessions lost to a backend restart), 403 when a session
    is accessed by someone who is not its owner — for LIVE sessions too,
    not only the archived mirror (the live branch used to skip the
    ownership check, so any authenticated user could read/resume/cancel
    someone else's run and read their AI prompts, which contain that
    user's full candidate profile)."""
    try:
        session = store.get_session(session_id)
    except UnknownSessionError:
        session = None
    if session is not None:
        if not owns_session(session, str(user.id)):
            raise HTTPException(403, "This run belongs to a different user.")
        return session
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


# ---------------------------------------------------------------
# AI bridge (local AI inference in the user's BROWSER)
#
# The backend KNOWS when it needs the model (eligibility prompt,
# per-field form-matching prompt — it builds them as before) but the
# model itself runs on the USER'S machine, reachable only from their
# browser. So the run thread parks the prompt in the broker
# (app/services/ai_broker.py) and the open frontend tab:
#
#     1. polls  GET  /applications/{id}/ai/next    → gets the task
#     2. runs the prompt on the user's local Ollama
#     3. posts  POST /applications/{id}/ai/answer  → answer back
#
# and the run thread resumes with the answer. On timeout the run
# skips the AI step — a run never hangs on the bridge.
# ---------------------------------------------------------------
@app.get("/applications/{session_id}/ai/next")
def next_ai_task(session_id: str,
                 user: User = Depends(get_current_user)):
    """The next pending AI inference task for this run (or null).
    Polled by the frontend tab while the run is active."""
    _require_access(session_id, user)
    return {"task": ai_broker.next_task(session_id)}


@app.post("/applications/{session_id}/ai/answer")
def answer_ai_task(session_id: str, payload: AIBridgeAnswer,
                   user: User = Depends(get_current_user)):
    """Deliver the browser's Ollama answer for one bridge task."""
    _require_access(session_id, user)
    if not ai_broker.submit_answer(session_id, payload.task_id,
                                   payload.answer):
        raise HTTPException(
            404, "Unknown or expired AI task — the run may have already "
                 "timed out or moved on. Nothing to retry.")
    return {"ok": True}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT)
