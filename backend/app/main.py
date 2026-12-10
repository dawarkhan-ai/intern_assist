"""FastAPI entry point.

Runs the automation as a backend service. One application run = one
session in the store = one background thread with a visible Chrome
window.

    uvicorn app.main:app --reload        (from backend/)
    python -m app.main                   (same, using .env host/port)

API:

    GET  /health                        service + config summary
    POST /applications                  start a run for a job URL
    GET  /applications                  list all sessions
    GET  /applications/{id}             session detail incl. event log
    POST /applications/{id}/resume      continue after a manual-action pause
    POST /applications/{id}/cancel      cancel a run

The tool never submits the application itself: when the Submit button is
detected the run stops and waits for your final review.
"""

import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, field_validator

from app import runner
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
from app.session_store import (
    COMPLETED,
    UnknownSessionError,
    store,
)

setup_logging()
logger = get_logger("api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_data_dir()
    logger.info(
        "%s ready — %s:%s | model=%s | headless=%s",
        APP_NAME, HOST, PORT, OLLAMA_MODEL, HEADLESS_BROWSER,
    )
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Intern Assist Backend",
    description=(
        "Reads a job page, checks eligibility with a local AI model, "
        "then fills the application form. Never submits by itself."
    ),
    version="0.2.0",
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


# ---------------------------------------------------------------
# Background worker (one thread per application run)
# ---------------------------------------------------------------
def _run_in_background(url: str, session_id: str) -> None:
    try:
        summary = runner.run_job_application(url, session_id=session_id)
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
    }


@app.post("/applications", status_code=202)
def create_application(payload: ApplicationCreate):
    """Start filling the application form for a job URL. Returns 202 with
    the new session; the browser opens and progress is visible under
    GET /applications/{id}."""
    session = store.create_session(str(payload.url).strip())
    thread = threading.Thread(
        target=_run_in_background,
        args=(session["url"], session["id"]),
        daemon=True,
        name=f"application-{session['id']}",
    )
    thread.start()
    logger.info("Started session %s for %s", session["id"], session["url"])
    return {"session": session}


@app.get("/applications")
def list_applications():
    return {"sessions": store.list_sessions()}


@app.get("/applications/{session_id}")
def get_application(session_id: str):
    try:
        return {"session": store.get_session(session_id)}
    except UnknownSessionError:
        raise HTTPException(404, f"Unknown session: {session_id}")


@app.post("/applications/{session_id}/resume")
def resume_application(session_id: str):
    """Continue a run that is paused in ``awaiting_manual_action`` —
    call this after filling manual fields or doing the final review."""
    try:
        return {"session": store.resume_session(session_id)}
    except UnknownSessionError:
        raise HTTPException(404, f"Unknown session: {session_id}")
    except ValueError as exc:
        raise HTTPException(409, str(exc))


@app.post("/applications/{session_id}/cancel")
def cancel_application(session_id: str):
    try:
        return {"session": store.cancel_session(session_id)}
    except UnknownSessionError:
        raise HTTPException(404, f"Unknown session: {session_id}")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT)
