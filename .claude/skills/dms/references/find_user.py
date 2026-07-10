#!/usr/bin/env python3
"""Find a TeamPlus user in the org directory by name / department / account.

Unlike list_dms.py / fetch-hx (which only see conversations you already have),
this searches the whole organisation — so it resolves people you've *never*
messaged into a UserNo you can act on.

Usage:
  python3 references/find_user.py 徐千富            # table of matches
  python3 references/find_user.py cfhsu8 --json     # raw contact records
  python3 references/find_user.py 幹細胞            # dept/keyword also works

For a DM, UserNo == Mobile, so a hit feeds straight into:
  python3 references/send_now.py --mobile <UserNo> --text "…"
"""
from __future__ import annotations

import argparse
import json
import sys

import teamplus as tp


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("query", help="name / department / login account to search")
    ap.add_argument("--json", action="store_true", help="emit raw contact records")
    args = ap.parse_args()

    try:
        hits = tp.search_directory(args.query)
    except Exception as e:  # cookie/network failure
        print(f"(directory search failed: {e} — cookies expired? make refresh)")
        return 1

    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
        return 0 if hits else 1

    if not hits:
        print(f"(no directory match for “{args.query}”. "
              f"Try a shorter/looser query; if you expected a hit, cookies "
              f"may be stale — run `make refresh`.)")
        return 1

    for c in hits:
        uno = c.get("UserNo") or c.get("Mobile") or ""
        name = c.get("UserName") or c.get("RealName") or "?"
        dept = c.get("DeptName") or ""
        title = c.get("JobContent") or ""
        login = c.get("LoginName") or ""
        ext = c.get("OfficePhoneExt") or ""
        cell = c.get("CellPhone") or ""
        line = f"{uno:>6}  {name}"
        meta = "  ".join(x for x in (dept, title) if x)
        if meta:
            line += f"  ·  {meta}"
        tail = "  ".join(x for x in (f"@{login}" if login else "",
                                     f"ext {ext}" if ext else "",
                                     cell) if x)
        if tail:
            line += f"  ·  {tail}"
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
