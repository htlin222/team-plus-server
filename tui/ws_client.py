#!/usr/bin/env python3
"""TeamPlus live-message WebSocket client (background thread → queue).

Ports the protocol from archive/telegram-bridge/channel/teamplus.ts:
  1. POST Ask=getToken to {BASE}/AppService/WSService.ashx  → session token
  2. connect wss://{host}/AppService/WSService.ashx (Cookie header)
  3. send {"Ask":"CORE:AUTH","Data":<token>}
  4. send {"Ask":"PING"} every 30s (keepalive)
  5. on each frame: keep only Event/Ask == "IM_CHAT:NEW_MESSAGE",
     normalize, push onto the out queue
  6. reconnect 5s after any close/error

Unlike the bridge, we do NOT drop our own messages — the TUI wants to see
outbound echoes (direction="out") too.

Standalone smoke test:
  .venv/bin/python -m tui.ws_client --test [--seconds 60]
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

import websocket  # websocket-client (the one third-party dep)

# Reuse the dms skill's REST/auth layer (cookies, my_id, BASE) — same
# sys.path trick fetch-hx/references/hx.py uses.
_DMS_REFS = Path(__file__).resolve().parents[1] / ".claude" / "skills" / "dms" / "references"
if str(_DMS_REFS) not in sys.path:
    sys.path.insert(0, str(_DMS_REFS))
import teamplus as tp  # noqa: E402

PING_INTERVAL_S = 30
RECONNECT_DELAY_S = 5
NEW_MESSAGE_EVENT = "IM_CHAT:NEW_MESSAGE"


def token_url() -> str:
    return f"{tp.BASE}/AppService/WSService.ashx"


def ws_url() -> str:
    # https → wss, http → ws
    return f"{tp.BASE.replace('http', 'ws', 1)}/AppService/WSService.ashx"


def get_token() -> str:
    """POST Ask=getToken; return the session token, or raise."""
    req = urllib.request.Request(
        token_url(),
        method="POST",
        data=b"Ask=getToken",
        headers={
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
            "cookie": tp.cookie_header(),
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read())
    token = data.get("Data")
    if not token:
        raise RuntimeError(f"getToken failed (cookies expired? make refresh): {data}")
    return str(token)


def _parse_ts(value: Any) -> str:
    """Best-effort ISO-ish timestamp string for display (matches REST CreateTime)."""
    if isinstance(value, str) and value:
        return value[:19].replace("T", " ")
    if isinstance(value, (int, float)):
        secs = value / 1000 if value > 10_000_000_000 else value
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(secs))
    return ""


def normalize(data: dict[str, Any], my_id: int) -> dict[str, Any] | None:
    """Turn a raw IM_CHAT:NEW_MESSAGE Data payload into a message dict whose
    keys match the REST rows (fetch_history) so state can merge them."""
    chat_id = str(data.get("ChatID") or "")
    if not chat_id:
        return None
    try:
        sender_id = int(data.get("SenderID"))
    except (TypeError, ValueError):
        return None
    msg_sn = data.get("MessageSN") or data.get("SN") or 0
    try:
        msg_sn = int(msg_sn)
    except (TypeError, ValueError):
        msg_sn = 0
    msg_id = str(
        data.get("MsgID") or data.get("MessageID") or data.get("ID")
        or f"{chat_id}-{data.get('SendTime') or msg_sn}"
    )
    return {
        "ChatID": chat_id,
        "SenderID": sender_id,
        "MessageSN": msg_sn,
        "MsgId": msg_id,
        "MsgType": int(data.get("MsgType") or 1),
        "MsgContent": str(data.get("Content") or data.get("MsgContent") or ""),
        "Content2": str(data.get("Content2") or ""),
        "CreateTime": _parse_ts(data.get("SendTime") or data.get("CreateTime")),
        "SenderName": str(data.get("SenderName") or data.get("SenderRealName") or ""),
        "ChatName": (str(data["ChatName"]) if data.get("ChatName") else None),
        "HasRead": bool(data.get("HasRead")),
        "direction": "out" if sender_id == my_id else "in",
    }


def _ping_loop(ws: "websocket.WebSocket", stop: threading.Event) -> None:
    while not stop.wait(PING_INTERVAL_S):
        try:
            ws.send(json.dumps({"Ask": "PING"}))
        except Exception:
            return  # recv loop will notice the close


def _session(out: "queue.Queue[dict]", stop: threading.Event,
             log: Callable[[str], None]) -> None:
    my_id = tp.my_id()
    token = get_token()
    log("ws: ✓ token acquired")
    ws = websocket.create_connection(
        ws_url(),
        header=[f"Cookie: {tp.cookie_header()}"],
        timeout=30,
    )
    try:
        ws.send(json.dumps({"Ask": "CORE:AUTH", "Data": token}))
        log("ws: ✓ authenticated, listening")
        # tell the UI we (re)connected: anything sent while the socket was down
        # was never pushed, so the UI re-pulls inbox + open conversation.
        out.put({"__ctrl": "ws_connected"})
        pinger = threading.Thread(target=_ping_loop, args=(ws, stop), daemon=True)
        pinger.start()
        ws.settimeout(1.0)  # let the recv loop check `stop` regularly
        while not stop.is_set():
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if raw is None or raw == "":
                continue
            try:
                msg = json.loads(raw)
            except (ValueError, TypeError):
                continue
            event = msg.get("Event") or msg.get("Ask") or ""
            if event != NEW_MESSAGE_EVENT:
                continue
            data = msg.get("Data")
            if not isinstance(data, dict):
                continue
            norm = normalize(data, my_id)
            if norm:
                out.put(norm)
    finally:
        try:
            ws.close()
        except Exception:
            pass


def run_forever(out: "queue.Queue[dict]", stop: threading.Event,
                log: Callable[[str], None] = lambda s: None) -> None:
    """Reconnect loop; run this in a daemon thread. Drains into `out`."""
    while not stop.is_set():
        try:
            _session(out, stop, log)
        except Exception as e:
            log(f"ws: session error: {e}")
        if stop.is_set():
            break
        log(f"ws: closed; reconnecting in {RECONNECT_DELAY_S}s")
        stop.wait(RECONNECT_DELAY_S)


def _test(seconds: int) -> int:
    q: "queue.Queue[dict]" = queue.Queue()
    stop = threading.Event()
    t = threading.Thread(target=run_forever, args=(q, stop, lambda s: print(s, file=sys.stderr)), daemon=True)
    t.start()
    print(f"# listening {seconds}s — send yourself a TeamPlus message to see it live", file=sys.stderr)
    deadline = time.time() + seconds
    n = 0
    try:
        while time.time() < deadline:
            try:
                m = q.get(timeout=0.5)
            except queue.Empty:
                continue
            n += 1
            who = m["SenderName"] or m["SenderID"]
            arrow = "you →" if m["direction"] == "out" else "→ you"
            print(f"{m['CreateTime']}  {arrow}  [{m['ChatID']}] {who}: {m['MsgContent'][:80]}")
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
    print(f"# received {n} live message(s)", file=sys.stderr)
    return 0 if n or seconds < 5 else 0


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="connect and print live messages")
    ap.add_argument("--seconds", type=int, default=60)
    args = ap.parse_args()
    if args.test:
        sys.exit(_test(args.seconds))
    ap.error("nothing to do — pass --test (or import run_forever)")
