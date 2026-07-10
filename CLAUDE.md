# team-plus-server

## TeamPlus messaging

Read and send TeamPlus messages through the skills, not a daemon:

- **`dms`** — triage the inbox (DMs + groups), read history, find people in the
  org directory (`find_user.py`), and **send directly** via REST.
- **`fetch-hx`** — fast "name → recent dialog" for one thread.
- **`tui/`** — a curses live client (`make tui`): browse threads, watch replies
  arrive over the TeamPlus WebSocket, and send. See `tui/README.md`.

Sending is **direct** (`SendMsgHandler.ashx`, action `sendChatMessage`): no
approval detour. Still confirm the exact text with the user before sending a
new outbound message — don't invent commitments — then send and report
delivery. `scripts/send.mjs` is an alternative cloud path (via the worker).

## Retired: Telegram bridge

The TeamPlus ↔ Telegram bridge daemon (inbound forwarding + Telegram draft
approval + Stop-hook reply forwarding) was retired. Its code is preserved
under `archive/telegram-bridge/` for reference. Nothing in the live tree
depends on it; cookies, the cloud worker, and the skills stand alone.
