#!/usr/bin/env python3
"""In-memory model for the TUI. Single-threaded: only the curses main loop
mutates it. WS events are routed in via `route_ws`, REST backfill via
`set_threads` / `load_history`. Dedup + ordering key is MessageSN (fallback
MsgId)."""
from __future__ import annotations

from typing import Any

UNREAD_CAP = 999


def _msg_key(m: dict[str, Any]) -> str:
    sn = m.get("MessageSN") or 0
    if sn:
        return f"sn:{sn}"
    return "id:" + str(m.get("MsgId") or m.get("MsgID") or m.get("CreateTime") or "")


class Store:
    def __init__(self, my_id: int) -> None:
        self.my_id = my_id
        self.threads: list[dict[str, Any]] = []          # ordered, newest-first
        self.by_chatid: dict[str, dict[str, Any]] = {}   # chatId → thread (WS routing)
        self.convos: dict[str, list[dict[str, Any]]] = {}  # thread key → messages (chrono)
        self.seen: dict[str, set[str]] = {}              # thread key → message keys
        self.open_key: str | None = None                 # currently-open thread key

    # ---- threads -------------------------------------------------------
    def set_threads(self, rows: list[dict[str, Any]]) -> None:
        # preserve existing unread counts / convos across a refresh
        for r in rows:
            r.setdefault("unread", 0)
        self.threads = rows
        self.by_chatid = {r["chatId"]: r for r in rows if r.get("chatId")}
        self.sort_threads()

    def sort_threads(self) -> None:
        """Unread threads first, then most-recent last message (MessageSN)."""
        self.threads.sort(key=lambda t: (bool(t.get("unread")),
                                         int(t.get("messageSN") or 0)),
                          reverse=True)

    def add_thread(self, thread: dict[str, Any]) -> dict[str, Any]:
        """Insert a thread (e.g. from directory search) if not already present."""
        existing = self.by_chatid.get(thread.get("chatId", ""))
        if existing:
            return existing
        for t in self.threads:
            if t["key"] == thread["key"]:
                return t
        self.threads.insert(0, thread)
        if thread.get("chatId"):
            self.by_chatid[thread["chatId"]] = thread
        return thread

    def thread_by_key(self, key: str) -> dict[str, Any] | None:
        for t in self.threads:
            if t["key"] == key:
                return t
        return None

    # ---- messages ------------------------------------------------------
    def load_history(self, thread: dict[str, Any], msgs: list[dict[str, Any]]) -> None:
        """Replace a convo with REST history, but keep any already-received
        messages *newer* than the REST result (a WS push can beat the REST
        snapshot — don't let the reload swallow it)."""
        key = thread["key"]
        base = list(msgs)
        seen = {_msg_key(m) for m in base}
        max_sn = max((int(m.get("MessageSN") or 0) for m in base), default=0)
        for m in self.convos.get(key, []):
            mk = _msg_key(m)
            if mk not in seen and int(m.get("MessageSN") or 0) > max_sn:
                base.append(m)
                seen.add(mk)
        self.convos[key] = base
        self.seen[key] = seen

    def append(self, thread_key: str, msg: dict[str, Any]) -> bool:
        """Append a message if unseen. Returns True if it was new."""
        seen = self.seen.setdefault(thread_key, set())
        mk = _msg_key(msg)
        if mk in seen:
            return False
        seen.add(mk)
        self.convos.setdefault(thread_key, []).append(msg)
        return True

    def total_unread(self) -> int:
        return sum(int(t.get("unread", 0)) for t in self.threads)

    def route_ws(self, event: dict[str, Any]) -> tuple[str | None, bool]:
        """Route a normalized WS message into the store. Returns
        (thread_key, is_new). is_new is False for duplicates; thread_key is
        None only if the message couldn't be placed."""
        chat_id = event.get("ChatID") or ""
        thread = self.by_chatid.get(chat_id)
        if thread is None:
            # A message for a thread not in the list yet — synthesize one so it
            # shows up. DM chatId is "<low>_<high>"; the peer is the non-me half.
            if "-" in chat_id:  # group UUID
                thread = {"type": "group", "name": event.get("ChatName") or chat_id[:8],
                          "mobile": "", "chatId": chat_id, "key": chat_id,
                          "unread": 0, "time": "", "snippet": "", "messageSN": 0}
            else:
                parts = chat_id.split("_")
                peer = next((p for p in parts if p != str(self.my_id)), parts[0] if parts else "")
                if not peer:
                    return None
                thread = {"type": "dm", "name": event.get("SenderName") or peer,
                          "mobile": peer, "chatId": chat_id, "key": peer,
                          "unread": 0, "time": "", "snippet": "", "messageSN": 0}
            thread = self.add_thread(thread)
        key = thread["key"]
        is_new = self.append(key, event)
        if not is_new:
            return key, False
        thread["snippet"] = (event.get("MsgContent") or "").replace("\n", " ")[:80]
        thread["time"] = event.get("CreateTime") or thread.get("time", "")
        sn = int(event.get("MessageSN") or 0)
        if sn > int(thread.get("messageSN") or 0):
            thread["messageSN"] = sn
        # bump unread if inbound and not the open thread
        if event.get("direction") == "in" and key != self.open_key:
            thread["unread"] = min(UNREAD_CAP, int(thread.get("unread", 0)) + 1)
        # ordering (unread first, then by last message) is reapplied by the
        # caller via sort_threads() so the selection can be preserved.
        return key, True

    def mark_read(self, thread_key: str) -> None:
        t = self.thread_by_key(thread_key)
        if t:
            t["unread"] = 0
