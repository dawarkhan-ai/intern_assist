"""Remote Browser Control — API surface.

NEW endpoints (mounted in app/main.py, all under ``/applications/{id}``):

    GET  /applications/{id}/browser     VNC availability for the run
                                        (active | fallback + why)
    POST /applications/{id}/browser/attach   (re)start VNC for a run that
                                        is alive but has no stream yet
                                        (e.g. started before the feature)
    WS   /applications/{id}/browser/ws   the actual VNC stream — a
                                        WebSocket bridge between the
                                        browser client and the session's
                                        x11vnc port on 127.0.0.1

The stream is what the frontend's noVNC client connects to; noVNC itself
(an HTML/JS VNC client) is served by the backend as static files under
``/novnc/`` so the iframe needs no extra server.

Auth: the WebSocket accepts the caller's JWT either as a query parameter
(``?token=…`` — WebSocket browsers cannot set Authorization headers) or
as a ``Bearer`` header, then enforces the same session ownership rules as
the rest of the API. A user can only watch/control their OWN run.
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, \
    WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response

from app.core.security import get_current_user, decode_access_token
from app.db.models import User
from app.services.session_store import UnknownSessionError, store
from app.services.vnc_manager import vnc_manager
from app.services.frame_store import frame_store
from app.core.config import (
    NOVNC_STATIC_DIR,
    REMOTE_BROWSER_CONTROL,
    VNC_WS_BRIDGE_BUFFER,
)
from app.core.logging_utils import get_logger
import os

logger = get_logger("vnc-api")

router = APIRouter(tags=["remote-browser"])


def _live_session(session_id: str) -> dict | None:
    """The live in-memory session, or None (unlike main.py's
    _require_access we do NOT fall back to archived history — an archived
    run has no browser to control)."""
    try:
        return store.get_session(session_id)
    except UnknownSessionError:
        return None


def _require_live_session(session_id: str, user: User) -> dict:
    session = _live_session(session_id)
    if session is None:
        raise HTTPException(404, f"Unknown session: {session_id}")
    if not (session.get("user_id") is None or
            str(session.get("user_id")) == str(user.id)):
        raise HTTPException(403, "This run belongs to a different user.")
    return session


# ---------------------------------------------------------------
# REST endpoints
# ---------------------------------------------------------------
@router.get("/applications/{session_id}/browser")
def browser_status(session_id: str,
                   user: User = Depends(get_current_user)):
    """Can the client attach a live view to this run?"""
    session = _require_live_session(session_id, user)
    handle = vnc_manager.get(session_id)
    active = handle is not None
    frame = None if active else frame_store.get(session_id)
    if active:
        reason = None
    elif frame is not None:
        reason = None
    elif vnc_manager.missing_vnc_binaries():
        reason = ("No live VNC stream for this session — the server is "
                  "missing binaries: "
                  + ", ".join(vnc_manager.missing_vnc_binaries())
                  + ". Install xvfb + x11vnc to enable the live view; "
                  "the run itself continues normally.")
    else:
        reason = ("No live VNC stream for this session — it is either "
                  "finished, or the stream was not available on the "
                  "server when the run started.")
    return {
        "session_id": session_id,
        "status": session["status"],
        "available": active or frame is not None,
        # vnc: full interactive stream; screenshot: read-only frames
        # (host without Xvfb/x11vnc — Windows/macOS); fallback: nothing.
        "mode": ("vnc" if active
                 else "screenshot" if frame is not None else "fallback"),
        "display": f":{handle.display}" if handle else None,
        "width": handle.width if handle else None,
        "height": handle.height if handle else None,
        "enabled": REMOTE_BROWSER_CONTROL,
        "reason": reason,
    }


def _frame_user(request: Request) -> User:
    """Auth for the /frame endpoint. The consumer is an ``<img src>``,
    which cannot set an Authorization header — the JWT is accepted as
    ``?token=`` (the Bearer header still works for API-style callers)."""
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else None
    if not token:
        token = request.query_params.get("token")
    if not token:
        raise HTTPException(401, "Not authenticated.")
    user_id = decode_access_token(token)
    if not user_id:
        raise HTTPException(401, "Invalid or expired token.")
    try:
        from app.db.engine import session_scope
        from app.db.repository import get_user_by_id
        with session_scope() as db:
            user = get_user_by_id(db, user_id)
    except Exception as exc:  # noqa: BLE001 — DB down: refuse the frame
        raise HTTPException(503, "Authentication backend unavailable.") from exc
    if user is None:
        raise HTTPException(401, "Unknown user.")
    return user


@router.get("/applications/{session_id}/frame",
            response_model=None)
def browser_frame(session_id: str,
                  user: User = Depends(_frame_user)):
    """The latest screenshot frame of this run's page (JPEG), for the
    screenshot-mode live view. 404 until the first frame exists; the
    frontend keeps polling — frames appear once the page opens.

    Auth accepts the JWT either as an ``Authorization: Bearer`` header
    or as ``?token=`` — the consumer is an ``<img src>``, which cannot
    send headers."""
    _require_live_session(session_id, user)
    frame = frame_store.get(session_id)
    if frame is None:
        raise HTTPException(404, "No frame yet for this session.")
    _ts, jpeg = frame
    return Response(jpeg, media_type="image/jpeg")


@router.post("/applications/{session_id}/browser/attach")
async def browser_attach(session_id: str,
                          user: User = Depends(get_current_user)):
    """(Re)start the VNC stream for an ALIVE session that has no stream
    yet. The browser window must still be open — the runner re-parents it
    to the new display (moving an X window between displays is not
    possible, so we start a display only; when the run is paused and its
    Chrome already sits on a display, the manager returns that display)."""
    session = _require_live_session(session_id, user)
    if session["status"] not in ("running", "awaiting_manual_action"):
        raise HTTPException(
            409, f"Session is {session['status']} — no live browser to "
                  "attach to.")
    handle = vnc_manager.get(session_id)
    if handle is None:
        # Only useful when the browser is still opening/paused — for a
        # run already past browser launch there is nothing to show; a
        # fresh start here would show an empty desktop.
        raise HTTPException(
            409, "No VNC display exists for this run — the browser was "
                 "launched before remote control was available, or the "
                 "run is past its browser phase. Start a new run to use "
                 "the remote view.")
    return {
        "session_id": session_id,
        "available": True,
        "display": f":{handle.display}",
        "width": handle.width,
        "height": handle.height,
    }


# ---------------------------------------------------------------
# WebSocket bridge: browser (noVNC) ⇄ x11vnc
# ---------------------------------------------------------------
async def _websocket_user(websocket: WebSocket) -> User | None:
    """Authenticate a WebSocket handshake. Browsers cannot set an
    Authorization header on a WebSocket, so the JWT is accepted as
    ``?token=`` too. Returns None on failure (caller closes the socket)."""
    # Header first (works for non-browser clients)
    auth = websocket.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else None
    if not token:
        token = websocket.query_params.get("token")
    if not token:
        return None
    user_id = decode_access_token(token)
    if not user_id:
        return None
    # Look the user up through the same DB path as the REST auth.
    try:
        from app.db.engine import session_scope
        from app.db.repository import get_user_by_id
        with session_scope() as db:
            return get_user_by_id(db, user_id)
    except Exception:  # noqa: BLE001 — DB down: refuse, never leak the stream
        return None


@router.websocket("/applications/{session_id}/browser/ws")
async def browser_stream(websocket: WebSocket, session_id: str):
    """Bidirectional VNC bridge. Each accepted socket pumps raw RFB bytes
    between the client and the session's x11vnc port on 127.0.0.1."""
    user = await _websocket_user(websocket)
    if user is None:
        await websocket.close(code=4401, reason="Not authenticated.")
        return

    session = _live_session(session_id)
    if session is None:
        await websocket.close(code=4404, reason="Unknown session.")
        return
    if not (session.get("user_id") is None or
            str(session.get("user_id")) == str(user.id)):
        await websocket.close(
            code=4403, reason="This run belongs to a different user.")
        return

    handle = vnc_manager.get(session_id)
    if handle is None:
        await websocket.close(
            code=4409, reason="No live VNC stream for this session.")
        return

    await websocket.accept()
    logger.info("VNC bridge open: session %s ← user %s.",
                session_id, user.id)

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1",
                                                       handle.port)
    except OSError as exc:
        await websocket.close(code=1011, reason=f"VNC server unreachable: {exc}")
        return

    async def _pump_to_client() -> None:
        """x11vnc → browser: RFB framebuffer/updates."""
        try:
            while True:
                chunk = await reader.read(VNC_WS_BRIDGE_BUFFER)
                if not chunk:
                    break
                await websocket.send_bytes(chunk)
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception as exc:  # noqa: BLE001 — bridge must never crash
            logger.debug("VNC bridge client-side error: %s", exc)

    async def _pump_to_vnc() -> None:
        """browser → x11vnc: keyboard/mouse events."""
        try:
            while True:
                message = await websocket.receive_bytes()
                writer.write(message)
                await writer.drain()
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception as exc:  # noqa: BLE001
            logger.debug("VNC bridge vnc-side error: %s", exc)

    # Both directions run concurrently; the pair ends when EITHER side
    # closes (a stopped run stops x11vnc → the read returns EOF).
    await asyncio.gather(_pump_to_client(), _pump_to_vnc())

    writer.close()
    try:
        await writer.wait_closed()
    except Exception:  # noqa: BLE001 — cleanup only
        pass
    logger.info("VNC bridge closed: session %s.", session_id)


