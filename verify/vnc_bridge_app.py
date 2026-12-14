"""Minimal FastAPI app exposing TWO VNC-bridge WebSocket endpoints:

  /buggy/ws   — the OLD code: accept() with no subprotocol (reproduces bug)
  /fixed/ws   — the PATCHED code: accept(subprotocol="binary") (verifies fix)

Both pump raw bytes to a fake x11vnc TCP server (RFB banner + echo) on
127.0.0.1:VNC_PORT, exactly like the real browser_router.browser_stream.

Run with:  uvicorn vnc_bridge_app:app --port 8765
The fake RFB server is started in a background thread on import.
"""
from __future__ import annotations

import asyncio
import os
import socket
import threading
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

VNC_PORT = int(os.environ.get("FAKE_VNC_PORT", "0"))

app = FastAPI()


# ---------------------------------------------------------------------------
# Fake x11vnc: a TCP listener that sends the RFB banner then echoes bytes.
# ---------------------------------------------------------------------------
def _serve_fake_rfb(sock: socket.socket) -> None:
    sock.settimeout(60.0)
    while True:
        try:
            conn, _ = sock.accept()
        except socket.timeout:
            return
        threading.Thread(target=_handle, args=(conn,), daemon=True).start()


def _handle(conn: socket.socket) -> None:
    try:
        conn.sendall(b"RFB 003.008\n")
        while True:
            data = conn.recv(4096)
            if not data:
                break
            conn.sendall(data)
    except OSError:
        pass
    finally:
        try: conn.close()
        except OSError: pass


def _bind_fake_rfb() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", VNC_PORT if VNC_PORT else 0))
    s.listen(8)
    port = s.getsockname()[1]
    threading.Thread(target=_serve_fake_rfb, args=(s,), daemon=True).start()
    return port


FAKE_VNC_PORT = _bind_fake_rfb()
print(f"[vnc_bridge_app] fake RFB server on 127.0.0.1:{FAKE_VNC_PORT}",
      flush=True)


# ---------------------------------------------------------------------------
# Shared bridge body. The ONLY difference between buggy/fixed is the accept()
# call — exactly the one-line patch in browser_router.py.
# ---------------------------------------------------------------------------
async def _bridge(websocket: WebSocket, accept_subprotocol: bool) -> None:
    if accept_subprotocol:
        sub = None
        offered = websocket.headers.get("sec-websocket-protocol", "")
        offered = [p.strip().lower() for p in offered.split(",") if p.strip()]
        if "binary" in offered:
            sub = "binary"
        elif offered:
            sub = offered[0]
        await websocket.accept(subprotocol=sub)
        print(f"[fixed] accepted subprotocol={sub!r}", flush=True)
    else:
        # OLD behaviour — no subprotocol echoed back.
        await websocket.accept()
        print("[buggy] accepted (no subprotocol)", flush=True)

    try:
        reader, writer = await asyncio.open_connection("127.0.0.1",
                                                       FAKE_VNC_PORT)
    except OSError as exc:
        await websocket.close(code=1011, reason=f"VNC unreachable: {exc}")
        return

    async def pump_to_client():
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                await websocket.send_bytes(chunk)
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception:
            pass

    async def pump_to_vnc():
        try:
            while True:
                msg = await websocket.receive_bytes()
                writer.write(msg)
                await writer.drain()
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception:
            pass

    await asyncio.gather(pump_to_client(), pump_to_vnc())
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass


@app.websocket("/buggy/ws")
async def buggy_ws(websocket: WebSocket):
    await _bridge(websocket, accept_subprotocol=False)


@app.websocket("/fixed/ws")
async def fixed_ws(websocket: WebSocket):
    await _bridge(websocket, accept_subprotocol=True)


@app.get("/info")
def info():
    return {"fake_vnc_port": FAKE_VNC_PORT}


# ---------------------------------------------------------------------------
# Self-heal resilience test endpoint: simulate the status-poll banner probe
# failing a few times WHILE a viewer is connected. The patched manager must
# NOT respawn x11vnc (which would kill the viewer's TCP) when viewers are
# registered; the OLD manager had no such guard.
# ---------------------------------------------------------------------------
@app.post("/heal-probe/{session_id}")
def heal_probe(session_id: str):
    """Simulate the status-poll calling pair_alive() — opens a throwaway
    TCP connection to the fake x11vnc, reads the banner, closes. Returns
    whether the banner was seen. The point is just to exercise the path
    while a viewer is connected; the manager's register_viewer() makes
    ensure_session_vnc trust the live process and skip respawn."""
    import socket as _s
    try:
        with _s.create_connection(("127.0.0.1", FAKE_VNC_PORT), timeout=1) as c:
            c.settimeout(1)
            banner = c.recv(12)
            return {"ok": banner.startswith(b"RFB "), "banner": banner.decode("ascii", "replace")}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
