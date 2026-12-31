"""Application session store.

The backend must be able to track several application runs at once
(one run = one Playwright browser walking one job's application form).
This module keeps that state in memory, in a thread-safe registry:

    session = {
        "id":            short unique id,
        "url":           job URL the run was started with,
        "user_id":       owning user's UUID,
        "status":        pending | queued | running | awaiting_manual_action
                         | completed | failed | cancelled,
        "current_page":  which application page the flow is on,
        "last_message":  newest human-readable progress line,
        "error":         exception text when status == failed,
        "result":        summary dict when status == completed,
        "created_at":    ISO timestamp,
        "updated_at":    ISO timestamp,
        "events":        [{at, message}, ...] progress log,
    }

The store also coordinates the human-in-the-loop pauses: the runner
thread blocks in ``wait_for_resume()`` while the flow waits for manual
fields, and an API call to ``resume_session()`` / ``cancel_session()``
lets it continue or abort.

* Sessions carry the ``user_id`` of the authenticated user that started
  them; ``owns_session()`` makes a session visible ONLY to its owner.
* Every create/update is mirrored into the ``application_history`` table
  (best-effort — if PostgreSQL is down the in-memory store keeps
  working), and terminal sessions are evicted from memory after a while
  (the database mirror is then the read-only source of truth), so a
  long-lived backend does not grow without bound.
"""

import threading
import uuid
from datetime import datetime, timezone

from app.db import repository as db_service

# ---------------------------------------------------------------
# Session statuses
# ---------------------------------------------------------------
PENDING = "pending"
QUEUED = "queued"  # NEW — created by POST /applications/batch, waiting for the worker
RUNNING = "running"
AWAITING_MANUAL_ACTION = "awaiting_manual_action"
COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"

TERMINAL_STATUSES = {COMPLETED, FAILED, CANCELLED}

# Outcomes of wait_for_resume() (CANCELLED is shared with the status above)
RESUMED = "resumed"
SUBMITTED = "submitted"
TIMEOUT = "timeout"

# A terminal session is dropped from MEMORY once it has been settled for
# this long; the application_history mirror keeps serving it read-only.
TERMINAL_SESSION_TTL_SECONDS = 3600
# Progress log is capped — a long form can emit hundreds of messages.
MAX_EVENTS_PER_SESSION = 300


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class UnknownSessionError(KeyError):
    """Raised when an operation references a session id that does not exist."""


def owns_session(session: dict, user_id: str | None) -> bool:
    """True if ``user_id`` may access ``session``.

    Every run belongs to the authenticated user that started it, so a
    session is visible ONLY to its owner. (The old anonymous-run branch
    is gone: the API and the runner both require a user_id.)
    """
    owner = session.get("user_id")
    return owner is not None and user_id is not None \
        and str(owner) == str(user_id)


