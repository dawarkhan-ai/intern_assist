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


def _wait_vnc_ready(port: int, proc: subprocess.Popen,
                    timeout: float = 8.0) -> bool:
    """Wait until the listener on ``port`` is REALLY the VNC server.

    Plain TCP connect (the old ``_wait_port``) is NOT enough: between
    ``_free_port()`` and x11vnc's bind there is a TOCTOU window, and Chrome
    — launched seconds later with dozens of internal listeners (DevTools,
    mojo, …) — can occupy an ephemeral port too. A wrong listener accepts
    TCP just as happily, the handle would look 'available', and the noVNC
    handshake would die instantly: the exact 'Failed to connect to
    server' with a perfectly healthy-looking run. A VNC server speaks
    RFB, so we read the banner: the first bytes MUST be 'RFB nnn.nnn'.
    Also fails fast when the x11vnc process itself exits (e.g. the port
    was already taken and it refused to bind).
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            logger.warning("x11vnc exited during startup (rc=%s) — port %d "
                           "was probably taken by another process.",
                           proc.returncode, port)
            return False
        try:
            with socket.create_connection(("127.0.0.1", port),
                                          timeout=0.5) as sock:
                sock.settimeout(1.0)
                banner = sock.recv(12)
            if banner.startswith(b"RFB "):
                return True
            logger.warning("Port %d accepted a connection but is NOT a VNC "
                           "server (banner %r) — another process took the "
                           "port. Retrying with a new port…", port,
                           banner[:8])
        except OSError:
            pass
        time.sleep(0.1)
    logger.warning("No RFB banner on port %d within %.0fs — VNC server "
                   "did not come up.", port, timeout)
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

    CHANGED (self-healing): the manager now tracks process liveness and
    can respawn a dead x11vnc on the same display, because a VNC server
    that died mid-run used to leave a still-'available' handle that every
    noVNC connection instantly bounced off ('Failed to connect to
    server') with nothing in the logs explaining why.
    """

    HEAL_COOLDOWN_S = 3.0
    # How many times _pair_alive_locked retries the RFB banner read before
    # declaring the pair dead. A SINGLE transient refusal (x11vnc briefly
    # busy mid-handshake with another viewer, a kernel backlog blip) used
    # to return False → ensure_session_vnc respawned x11vnc → the active
    # viewer's TCP connection died → the bridge logged 'open → closed' in
    # ~1s and noVNC reconnected, looping forever. Retrying absorbs the
    # blip without tearing a working stream down.
    LIVENESS_RETRY = 3
    LIVENESS_RETRY_DELAY_S = 0.25

    def __init__(self):
        self._handles: dict[str, VncHandle] = {}
        self._xvfb_procs: dict[str, _VncProcess] = {}
        self._vnc_procs: dict[str, _VncProcess] = {}
        self._lock = threading.RLock()
        # Last failure reason per session (shown by the browser status
        # endpoint so the panel can explain WHY instead of failing dumbly).
        self._last_error: dict[str, str] = {}
        self._last_heal: dict[str, float] = {}
        # Count of viewer WebSocket bridges currently pumping bytes for
        # this session. The status-poll self-heal path checks this before
        # respawning x11vnc: a respawn kills every active viewer's TCP
        # connection, so we only do it when the x11vnc PROCESS is actually
        # dead (poll() is not None), never just because a banner probe
        # transiently failed while a viewer is connected.
        self._active_viewers: dict[str, int] = {}

    # -----------------------------------------------------------
    # Lookup (API side)
    # -----------------------------------------------------------
    def get(self, session_id: str) -> VncHandle | None:
        with self._lock:
            handle = self._handles.get(session_id)
            return handle

    def pair_alive(self, session_id: str) -> bool:
        """True when BOTH managed OS processes of the pair still run.

        A handle whose x11vnc/Xvfb died is a zombie: the API would keep
        advertising it as available and every viewer connection would
        bounce. Also checks that the registered port still answers with an
        RFB banner — a dead-but-unreaped child or a port hijacked by
        another process must not pass as a healthy stream.
        """
        with self._lock:
            xvfb = self._xvfb_procs.get(session_id)
            vnc = self._vnc_procs.get(session_id)
        if xvfb is None or vnc is None:
            return False
        if xvfb.proc.poll() is not None or vnc.proc.poll() is not None:
            return False
        handle = self.get(session_id)
        if handle is None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", handle.port),
                                          timeout=0.5) as sock:
                sock.settimeout(1.0)
                return bool(sock.recv(4).startswith(b"RFB "))
        except OSError:
            return False

    def last_error(self, session_id: str) -> str | None:
        with self._lock:
            return self._last_error.get(session_id)

    # -----------------------------------------------------------
    # Active-viewer registry (called by the WebSocket bridge)
    # -----------------------------------------------------------
    def register_viewer(self, session_id: str) -> None:
        """Called by the bridge right after it accepts a WebSocket and
        opens the TCP leg to x11vnc. While at least one viewer is
        registered, the status-poll self-heal will NOT respawn x11vnc on a
        transient banner-probe failure — a respawn would sever the very
        stream we are trying to keep alive."""
        with self._lock:
            self._active_viewers[session_id] = (
                self._active_viewers.get(session_id, 0) + 1)

    def release_viewer(self, session_id: str) -> None:
        """Called by the bridge when either pump ends (viewer disconnected
        or x11vnc closed the TCP). Pairs with register_viewer; never
        raises."""
        with self._lock:
            n = self._active_viewers.get(session_id, 0)
            if n <= 1:
                self._active_viewers.pop(session_id, None)
            else:
                self._active_viewers[session_id] = n - 1

    def active_viewers(self, session_id: str) -> int:
        with self._lock:
            return self._active_viewers.get(session_id, 0)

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
    def ensure_session_vnc(self, session_id: str) -> VncHandle | None:
        """Return a LIVE handle for the session, self-healing what broke.

        - no handle        → start a fresh pair (same as start_session_vnc)
        - pair healthy     → return it unchanged
        - x11vnc dead,
          Xvfb alive       → respawn ONLY x11vnc on the same display: Chrome
                             keeps rendering, the view comes back on a new
                             port within seconds
        - Xvfb dead        → tear down (the browser on that display is gone
                             anyway) and return None

        ``None`` means 'no view available now' — the caller keeps working
        and the status endpoint explains the reason. Heal attempts are
        rate-limited so concurrent status polls cannot spawn-storm.
        """
        if not vnc_available():
            return None

        with self._lock:
            handle = self._handles.get(session_id)
            xvfb = self._xvfb_procs.get(session_id)
            vnc = self._vnc_procs.get(session_id)

            if handle is not None and self._pair_alive_locked(
                    session_id, handle, xvfb, vnc):
                self._last_error.pop(session_id, None)
                return handle

            if handle is not None:
                # Something died. Xvfb death is unrecoverable (the Chrome
                # window lived on that display and is gone with it).
                if xvfb is None or xvfb.proc.poll() is not None:
                    self._last_error[session_id] = (
                        "The virtual display (Xvfb) of this run died — the "
                        "live view cannot recover. The run itself keeps "
                        "going; start a new run to get a fresh view.")
                    logger.warning("Session %s: Xvfb died — tearing the VNC "
                                   "pair down.", session_id)
                    self._teardown_locked(session_id)
                    return None
                # x11vnc is dead OR stopped answering RFB banners.
                # Stop the old x11vnc process (if still running) and
                # respawn it on the same display instead of leaking the
                # entire Xvfb/x11vnc pair by falling through to _start_pair_locked.
                now = time.monotonic()
                if now - self._last_heal.get(session_id, 0.0) < self.HEAL_COOLDOWN_S:
                    return None
                self._last_heal[session_id] = now
                if vnc is not None and vnc.proc.poll() is None:
                    logger.warning(
                        "Session %s: x11vnc is running but not speaking RFB — "
                        "restarting it on display :%d.",
                        session_id, handle.display,
                    )
                    vnc.stop()
                new_handle = self._respawn_vnc_locked(session_id, handle)
                if new_handle is not None:
                    self._last_error.pop(session_id, None)
                    return new_handle
                self._last_error[session_id] = (
                    "The VNC server of this run died and the automatic "
                    "restart failed. The run keeps going; the live view "
                    "will retry on the next check.")
                return None

            # No handle at all — start a fresh pair.
            return self._start_pair_locked(session_id)

    def start_session_vnc(self, session_id: str) -> VncHandle | None:
        """Bring up the virtual display + VNC server for one run (runner
        entry point). Kept as the runner-facing name — it now goes
        through the self-healing ensure() path, which for a session
        without a handle simply starts a fresh pair.

        Returns the handle, or ``None`` when the feature is unavailable on
        this host — the caller then keeps the legacy local-window flow.
        """
        return self.ensure_session_vnc(session_id)

    def stop_session_vnc(self, session_id: str) -> None:
        """Tear the pair down (browser already closed by the runner)."""
        with self._lock:
            self._teardown_locked(session_id)

    # -----------------------------------------------------------
    # Internal helpers (call ONLY while holding self._lock)
    # -----------------------------------------------------------
    def _pair_alive_locked(self, session_id, handle, xvfb, vnc) -> bool:
        """True only when the pair is REALLY alive: processes running AND
        the registered port still answers with an RFB banner.

        Retries the banner probe a few times before declaring death: a
        single transient refusal (x11vnc briefly mid-handshake with
        another viewer, a backlog blip) used to make this return False,
        which sent ensure_session_vnc down the respawn path — and the
        respawn killed the active viewer's TCP connection, producing the
        ~1s 'bridge open → closed' loop. With viewers connected we are
        EXTRA conservative: only the process-poll (cheap, deterministic)
        can fail the check; a banner probe that eventually succeeds is
        enough."""
        if handle is None or xvfb is None or vnc is None:
            return False
        if xvfb.proc.poll() is not None or vnc.proc.poll() is not None:
            return False
        # When a viewer is actively streaming, a flaky banner probe must
        # NOT tear the pair down — the TCP leg is provably carrying RFB
        # bytes, so the port IS a VNC server; a fresh probe just lost the
        # race with x11vnc's accept loop. Trust the live process state.
        if self._active_viewers.get(session_id, 0) > 0:
            return True
        for attempt in range(self.LIVENESS_RETRY):
            try:
                with socket.create_connection(("127.0.0.1", handle.port),
                                              timeout=0.5) as sock:
                    sock.settimeout(1.0)
                    banner = sock.recv(4)
                    if banner.startswith(b"RFB "):
                        return True
                    # Wrong listener (port hijacked) — no point retrying.
                    return False
            except OSError:
                pass
            time.sleep(self.LIVENESS_RETRY_DELAY_S)
        return False

    def _spawn_xvfb_locked(self, session_id: str, display: int) -> _VncProcess:
        return _VncProcess(
            ["Xvfb", f":{display}",
             "-screen", "0", f"{VNC_SCREEN_WIDTH}x{VNC_SCREEN_HEIGHT}x24",
             "-nolisten", "tcp", "+extension", "RANDR"],
            f"Xvfb:{display}({session_id})",
        )

    def _spawn_x11vnc_locked(self, session_id: str, display: int,
                             port: int) -> _VncProcess:
        # THE FIX (choppy/hanging scroll in the shared browser):
        # ``-noxdamage`` forced x11vnc to POLL the whole screen for
        # changes instead of reacting to X damage events — while the
        # remote page scrolled, frames were missed and the stream felt
        # like it hung between jumps. With X DAMAGE enabled (the
        # default; the flag is kept explicit here) updates are
        # event-driven: scrolling produces a steady, smooth frame rate at
        # a fraction of the CPU. ``-defer 8`` pushes each finished frame
        # out after at most 8ms instead of batching longer, which keeps
        # the visual latency low during fast scrolling.
        return _VncProcess(
            ["x11vnc", "-display", f":{display}",
             "-rfbport", str(port),
             "-localhost", "-nopw",
             "-forever", "-shared",
             "-xdamage", "-wait", "5", "-defer", "8"],
            f"x11vnc:{display}({session_id})",
        )

    def _start_pair_locked(self, session_id: str) -> VncHandle | None:
        """Fresh Xvfb + x11vnc pair for the session."""
        display = self._pick_display()
        if display is None:
            self._last_error[session_id] = (
                "No free X display number on the server — all "
                f"{VNC_DISPLAY_MIN}..{VNC_DISPLAY_MAX} are in use.")
            logger.warning("No free X display in %d..%d — remote view off.",
                           VNC_DISPLAY_MIN, VNC_DISPLAY_MAX)
            return None

        xvfb = self._spawn_xvfb_locked(session_id, display)
        if not _wait_socket(_display_socket(display)):
            self._last_error[session_id] = (
                "The virtual display (Xvfb) failed to start on the server.")
            logger.warning("Xvfb :%d did not come up — remote view off.",
                           display)
            xvfb.stop()
            return None

        handle = self._start_x11vnc_locked(session_id, display, xvfb)
        if handle is None:
            xvfb.stop()
            return None

        self._handles[session_id] = handle
        self._xvfb_procs[session_id] = xvfb
        logger.info("Session %s: virtual display :%d, VNC on 127.0.0.1:%d.",
                    session_id, handle.display, handle.port)
        return handle

    def _start_x11vnc_locked(self, session_id: str, display: int,
                             xvfb: _VncProcess) -> VncHandle | None:
        """Spawn x11vnc on a verified port; a plain TCP open is NOT enough
        (see _wait_vnc_ready) — a wrong listener would look available and
        bounce every noVNC connection silently. A refused bind or a hijack
        is retried on a couple of fresh ports before giving up."""
        for attempt in range(3):
            port = _free_port()
            vnc = self._spawn_x11vnc_locked(session_id, display, port)
            if _wait_vnc_ready(port, vnc.proc):
                # Register the process FIRST — a handle without a registered
                # x11vnc process is a zombie in pair_alive() and would be
                # rejected/reflapped by every health check.
                self._vnc_procs[session_id] = vnc
                return VncHandle(
                    session_id=session_id, display=display, port=port,
                    width=VNC_SCREEN_WIDTH, height=VNC_SCREEN_HEIGHT,
                )
            vnc.stop()
            logger.warning("x11vnc on port %d did not come up (attempt "
                           "%d/3) — trying a new port.", port, attempt + 1)
        self._last_error[session_id] = (
            "The VNC server could not start on the server (its port never "
            "became a working RFB listener).")
        logger.warning("Session %s: x11vnc failed to start after 3 "
                       "attempts — remote view off.", session_id)
        return None

    def _respawn_vnc_locked(self, session_id: str,
                            old_handle: VncHandle) -> VncHandle | None:
        """Restart ONLY x11vnc on the same (still-alive) display."""
        logger.info("Session %s: x11vnc died — restarting it on the same "
                    "display :%d.", session_id, old_handle.display)
        self._vnc_procs.pop(session_id, None)  # old proc already dead
        handle = self._start_x11vnc_locked(session_id, old_handle.display,
                                           self._xvfb_procs.get(session_id))
        if handle is None:
            return None
        self._handles[session_id] = handle
        logger.info("Session %s: VNC view recovered — new port "
                    "127.0.0.1:%d (was %d).", session_id, handle.port,
                    old_handle.port)
        return handle

    def _teardown_locked(self, session_id: str) -> None:
        handle = self._handles.pop(session_id, None)
        xvfb = self._xvfb_procs.pop(session_id, None)
        vnc = self._vnc_procs.pop(session_id, None)
        self._last_error.pop(session_id, None)
        self._last_heal.pop(session_id, None)
        self._active_viewers.pop(session_id, None)
        if vnc is not None:
            vnc.stop()
        if xvfb is not None:
            xvfb.stop()
        if handle is not None:
            # A SIGKILLed Xvfb can leave its /tmp/.X11-unix/X{n} socket
            # behind; _pick_display treats that number as taken FOREVER,
            # and after ~50 leaked displays remote view is dead until
            # someone removes the sockets by hand. Remove ours on teardown.
            try:
                stale = _display_socket(handle.display)
                if os.path.exists(stale):
                    os.unlink(stale)
            except OSError:
                pass  # already gone / not removable — best effort only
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
