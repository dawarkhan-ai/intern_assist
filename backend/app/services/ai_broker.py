"""The AI request broker — the backend hands AI work to the BROWSER.

Ollama models run ONLY on the user's computer, so the backend never
calls Ollama directly. Instead, it parks the prompt/messages and
model-specific configuration in this broker and BLOCKS the run thread
until the browser delivers the answer:

    1. run thread      → ai_broker.request_inference(...)   (blocks)
    2. frontend polls  → GET /applications/{id}/ai/next     (task out)
    3. frontend runs the prompt on the user's local Ollama
    4. frontend posts  → POST /applications/{id}/ai/answer  (answer in)
    5. run thread wakes up and parses the answer like any Ollama reply

Fail-safe behaviour (a run must never hang on the browser):

* ``request_inference`` waits at most ``AI_BRIDGE_TIMEOUT_SECONDS``
  (config) — on timeout it returns ``None`` and the caller skips the
  AI step.
* A cancelled run is detected via a ``cancel_check`` callback and also
  returns ``None`` immediately.
* Tasks are removed from the queue the moment they are answered,
  timed out or cancelled — a stale task can never be answered twice.
"""

import logging
import threading
import time
import uuid

from app.core.config import AI_BRIDGE_TIMEOUT_SECONDS

logger = logging.getLogger("ai_broker")


class _PendingTask:
    """One parked inference request waiting for the browser."""

    def __init__(
        self,
        kind: str,
        prompt: str,
        model: str,
        *,
        messages: list[dict[str, str]] | None = None,
        options: dict | None = None,
        think: bool | None = None,
        response_format: str = "json",
    ) -> None:
        self.id = uuid.uuid4().hex
        self.kind = kind                 # "eligibility" | "field_match"
        self.prompt = prompt
        self.model = model
        self.messages = messages
        self.options = options
        self.think = think
        self.response_format = response_format
        self.created_at = time.time()
        self.done = threading.Event()
        self.content: str | None = None  # the raw model output text

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "prompt": self.prompt,
            "model": self.model,
            "messages": self.messages,
            "options": self.options,
            "think": self.think,
            "format": self.response_format,
            "created_at": self.created_at,
        }


# session_id → [pending tasks]; guarded by _lock. Tasks only exist
# while a run thread is actively waiting for them, so the map stays
# tiny (at most one task at a time in the current flows).
_tasks: dict[str, list[_PendingTask]] = {}
_lock = threading.Lock()


def _pop_task(session_id: str, task: _PendingTask) -> None:
    """Remove ``task`` from its queue (housekeeping, never raises)."""
    with _lock:
        queue = _tasks.get(session_id)
        if not queue:
            return
        try:
            queue.remove(task)
        except ValueError:
            pass
        if not queue:
            _tasks.pop(session_id, None)


def request_inference(session_id: str, kind: str, prompt: str,
                      model: str,
                      *,
                      messages: list[dict[str, str]] | None = None,
                      options: dict | None = None,
                      think: bool | None = None,
                      response_format: str = "json",
                      timeout_seconds: int | None = None,
                      cancel_check=None) -> str | None:
    """Park an inference request and wait for the browser's answer.

    Returns the raw model output (the same string an Ollama chat reply
    would carry in ``message.content``), or ``None`` when the browser
    did not answer in time / the run was cancelled / the waiter gave up
    for any other reason.
    """
    timeout = timeout_seconds or AI_BRIDGE_TIMEOUT_SECONDS
    task = _PendingTask(
        kind, prompt, model,
        messages=messages,
        options=options,
        think=think,
        response_format=response_format,
    )
    with _lock:
        _tasks.setdefault(session_id, []).append(task)

    deadline = time.monotonic() + timeout
    logger.info("AI bridge: parked a '%s' task for session %s "
                "(waiting up to %ss for the browser).",
                kind, session_id, timeout)
    try:
        while True:
            if task.done.wait(timeout=1.0):
                if task.content is not None:
                    logger.info("AI bridge: browser answered task %s "
                                "(%s).", task.id[:8], kind)
                    return task.content
                return None  # answered empty — treat as no answer
            if cancel_check is not None and cancel_check():
                logger.info("AI bridge: run %s cancelled while waiting "
                            "for the browser.", session_id)
                return None
            if time.monotonic() >= deadline:
                logger.warning(
                    "AI bridge: no browser answer within %ss — the task "
                    "is dropped. Is the browser tab open and is local "
                    "Ollama running?", timeout)
                return None
    finally:
        _pop_task(session_id, task)


def next_task(session_id: str) -> dict | None:
    """The oldest pending task for the session (the frontend polls
    this). Every parked task belongs to a live waiter that removes it
    from the queue itself (timeout/cancel/answer), so no extra TTL
    bookkeeping is needed here."""
    with _lock:
        for task in _tasks.get(session_id, []):
            if not task.done.is_set():
                return task.to_dict()
    return None


def submit_answer(session_id: str, task_id: str, content: str) -> bool:
    """Hand the browser's answer to the waiting run thread. Returns
    False when the task is unknown/expired (the frontend just drops
    it — no retry, the backend already fell back)."""
    with _lock:
        for task in _tasks.get(session_id, []):
            if task.id == task_id and not task.done.is_set():
                task.content = content
                task.done.set()
                return True
    return False


def reset_state() -> None:
    """Forget everything (tests)."""
    with _lock:
        _tasks.clear()
