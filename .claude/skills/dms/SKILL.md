---
name: dms
description: Triage TeamPlus inbox — 1-on-1 DMs *and* group chats. Use when the user wants to fetch the latest personal messages, scan group activity, read history with one peer or one group, find someone in the org directory, send a reply directly (DM or group), or manage an ignore list. Trigger phrases include "DMs", "messages", "群組", "回覆", "reply to <name>", "send <name>", "find <name>", "ignore <name>", "TeamPlus".
---

# dms — fetch, find, send TeamPlus messages

Five small Python scripts under `references/`, each runnable by hand with
`python3 .claude/skills/dms/references/<script>.py …`. Cookies & `my_id`
come from the project root (`cookies.json`, `.config.json`). Sending is
**direct** via REST — no daemon, no approval flow (the old Telegram bridge is
retired; see `archive/telegram-bridge/`).

## Workflow

```
find_user.py         ───────────► name/dept/account → UserNo, for anyone in the
        │                          org directory — even people you've never
        │                          messaged (list_dms only sees existing threads)
        ▼
list_dms.py          ───────────► what's recent (DMs + groups by default)
        │
        ▼ pick a peer (mobile) or a group (chat-id)
fetch_history.py     ───────────► what they actually said (chronological)
        │
        ▼ compose a reply, confirm the text with the user
send_now.py          ───────────► send it directly (DM by --mobile, group by
                                   --chat-id) and report delivery
```

`ignore.py add/remove/list` controls which UserNos `list_dms.py` hides and
which `send_now` refuses to target. **DM only** — group chats are always shown
(no per-group ignore yet).

## Concrete examples

```bash
# Find someone in the org directory (name, department, or login account) —
# works even if you've never messaged them:
python3 .claude/skills/dms/references/find_user.py 徐千富
#   1876  徐千富  ·  幹細胞移植與細胞治療部  主治醫師  ·  @cfhsu8  61652/121652
# The UserNo (1876) == the DM mobile → feed it straight into send_now.

# Triage: what's new across DMs + groups (ignored DMs excluded)
python3 .claude/skills/dms/references/list_dms.py

# Just DMs:
python3 .claude/skills/dms/references/list_dms.py --scope dm

# Just groups:
python3 .claude/skills/dms/references/list_dms.py --scope group

# DM history with mobile=729:
python3 .claude/skills/dms/references/fetch_history.py --mobile 729 --count 30

# Group history (note the UUID-style ChatID from list_dms output):
python3 .claude/skills/dms/references/fetch_history.py \
  --chat-id afcf8a37-3a4a-489f-9b62-45f54e75c314 --count 30

# Send a DM directly (after confirming the text with the user):
python3 .claude/skills/dms/references/send_now.py \
  --mobile 729 --text "明天下午 2-3 點我有空，方便嗎？"

# Send into a group (UUID ChatID from list_dms):
python3 .claude/skills/dms/references/send_now.py \
  --chat-id afcf8a37-3a4a-489f-9b62-45f54e75c314 --text "收到，謝謝"

# Stop seeing a noisy system DM:
python3 .claude/skills/dms/references/ignore.py add 1812 \
  --name "住院病人資訊" "system bot, no human on the other side"

# Re-include later:
python3 .claude/skills/dms/references/ignore.py remove 1812
```

## Output contract for orchestration

`list_dms.py --json` prints rows tagged with `"type": "dm" | "group"` and
a `"key"` field that is the right handle to feed into the next step:

- `type=dm`    → `key` is the peer's mobile (= UserNo). Pass with `--mobile`.
- `type=group` → `key` is the group's ChatID (UUID). Pass with `--chat-id`.

Both `list_dms.py --json` and `fetch_history.py --json` emit JSON arrays
suitable for piping into another tool. Default human output is a fixed-
width table (`t` column: `DM` or `G`).

For a DM the ChatID is the two UserNos joined in ascending numeric order
(`"<low>_<high>"`); `teamplus.dm_chat_id()` builds it for you. For groups the
ChatID is a server-issued UUID.

## Directory search — reach people with no thread yet

`list_dms.py` / `fetch_history.py` / fetch-hx all only see conversations you
**already have**. To message someone new you first need their UserNo, which
lives in the org directory. `find_user.py` (and `teamplus.search_directory`)
query it via the web client's 選擇成員 dialog endpoint:

```
POST {BASE}/EIM/Contact/SelectContactApi.ashx   (form-urlencoded, XHR)

# step 1 — name/dept/account → matching UserNos
action=getAllDeptContactMemberUserNoList&searchkey=<q>
        &addSelf=false&isCloseInviteLevel=false&canUseCustomContact=true
        → { "Data": [1876, …], "IsSuccess": true }

# step 2 — UserNos → full contact records
action=getContactByUserNoList&userNoList=["1876", …]
        → { "DataList": [ {UserNo, UserName, DeptName, JobContent,
                           LoginName, Mobile, CellPhone, OfficePhoneExt}, … ] }
```

`search_directory(name)` runs both steps and returns the `DataList` records.
Because a DM's `UserNo == Mobile`, a hit drops straight into
`send_now.py --mobile <UserNo>`. `getContactByUserNoList` is also what
`fetch-hx` uses to turn group `SenderID`s into names
(`teamplus.contacts_by_userno`).

`searchkey` is fuzzy and matches Chinese name, department name, or login
account. On no match `Data` is empty (not an error).

## Drafting rules (what to write)

- Match the peer's language. Most peers write Traditional Chinese; mirror
  that unless their last message is in another language.
- Keep replies 1-2 sentences.
- Reference what they actually asked. Pull a short quote from
  `fetch_history.py` rather than guessing.
- Never invent commitments (times, attendance, decisions). If the reply
  needs a fact you don't have, ask the user first instead of drafting.
- **Confirm the exact text with the user before sending**, then send directly
  with `send_now.py` and report delivery. Sending is immediate — there is no
  approval step to undo it, so get the wording right first.
- Group sends work too (`send_now.py --chat-id <uuid>`); the same "confirm
  first" rule applies.

## Failure modes worth checking

- **Cookies expired** — `loadPersonalLogListForMessenger` returns
  `IsSessionTimeOut: true` (or `send_now` reports failure). Run `make refresh`
  from the project root.
- **Ignore list squelching real people** — pass `--include-ignored` to
  `list_dms.py` to audit; `ignore.py list` to read the table.
- **Missing groups** — `list_dms.py --scope group` should show them; if
  empty, cookies likely expired.
- **`find_user.py` returns nothing** — `searchkey` is fuzzy but exact; try a
  shorter query (surname, partial dept). A true empty result is a real "no
  such person", not an error. If you *expected* a hit, cookies may be stale —
  `make refresh`. Service channels / bots (e.g. 譯術家) aren't in the human
  directory and won't appear.

## Files this skill manipulates

| Path | Role |
|------|------|
| `cookies.json` (read) | TeamPlus session cookies for REST POSTs |
| `.config.json` (read) | `my_id` |
| `state/dm_ignore.json` (read/write) | Ignore list maintained by `ignore.py` (DMs only) |
