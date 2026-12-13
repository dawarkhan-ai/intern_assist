"""Per-session virtual display + VNC server manager.

Remote Browser Control: every application run that starts a session with
``REMOTE_BROWSER_CONTROL`` enabled gets its own

    Xvfb :<display>   (virtual X screen, 1280x800x24 by default)
    x11vnc            (VNC server bound to 127.0.0.1 only, no password)

pair. The Playwright Chrome of that run is launched with ``DISPLAY``
pointing at that virtual screen, so the whole automation happens inside
it — and the browser router proxies the VNC stream to an authenticated
WebSocket, which the frontend feeds into noVNC. The user watches the
automated browser live inside their own web page and can take over with
mouse + keyboard at any moment (x11vnc runs with ``-shared``).

Security model:

    * x11vnc listens on 127.0.0.1 ONLY (-localhost) with no VNC password
      — nothing is exposed to the network directly.
    * The only door to the VNC stream is the backend's authenticated
      WebSocket bridge (JWT + session ownership, same rules as the rest
      of the API).

Everything here is best-effort with graceful fallback: when Xvfb or
x11vnc is not installed on the host, ``start_session_vnc()`` returns
``None`` and the runner keeps the OLD behaviour (local visible Chrome
window). Existing functionality is never broken by a missing binary.
"""

import os
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass

from app.core.config import (
    VNC_DISPLAY_MAX,
    VNC_DISPLAY_MIN,
    VNC_SCREEN_HEIGHT,
    VNC_SCREEN_WIDTH,
)
from app.core.logging_utils import get_logger

logger = get_logger("vnc")


@dataclass
class VncHandle:
    """Live virtual-display + VNC pair for one application session."""
    session_id: str
    display: int            # X display number (e.g. 20 → ":20")
    port: int               # x11vnc TCP port on 127.0.0.1
    width: int              # virtual screen size
    height: int


class _VncProcess:
    """One managed OS process (Xvfb or x11vnc) with a quiet stop()."""

    def __init__(self, cmd: list[str], label: str):
        self.label = label
        self.proc = subprocess.Popen(  # noqa: S603 — fixed argv, no shell
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )

    def stop(self) -> None:
        if self.proc.poll() is not None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                logger.warning("%s (pid %d) refused to die", self.label,
                               self.proc.pid)


def vnc_available() -> bool:
    """True when both external binaries needed for remote browser control
    exist on this host. Cached — a missing binary is not a transient state."""
    return not missing_vnc_binaries()


def missing_vnc_binaries() -> list[str]:
    """The VNC-related binaries missing on this host (empty when all are
    installed). The runner turns this into a progress-log event so the
    frontend's progress log explains WHY the live browser share is off
    instead of silently missing."""
    global _availability_cached
    if _availability_cached is None:
        _availability_cached = [b for b in ("Xvfb", "x11vnc")
                                if not shutil.which(b)]
        if _availability_cached:
            logger.warning(
                "Remote browser control unavailable — missing binaries: %s. "
                "Falling back to the local Chrome window behaviour.",
                ", ".join(_availability_cached),
            )
    return list(_availability_cached)


_availability_cached: list[str] | None = None


def _display_socket(display: int) -> str:
    return f"/tmp/.X11-unix/X{display}"


