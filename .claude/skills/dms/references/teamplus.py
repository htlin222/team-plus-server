"""Shared helpers for the dms skill — cookies, REST POSTs, my_id, ignore list."""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3].parent  # → repo root
COOKIES_FILE = ROOT / "cookies.json"
CONFIG_FILE = ROOT / ".config.json"
STATE_DIR = ROOT / "state"
IGNORE_FILE = STATE_DIR / "dm_ignore.json"


def _teamplus_base() -> str:
    """TeamPlus base URL (origin, no trailing slash) from env or .env."""
    base = os.environ.get("TEAMPLUS_BASE", "")
    if not base:
        env_file = ROOT / ".env"
        if env_file.exists():
            for raw in env_file.read_text().splitlines():
                line = raw.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                if key.strip() == "TEAMPLUS_BASE":
                    base = val.strip()
    return base.rstrip("/")


BASE = _teamplus_base()
TEAMPLUS_HOST = BASE.split("://", 1)[-1].split("/", 1)[0]
ENDPOINT = f"{BASE}/EIM/Chat/ChatMainHandler.ashx"
CONTACT_ENDPOINT = f"{BASE}/EIM/Contact/SelectContactApi.ashx"
SEND_ENDPOINT = f"{BASE}/EIM/Common/SendMsgHandler.ashx"


def cookie_header() -> str:
    cookies = json.loads(COOKIES_FILE.read_text())
    return "; ".join(
        f"{c['name']}={c['value']}"
        for c in cookies
        if c.get("domain", "").endswith(TEAMPLUS_HOST)
    )


def my_id() -> int:
    return int(json.loads(CONFIG_FILE.read_text())["my_id"])


def post(body: str | bytes) -> dict[str, Any]:
    if isinstance(body, str):
        body = body.encode()
    req = urllib.request.Request(
        ENDPOINT,
        method="POST",
        data=body,
        headers={
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
            "cookie": cookie_header(),
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


# ----- direct send (no daemon) ------------------------------------------

def dm_chat_id(mobile: str | int) -> str:
    """Canonical DM ChatID: the two UserNos joined low_high (numeric order)."""
    a, b = sorted((int(mobile), my_id()))
    return f"{a}_{b}"


def send_chat_message(
    chat_id: str,
    content: str,
    *,
    channel_type: int | None = None,
    recipient_mobile: str | int | None = None,
    reply_batch_id: str = "",
) -> dict[str, Any]:
    """Send a TeamPlus message directly via REST — no daemon, no approval.

    `channel_type` defaults to 0 (DM) for an `<n>_<n>` chat id, 1 (group) for
    a UUID. For DMs pass `recipient_mobile` (the peer's UserNo); groups don't
    need it. Returns {isSuccess, description, batchId, raw}.
    """
    if channel_type is None:
        channel_type = 1 if "-" in chat_id else 0
    recipients = (
        [{"Mobile": str(recipient_mobile), "Email": ""}]
        if recipient_mobile else []
    )
    batch_id = str(uuid.uuid4())
    fields = {
        "action": "sendChatMessage",
        "batchID": batch_id,
        "ChannelType": str(channel_type),
        "ChatID": chat_id,
        "Recipients": json.dumps(recipients),
        "GroupList": "[]",
        "MsgContent": content,
        "Content2": "",
        "MsgType": "1",
        "FileList": "",
        "SourceType": "1",
        "AtUsers": "[]",
        "replyBatchID": reply_batch_id,
        "UrlPreviewList": "[]",
    }
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(
        SEND_ENDPOINT,
        method="POST",
        data=data,
        headers={
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
            "cookie": cookie_header(),
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        resp = json.loads(r.read())
    return {
        "isSuccess": bool(resp.get("IsSuccess")),
        "description": str(resp.get("Description") or ""),
        "batchId": batch_id,
        "raw": resp,
    }


# ----- org directory (contact search) -----------------------------------

def post_contact(fields: dict[str, Any]) -> dict[str, Any]:
    """POST form-encoded params to the Contact/SelectContactApi endpoint.

    This is a *different* endpoint from `post()` (which targets the chat
    handler). It backs the web client's 選擇成員 (select-member) dialog.
    """
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(
        CONTACT_ENDPOINT,
        method="POST",
        data=data,
        headers={
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
            "cookie": cookie_header(),
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def contacts_by_userno(user_nos: list[str | int]) -> list[dict[str, Any]]:
    """Full contact records for a batch of UserNos (name, dept, title, …)."""
    unos = [str(u) for u in user_nos if str(u)]
    if not unos:
        return []
    data = post_contact(
        {"action": "getContactByUserNoList", "userNoList": json.dumps(unos)}
    )
    return list(data.get("DataList") or data.get("ContactList") or [])


def search_directory(name: str) -> list[dict[str, Any]]:
    """Resolve a fuzzy name / department / account against the org directory.

    Mirrors the web 選擇成員 dialog's two-step search, so it finds anyone in
    the organisation — **even people you have never messaged**:

      1. getAllDeptContactMemberUserNoList → matching UserNos
      2. getContactByUserNoList           → full contact records

    Returns a list of contact dicts with keys like UserNo, UserName,
    DeptName, JobContent, LoginName, Mobile, CellPhone, OfficePhoneExt.
    Empty list on no match. For a DM, `UserNo == Mobile`, so a hit here
    feeds straight into `send_now.py --mobile <UserNo>`.
    """
    d1 = post_contact(
        {
            "action": "getAllDeptContactMemberUserNoList",
            "searchkey": name,
            "addSelf": "false",
            "isCloseInviteLevel": "false",
            "canUseCustomContact": "true",
        }
    )
    return contacts_by_userno(d1.get("Data") or [])


# ----- ignore list ------------------------------------------------------

def load_ignore() -> dict[str, dict]:
    """Return {userNo(str): {"name":..., "reason":..., "addedAt":...}}."""
    if not IGNORE_FILE.exists():
        return {}
    raw = json.loads(IGNORE_FILE.read_text())
    # {"ignored": [...]} or already-keyed map; normalize either way.
    if isinstance(raw, dict) and "ignored" in raw:
        return {str(e["userNo"]): e for e in raw["ignored"]}
    return {str(k): v for k, v in raw.items()} if isinstance(raw, dict) else {}


def save_ignore(table: dict[str, dict]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"ignored": list(table.values())}
    IGNORE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2))


def is_ignored(user_no: str | int, table: dict[str, dict] | None = None) -> bool:
    table = table if table is not None else load_ignore()
    return str(user_no) in table
