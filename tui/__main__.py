#!/usr/bin/env python3
"""Entrypoint: `python -m tui`.

Starts the WebSocket listener in a daemon thread (feeding a queue) and runs
the curses UI, which drains that queue for live messages.
"""
from __future__ import annotations

import curses
import queue
import sys
import threading

from . import app as app_mod
from . import data as D
from . import ws_client
from .state import Store


def main() -> int:
    try:
        my_id = D.my_id()
    except Exception as e:
        print(f"cannot read my_id/.config.json: {e}", file=sys.stderr)
        return 1

    wsq: "queue.Queue[dict]" = queue.Queue()
    stop = threading.Event()
    store = Store(my_id)

    # WS listener: connect/auth/reconnect happen inside; failures (e.g. expired
    # cookies) surface as status in the UI when REST calls also fail.
    ws_thread = threading.Thread(
        target=ws_client.run_forever, args=(wsq, stop, lambda s: None), daemon=True
    )
    ws_thread.start()

    try:
        curses.wrapper(app_mod.run, store, wsq)
    finally:
        stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
