"""Remote Browser Control — API surface.

Endpoints (mounted in app/main.py, all under ``/applications/{id}``):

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

from fastapi import APIRouter, Depends, HTTPException, WebSocket, \
    WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response

from app.core.security import get_current_user, decode_access_token
from app.db.models import User
from app.services.session_store import UnknownSessionError, store
from app.services.vnc_manager import vnc_manager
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
    # Every run belongs to its owner (the API and the runner both
    # require a user_id) — no anonymous branch any more.
    if str(session.get("user_id")) != str(user.id):
        raise HTTPException(403, "This run belongs to a different user.")
    return session


# ---------------------------------------------------------------
# REST endpoints
# ---------------------------------------------------------------
def _heal_or_get(session_id: str, session: dict) -> tuple[object | None,
                                                            str | None]:
    """The (possibly self-healed) VNC handle + a human reason when off.

    CHANGED: this used to report the bare in-memory handle, which could be
    a ZOMBIE — x11vnc (or the whole pair) had died while the handle stayed
    registered, so the panel said 'available' while every viewer
    connection was bounced instantly. ensure_session_vnc() now verifies
    real liveness (processes + RFB banner) and restarts a dead x11vnc.
    Healing is only attempted while the run can still use a view — never
    for terminal runs (the runner already tore the pair down).
    """
    if not REMOTE_BROWSER_CONTROL:
        return None, "Remote browser control is disabled on the server."
    if session["status"] not in ("running", "awaiting_manual_action"):
        return None, ("The run is %s — the live view is closed after the "
                      "browser phase ends." % session["status"])
    handle = vnc_manager.ensure_session_vnc(session_id)
    if handle is not None:
        return handle, None
    if vnc_manager.missing_vnc_binaries():
        return None, ("The server is missing the remote-view binaries: "
                      + ", ".join(vnc_manager.missing_vnc_binaries())
                      + ". Deploy the backend with docker-compose.yml to "
                        "enable the live view; the run itself continues "
                        "normally.")
    stored = vnc_manager.last_error(session_id)
    if stored:
        return None, stored
    return None, ("No live VNC stream for this run right now — it starts "
                  "with the browser and retries automatically every few "
                  "seconds.")


@router.get("/applications/{session_id}/browser")
def browser_status(session_id: str,
                   user: User = Depends(get_current_user)):
    """Can the client attach a live view to this run?"""
    session = _require_live_session(session_id, user)
    handle, reason = _heal_or_get(session_id, session)
    active = handle is not None
    return {
        "session_id": session_id,
        "status": session["status"],
        "available": active,
        # vnc: full interactive stream; fallback: nothing (feature off
        # or the host cannot run it).
        "mode": "vnc" if active else "fallback",
        "display": f":{handle.display}" if handle else None,
        "width": handle.width if handle else None,
        "height": handle.height if handle else None,
        "enabled": REMOTE_BROWSER_CONTROL,
        "reason": reason,
    }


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
    handle = vnc_manager.ensure_session_vnc(session_id)
    if handle is None:
        stored = vnc_manager.last_error(session_id)
        raise HTTPException(
            409, stored or "No live VNC stream for this run — the browser "
                           "was launched before remote control was "
                           "available, or the run is past its browser "
                           "phase. Start a new run to use the remote view.")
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
def _pick_vnc_subprotocol(websocket: WebSocket) -> str | None:
    """Pick the WebSocket subprotocol to echo back in the 101 response.

    noVNC's RFB core (core/rfb.js) opens its socket as
    ``new WebSocket(uri, "binary")``, so the browser advertises
    ``Sec-WebSocket-Protocol: binary``. RFC 6455 §4.2.2 says the server
    MUST return one of the offered subprotocols; returning none when the
    client offered some makes the browser abort the connection right
    after the handshake — the invisible cause of the
    'bridge open → closed in ~3s' loop. We accept ``binary`` when the
    client asked for it, else fall back to no subprotocol (raw bridges,
    debug clients) so nothing else regresses.
    """
    offered = websocket.headers.get("sec-websocket-protocol", "")
    if not offered:
        return None
    offered = [p.strip().lower() for p in offered.split(",") if p.strip()]
    if "binary" in offered:
        return "binary"
    # Accept the first offered subprotocol the caller asked for — keeps
    # the handshake valid for any future/alternate viewer.
    return offered[0] if offered else None


async def _websocket_user(websocket: WebSocket) -> User | None:
    """Authenticate a WebSocket handshake. Browsers cannot set an
    Authorization header on a WebSocket, so the JWT is accepted as
    ``?token=`` too. Returns None on failure (caller closes the socket)."""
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
    if str(session.get("user_id")) != str(user.id):
        await websocket.close(
            code=4403, reason="This run belongs to a different user.")
        return

    handle = vnc_manager.get(session_id)
    if handle is None:
        await websocket.close(
            code=4409, reason="No live VNC stream for this session.")
        return
    if not vnc_manager.pair_alive(session_id):
        # The handle exists but the pair is a zombie (a process died or
        # the port stopped speaking RFB). Closing with a CLEAR reason —
        # this used to be the invisible failure: the viewer saw 'Failed
        # to connect to server' with nothing in the backend log. The
        # status poll (every few seconds) self-heals the pair, so the
        # client's next attempt succeeds.
        logger.warning("VNC bridge refused: session %s handle is a zombie "
                       "(process dead or port not speaking RFB) — waiting "
                       "for the status poll to heal it.", session_id)
        await websocket.close(
            code=4409, reason="VNC server of this run is down — restarting "
                              "it automatically; try again in a few seconds.")
        return

    # THE FIX (root cause of the "bridge open → closed in ~3s" loop):
    # noVNC's RFB core opens its WebSocket with the ``binary``
    # subprotocol (new WebSocket(uri, "binary")), so the browser sends
    #   Sec-WebSocket-Protocol: binary
    # in the handshake. Per RFC 6455 §4.2.2, when the client offers
    # subprotocols and the server's 101 response carries NONE of them,
    # the browser MUST abort the connection — onerror + onclose fire
    # immediately, before any RFB byte is exchanged. The TCP bridge to
    # x11vnc opened fine and the RFB banner was healthy, but the noVNC
    # client tore the socket down right after the handshake → exactly
    # the symptom "VNC bridge open … VNC bridge closed" a few seconds
    # apart, with no error line in the backend log. Accepting WITH the
    # requested subprotocol makes the handshake valid and the stream
    # then stays up for the whole run.
    subprotocol = _pick_vnc_subprotocol(websocket)
    await websocket.accept(subprotocol=subprotocol)
    logger.info("VNC bridge open: session %s ← user %s (subprotocol=%r).",
                session_id, user.id, subprotocol)

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1",
                                                       handle.port)
    except OSError as exc:
        # This failure used to be completely silent — no log line at all,
        # so 'bridge open → closed' was undiagnosable.
        logger.warning("VNC bridge: TCP to x11vnc on port %d failed: %s",
                       handle.port, exc)
        await websocket.close(code=1011, reason=f"VNC server unreachable: {exc}")
        return

    # Tell the manager a viewer is actively pumping bytes for this
    # session. While at least one viewer is registered, the status-poll
    # self-heal trusts the live process state instead of probing the port,
    # so a transient banner-probe failure can no longer trigger an x11vnc
    # respawn that would sever THIS stream (the ~1s open→close loop).
    vnc_manager.register_viewer(session_id)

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

    # Both directions run concurrently; cancel the remaining task when
    # EITHER side closes so the viewer slot and TCP writer are released
    # immediately instead of waiting on the peer.
    tasks = [
        asyncio.create_task(_pump_to_client()),
        asyncio.create_task(_pump_to_vnc()),
    ]
    try:
        _done, pending = await asyncio.wait(
            tasks, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    finally:
        # Always release the viewer slot — even on an exception inside a
        # pump — so the manager's self-heal can resume probing the port
        # once no one is watching.
        vnc_manager.release_viewer(session_id)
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
#
# /novnc/bridge.html: our own resilient viewer page (served from
# app/static/, NOT the distro's noVNC folder). noVNC 1.2's stock ui.js
# gives up FOREVER after one unclean disconnect (its reconnect setting
# only retries CLEAN disconnects), which is exactly the stuck "Failed
# to connect to server" screen. bridge.html drives the same RFB core
# but retries every unclean disconnect until the iframe is closed.
# ---------------------------------------------------------------
_BRIDGE_HTML_PATH = os.path.join(os.path.dirname(__file__), "..",
                                 "static", "bridge.html")


@router.get("/novnc/bridge.html", include_in_schema=False,
            response_model=None)
async def novnc_bridge_page() -> HTMLResponse | JSONResponse:
    """The self-healing viewer page (registered BEFORE the /novnc/{path}
    catch-all so the static folder never shadows it)."""
    if not REMOTE_BROWSER_CONTROL:
        return JSONResponse({"error": "Remote browser control disabled."},
                            status_code=503)
    try:
        with open(_BRIDGE_HTML_PATH, "r", encoding="utf-8") as fh:
            return HTMLResponse(fh.read())
    except OSError:
        return JSONResponse({"error": "bridge.html not deployed."},
                            status_code=503)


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