# ---------------------------------------------------------------
# noVNC static hosting (/novnc/…) — served by the backend so the
# frontend needs nothing else. Optional: when the folder is absent the
# frontend shows the "not installed" hint instead.
# ---------------------------------------------------------------
@router.get("/novnc", include_in_schema=False, response_model=None)
async def novnc_index() -> HTMLResponse | JSONResponse:
    return _novnc_file("vnc.html")


@router.get("/novnc/{path:path}", include_in_schema=False,
            response_model=None)
async def novnc_files(path: str) -> HTMLResponse | JSONResponse:
    return _novnc_file(path)


def _novnc_file(path: str):
    """Serve a file from the noVNC static directory, safely resolved
    (no traversal), with a JSON hint when noVNC is not installed."""
    if not REMOTE_BROWSER_CONTROL:
        return JSONResponse({"error": "Remote browser control disabled."},
                            status_code=503)
    base = os.path.realpath(NOVNC_STATIC_DIR)
    if not os.path.isdir(base):
        return JSONResponse(
            {"error": "noVNC static files not installed at "
                      f"{NOVNC_STATIC_DIR}. Install the novnc package "
                      "(or clone noVNC there) to enable the embedded view."},
            status_code=503)
    target = os.path.realpath(os.path.join(base, path))
    if not (target == base or target.startswith(base + os.sep)):
        return JSONResponse({"error": "Not found."}, status_code=404)
    if not os.path.isfile(target):
        return JSONResponse({"error": "Not found."}, status_code=404)
    content_types = {
        ".html": "text/html", ".js": "application/javascript",
        ".css": "text/css", ".png": "image/png", ".svg": "image/svg+xml",
    }
    ext = os.path.splitext(target)[1].lower()
    with open(target, "rb") as fh:
        body = fh.read()
    return Response(body, media_type=content_types.get(ext,
                                                        "application/octet-stream"))