class SessionStore:
    """Thread-safe in-memory registry of application sessions."""

    def __init__(self):
        self._sessions = {}
        self._resume_events = {}   # session id -> threading.Event
        self._outcomes = {}        # session id -> RESUMED / CANCELLED
        self._lock = threading.RLock()

    # -----------------------------------------------------------
    # Eviction (terminal sessions live in the DB mirror afterwards)
    # -----------------------------------------------------------
    def _evict_settled_locked(self) -> None:
        """Drop terminal sessions that settled long ago — otherwise the
        registry (and its per-session event log) grows forever in a
        long-lived backend process. The database mirror already holds
        every field a read-only client needs."""
        now = datetime.now(timezone.utc)
        expired = []
        for session_id, session in self._sessions.items():
            if session["status"] not in TERMINAL_STATUSES:
                continue
            try:
                settled_at = datetime.fromisoformat(session["updated_at"])
            except (TypeError, ValueError):
                continue
            if (now - settled_at).total_seconds() \
                    >= TERMINAL_SESSION_TTL_SECONDS:
                expired.append(session_id)
        for session_id in expired:
            self._sessions.pop(session_id, None)
            self._resume_events.pop(session_id, None)
            self._outcomes.pop(session_id, None)

    # -----------------------------------------------------------
    # CRUD
    # -----------------------------------------------------------
    def create_session(self, url: str, user_id: str | None = None,
                       status: str = PENDING) -> dict:
        session_id = uuid.uuid4().hex[:12]
        message = ("Session created, waiting to start." if status == PENDING
                   else "Queued — waiting for earlier runs to finish.")
        session = {
            "id": session_id,
            "url": url,
            "user_id": user_id,
            "status": status,
            "current_page": None,
            "last_message": message,
            "error": None,
            "result": None,
            "created_at": _now(),
            "updated_at": _now(),
            "events": [{"at": _now(), "message": message}],
        }
        with self._lock:
            self._evict_settled_locked()
            self._sessions[session_id] = session
            self._resume_events[session_id] = threading.Event()
            self._outcomes[session_id] = None
            snapshot = {**session, "events": list(session["events"])}
        self._mirror(snapshot)
        return snapshot

    def get_session(self, session_id: str) -> dict:
        with self._lock:
            if session_id not in self._sessions:
                raise UnknownSessionError(session_id)
            snapshot = dict(self._sessions[session_id])
            # Copy the mutable event list too — callers must never be able
            # to corrupt the live session through the returned snapshot.
            snapshot["events"] = list(snapshot["events"])
            return snapshot

    def list_sessions(self, user_id: str | None = None,
                      owned_only: bool = False) -> list:
        """All sessions, or (``owned_only=True``) only those owned by
        ``user_id`` — used by GET /applications when a JWT is supplied."""
        with self._lock:
            self._evict_settled_locked()
            sessions = [
                {**s, "events": list(s["events"])}
                for s in self._sessions.values()
            ]
        if owned_only and user_id is not None:
            sessions = [s for s in sessions
                        if str(s.get("user_id")) == str(user_id)]
        return sessions

    # -----------------------------------------------------------
    # Progress updates (used by the runner thread)
    # -----------------------------------------------------------
    def update_session(self, session_id: str, status: str | None = None,
                       message: str | None = None, page: int | None = None,
                       error: str | None = None, result=None) -> dict:
        with self._lock:
            if session_id not in self._sessions:
                raise UnknownSessionError(session_id)
            session = self._sessions[session_id]
            # A finished session never changes status again (e.g. a late
            # "completed" must not overwrite "cancelled").
            if status is not None and session["status"] not in TERMINAL_STATUSES:
                session["status"] = status
            if message is not None:
                session["last_message"] = message
                session["events"].append({"at": _now(), "message": message})
                if len(session["events"]) > MAX_EVENTS_PER_SESSION:
                    del session["events"][:-MAX_EVENTS_PER_SESSION]
            if page is not None:
                session["current_page"] = page
            if error is not None:
                session["error"] = error
            if result is not None:
                session["result"] = result
            session["updated_at"] = _now()
            snapshot = {**session, "events": list(session["events"])}
        self._mirror(snapshot)
        return snapshot

    # -----------------------------------------------------------
    # Neon mirror (best-effort — never breaks a live run)
    # -----------------------------------------------------------
    @staticmethod
    def _mirror(session: dict) -> None:
        try:
            db_service.upsert_application_history(session)
        except Exception:  # noqa: BLE001 — db_service already logs
            pass

    # -----------------------------------------------------------
    # Human-in-the-loop coordination
    # -----------------------------------------------------------
    def pause_for_manual_action(self, session_id: str, message: str) -> None:
        """Called by the runner: the flow needs manual input in the
        browser window (fill a field, answer a question, review + submit)."""
        self.update_session(
            session_id,
            status=AWAITING_MANUAL_ACTION,
            message=message,
        )

    def wait_for_resume(self, session_id: str, timeout: float) -> str:
        """Block the runner thread until the user resumes / cancels the
        session or the timeout expires. Returns RESUMED, CANCELLED or
        TIMEOUT."""
        with self._lock:
            event = self._resume_events.get(session_id)
        if event is None:
            raise UnknownSessionError(session_id)
        awakened = event.wait(timeout=timeout)
        with self._lock:
            # The outcome slot always exists (None until resume/cancel sets
            # it), so a timeout must be decided from ``awakened`` — a plain
            # dict.get default would never apply and a timeout would be
            # mistaken for a resume.
            outcome = self._outcomes.get(session_id) if awakened else None
            event.clear()
            self._outcomes[session_id] = None
        return outcome or (RESUMED if awakened else TIMEOUT)

    def is_cancelled(self, session_id: str) -> bool:
        """True once the user cancelled the session (checked by the runner
        between steps so a cancel also stops a run that is not paused)."""
        with self._lock:
            session = self._sessions.get(session_id)
            return bool(session) and session["status"] == CANCELLED

    def resume_session(self, session_id: str) -> dict:
        """Called from the API after the user finished the manual work."""
        return self._resume_internal(
            session_id,
            "Resumed by user — continuing the application flow.",
        )

    def auto_resume_session(self, session_id: str, *, submitted: bool = False) -> dict:
        """NEW — resume because the user's action was DETECTED in the
        shared browser (a Next/Submit-style click or the form page
        changing — see app/services/interaction_watch.py). Behaves like
        resume_session() but says so in the progress log, so the user
        understands why the run moved on without pressing Resume."""
        return self._resume_internal(
            session_id,
            "Continuing automatically — your action in the "
            "shared browser was detected.",
            outcome=SUBMITTED if submitted else RESUMED,
        )

    def _resume_internal(self, session_id: str, message: str,
                         outcome: str = RESUMED) -> dict:
        """Shared resume path. FIX — the status flip to RUNNING and the
        wake-up used to happen in TWO separate lock sections: the runner
        could re-pause (e.g. pause again on the very next page) between
        them, and the late status=RUNNING then OVERWROTE the new
        awaiting_manual_action — the session said 'running' while the
        thread was parked, Resume 409'd and the run wedged until its
        timeout. Everything now mutates under ONE lock, in the right
        order: status first, wake-up last."""
        with self._lock:
            if session_id not in self._sessions:
                raise UnknownSessionError(session_id)
            session = self._sessions[session_id]
            if session["status"] != AWAITING_MANUAL_ACTION:
                raise ValueError(
                    f"Session {session_id} is not awaiting manual action "
                    f"(status: {session['status']})"
                )
            session["status"] = RUNNING
            session["last_message"] = message
            session["events"].append({"at": _now(), "message": message})
            if len(session["events"]) > MAX_EVENTS_PER_SESSION:
                del session["events"][:-MAX_EVENTS_PER_SESSION]
            session["updated_at"] = _now()
            snapshot = dict(session)
            snapshot["events"] = list(session["events"])
            self._outcomes[session_id] = outcome
            self._resume_events[session_id].set()
        self._mirror(snapshot)
        return snapshot

    def cancel_session(self, session_id: str) -> dict:
        """Cancel a running or paused session. The runner thread wakes up,
        sees CANCELLED and aborts; terminal sessions are left untouched."""
        with self._lock:
            if session_id not in self._sessions:
                raise UnknownSessionError(session_id)
            if self._sessions[session_id]["status"] in TERMINAL_STATUSES:
                return dict(self._sessions[session_id])
            session = self._sessions[session_id]
            session["status"] = CANCELLED
            session["last_message"] = "Cancelled by user."
            session["events"].append({"at": _now(), "message": "Cancelled by user."})
            if len(session["events"]) > MAX_EVENTS_PER_SESSION:
                del session["events"][:-MAX_EVENTS_PER_SESSION]
            session["updated_at"] = _now()
            snapshot = {**session, "events": list(session["events"])}
            # Publish the terminal state before waking a waiting runner.
            self._outcomes[session_id] = CANCELLED
            self._resume_events[session_id].set()
        self._mirror(snapshot)
        return snapshot


# Shared instance used by the API and the runner.
store = SessionStore()
