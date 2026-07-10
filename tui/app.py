#!/usr/bin/env python3
"""curses UI + main loop for the TeamPlus live client.

Single-threaded UI: the WS thread only enqueues normalized events; this loop
drains the queue every tick and repaints. All curses calls stay here.
"""
from __future__ import annotations

import curses
import queue
import unicodedata
from typing import Any

from . import data as D
from .state import Store

SIDEBAR_W = 30
POLL_MS = 120

MODE_NORMAL, MODE_COMPOSE, MODE_SEARCH = "normal", "compose", "search"


# ---- display-width helpers (CJK-aware, stdlib only) --------------------
def _cw(c: str) -> int:
    return 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1


def dwidth(s: str) -> int:
    return sum(_cw(c) for c in s)


def trunc(s: str, w: int) -> str:
    out, cur = [], 0
    for c in s:
        cw = _cw(c)
        if cur + cw > w:
            break
        out.append(c)
        cur += cw
    return "".join(out)


def pad(s: str, w: int) -> str:
    t = trunc(s, w)
    return t + " " * (w - dwidth(t))


class App:
    def __init__(self, scr: "curses._CursesWindow", store: Store,
                 wsq: "queue.Queue[dict]") -> None:
        self.scr = scr
        self.store = store
        self.wsq = wsq
        self.mode = MODE_NORMAL
        self.sel = 0                # selected thread index
        self.scroll = 0            # conversation scroll offset (0 = bottom)
        self.buf = ""              # compose / search input buffer
        self.status = "loading…"
        self.search_hits: list[dict[str, Any]] = []
        self.convo_rows = 10       # conversation viewport height (updated on render)
        self.dirty = True

    # ---- data ops (blocking; brief freeze is acceptable in v1) ---------
    def refresh_threads(self) -> None:
        try:
            self.store.set_threads(D.list_threads(40))
            self.status = f"{len(self.store.threads)} threads · ⏎ open · / search · q quit"
        except Exception as e:
            self.status = self._err(e)
        self.dirty = True

    def open_selected(self) -> None:
        if not self.store.threads:
            return
        t = self.store.threads[self.sel]
        self.store.open_key = t["key"]
        self.store.mark_read(t["key"])
        try:
            msgs = D.fetch_history(t, 40)
            if t["type"] == "group":
                self._annotate_group_names(msgs)
            self.store.load_history(t, msgs)
            self.scroll = 0
            self.status = f"{t['name']} · type to reply · Esc back"
        except Exception as e:
            self.status = self._err(e)
        self.dirty = True

    def _annotate_group_names(self, msgs: list[dict[str, Any]]) -> None:
        need = sorted({str(m.get("SenderID")) for m in msgs
                       if m.get("SenderID") != self.store.my_id
                       and not (m.get("SenderUserName") or m.get("UserName"))})
        if not need:
            return
        names = D.resolve_names(need)
        for m in msgs:
            sid = str(m.get("SenderID"))
            if sid in names:
                m["SenderUserName"] = names[sid]

    def do_send(self) -> None:
        text = self.buf.strip()
        self.buf = ""
        self.mode = MODE_NORMAL
        if not text or self.store.open_key is None:
            self.dirty = True
            return
        t = self.store.thread_by_key(self.store.open_key)
        try:
            res = D.send(t, text)
            if res["isSuccess"]:
                self.status = "✓ sent"
            elif D.is_session_timeout(res):
                self.status = "✗ cookies expired — run: make refresh"
            else:
                self.status = f"✗ send failed: {res['description']}"
        except Exception as e:
            self.status = self._err(e)
        self.dirty = True

    def do_search(self) -> None:
        name = self.buf.strip()
        self.buf = ""
        self.mode = MODE_NORMAL
        if not name:
            self.dirty = True
            return
        try:
            self.search_hits = D.search_directory(name)
        except Exception as e:
            self.status = self._err(e)
            self.dirty = True
            return
        if not self.search_hits:
            self.status = f"no directory match for “{name}”"
        elif len(self.search_hits) == 1:
            self._open_contact(self.search_hits[0])
        else:
            self.status = (f"{len(self.search_hits)} matches — "
                           "press 1-9 to open")
        self.dirty = True

    def _open_contact(self, contact: dict[str, Any]) -> None:
        t = self.store.add_thread(D.thread_from_contact(contact))
        self.search_hits = []
        self.sel = self.store.threads.index(t)
        self.open_selected()

    @staticmethod
    def _err(e: Exception) -> str:
        s = str(e)
        if "time out" in s.lower() or "SessionTimeOut" in s:
            return "✗ cookies expired — run: make refresh"
        return f"✗ {s[:60]}"

    # ---- WS drain ------------------------------------------------------
    def drain_ws(self) -> None:
        changed = False
        for _ in range(200):
            try:
                ev = self.wsq.get_nowait()
            except queue.Empty:
                break
            key = self.store.route_ws(ev)
            if key is not None:
                changed = True
                if key == self.store.open_key and ev.get("direction") == "in":
                    self.store.mark_read(key)
        if changed:
            self.dirty = True

    # ---- render --------------------------------------------------------
    def render(self) -> None:
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        sb = min(SIDEBAR_W, max(16, w // 3))
        # title
        title = " TeamPlus live "
        scr.addstr(0, 0, pad(title, w), curses.A_REVERSE)
        # sidebar
        self._render_sidebar(1, 0, h - 2, sb)
        # divider
        for y in range(1, h - 1):
            try:
                scr.addch(y, sb, curses.ACS_VLINE)
            except curses.error:
                pass
        # conversation or search results
        if self.search_hits:
            self._render_search(1, sb + 1, h - 2, w - sb - 1)
        else:
            self._render_convo(1, sb + 1, h - 2, w - sb - 1)
        # status / input line
        self._render_status(h - 1, w)
        scr.noutrefresh()
        curses.doupdate()
        self.dirty = False

    def _render_sidebar(self, y0: int, x0: int, rows: int, w: int) -> None:
        for i in range(rows):
            idx = i
            if idx >= len(self.store.threads):
                break
            t = self.store.threads[idx]
            badge = f"({t['unread']})" if t["unread"] else ""
            kind = "" if t["type"] == "dm" else "#"
            label = f"{kind}{t['name']}"
            line = pad(label, w - len(badge) - 1) + badge + " "
            attr = curses.A_REVERSE if idx == self.sel else curses.A_NORMAL
            if t["unread"]:
                attr |= curses.A_BOLD
            try:
                self.scr.addstr(y0 + i, x0, trunc(line, w), attr)
            except curses.error:
                pass

    def _render_convo(self, y0: int, x0: int, rows: int, w: int) -> None:
        self.convo_rows = rows
        key = self.store.open_key
        if key is None:
            self.scr.addstr(y0, x0, trunc("select a conversation (⏎) or search (/)", w))
            return
        msgs = self.store.convos.get(key, [])
        lines: list[tuple[str, int]] = []
        for m in msgs:
            when = (m.get("CreateTime") or "")[11:16] or (m.get("CreateTime") or "")[:5]
            out = m.get("direction") == "out" or m.get("SenderID") == self.store.my_id
            who = "you" if out else (m.get("SenderUserName") or m.get("UserName")
                                     or m.get("SenderName") or self._peer_name(key))
            read = "✓" if m.get("HasRead") else ""
            body = (m.get("MsgContent") or self._msg_placeholder(m)).replace("\n", " ")
            head = f"{when} {who}: "
            attr = curses.A_BOLD if out else curses.A_NORMAL
            for seg in self._wrap(head + body, w):
                lines.append((seg, attr))
        # scroll: 0 = bottom
        total = len(lines)
        end = total - self.scroll
        start = max(0, end - rows)
        view = lines[start:end]
        for i, (seg, attr) in enumerate(view):
            try:
                self.scr.addstr(y0 + i, x0, seg, attr)
            except curses.error:
                pass

    def _render_search(self, y0: int, x0: int, rows: int, w: int) -> None:
        self.scr.addstr(y0, x0, trunc("directory matches — press number to open:", w),
                        curses.A_BOLD)
        for i, c in enumerate(self.search_hits[:9]):
            uno = c.get("UserNo") or c.get("Mobile") or "?"
            meta = " · ".join(x for x in (c.get("DeptName"), c.get("JobContent")) if x)
            line = f"{i+1}. {c.get('UserName')}  [{uno}]  {meta}"
            try:
                self.scr.addstr(y0 + 2 + i, x0, trunc(line, w))
            except curses.error:
                pass

    def _render_status(self, y: int, w: int) -> None:
        if self.mode == MODE_COMPOSE:
            s = "> " + self.buf
        elif self.mode == MODE_SEARCH:
            s = "/ " + self.buf
        else:
            s = self.status
        self.scr.addstr(y, 0, pad(trunc(s, w - 1), w - 1), curses.A_REVERSE)

    def _peer_name(self, key: str) -> str:
        t = self.store.thread_by_key(key)
        return t["name"] if t else key

    @staticmethod
    def _msg_placeholder(m: dict[str, Any]) -> str:
        mt = m.get("MsgType")
        if mt in (205, "205"):
            return "[image]"
        if mt in (206, "206"):
            return "[file]"
        return ""

    @staticmethod
    def _wrap(s: str, w: int) -> list[str]:
        out, cur = [], ""
        for c in s:
            if dwidth(cur) + _cw(c) > w:
                out.append(cur)
                cur = ""
            cur += c
        out.append(cur)
        return out or [""]

    # ---- input ---------------------------------------------------------
    def handle_key(self, ch: Any) -> bool:
        """Return False to quit."""
        if self.mode == MODE_NORMAL:
            return self._key_normal(ch)
        return self._key_input(ch)

    # get_wch() returns str for printable keys, int for special keys — the
    # helpers below accept both forms.
    @staticmethod
    def _is_enter(ch: Any) -> bool:
        return ch in ("\n", "\r") or ch in (curses.KEY_ENTER, 10, 13)

    @staticmethod
    def _is_backspace(ch: Any) -> bool:
        return ch in ("\x7f", "\x08") or ch in (curses.KEY_BACKSPACE, 127, 8)

    def _key_normal(self, ch: Any) -> bool:
        if ch in ("q", "Q"):
            return False
        if self.search_hits and isinstance(ch, str) and ch.isdigit():
            i = int(ch) - 1
            if 0 <= i < len(self.search_hits):
                self._open_contact(self.search_hits[i])
            return True
        half = max(1, self.convo_rows // 2)
        if ch == curses.KEY_DOWN or ch == "j":  # next thread
            self.sel = min(len(self.store.threads) - 1, self.sel + 1)
            self.dirty = True
        elif ch == curses.KEY_UP or ch == "k":  # prev thread
            self.sel = max(0, self.sel - 1)
            self.dirty = True
        elif ch == "g":  # top of list
            self.sel = 0
            self.dirty = True
        elif ch == "G":  # bottom of list
            self.sel = max(0, len(self.store.threads) - 1)
            self.dirty = True
        elif ch == "\x04" or ch == curses.KEY_NPAGE:  # Ctrl-D: scroll convo down
            self.scroll = max(0, self.scroll - half)
            self.dirty = True
        elif ch == "\x15" or ch == curses.KEY_PPAGE:  # Ctrl-U: scroll convo up
            self.scroll += half
            self.dirty = True
        elif self._is_enter(ch) or ch == "l":  # open thread (l = go right/in)
            if self.store.open_key is not None and self.store.threads and \
                    self.store.threads[self.sel]["key"] == self.store.open_key:
                self.mode = MODE_COMPOSE  # already open → start typing
            else:
                self.search_hits = []
                self.open_selected()
            self.dirty = True
        elif ch == "/":
            self.mode = MODE_SEARCH
            self.buf = ""
            self.dirty = True
        elif ch == "i" and self.store.open_key is not None:
            self.mode = MODE_COMPOSE
            self.buf = ""
            self.dirty = True
        elif ch == "r":
            self.refresh_threads()
        return True

    def _key_input(self, ch: Any) -> bool:
        if ch == "\x1b" or ch == 27:  # Esc
            self.mode = MODE_NORMAL
            self.buf = ""
            self.dirty = True
        elif self._is_enter(ch):
            if self.mode == MODE_COMPOSE:
                self.do_send()
            else:
                self.do_search()
        elif self._is_backspace(ch):
            self.buf = self.buf[:-1]
            self.dirty = True
        elif isinstance(ch, str) and len(ch) == 1 and ch.isprintable():
            self.buf += ch
            self.dirty = True
        return True

    # ---- loop ----------------------------------------------------------
    def run(self) -> None:
        curses.curs_set(0)
        self.scr.timeout(POLL_MS)
        self.refresh_threads()
        while True:
            if self.dirty:
                self.render()
            try:
                ch = self.scr.get_wch()
            except curses.error:
                ch = None  # timeout → tick
            except KeyboardInterrupt:
                break  # Ctrl-C quits cleanly
            if ch is not None:
                if ch == curses.KEY_RESIZE:
                    self.dirty = True
                elif not self.handle_key(ch):
                    break
            self.drain_ws()


def run(scr: "curses._CursesWindow", store: Store, wsq: "queue.Queue[dict]") -> None:
    App(scr, store, wsq).run()
