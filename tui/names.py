#!/usr/bin/env python3
"""Background SenderID → display-name resolution.

WS payloads often omit SenderName (group messages always carry only the
numeric SenderID). On the first message from an unknown sender the main loop
queues the ID here; a daemon worker resolves it through the org directory
(persistent cache shared with fetch-hx in state/contacts.json) and the main
loop patches the store when the answer lands. Each ID is attempted at most
once per session so a directory miss doesn't re-hit the network per message.
"""
from __future__ import annotations

import queue
import threading

from . import data as D


class NameResolver:
    def __init__(self) -> None:
        self.results: "queue.Queue[dict[str, str]]" = queue.Queue()
        self._work_q: "queue.Queue[str]" = queue.Queue()
        self._asked: set[str] = set()   # IDs already queued/attempted
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()

    def request(self, sender_ids: list[str]) -> None:
        """Queue unknown IDs for lookup (dedup across the session)."""
        with self._lock:
            fresh = [s for s in sender_ids if s and s not in self._asked]
            self._asked.update(fresh)
        for s in fresh:
            self._work_q.put(s)

    def _worker(self) -> None:
        while True:
            batch = [self._work_q.get()]
            while True:  # coalesce whatever else is already queued
                try:
                    batch.append(self._work_q.get_nowait())
                except queue.Empty:
                    break
            names = D.resolve_names(batch)
            if names:
                self.results.put(names)
