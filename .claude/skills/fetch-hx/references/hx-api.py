#!/usr/bin/env python3
"""hx-api — name → recent TeamPlus dialog via Worker API (no local cookies needed).

This is the new version of hx.py that uses Cloudflare Worker's /v1/logs API
instead of local cookies. Worker auto-refreshes cookies every 12h, so this
always works even if local cookies expire.

Usage:
  python3 references/hx-api.py "寫作平台"            # fuzzy name → newest messages
  python3 references/hx-api.py 譯術家 --count 50
  python3 references/hx-api.py "寫作平台" --json
  python3 references/hx-api.py --list                # list all chats in last 7 days
  python3 references/hx-api.py "徐千富" --dm         # DM only
  python3 references/hx-api.py "寫作平台" --group    # group only

Exit codes: 0 ok · 1 no/empty result · 2 ambiguous (multiple matches printed).
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# Load config from project root (skip .claude/skills/fetch-hx/references/)
CONFIG_FILE = Path(__file__).resolve().parents[4] / ".cf-worker.env"
WORKER_URL = None
DB_KEY = None

def _load_config() -> None:
    global WORKER_URL, DB_KEY
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"Missing {CONFIG_FILE}. Run: ./scripts/setup_creds.sh")
    for line in CONFIG_FILE.read_text().splitlines():
        if line.startswith("CF_TEAMPLUS_WORKER_URL="):
            WORKER_URL = line.split("=", 1)[1].strip('"')
        elif line.startswith("CF_TEAMPLUS_UPLOAD_SECRET="):
            # For now, use upload secret as fallback (both are hexadecimal keys)
            # TODO: ideally store TEAMPLUS_DB_KEY separately
            DB_KEY = line.split("=", 1)[1].strip('"')
            if DB_KEY.startswith("op://"):  # 1Password reference
                import subprocess
                DB_KEY = subprocess.run(["op", "read", "--no-newline", DB_KEY],
                                        capture_output=True, text=True, check=True).stdout

    # If DB_KEY not found, try reading from worker/.dev.vars
    if not DB_KEY:
        dev_vars = Path(__file__).resolve().parents[3] / "worker" / ".dev.vars"
        if dev_vars.exists():
            for line in dev_vars.read_text().splitlines():
                if line.startswith("TEAMPLUS_DB_KEY="):
                    DB_KEY = line.split("=", 1)[1].strip()

    if not WORKER_URL or not DB_KEY:
        raise FileNotFoundError(f"Missing worker config in {CONFIG_FILE}")

def _fetch_logs(hours: int = 168) -> list[dict]:
    """Fetch recent messages from worker API (default: 7 days)."""
    _load_config()
    url = f"{WORKER_URL}/v1/logs?hours={hours}&limit=2000"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"X-API-Key": DB_KEY},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())["messages"]
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise RuntimeError("API key invalid — check .cf-worker.env TEAMPLUS_DB_KEY")
        raise
    except Exception as e:
        raise RuntimeError(f"Failed to fetch logs: {e}")

def _group_by_chat(messages: list[dict]) -> dict[str, dict]:
    """Group messages by chat_id, keeping the most recent info."""
    chats: dict[str, dict] = {}
    for msg in messages:
        cid = msg.get("chat_id", "")
        if not cid:
            continue
        if cid not in chats:
            chats[cid] = {
                "chat_id": cid,
                "chat_name": msg.get("chat_name", "?"),
                "channel_type": msg.get("channel_type", 0),
                "type": "dm" if msg.get("channel_type") == 0 else "group",
                "messages": [],
                "ts": msg.get("ts", ""),
            }
        chats[cid]["messages"].append(msg)
    return chats

def _match(chats: dict[str, dict], query: str, only: str | None) -> list[dict]:
    """Match chats by name, returning list of {chat_id, chat_name, type, ts, message_count}."""
    q = query.casefold()
    hits = [
        {
            "chat_id": cid,
            "chat_name": chat["chat_name"],
            "type": chat["type"],
            "ts": chat["ts"],
            "message_count": len(chat["messages"]),
        }
        for cid, chat in chats.items()
        if q in (chat["chat_name"] or "").casefold()
    ]

    if only:
        hits = [h for h in hits if h["type"] == only]

    # Exact match wins.
    exact = [h for h in hits if (h["chat_name"] or "").casefold() == q]
    return exact or hits

def _print_messages(chats: dict[str, dict], chat_id: str, as_json: bool, count: int | None) -> int:
    """Print messages from a specific chat."""
    if chat_id not in chats:
        print(f"(no messages for {chat_id})")
        return 1

    chat = chats[chat_id]
    messages = chat["messages"]
    messages.sort(key=lambda m: m.get("ts", ""))  # oldest → newest

    if count:
        messages = messages[-count:]

    if as_json:
        print(json.dumps(messages, ensure_ascii=False, indent=2))
        return 0

    if not messages:
        print("(no messages)")
        return 1

    is_group = chat["type"] == "group"
    for m in messages:
        when = (m.get("ts", "")[:19]).replace("T", " ")
        direction = "you →" if m.get("direction") == "out" else "→ you"
        content = (m.get("content") or "").replace("\n", " ⏎ ")[:200]
        read = "✓" if m.get("HasRead") else " "

        if is_group and m.get("direction") != "out":
            sender = m.get("sender_name") or m.get("sender_id") or "?"
            print(f"{when}  {direction}  {read}  [{sender}] {content}")
        else:
            print(f"{when}  {direction}  {read}  {content}")

    return 0

def main() -> int:
    ap = argparse.ArgumentParser(description="name → recent TeamPlus dialog (via Worker API)")
    ap.add_argument("query", nargs="?", help="fuzzy conversation name")
    ap.add_argument("--chat-id", dest="chat_id", help="skip resolution, fetch this chat UUID")
    ap.add_argument("--count", type=int, default=30)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dm", action="store_const", const="dm", dest="only",
                    help="only match DMs")
    ap.add_argument("--group", action="store_const", const="group", dest="only",
                    help="only match groups")
    ap.add_argument("--list", action="store_true", dest="dump",
                    help="list all chats in last 7 days")
    ap.add_argument("--hours", type=int, default=168, help="time window (default 7 days)")
    args = ap.parse_args()

    try:
        messages = _fetch_logs(args.hours)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    chats = _group_by_chat(messages)

    if args.dump:
        for cid, chat in sorted(chats.items()):
            tag = "DM " if chat["type"] == "dm" else "G  "
            count = len(chat["messages"])
            print(f"{tag} {cid:<36} {chat['chat_name']:<30} ({count} msgs)")
        print(f"--- {len(chats)} chats in last {args.hours}h")
        return 0

    # Direct chat ID fetch.
    if args.chat_id:
        print(f"# {chats.get(args.chat_id, {}).get('chat_name', '?')}  ({args.chat_id})", file=sys.stderr)
        return _print_messages(chats, args.chat_id, args.json, args.count)

    if not args.query:
        ap.error("give a name query, or --chat-id, or --list")

    hits = _match(chats, args.query, args.only)
    if not hits:
        print(f"(no conversation matched '{args.query}' — try --hours N or --list to see all)")
        return 1
    if len(hits) > 1:
        print(f"ambiguous '{args.query}' — {len(hits)} matches, narrow it:")
        for h in hits:
            tag = "DM " if h["type"] == "dm" else "G  "
            print(f"  {tag} {h['chat_id']:<36} {h['chat_name']}")
        return 2

    hit = hits[0]
    print(f"# {hit['chat_name']}  ({hit['type']} {hit['chat_id']})", file=sys.stderr)
    return _print_messages(chats, hit["chat_id"], args.json, args.count)

if __name__ == "__main__":
    sys.exit(main())