def _wait_socket(path: str, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(path):
            return True
        time.sleep(0.1)
    return False


def _wait_port(port: int, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _free_port() -> int:
    """An unused localhost TCP port (small TOCTOU window — acceptable for
    an internal VNC port; x11vnc failing to bind is caught and reported)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class VncManager:
    """Thread-safe registry of live per-session VNC pairs.

    Called from the runner threads (start/stop) and from the API
    (read-only lookups). One session → one virtual display → one x11vnc.
    """

    def __init__(self):
        self._handles: dict[str, VncHandle] = {}
        self._xvfb_procs: dict[str, _VncProcess] = {}
        self._vnc_procs: dict[str, _VncProcess] = {}
        self._lock = threading.RLock()

    # -----------------------------------------------------------
    # Lookup (API side)
    # -----------------------------------------------------------
    def get(self, session_id: str) -> VncHandle | None:
        with self._lock:
            handle = self._handles.get(session_id)
            return handle

    def is_active(self, session_id: str) -> bool:
        return self.get(session_id) is not None

    def missing_vnc_binaries(self) -> list[str]:
        """The VNC binaries missing on this host (empty = all installed).

        Instance method on purpose: the runner and the browser router both
        call ``vnc_manager.missing_vnc_binaries()`` — the module-level
        helper of the same name is kept for standalone use.
        """
        return missing_vnc_binaries()

    # -----------------------------------------------------------
    # Lifecycle (runner side)
    # -----------------------------------------------------------
    def start_session_vnc(self, session_id: str) -> VncHandle | None:
        """Bring up the virtual display + VNC server for one run.

        Returns the handle, or ``None`` when the feature is unavailable on
        this host — the caller then keeps the legacy local-window flow.
        """
        if not vnc_available():
            return None

        with self._lock:
            if session_id in self._handles:      # already up (shouldn't happen)
                return self._handles[session_id]
            display = self._pick_display()
            if display is None:
                logger.warning("No free X display in %d..%d — remote view off.",
                               VNC_DISPLAY_MIN, VNC_DISPLAY_MAX)
                return None

            xvfb = _VncProcess(
                ["Xvfb", f":{display}",
                 "-screen", "0", f"{VNC_SCREEN_WIDTH}x{VNC_SCREEN_HEIGHT}x24",
                 "-nolisten", "tcp", "+extension", "RANDR"],
                f"Xvfb:{display}({session_id})",
            )
            if not _wait_socket(_display_socket(display)):
                logger.warning("Xvfb :%d did not come up — remote view off.",
                               display)
                xvfb.stop()
                return None

            port = _free_port()
            vnc = _VncProcess(
                ["x11vnc", "-display", f":{display}",
                 "-rfbport", str(port),
                 "-localhost", "-nopw",
                 "-forever", "-shared",
                 "-noxdamage", "-wait", "5", "-defer", "10"],
                f"x11vnc:{display}({session_id})",
            )
            if not _wait_port(port):
                logger.warning("x11vnc on port %d did not come up — "
                               "remote view off.", port)
                vnc.stop()
                xvfb.stop()
                return None

            handle = VncHandle(
                session_id=session_id, display=display, port=port,
                width=VNC_SCREEN_WIDTH, height=VNC_SCREEN_HEIGHT,
            )
            self._handles[session_id] = handle
            self._xvfb_procs[session_id] = xvfb
            self._vnc_procs[session_id] = vnc

        logger.info("Session %s: virtual display :%d, VNC on 127.0.0.1:%d.",
                    session_id, display, port)
        return handle

    def stop_session_vnc(self, session_id: str) -> None:
        """Tear the pair down (browser already closed by the runner)."""
        with self._lock:
            handle = self._handles.pop(session_id, None)
            xvfb = self._xvfb_procs.pop(session_id, None)
            vnc = self._vnc_procs.pop(session_id, None)
        if vnc is not None:
            vnc.stop()
        if xvfb is not None:
            xvfb.stop()
        if handle is not None:
            logger.info("Session %s: VNC stopped (display :%d, port %d).",
                        session_id, handle.display, handle.port)

    def _pick_display(self) -> int | None:
        """First free display number; a stale /tmp/.X11-unix socket means
        the number is taken, and live handles reserve theirs too."""
        for display in range(VNC_DISPLAY_MIN, VNC_DISPLAY_MAX + 1):
            if os.path.exists(_display_socket(display)):
                continue
            if any(h.display == display for h in self._handles.values()):
                continue
            return display
        return None


# Shared instance (used by the runner threads and the browser router).
vnc_manager = VncManager()
