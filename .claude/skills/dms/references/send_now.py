#!/usr/bin/env python3
"""Send a TeamPlus message directly via REST — no daemon, no approval flow.

Confirm the exact text with the user first (don't invent commitments); once
confirmed, this delivers immediately and reports the result.

Usage:
  # DM to a peer's UserNo:
  python3 references/send_now.py --mobile 1106 --text "OK 收到"

  # Group (UUID ChatID from list_dms):
  python3 references/send_now.py --chat-id afcf8a37-… --text "收到，謝謝"
"""
from __future__ import annotations

import argparse
import sys

import teamplus as tp


def main() -> int:
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--mobile", help="peer UserNo for a DM")
    src.add_argument("--chat-id", dest="chat_id", help="group ChatID (UUID)")
    ap.add_argument("--text", required=True)
    args = ap.parse_args()

    if args.mobile:
        if tp.is_ignored(args.mobile):
            print(f"✗ {args.mobile} is on the ignore list — refusing to send.",
                  file=sys.stderr)
            return 2
        chat_id = tp.dm_chat_id(args.mobile)
        result = tp.send_chat_message(
            chat_id, args.text, channel_type=0, recipient_mobile=args.mobile
        )
        target = f"{chat_id} (mobile {args.mobile})"
    else:
        chat_id = args.chat_id
        result = tp.send_chat_message(chat_id, args.text, channel_type=1)
        target = chat_id

    if result["isSuccess"]:
        print(f"✓ sent → {target}")
        return 0
    print(f"✗ send failed → {target}: {result['description']}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
