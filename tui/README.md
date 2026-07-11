# tui — live TeamPlus terminal client

A curses chat client: browse threads, open a conversation, **see replies arrive
live**, and type back — all in the terminal.

```
make tui          # or: .venv/bin/python -m tui
```

## How it works

- **Live inbound** comes over the TeamPlus **WebSocket**
  (`{BASE}/AppService/WSService.ashx`): `ws_client.py` connects, authenticates
  (`getToken` → `CORE:AUTH`), keeps alive with a 30s `PING`, and pushes each
  `IM_CHAT:NEW_MESSAGE` onto a queue that the UI drains every ~120ms. Reconnects
  automatically. (Protocol ported from the retired bridge's `teamplus.ts`.)
- **Everything else is REST**, delegated to the `dms` skill's `teamplus.py`:
  thread list (`list_dms.fetch_inbox`), history backfill
  (`fetch_history.fetch_dm/fetch_group`), send (`send_chat_message`), and
  org-directory people search (`search_directory`).

WS gives new messages going forward; REST supplies the initial state. No daemon.

- **Reconnect resync**: the WS only pushes messages sent *while connected* —
  anything sent during a disconnect (laptop sleep, network blip, cookie
  refresh) would be silently missing. So on every (re)connect the client
  emits a control event and the UI re-pulls the inbox and the open
  conversation. History reloads merge rather than replace, so a live WS
  message that beat a stale REST snapshot is never swallowed.

- **Startup preview**: the latest thread opens automatically so the right pane
  shows the newest conversation immediately. Its unread badge is *not*
  cleared by the preview — only when you actually enter it (`l`/`Enter`).
- **Thread ordering**: unread threads always sort to the top (newest first
  within them); read threads follow, by last message. Opening a thread clears
  its unread count and it slides back into time order. The sidebar cursor
  stays on the same thread across reorders.

- **Unknown senders resolve in the background**: WS payloads often omit the
  sender's name (group messages carry only the numeric SenderID). On the first
  message from an unknown sender, `names.py` queues the ID to a daemon worker
  that looks it up in the org directory — cache-first via `state/contacts.json`
  (shared with `fetch-hx`) — and the UI patches the message and thread label
  when the answer lands. On startup (and every `r` refresh) the thread list is
  scanned the same way: any DM whose label is missing or just the raw peer
  number gets queued for enrichment. The UI never blocks on the lookup.

## Keys (vim-style, two-pane focus)

`h`/`l` (or `←`/`→`) switch focus between the **left** thread list and the
**right** conversation; the title shows `[list]`/`[chat]` and the divider
brightens on the focused side. The unfocused pane is **dimmed**, and on every
focus switch the newly-focused pane's frame **flashes once** so you always
know where you are. `j`/`k` (or `↓`/`↑`) then move within whichever pane has
focus.

| Key | Action |
|-----|--------|
| `h` / `l`  (`←`/`→`) | focus left (thread list) / right (conversation) |
| `j` / `k`  (`↓`/`↑`) | down / up in the focused pane (thread ↔ message cursor) |
| `g` / `G` | jump to top / bottom (of list or conversation) |
| `l` / `Enter` | open the selected thread |
| `Enter` (on a message) | open its URL — a menu (`j`/`k`) if it has several; else start a reply |
| `◆` | marks a message that contains a link |
| `u` / `d` | page up / down the conversation (also `Ctrl-U`/`Ctrl-D`, `PgUp`/`PgDn`) |
| `i` | compose a reply · `Enter` sends · `Esc` cancels |
| `/` | search the org directory — full-page list, `j`/`k` + `Enter`, or `1`-`9` |
| `r` | refresh thread list |
| `t` | cycle Catppuccin theme (Mocha → Macchiato → Frappé → Latte) |
| `n` | cycle notifications (system → bell → off) |
| `?` | toggle the keyboard-shortcut help overlay |
| `q` / `Ctrl-C` | quit |

A **key-hint bar** sits above the status bar; `?` opens a full **help dialog**.
URLs open with `open` (macOS) / `xdg-open` (Linux).

## Look & feel

- **[Catppuccin](https://catppuccin.com) theming**, 4 flavors cycled with `t`
  (`theme.py`). Exact RGB via `curses.init_color` where the terminal allows it,
  else nearest xterm-256.
- **Message colors**: your messages in one accent, others in another; in a
  **group chat every sender gets their own color** (hashed to a Catppuccin
  accent).
- **Channels vs DMs**: group/channel threads are a distinct color in the
  sidebar (`#` prefix); **unread** threads are highlighted (`●` + accent + bold).
- **Date separators**: `──── 2026-07-11 ────` (real box-drawing rule) mark day
  boundaries in a conversation.
- **Status bar** (bottom): current time, total unread, active theme, and
  notification mode — plus a transient `● new from …` hint when a background
  message arrives.

## Notifications

Modeled on [herdr's config](https://herdr.dev/docs/configuration/#notifications):
notify only for **background** messages — never for the thread you're viewing.
`n` cycles modes:

- `system` — macOS desktop notification (`terminal-notifier` if installed, else
  `osascript`).
- `bell` — terminal bell.
- `off`.

Throttled to at most one every few seconds.

## Layout

```
tui/__main__.py   entrypoint: start WS thread → curses.wrapper(app.run)
tui/ws_client.py  WebSocket listener (thread) → queue  [dep: websocket-client]
tui/data.py       REST layer, delegates to dms/references/teamplus.py
tui/state.py      in-memory model (threads, conversations, unread, dedup)
tui/app.py        curses UI + main loop
tui/__init__.py   points OpenSSL at certifi's CA bundle (SSL_CERT_FILE)
```

## Requirements

- `.venv` with `requirements.txt` (`websocket-client`, `certifi`) — `make tui`
  bootstraps it via `uv`.
- Fresh cookies. If the WS won't authenticate or sends fail with a session
  timeout, run `make refresh`.
