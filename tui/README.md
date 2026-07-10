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

## Keys (vim-style)

| Key | Action |
|-----|--------|
| `j` / `k` | next / previous thread (also `↓`/`↑`) |
| `g` / `G` | jump to top / bottom of thread list |
| `l` / `Enter` | open selected thread (go in; again → start typing) |
| `Ctrl-D` / `Ctrl-U` | scroll conversation down / up (half page; also `PgDn`/`PgUp`) |
| `i` | insert mode — compose in the open thread |
| type + `Enter` | send · `Esc` cancels |
| `/` | search the org directory by name → open (press `1`-`9` to pick) |
| `r` | refresh thread list |
| `q` / `Ctrl-C` | quit |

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
