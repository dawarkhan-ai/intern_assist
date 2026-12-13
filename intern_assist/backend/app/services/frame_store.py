"""Live screenshot frames — the Windows-friendly browser share.

The VNC share needs Xvfb + x11vnc, which exist only on Linux; on a
Windows/macOS dev machine the binaries can never be installed and the
live view was simply missing. This module is the fallback: while a run
is alive (and has no VNC stream) the runner thread captures the
automation page as JPEG screenshots, and the API serves the latest
frame at ``GET /applications/{id}/frame`` — the frontend polls that
URL and shows the frames as a live (read-only) view.

WHY the capture runs on the runner thread, not a background one:
Playwright's sync API is greenlet-based — calling ``page.screenshot()``
from any thread other than the one that created the page raises
``greenlet.error: cannot switch to a different thread``. So the capture
hooks live inside the automation flow itself (the pause loop in the
runner's ``interact_cb``, and small waits between steps), all on the
same thread that owns the page. The store is just a dict guarded by a
lock — put/get from different threads is fine.
"""

import threading
import time

from app.core.logging_utils import get_logger

logger = get_logger("frames")


class FrameStore:
    """Thread-safe registry of the latest screenshot per session."""

    def __init__(self):
        self._frames: dict[str, tuple[float, bytes]] = {}
        self._lock = threading.RLock()

    def put(self, session_id: str, jpeg: bytes) -> None:
        """Record the latest frame for a session (overwrites the old one)."""
        with self._lock:
            self._frames[session_id] = (time.monotonic(), jpeg)

    def get(self, session_id: str) -> tuple[float, bytes] | None:
        with self._lock:
            return self._frames.get(session_id)

    def pop(self, session_id: str) -> None:
        """Forget a session's frame (called when the run's browser closed)."""
        with self._lock:
            self._frames.pop(session_id, None)


frame_store = FrameStore()


def capture_page_frame(session_id: str, page) -> bool:
    """Screenshot the automation page NOW (runner thread only!) and
    store it for the /frame endpoint. Best-effort: a page mid-navigation
    or a closed tab is logged (debug) and simply not captured — the
    next hook retries. Returns True when a frame was stored."""
    try:
        jpeg = page.screenshot(type="jpeg", quality=70, timeout=8000)
    except Exception as exc:  # noqa: BLE001 — capture must never break
        # the run itself; the page may be mid-navigation.
        logger.debug("Frame capture failed (session %s): %s",
                     session_id, exc)
        return False
    frame_store.put(session_id, jpeg)
    return True


def frame_pause_loop(session_id: str, page, stop_check, poll_seconds=2.0,
                      on_cancel=None):
    """Pause the RUNNER THREAD while showing live frames.

    Blocks while ``stop_check()`` is False (the manual-action pause),
    capturing a frame every ``poll_seconds`` so the frontend's
    screenshot view keeps updating while the automation waits for the
    user. All Playwright calls stay on the runner's own thread — see
    the module docstring. ``stop_check`` returning True ends the loop
    (the caller then resumes/cancels through its normal path); an
    ``on_cancel`` callback fires when stop_check raised, letting the
    caller translate that into its own cancel semantics.
    """
    while True:
        try:
            if stop_check():
                return
        except Exception as exc:  # noqa: BLE001 — caller-defined check
            if on_cancel is not None:
                on_cancel(exc)
            return
        capture_page_frame(session_id, page)
        time.sleep(poll_seconds)
