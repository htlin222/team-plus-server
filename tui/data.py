#!/usr/bin/env python3
"""REST layer for the TUI — thin delegation to the `dms` skill's helpers.

Everything here is stdlib + the shared teamplus module; no network protocol
lives here beyond what teamplus/fetch_history/list_dms already do.
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any

_DMS_REFS = Path(__file__).resolve().parents[1] / ".claude" / "skills" / "dms" / "references"
if str(_DMS_REFS) not in sys.path:
    sys.path.insert(0, str(_DMS_REFS))

import teamplus as tp          # noqa: E402
import fetch_history as fh     # noqa: E402
import list_dms as ld          # noqa: E402


def my_id() -> int:
    return tp.my_id()


def list_threads(count: int = 40) -> list[dict[str, Any]]:
    """Recent DMs + groups, newest-first, normalized like list_dms --json.

    Each row: {type: 'dm'|'group', name, key, mobile, chatId, unread,
               time, snippet, messageSN}. `key` is the handle for the next
               step (mobile for DMs, ChatID for groups).
    """
    ignore = tp.load_ignore()
    raw = ld.fetch_inbox(target=count + len(ignore) + 5, scope="all")
    rows: list[dict[str, Any]] = []
    for r in raw:
        is_dm = r.get("ChannelType") == 0
        mobile = str(r.get("Mobile", ""))
        chat_id = r.get("ChatID", "") or ""
        if is_dm and tp.is_ignored(mobile, ignore):
            continue
        rows.append({
            "type": "dm" if is_dm else "group",
            "name": r.get("AllUserName") or r.get("UserName") or "?",
            "mobile": mobile if is_dm else "",
            "chatId": chat_id,
            "key": mobile if is_dm else chat_id,
            "unread": int(r.get("UnreadCount") or 0),
            "time": r.get("TimeDesc") or r.get("CreateTime", ""),
            "snippet": (r.get("MsgContent") or "").replace("\n", " ")[:80],
            "messageSN": r.get("MessageSN") or 0,
        })
        if len(rows) >= count:
            break
    return rows


def fetch_history(thread: dict[str, Any], count: int = 40) -> list[dict[str, Any]]:
    """Chronological (oldest→newest) message rows for one thread."""
    if thread["type"] == "dm":
        msgs = fh.fetch_dm(thread["key"], count)
    else:
        msgs = fh.fetch_group(thread["key"], count)
    msgs.sort(key=lambda m: m.get("MessageSN", 0))
    return msgs


def send(thread: dict[str, Any], text: str) -> dict[str, Any]:
    """Send `text` into a thread. Returns {isSuccess, description, batchId, raw}."""
    if thread["type"] == "dm":
        chat_id = tp.dm_chat_id(thread["key"])
        return tp.send_chat_message(chat_id, text, channel_type=0,
                                    recipient_mobile=thread["key"])
    return tp.send_chat_message(thread["key"], text, channel_type=1)


def search_directory(name: str) -> list[dict[str, Any]]:
    """Org-directory people search → contact records (UserNo==Mobile for DMs)."""
    return tp.search_directory(name)


def thread_from_contact(contact: dict[str, Any]) -> dict[str, Any]:
    """Build a DM thread row from a directory search hit (no existing thread)."""
    uno = str(contact.get("UserNo") or contact.get("Mobile") or "")
    return {
        "type": "dm", "name": contact.get("UserName") or uno,
        "mobile": uno, "chatId": tp.dm_chat_id(uno), "key": uno,
        "unread": 0, "time": "", "snippet": "", "messageSN": 0,
    }


# UserNo → name cache, shared with fetch-hx (same file, same shape).
CONTACTS_FILE = tp.STATE_DIR / "contacts.json"
_contacts_lock = threading.Lock()  # main loop + NameResolver worker both call in


def _load_contacts() -> dict[str, str]:
    try:
        return json.loads(CONTACTS_FILE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def resolve_names(user_nos: list[str | int]) -> dict[str, str]:
    """UserNo → display name (for group SenderIDs). Cache-first; only real
    names are returned — unresolved IDs are simply absent."""
    with _contacts_lock:
        want = {str(u) for u in user_nos if str(u)}
        cache = _load_contacts()
        out = {u: cache[u] for u in want if cache.get(u)}
        misses = sorted(want - out.keys())
        if not misses:
            return out
        try:
            for c in tp.contacts_by_userno(misses):
                uno = str(c.get("UserNo") or c.get("Mobile") or "")
                name = c.get("UserName") or c.get("RealName") or ""
                if uno and name:
                    cache[uno] = name
                    out[uno] = name
            tp.STATE_DIR.mkdir(parents=True, exist_ok=True)
            CONTACTS_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2))
        except Exception:
            pass
        return out


def is_ignored_dm(user_no: str | int) -> bool:
    """True if this peer is on the DM ignore list (state/dm_ignore.json)."""
    try:
        return tp.is_ignored(str(user_no))
    except Exception:
        return False


def is_session_timeout(result: dict[str, Any]) -> bool:
    """True if a REST result signals expired cookies."""
    raw = result.get("raw", result)
    return bool(raw.get("IsSessionTimeOut")) or (
        not result.get("isSuccess", True) and "time out" in str(result.get("description", "")).lower()
    )
