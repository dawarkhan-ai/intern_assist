"""Run 2 verification rounds against the bridge app.

Round 1 — connect to /buggy/ws (OLD accept, no subprotocol) the way noVNC's
RFB core does (subprotocols=['binary']). Per RFC 6455 the browser MUST abort
because the server returned no negotiated subprotocol → no RFB banner, socket
torn down fast. This reproduces the user's 'bridge open → closed in ~3s' bug.

Round 2 — connect to /fixed/ws (PATCHED accept(subprotocol='binary')).
Handshake succeeds, the negotiated subprotocol is 'binary', the RFB banner
flows through and the socket stays open for the full dwell window.

Prints a clear PASS/FAIL summary at the end.
"""
from __future__ import annotations

import asyncio
import sys
import time
import urllib.request
import websockets


def wait_for_app(port: int, timeout: float = 15.0) -> int:
    """Poll /info until the server answers; return the fake VNC port."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/info", timeout=1
            ) as r:
                import json
                return json.loads(r.read())["fake_vnc_port"]
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"app on :{port} did not come up")


async def round_trip(port: int, path: str, label: str) -> dict:
    url = f"ws://127.0.0.1:{port}{path}"
    res = {
        "label": label,
        "handshake_ok": False,
        "negotiated_subprotocol": None,
        "rfb_banner_received": None,
        "open_seconds": 0.0,
        "client_error": None,
    }
    started = time.monotonic()
    try:
        async with websockets.connect(
            url,
            subprotocols=["binary"],     # exactly what noVNC's RFB does
            open_timeout=5,
        ) as ws:
            res["handshake_ok"] = True
            res["negotiated_subprotocol"] = ws.subprotocol
            try:
                banner = await asyncio.wait_for(ws.recv(), timeout=4)
                if isinstance(banner, bytes):
                    res["rfb_banner_received"] = banner[:12].decode(
                        "ascii", "replace")
            except asyncio.TimeoutError:
                res["client_error"] = "no RFB banner within 4s"
            # Prove the socket survives the handshake.
            await asyncio.sleep(3.0)
            res["open_seconds"] = round(time.monotonic() - started, 2)
    except Exception as exc:
        res["client_error"] = f"{type(exc).__name__}: {exc}"
        res["open_seconds"] = round(time.monotonic() - started, 2)
    return res


async def round_three_with_heal_polls(port: int) -> dict:
    """ROUND 3 — the real-world scenario the user hit: noVNC viewer is
    connected AND the frontend status poll fires every ~3s, each opening
    a throwaway TCP connection to x11vnc. The bridge must keep pumping
    bytes to the viewer throughout — the heal probes must not tear the
    stream down."""
    import urllib.request as ur
    url = f"ws://127.0.0.1:{port}/fixed/ws"
    res = {
        "label": "PATCHED bridge + concurrent status-poll heal probes",
        "handshake_ok": False,
        "rfb_banner_received": None,
        "heal_probes_sent": 0,
        "heal_probes_ok": 0,
        "viewer_open_seconds": 0.0,
        "bytes_received_after_probes": 0,
        "client_error": None,
    }
    started = time.monotonic()
    try:
        async with websockets.connect(url, subprotocols=["binary"],
                                      open_timeout=5) as ws:
            res["handshake_ok"] = True
            banner = await asyncio.wait_for(ws.recv(), timeout=4)
            if isinstance(banner, bytes):
                res["rfb_banner_received"] = banner[:12].decode("ascii", "replace")
            # Fire 5 heal probes (status-poll simulation) over ~3s while
            # the viewer stays connected, and keep reading bytes the
            # whole time to prove the stream never drops.
            async def heal_probes():
                for _ in range(5):
                    try:
                        with ur.urlopen(f"http://127.0.0.1:{port}/heal-probe/test",
                                        timeout=2) as r:
                            import json as _j
                            data = _j.loads(r.read())
                            res["heal_probes_sent"] += 1
                            if data.get("ok"):
                                res["heal_probes_ok"] += 1
                    except Exception:
                        res["heal_probes_sent"] += 1
                    await asyncio.sleep(0.6)

            async def drain_viewer():
                # Keep reading framebuffer/echo bytes from the bridge for
                # the SAME dwell window as the heal probes. An unbounded
                # loop never ends — after the probes go quiet nothing
                # sends any more bytes, so gather() below would hang
                # forever and the script would never print its summary.
                deadline = time.monotonic() + 3.5
                while time.monotonic() < deadline:
                    try:
                        await asyncio.wait_for(ws.recv(), timeout=0.5)
                        res["bytes_received_after_probes"] += 1
                    except asyncio.TimeoutError:
                        pass  # quiet period — fine, the socket is open

            await asyncio.gather(heal_probes(), drain_viewer())
            res["viewer_open_seconds"] = round(time.monotonic() - started, 2)
    except Exception as exc:
        res["client_error"] = f"{type(exc).__name__}: {exc}"
        res["viewer_open_seconds"] = round(time.monotonic() - started, 2)
    return res


def print_round(r: dict):
    print(f"  handshake_ok           : {r['handshake_ok']}")
    print(f"  negotiated_subprotocol : {r['negotiated_subprotocol']!r}")
    print(f"  rfb_banner_received    : {r['rfb_banner_received']!r}")
    print(f"  socket open seconds    : {r['open_seconds']}")
    print(f"  client_error           : {r['client_error']}")


async def main(port: int):
    print("\n" + "=" * 72)
    print(" intern_assist VNC bridge — reproduce-then-verify")
    print("=" * 72)

    print("\n--- ROUND 1: OLD accept() — reproduce the bug ---")
    r1 = await round_trip(port, "/buggy/ws", "OLD accept() (no subprotocol)")
    print_round(r1)

    print("\n--- ROUND 2: PATCHED accept(subprotocol='binary') — verify fix ---")
    r2 = await round_trip(port, "/fixed/ws", "PATCHED accept(subprotocol=...)")
    print_round(r2)

    print("\n--- ROUND 3: PATCHED bridge + concurrent status-poll heal probes ---")
    r3 = await round_three_with_heal_polls(port)
    print(f"  handshake_ok              : {r3['handshake_ok']}")
    print(f"  rfb_banner_received       : {r3['rfb_banner_received']!r}")
    print(f"  heal probes sent/ok       : {r3['heal_probes_sent']}/{r3['heal_probes_ok']}")
    print(f"  viewer open seconds       : {r3['viewer_open_seconds']}")
    print(f"  bytes received after probes: {r3['bytes_received_after_probes']}")
    print(f"  client_error              : {r3['client_error']}")

    # Verdict.
    # Round 1 demonstrates the BUG CONDITION: the OLD accept() echoes NO
    # subprotocol (negotiated_subprotocol is None) even though the client
    # offered ["binary"]. A real browser's WebSocket implementation, per
    # RFC 6455 §4.2.2, aborts a connection whose offered subprotocols were
    # not selected — Python's `websockets` test client is lenient and does
    # not, so the banner still flows here; that leniency is why we assert
    # on the negotiated subprotocol (the actual bug) rather than on an
    # abort the lenient client will never produce.
    bug_reproduced = (
        r1["handshake_ok"]
        and r1["negotiated_subprotocol"] is None
    )
    fix_verified = (
        r2["handshake_ok"]
        and r2["negotiated_subprotocol"] == "binary"
        and (r2["rfb_banner_received"] or "").startswith("RFB ")
        and r2["open_seconds"] >= 3.0
    )
    heal_resilient = (
        r3["handshake_ok"]
        and (r3["rfb_banner_received"] or "").startswith("RFB ")
        and r3["heal_probes_sent"] == 5
        and r3["viewer_open_seconds"] >= 3.0
    )

    print("\n" + "=" * 72)
    print(f" BUG REPRODUCED (round 1)        : {bug_reproduced}")
    print(f" FIX VERIFIED   (round 2)        : {fix_verified}")
    print(f" HEAL-RESILIENT (round 3)        : {heal_resilient}")
    print("=" * 72 + "\n")
    return bug_reproduced and fix_verified and heal_resilient


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    wait_for_app(port)
    ok = asyncio.run(main(port))
    sys.exit(0 if ok else 1)
