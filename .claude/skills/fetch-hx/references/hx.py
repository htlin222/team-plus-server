#!/usr/bin/env python3
"""hx — one-shot "name → recent dialog" for TeamPlus threads.

The slow path is: list_dms (pages the whole inbox) → eyeball the ChatID →
fetch_history. This collapses it to a single fuzzy-name call and caches the
name→key map so repeat lookups skip the inbox paging entirely.

Usage:
  python3 references/hx.py "寫作平台"            # fuzzy name → newest 30 msgs
  python3 references/hx.py 譯術家 --count 50
  python3 references/hx.py "寫作平台" --json
  python3 references/hx.py --refresh "寫作平台"   # force rebuild the index
  python3 references/hx.py --list                # dump the cached index
  python3 references/hx.py --mobile 1344          # skip resolution, fetch a DM
  python3 references/hx.py --chat-id 9c15...      # skip resolution, fetch a group

Resolution order for a name query:
  1. cached index (state/hx_index.json) — substring, case-insensitive
  2. on miss (or --refresh / --deep) → page the live inbox, rebuild cache, retry

Exit codes: 0 ok · 1 no/empty result · 2 ambiguous (multiple matches printed).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

# Reuse the dms skill's helpers instead of re-implementing cookies/POST/fetch.
_DMS_REFS = Path(__file__).resolve().parents[2] / "dms" / "references"
sys.path.insert(0, str(_DMS_REFS))
import teamplus as tp  # noqa: E402
import fetch_history as fh  # noqa: E402

INDEX_FILE = tp.STATE_DIR / "hx_index.json"
CONTACTS_FILE = tp.STATE_DIR / "contacts.json"


# ----- SenderID → display name (cached) ---------------------------------

def _load_contacts() -> dict[str, str]:
    if CONTACTS_FILE.exists():
        try:
            return json.loads(CONTACTS_FILE.read_text())
        except json.JSONDecodeError:
            return {}
    return {}


def _save_contacts(cache: dict[str, str]) -> None:
    tp.STATE_DIR.mkdir(parents=True, exist_ok=True)
    CONTACTS_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2))


def resolve_names(user_nos: list[str]) -> dict[str, str]:
    """Map UserNo → UserName, filling cache misses via the org directory.

    Group messages carry only SenderID (== UserNo), no name. We batch-resolve
    misses through ``teamplus.contacts_by_userno`` and persist the result so
    repeat threads don't re-hit the network.
    """
    want = {str(u) for u in user_nos if str(u)}
    cache = _load_contacts()
    misses = sorted(want - cache.keys())
    if misses:
        try:
            for row in tp.contacts_by_userno(misses):
                uno = str(row.get("UserNo") or row.get("Mobile") or "")
                name = row.get("UserName") or row.get("RealName") or ""
                if uno and name:
                    cache[uno] = name
            _save_contacts(cache)
        except Exception:
            pass  # network/cookie failure → fall back to raw ids below
    return {u: cache.get(u, u) for u in want}


# ----- name→key index ---------------------------------------------------

def _scan_inbox(pages: int) -> list[dict]:
    """Page loadPersonalLogListForMessenger and return name/type/key rows."""
    rows: list[dict] = []
    compare_sn = 0
    for _ in range(pages):
        body = (
            f"action=loadPersonalLogListForMessenger"
            f"&loadCount=50&compareSN={compare_sn}&searchKey="
        )
        data = tp.post(body)
        page = data.get("AppMessageLogList") or []
        if not page:
            break
        for r in page:
            is_dm = r.get("ChannelType") == 0
            key = str(r.get("Mobile", "")) if is_dm else (r.get("ChatID") or "")
            if not key:
                continue
            rows.append(
                {
                    "name": r.get("AllUserName") or r.get("UserName") or "?",
                    "type": "dm" if is_dm else "group",
                    "key": key,
                    "time": r.get("TimeDesc") or r.get("CreateTime", ""),
                }
            )
        if not data.get("HasMore"):
            break
        compare_sn = data.get("LastSN") or page[-1].get("SN", 0)
        time.sleep(0.15)
    return rows


def _load_index() -> list[dict]:
    if INDEX_FILE.exists():
        try:
            return json.loads(INDEX_FILE.read_text())
        except json.JSONDecodeError:
            return []
    return []


def _save_index(rows: list[dict]) -> None:
    tp.STATE_DIR.mkdir(parents=True, exist_ok=True)
    # De-dup by key, keep first (most-recent) occurrence.
    seen: set[str] = set()
    uniq: list[dict] = []
    for r in rows:
        if r["key"] in seen:
            continue
        seen.add(r["key"])
        uniq.append(r)
    INDEX_FILE.write_text(json.dumps(uniq, ensure_ascii=False, indent=2))


def _refresh_index(pages: int) -> list[dict]:
    rows = _scan_inbox(pages)
    if rows:
        _save_index(rows)
    return rows


def _match(rows: list[dict], query: str, only: str | None) -> list[dict]:
    q = query.casefold()
    hits = [r for r in rows if q in (r["name"] or "").casefold()]
    if only:
        hits = [r for r in hits if r["type"] == only]
    # Exact name match wins outright — collapses "陳鵬宇" (DM) vs the groups
    # whose names merely *contain* it.
    exact = [r for r in hits if (r["name"] or "").casefold() == q]
    return exact or hits


def resolve(query: str, *, refresh: bool, deep: bool, only: str | None) -> list[dict]:
    """Return matching index rows, refreshing the cache when needed."""
    rows = [] if refresh else _load_index()
    hits = _match(rows, query, only)
    if hits and not refresh:
        return hits
    rows = _refresh_index(pages=8 if deep else 4)
    return _match(rows, query, only)


# ----- output -----------------------------------------------------------

def _print_history(msgs: list[dict], is_group: bool, as_json: bool) -> int:
    msgs.sort(key=lambda m: m.get("MessageSN", 0))  # oldest → newest
    if as_json:
        print(json.dumps(msgs, ensure_ascii=False, indent=2))
        return 0 if msgs else 1
    if not msgs:
        print("(no messages — wrong key? cookies expired? run: make refresh)")
        return 1
    me = tp.my_id()
    # For groups, batch-resolve any SenderID the message didn't name itself.
    names: dict[str, str] = {}
    if is_group:
        need = [
            str(m.get("SenderID"))
            for m in msgs
            if m.get("SenderID") != me
            and not (m.get("SenderUserName") or m.get("UserName"))
        ]
        if need:
            names = resolve_names(need)
    for m in msgs:
        sender = m.get("SenderID")
        arrow = "you →" if sender == me else "→ you"
        when = (m.get("CreateTime") or "")[:19].replace("T", " ")
        text = (m.get("MsgContent") or "").replace("\n", " ⏎ ")[:200]
        read = "✓" if m.get("HasRead") else " "
        if is_group and sender != me:
            who = (m.get("SenderUserName") or m.get("UserName")
                   or names.get(str(sender)) or str(sender))
            print(f"{when}  {arrow}  {read}  [{who}] {text}")
        else:
            print(f"{when}  {arrow}  {read}  {text}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="name → recent TeamPlus dialog")
    ap.add_argument("query", nargs="?", help="fuzzy conversation name")
    ap.add_argument("--mobile", help="skip resolution, fetch this DM UserNo")
    ap.add_argument("--chat-id", dest="chat_id", help="skip resolution, group UUID")
    ap.add_argument("--count", type=int, default=30)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--refresh", action="store_true", help="rebuild index first")
    ap.add_argument("--deep", action="store_true", help="page deeper (8 pages)")
    ap.add_argument("--dm", action="store_const", const="dm", dest="only",
                    help="only match DMs")
    ap.add_argument("--group", action="store_const", const="group", dest="only",
                    help="only match groups")
    ap.add_argument("--list", action="store_true", dest="dump",
                    help="print the cached index and exit")
    args = ap.parse_args()

    if args.dump:
        rows = _refresh_index(8) if args.refresh else (_load_index() or _refresh_index(8))
        for r in sorted(rows, key=lambda x: x["type"]):
            tag = "DM " if r["type"] == "dm" else "G  "
            print(f"{tag} {r['key']:<38} {r['name']}")
        print(f"--- {len(rows)} conversations cached at {INDEX_FILE}")
        return 0

    # Explicit key → fetch directly, no resolution.
    if args.mobile:
        return _print_history(fh.fetch_dm(args.mobile, args.count), False, args.json)
    if args.chat_id:
        return _print_history(fh.fetch_group(args.chat_id, args.count), True, args.json)

    if not args.query:
        ap.error("give a name query, or --mobile / --chat-id, or --list")

    hits = resolve(args.query, refresh=args.refresh, deep=args.deep, only=args.only)
    if not hits:
        print(f"(no conversation matched “{args.query}” — try --deep, or "
              "--refresh if it's brand new; cookies expired? make refresh)")
        # No thread yet — but the person may still exist in the org directory.
        try:
            people = tp.search_directory(args.query)
        except Exception:
            people = []
        if people:
            print(f"\nbut {len(people)} directory match(es) with no thread yet "
                  f"— message one with send_now.py --mobile <UserNo>:")
            for c in people[:10]:
                uno = c.get("UserNo") or c.get("Mobile") or "?"
                name = c.get("UserName") or "?"
                dept = c.get("DeptName") or ""
                title = c.get("JobContent") or ""
                meta = "  ·  ".join(x for x in (dept, title) if x)
                print(f"  {str(uno):>6}  {name}" + (f"  ·  {meta}" if meta else ""))
        return 1
    if len(hits) > 1:
        print(f"ambiguous “{args.query}” — {len(hits)} matches, narrow it:")
        for r in hits:
            tag = "DM " if r["type"] == "dm" else "G  "
            print(f"  {tag} {r['key']:<38} {r['name']}")
        return 2

    hit = hits[0]
    is_group = hit["type"] == "group"
    msgs = (fh.fetch_group(hit["key"], args.count) if is_group
            else fh.fetch_dm(hit["key"], args.count))
    print(f"# {hit['name']}  ({hit['type']} {hit['key']})", file=sys.stderr)
    return _print_history(msgs, is_group, args.json)


if __name__ == "__main__":
    sys.exit(main())
