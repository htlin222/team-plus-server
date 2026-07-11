#!/usr/bin/env python3
"""curses UI + main loop for the TeamPlus live client.

Single-threaded UI: the WS thread only enqueues normalized events; this loop
drains the queue every tick and repaints. All curses calls stay here.

Layout (top→bottom): title · [sidebar | conversation] · key-hint bar · status
bar. `?` opens a help overlay. Catppuccin theming (4 flavors, cycle with `t`).
"""
from __future__ import annotations

import curses
import queue
import re
import subprocess
import sys
import time
import unicodedata
from typing import Any

from . import data as D
from .names import NameResolver
from .notify import Notifier
from .state import Store
from .theme import Theme

SIDEBAR_W = 30
POLL_MS = 120
FLASH_S = 6.0  # how long a "new message" hint stays in the status bar
BLINK_S = 0.35  # focus-switch frame flash duration (a single flash)

_URL_RE = re.compile(r"https?://[^\s]+")

MODE_NORMAL, MODE_COMPOSE, MODE_SEARCH, MODE_HELP, MODE_URLPICK = \
    "normal", "compose", "search", "help", "urlpick"


def open_url(url: str) -> None:
    """Open a URL in the OS default browser (best-effort, non-blocking)."""
    cmd = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.Popen([cmd, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def urls_in(msg: dict[str, Any]) -> list[str]:
    """Extract URLs from a message, trimming trailing punctuation."""
    out = []
    for u in _URL_RE.findall(msg.get("MsgContent") or ""):
        out.append(u.rstrip(").,;!?，。）】、"))
    return out

HELP_KEYS = [
    ("h / l  (← / →)", "focus left (list) / right (conversation)"),
    ("j / k  (↓ / ↑)", "down / up in the focused pane"),
    ("g / G", "jump to top / bottom"),
    ("l / Enter", "open the selected thread"),
    ("Enter (on a msg)", "open its URL (menu if several), else reply"),
    ("◆", "marks a message that contains a link"),
    ("u / d", "page up / down the conversation"),
    ("i", "compose a reply · Enter sends · Esc cancels"),
    ("/", "search the org directory (j/k, Enter, 1-9)"),
    ("r", "refresh thread list"),
    ("t", "cycle Catppuccin theme (Mocha→…→Latte)"),
    ("n", "cycle notifications (system/bell/off)"),
    ("?", "toggle this help"),
    ("q / Ctrl-C", "quit"),
]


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
        self.theme = Theme()
        self.notifier = Notifier()
        self.names = NameResolver()
        self.mode = MODE_NORMAL
        self.prev_mode = MODE_NORMAL  # to return from help
        self.sel = 0
        self.scroll = 0
        self.buf = ""
        self.status = "loading…"
        self.flash = ""             # transient "new message" hint
        self.flash_until = 0.0
        self.search_hits: list[dict[str, Any]] = []
        self.search_sel = 0
        self.convo_rows = 10
        self.convo_total = 0        # total wrapped lines in the open conversation
        self.focus = "left"         # "left" (thread list) | "right" (conversation)
        self.blink_until = 0.0      # frame-flash deadline after a focus switch
        self._was_blinking = False  # to repaint once more after the flash ends
        self.msg_sel = 0            # selected message index (right-focus cursor)
        self.url_hits: list[str] = []  # URL picker candidates
        self.url_sel = 0
        self.dirty = True
        self._last_sec = -1

    # ---- data ops ------------------------------------------------------
    @staticmethod
    def _unnamed(t: dict[str, Any]) -> bool:
        """DM thread whose label is missing or just the raw peer number."""
        return t["type"] == "dm" and t["name"] in ("", "?", t["key"])

    def refresh_threads(self) -> None:
        sel_key = (self.store.threads[self.sel]["key"]
                   if self.sel < len(self.store.threads) else None)
        try:
            self.store.set_threads(D.list_threads(40))
            self.status = f"{len(self.store.threads)} threads"
            self._restore_sel(sel_key)
            unnamed = [t["key"] for t in self.store.threads if self._unnamed(t)]
            if unnamed:
                self.names.request(unnamed)
        except Exception as e:
            self.status = self._err(e)
        self.dirty = True

    def _restore_sel(self, key: str | None) -> None:
        """Point the sidebar cursor back at `key` after a reorder (clamp if gone)."""
        if key is not None:
            for i, t in enumerate(self.store.threads):
                if t["key"] == key:
                    self.sel = i
                    return
        self.sel = max(0, min(self.sel, len(self.store.threads) - 1))

    def _resort_threads(self) -> None:
        """Reapply thread ordering (unread first, then last message), keeping
        the sidebar selection on the same thread."""
        sel_key = (self.store.threads[self.sel]["key"]
                   if self.sel < len(self.store.threads) else None)
        self.store.sort_threads()
        self._restore_sel(sel_key)

    def open_selected(self, mark_read: bool = True) -> None:
        """Load the selected thread into the right pane. `mark_read=False` is
        the startup preview: show the latest conversation without clearing its
        unread badge — the user hasn't actually read it yet."""
        if not self.store.threads:
            return
        t = self.store.threads[self.sel]
        self.store.open_key = t["key"]
        if mark_read:
            self.store.mark_read(t["key"])
            self._resort_threads()  # read thread slides back into time order
        try:
            self._load_thread(t)
            self.scroll = 0
            self.msg_sel = max(0, len(self.store.convos.get(t["key"], [])) - 1)
            self.status = f"{t['name']}"
        except Exception as e:
            self.status = self._err(e)
        self.dirty = True

    def _load_thread(self, t: dict[str, Any]) -> None:
        """(Re)pull one thread's history from REST into the store."""
        msgs = D.fetch_history(t, 40)
        if t["type"] == "group":
            self._annotate_group_names(msgs)
        self.store.load_history(t, msgs)

    def resync(self) -> None:
        """After a WS (re)connect: anything sent while the socket was down was
        never pushed — re-pull the inbox and the open conversation."""
        self.refresh_threads()
        key = self.store.open_key
        t = self.store.thread_by_key(key) if key else None
        if t:
            try:
                self._load_thread(t)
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
        self.search_sel = 0
        if not self.search_hits:
            self.status = f"no directory match for “{name}”"
        elif len(self.search_hits) == 1:
            self._open_contact(self.search_hits[0])
        else:
            self.status = f"{len(self.search_hits)} matches — j/k + Enter, or 1-9"
        self.dirty = True

    def _open_contact(self, contact: dict[str, Any]) -> None:
        t = self.store.add_thread(D.thread_from_contact(contact))
        self.search_hits = []
        self.sel = self.store.threads.index(t)
        self.open_selected()

    def _enter_thread(self) -> None:
        """l/Enter on the sidebar: open the selected thread and focus it.
        If it's already open (startup preview), entering counts as reading."""
        if self.store.threads:
            if self.store.threads[self.sel]["key"] != self.store.open_key:
                self.search_hits = []
                self.open_selected()
            elif self.store.open_key is not None:
                self.store.mark_read(self.store.open_key)
                self._resort_threads()
        self._set_focus("right")

    def _set_focus(self, side: str) -> None:
        """Switch pane focus and flash the new pane's frame briefly."""
        if self.focus != side:
            self.focus = side
            self.blink_until = time.monotonic() + BLINK_S

    @staticmethod
    def _err(e: Exception) -> str:
        s = str(e)
        if "time out" in s.lower() or "SessionTimeOut" in s:
            return "✗ cookies expired — run: make refresh"
        return f"✗ {s[:60]}"

    # ---- WS drain + notifications --------------------------------------
    def drain_ws(self) -> None:
        changed = False
        need_resync = False
        unknown: set[str] = set()   # SenderIDs with no name in the payload
        for _ in range(200):
            try:
                ev = self.wsq.get_nowait()
            except queue.Empty:
                break
            if ev.get("__ctrl") == "ws_connected":
                need_resync = True
                continue
            # respect the DM ignore list on the live path too (the REST
            # inbox already filters these; don't let WS resurrect them)
            if ev.get("direction") == "in" and "-" not in (ev.get("ChatID") or "") \
                    and D.is_ignored_dm(ev.get("SenderID")):
                continue
            key, is_new = self.store.route_ws(ev)
            if key is None:
                continue
            changed = True
            if ev.get("direction") == "in" and not (
                    ev.get("SenderUserName") or ev.get("UserName") or ev.get("SenderName")):
                unknown.add(str(ev.get("SenderID")))
            if key == self.store.open_key and ev.get("direction") == "in":
                self.store.mark_read(key)
            elif is_new and ev.get("direction") == "in":
                # background message → notify + flash hint
                t = self.store.thread_by_key(key)
                who = (t["name"] if t else key)
                body = (ev.get("MsgContent") or "").replace("\n", " ")[:120]
                self.notifier.notify(f"TeamPlus · {who}", body)
                self.flash = f"● new from {who}: {body}"
                self.flash_until = time.monotonic() + FLASH_S
        if unknown:
            self.names.request(sorted(unknown))
        if changed:
            self._resort_threads()
            self.dirty = True
        if need_resync:
            self.resync()  # after routing, so live messages aren't clobbered

    def drain_names(self) -> None:
        """Apply background name lookups: patch messages and DM thread labels."""
        changed = False
        while True:
            try:
                names = self.names.results.get_nowait()
            except queue.Empty:
                break
            for msgs in self.store.convos.values():
                for m in msgs:
                    sid = str(m.get("SenderID"))
                    if sid in names and not (m.get("SenderUserName")
                                             or m.get("UserName") or m.get("SenderName")):
                        m["SenderUserName"] = names[sid]
                        changed = True
            for t in self.store.threads:
                if self._unnamed(t) and t["key"] in names:
                    t["name"] = names[t["key"]]
                    changed = True
        if changed:
            self.dirty = True

    # ---- render --------------------------------------------------------
    def render(self) -> None:
        scr = self.scr
        h, w = scr.getmaxyx()
        scr.erase()
        # Paint the base background manually. NOTE: curses `bkgd()` with a color
        # pair clobbers every cell's foreground pair (so all text renders in the
        # background color) — fill with spaces instead; normal addstr layering
        # keeps each cell's own color.
        if self.theme.enabled:
            blank = " " * (w - 1)
            for y in range(h):
                try:
                    scr.addstr(y, 0, blank, self.theme.pair("text"))
                except curses.error:
                    pass
        pane_h = max(1, h - 3)
        sb = min(SIDEBAR_W, max(16, w // 3))
        # title (shows which pane has focus)
        tag = "chat" if self.focus == "right" else "list"
        title = f" TeamPlus live · {self.theme.flavor} · [{tag}] "
        scr.addstr(0, 0, pad(title, w), self.theme.pair("title") | curses.A_BOLD)
        # panes
        self._render_sidebar(1, 0, pane_h, sb)
        # divider brightens on the focused side
        div = self.theme.pair("hint_key") if self.focus == "right" else self.theme.pair("meta")
        for y in range(1, 1 + pane_h):
            try:
                scr.addch(y, sb, curses.ACS_VLINE, div)
            except curses.error:
                pass
        if self.search_hits:
            self._render_search(1, sb + 1, pane_h, w - sb - 1)
        else:
            self._render_convo(1, sb + 1, pane_h, w - sb - 1)
        # focus-switch flash: blink a bright frame around the newly-focused pane
        if time.monotonic() < self.blink_until:
            if self.focus == "left":
                self._blink_frame(1, 0, pane_h, sb)
            else:
                self._blink_frame(1, sb + 1, pane_h, w - sb - 1)
        # bottom bars
        self._render_hintbar(h - 2, w)
        self._render_status(h - 1, w)
        if self.mode == MODE_URLPICK:
            self._render_urlpick(h, w)
        if self.mode == MODE_HELP:
            self._render_help(h, w)
        scr.noutrefresh()
        curses.doupdate()
        self.dirty = False

    def _render_sidebar(self, y0: int, x0: int, rows: int, w: int) -> None:
        dim = curses.A_DIM if self.focus == "right" else 0
        for i in range(rows):
            if i >= len(self.store.threads):
                break
            t = self.store.threads[i]
            unread = int(t.get("unread", 0))
            badge = f"({unread})" if unread else ""
            kind = "" if t["type"] == "dm" else "#"
            marker = "● " if unread else "  "
            label = f"{marker}{kind}{t['name']}"
            line = pad(label, w - len(badge) - 1) + badge + " "
            selected = (i == self.sel)
            if selected and unread:
                attr = self.theme.pair("unread_sel") | curses.A_BOLD
            elif selected:
                attr = self.theme.pair("selected") | curses.A_BOLD
            elif unread:
                attr = self.theme.pair("unread") | curses.A_BOLD
            elif t["type"] == "group":
                attr = self.theme.pair("group")   # channels a distinct color
            else:
                attr = self.theme.pair("text")
            try:
                self.scr.addstr(y0 + i, x0, trunc(line, w), attr | dim)
            except curses.error:
                pass

    def _render_convo(self, y0: int, x0: int, rows: int, w: int) -> None:
        self.convo_rows = rows
        key = self.store.open_key
        if key is None:
            self.scr.addstr(y0, x0, trunc("select a conversation (l/⏎) or search (/)", w),
                            self.theme.pair("meta"))
            return
        t = self.store.thread_by_key(key)
        is_group = bool(t and t["type"] == "group")
        msgs = self.store.convos.get(key, [])
        lines: list[tuple[str, int, int]] = []   # (segment, attr, msg_idx; -1=separator)
        msg_line: dict[int, tuple[int, int]] = {}  # msg_idx → (first_line, last_line)
        prev_date = ""
        for mi, m in enumerate(msgs):
            ct = m.get("CreateTime") or ""
            date = ct[:10]  # YYYY-MM-DD
            if date and date != prev_date:
                lines.append((self._date_sep(date, w), self.theme.pair("meta"), -1))
                prev_date = date
            when = ct[11:16] or ct[:5]
            out = m.get("direction") == "out" or m.get("SenderID") == self.store.my_id
            who = "you" if out else (m.get("SenderUserName") or m.get("UserName")
                                     or m.get("SenderName") or self._peer_name(key))
            link = "◆ " if urls_in(m) else ""   # ◆ marks a message with a URL
            body = (m.get("MsgContent") or self._msg_placeholder(m)).replace("\n", " ")
            if out:
                attr = self.theme.pair("mine")
            elif is_group:
                attr = self.theme.sender_pair(m.get("SenderID"))
            else:
                attr = self.theme.pair("other")
            first = len(lines)
            for seg in self._wrap(f"{link}{when} {who}: {body}", w):
                lines.append((seg, attr, mi))
            msg_line[mi] = (first, len(lines) - 1)
        total = len(lines)
        self.convo_total = total
        max_scroll = max(0, total - rows)
        if msgs:
            self.msg_sel = max(0, min(self.msg_sel, len(msgs) - 1))
        # right focus: keep the selected message visible
        if self.focus == "right" and msgs and self.msg_sel in msg_line:
            f_li, l_li = msg_line[self.msg_sel]
            end = total - self.scroll
            start = end - rows
            if l_li >= end:
                self.scroll = total - (l_li + 1)
            elif f_li - 1 < start:
                # show one line of context above (brings the date separator in)
                self.scroll = total - rows - max(0, f_li - 1)
        self.scroll = max(0, min(self.scroll, max_scroll))
        end = total - self.scroll
        start = max(0, end - rows)
        dim = curses.A_DIM if self.focus == "left" else 0
        for i, (seg, attr, mi) in enumerate(lines[start:end]):
            a = attr | dim
            if self.focus == "right" and mi >= 0 and mi == self.msg_sel:
                a = attr | curses.A_REVERSE | curses.A_BOLD
            try:
                self.scr.addstr(y0 + i, x0, seg, a)
            except curses.error:
                pass

    def _render_search(self, y0: int, x0: int, rows: int, w: int) -> None:
        n = len(self.search_hits)
        hdr = f"{n} directory matches — j/k move · Enter open · 1-9 quick · Esc cancel"
        self.scr.addstr(y0, x0, trunc(hdr, w),
                        self.theme.pair("status_hi") | curses.A_BOLD)
        list_rows = rows - 2
        self.search_sel = max(0, min(self.search_sel, n - 1))
        # scroll the list to keep the selection visible
        top = 0
        if self.search_sel >= list_rows:
            top = self.search_sel - list_rows + 1
        for row, i in enumerate(range(top, min(n, top + list_rows))):
            c = self.search_hits[i]
            uno = c.get("UserNo") or c.get("Mobile") or "?"
            meta = " · ".join(x for x in (c.get("DeptName"), c.get("JobContent"),
                                          c.get("LoginName")) if x)
            num = f"{i+1}." if i < 9 else "  "
            line = f"{num} {c.get('UserName')}  [{uno}]  {meta}"
            sel = (i == self.search_sel)
            attr = (self.theme.pair("selected") | curses.A_BOLD) if sel else self.theme.pair("text")
            try:
                self.scr.addstr(y0 + 2 + row, x0, pad(trunc(line, w), min(w, dwidth(line) + 2)) if sel else trunc(line, w), attr)
            except curses.error:
                pass

    def _render_hintbar(self, y: int, w: int) -> None:
        if self.mode == MODE_COMPOSE:
            hints = [("Enter", "send"), ("Esc", "cancel")]
        elif self.mode == MODE_SEARCH:
            hints = [("Enter", "search"), ("Esc", "cancel")]
        elif self.mode == MODE_HELP:
            hints = [("?/Esc", "close help")]
        elif self.mode == MODE_URLPICK:
            hints = [("j/k", "pick"), ("Enter", "open"), ("Esc", "cancel")]
        elif self.search_hits:
            hints = [("j/k", "move"), ("Enter", "open"), ("Esc", "cancel")]
        elif self.focus == "right":
            hints = [("j/k", "msg"), ("Enter", "open link/reply"), ("u/d", "page"),
                     ("h", "list"), ("i", "reply"), ("?", "help"), ("q", "quit")]
        else:
            hints = [("j/k", "nav"), ("l", "open"), ("/", "search"), ("t", "theme"),
                     ("n", "notify"), ("?", "help"), ("q", "quit")]
        self.scr.addstr(y, 0, pad("", w - 1), self.theme.pair("hint"))
        x = 0
        for key, desc in hints:
            k = f" {key} "
            d = f"{desc}  "
            if x + dwidth(k) + dwidth(d) > w - 1:
                break
            try:
                self.scr.addstr(y, x, k, self.theme.pair("hint_key") | curses.A_BOLD)
                x += dwidth(k)
                self.scr.addstr(y, x, d, self.theme.pair("hint"))
                x += dwidth(d)
            except curses.error:
                break

    def _render_status(self, y: int, w: int) -> None:
        if self.mode == MODE_COMPOSE:
            self.scr.addstr(y, 0, pad("> " + self.buf, w - 1), self.theme.pair("status"))
            return
        if self.mode == MODE_SEARCH:
            self.scr.addstr(y, 0, pad("/ " + self.buf, w - 1), self.theme.pair("status"))
            return
        unread = self.store.total_unread()
        clock = time.strftime("%H:%M:%S")
        right = f" unread {unread} · {clock} · {self.notifier.mode} "
        left_active = self.flash and time.monotonic() < self.flash_until
        left = self.flash if left_active else self.status
        left_w = max(0, w - 1 - dwidth(right))
        self.scr.addstr(y, 0, pad("", w - 1), self.theme.pair("status"))
        try:
            self.scr.addstr(y, 0, trunc(left, left_w),
                            self.theme.pair("status_hi") | curses.A_BOLD
                            if left_active else self.theme.pair("status"))
            self.scr.addstr(y, max(0, w - 1 - dwidth(right)), right, self.theme.pair("status"))
        except curses.error:
            pass

    def _render_help(self, h: int, w: int) -> None:
        bw = min(w - 4, 70)
        bh = min(h - 2, len(HELP_KEYS) + 4)
        y0 = (h - bh) // 2
        x0 = (w - bw) // 2
        border = self.theme.pair("dialog_border")
        body = self.theme.pair("dialog")
        for r in range(bh):
            try:
                self.scr.addstr(y0 + r, x0, " " * bw, body)
            except curses.error:
                pass
        try:
            self.scr.addstr(y0, x0, "┌" + "─" * (bw - 2) + "┐", border)
            self.scr.addstr(y0 + bh - 1, x0, "└" + "─" * (bw - 2) + "┘", border)
            for r in range(1, bh - 1):
                self.scr.addstr(y0 + r, x0, "│", border)
                self.scr.addstr(y0 + r, x0 + bw - 1, "│", border)
            self.scr.addstr(y0, x0 + 2, " Keyboard shortcuts ", border | curses.A_BOLD)
        except curses.error:
            pass
        for i, (key, desc) in enumerate(HELP_KEYS):
            ry = y0 + 2 + i
            if ry >= y0 + bh - 1:
                break
            try:
                self.scr.addstr(ry, x0 + 2, pad(key, 18),
                                self.theme.pair("dialog_key") | curses.A_BOLD)
                self.scr.addstr(ry, x0 + 20, trunc(desc, bw - 22), body)
            except curses.error:
                pass

    def _render_urlpick(self, h: int, w: int) -> None:
        n = len(self.url_hits)
        bw = min(w - 4, 88)
        bh = min(h - 2, n + 4)
        y0 = (h - bh) // 2
        x0 = (w - bw) // 2
        border = self.theme.pair("dialog_border")
        body = self.theme.pair("dialog")
        for r in range(bh):
            try:
                self.scr.addstr(y0 + r, x0, " " * bw, body)
            except curses.error:
                pass
        try:
            self.scr.addstr(y0, x0, "┌" + "─" * (bw - 2) + "┐", border)
            self.scr.addstr(y0 + bh - 1, x0, "└" + "─" * (bw - 2) + "┘", border)
            for r in range(1, bh - 1):
                self.scr.addstr(y0 + r, x0, "│", border)
                self.scr.addstr(y0 + r, x0 + bw - 1, "│", border)
            self.scr.addstr(y0, x0 + 2, " Open which link? (j/k, Enter, Esc) ",
                            border | curses.A_BOLD)
        except curses.error:
            pass
        for i, url in enumerate(self.url_hits):
            ry = y0 + 2 + i
            if ry >= y0 + bh - 1:
                break
            sel = (i == self.url_sel)
            attr = (self.theme.pair("selected") | curses.A_BOLD) if sel else body
            try:
                self.scr.addstr(ry, x0 + 2, trunc(f"{i+1}. {url}", bw - 4), attr)
            except curses.error:
                pass

    def _blink_frame(self, y0: int, x0: int, hgt: int, wid: int) -> None:
        """Overlay a box on the pane's outer edge for one brief flash."""
        if hgt < 2 or wid < 2:
            return
        attr = self.theme.pair("hint_key") | curses.A_BOLD
        y1, x1 = y0 + hgt - 1, x0 + wid - 1
        try:
            self.scr.addstr(y0, x0, "┌" + "─" * (wid - 2) + "┐", attr)
            self.scr.addstr(y1, x0, "└" + "─" * (wid - 2) + "┘", attr)
        except curses.error:
            pass
        for y in range(y0 + 1, y1):
            try:
                self.scr.addstr(y, x0, "│", attr)
                self.scr.addstr(y, x1, "│", attr)
            except curses.error:
                pass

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
    def _date_sep(date: str, w: int) -> str:
        """A full-width date separator: ──── 2026-07-11 ────── (real line char)."""
        label = f" {date} "
        rem = max(0, w - dwidth(label) - 4)
        left = "─" * 4
        right = "─" * rem
        return trunc(left + label + right, w)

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
        if self.mode == MODE_HELP:
            self.mode = self.prev_mode
            self.dirty = True
            return True
        if self.mode == MODE_URLPICK:
            return self._key_urlpick(ch)
        if self.mode == MODE_NORMAL:
            return self._key_normal(ch)
        return self._key_input(ch)

    def _key_urlpick(self, ch: Any) -> bool:
        if ch == "\x1b" or ch == 27:
            self.mode = MODE_NORMAL
        elif ch == "j" or ch == curses.KEY_DOWN:
            self.url_sel = min(len(self.url_hits) - 1, self.url_sel + 1)
        elif ch == "k" or ch == curses.KEY_UP:
            self.url_sel = max(0, self.url_sel - 1)
        elif isinstance(ch, str) and ch.isdigit() and 1 <= int(ch) <= len(self.url_hits):
            open_url(self.url_hits[int(ch) - 1])
            self.mode = MODE_NORMAL
        elif self._is_enter(ch):
            if self.url_hits:
                open_url(self.url_hits[self.url_sel])
                self.status = f"opened {self.url_hits[self.url_sel][:60]}"
            self.mode = MODE_NORMAL
        self.dirty = True
        return True

    @staticmethod
    def _is_enter(ch: Any) -> bool:
        return ch in ("\n", "\r") or ch in (curses.KEY_ENTER, 10, 13)

    @staticmethod
    def _is_backspace(ch: Any) -> bool:
        return ch in ("\x7f", "\x08") or ch in (curses.KEY_BACKSPACE, 127, 8)

    def _cur_msgs(self) -> list[dict[str, Any]]:
        return self.store.convos.get(self.store.open_key, []) if self.store.open_key else []

    def _key_normal(self, ch: Any) -> bool:
        if ch in ("q", "Q"):
            return False
        if ch == "?":
            self.prev_mode = MODE_NORMAL
            self.mode = MODE_HELP
            self.dirty = True
            return True
        # ---- search results: a full-page, j/k-navigable picker ----
        if self.search_hits:
            n = len(self.search_hits)
            if ch == "\x1b" or ch == 27:
                self.search_hits = []
            elif ch == "j" or ch == curses.KEY_DOWN:
                self.search_sel = min(n - 1, self.search_sel + 1)
            elif ch == "k" or ch == curses.KEY_UP:
                self.search_sel = max(0, self.search_sel - 1)
            elif ch == "g":
                self.search_sel = 0
            elif ch == "G":
                self.search_sel = n - 1
            elif isinstance(ch, str) and ch.isdigit() and 1 <= int(ch) <= min(9, n):
                self._open_contact(self.search_hits[int(ch) - 1])
            elif self._is_enter(ch) or ch == "l" or ch == curses.KEY_RIGHT:
                self._open_contact(self.search_hits[self.search_sel])
            elif ch in ("q", "Q"):
                return False
            self.dirty = True
            return True
        page = max(1, self.convo_rows - 1)
        msgs = self._cur_msgs()
        # ---- focus switch: h/← = left, l/→ = right (open) ----
        if ch == "h" or ch == curses.KEY_LEFT:
            self._set_focus("left")
        elif ch == "l" or ch == curses.KEY_RIGHT:
            if self.focus == "left":
                self._enter_thread()
        # ---- down / up: j/k (+ arrows) act within the focused pane ----
        elif ch == "j" or ch == curses.KEY_DOWN:
            if self.focus == "right":
                self.msg_sel = min(len(msgs) - 1, self.msg_sel + 1) if msgs else 0
            else:
                self.sel = min(len(self.store.threads) - 1, self.sel + 1)
        elif ch == "k" or ch == curses.KEY_UP:
            if self.focus == "right":
                self.msg_sel = max(0, self.msg_sel - 1)
            else:
                self.sel = max(0, self.sel - 1)
        elif ch == "g":
            if self.focus == "right":
                self.msg_sel = 0
            else:
                self.sel = 0
        elif ch == "G":
            if self.focus == "right":
                self.msg_sel = max(0, len(msgs) - 1)
            else:
                self.sel = max(0, len(self.store.threads) - 1)
        # ---- page nav: u/d (and Ctrl-U/Ctrl-D, PgUp/PgDn) ----
        elif ch in ("d", "\x04", curses.KEY_NPAGE):     # page down (toward newer)
            self.scroll = max(0, self.scroll - page)
        elif ch in ("u", "\x15", curses.KEY_PPAGE):     # page up (toward older)
            self.scroll += page
        # ---- Enter: open URL in the focused message, else compose ----
        elif self._is_enter(ch):
            if self.focus == "left":
                self._enter_thread()
            else:
                self._activate_message(msgs)
        elif ch == "/":
            self.mode = MODE_SEARCH
            self.buf = ""
        elif ch == "i" and self.store.open_key is not None:
            self.mode = MODE_COMPOSE
            self.buf = ""
        elif ch == "r":
            self.refresh_threads()
        elif ch == "t":
            self.theme.cycle()
        elif ch == "n":
            self.notifier.cycle()
            self.status = f"notifications: {self.notifier.mode}"
        self.dirty = True
        return True

    def _activate_message(self, msgs: list[dict[str, Any]]) -> None:
        """Enter on the focused message: open its URL(s), else start a reply."""
        if msgs and 0 <= self.msg_sel < len(msgs):
            hits = urls_in(msgs[self.msg_sel])
            if len(hits) == 1:
                open_url(hits[0])
                self.status = f"opened {hits[0][:60]}"
                return
            if len(hits) > 1:
                self.url_hits = hits
                self.url_sel = 0
                self.mode = MODE_URLPICK
                return
        # no URL → compose
        if self.store.open_key is not None:
            self.mode = MODE_COMPOSE
            self.buf = ""

    def _key_input(self, ch: Any) -> bool:
        if ch == "\x1b" or ch == 27:
            self.mode = MODE_NORMAL
            self.buf = ""
        elif self._is_enter(ch):
            if self.mode == MODE_COMPOSE:
                self.do_send()
            else:
                self.do_search()
        elif self._is_backspace(ch):
            self.buf = self.buf[:-1]
        elif isinstance(ch, str) and len(ch) == 1 and ch.isprintable():
            self.buf += ch
        self.dirty = True
        return True

    # ---- loop ----------------------------------------------------------
    def run(self) -> None:
        curses.curs_set(0)
        self.theme.start()
        self.names.start()
        self.scr.timeout(POLL_MS)
        self.refresh_threads()
        if self.store.threads:
            # preview the latest thread right away (badge stays until entered)
            self.sel = 0
            self.open_selected(mark_read=False)
        while True:
            if self.dirty:
                self.render()
            try:
                ch = self.scr.get_wch()
            except curses.error:
                ch = None
            except KeyboardInterrupt:
                break
            if ch is not None:
                if ch == curses.KEY_RESIZE:
                    self.dirty = True
                elif not self.handle_key(ch):
                    break
            self.drain_ws()
            self.drain_names()
            # animate the focus-switch flash (repaint every poll tick, plus one
            # final repaint after it ends to clear the frame)
            blinking = time.monotonic() < self.blink_until
            if blinking or self._was_blinking:
                self.dirty = True
            self._was_blinking = blinking
            # tick: refresh the clock / expire the flash once per second
            sec = int(time.monotonic())
            if sec != self._last_sec:
                self._last_sec = sec
                self.dirty = True


def run(scr: "curses._CursesWindow", store: Store, wsq: "queue.Queue[dict]") -> None:
    App(scr, store, wsq).run()
