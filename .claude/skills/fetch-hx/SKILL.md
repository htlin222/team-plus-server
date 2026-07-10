---
name: fetch-hx
description: Fast "name → recent dialog" for a specific TeamPlus thread (DM or group). Use when the user asks to read / see / 看 a particular conversation by person or group name — "看跟陳鵬宇的對話", "fetch the 寫作平台 thread", "what did 譯術家 say". One fuzzy-name call resolves to the right ChatID/UserNo (cached) and prints the recent messages, skipping the manual list_dms → eyeball-the-id → fetch_history dance.
---

# fetch-hx — name → recent TeamPlus dialog, fast

One script, `references/hx.py`. Give it a fuzzy conversation name; it resolves
to the right handle and prints the recent messages chronologically. It reuses
the `dms` skill's `teamplus.py` (cookies, POST, `my_id`) and fetch functions —
no separate config.

**Why this exists:** reading one specific thread used to mean
`list_dms.py` (pages the whole inbox, up to 8×50 rows) → scan the table for the
ChatID by eye → `fetch_history.py --chat-id <uuid>`. `hx.py` collapses that to
a single name call and **caches the name→key map** (`state/hx_index.json`), so
repeat lookups skip inbox paging entirely (~1.3s cold → ~0.1s warm).

## Use it

```bash
H=.claude/skills/fetch-hx/references/hx.py

python3 $H "寫作平台"                 # fuzzy name → newest 30 msgs
python3 $H 譯術家 --count 50          # more history
python3 $H "陳鵬宇" --dm              # name recurs in groups → pin to the DM
python3 $H "寫作平台" --json          # raw message objects for further processing
python3 $H --list                    # dump the cached name→key index
```

Resolution is layered and self-healing:
1. Try the cached index — substring, case-insensitive. An **exact** name match
   wins over mere substring hits (so `陳鵬宇` picks the DM, not the groups whose
   names *contain* it).
2. On a miss, it auto-refreshes the index from the live inbox and retries.
3. Still nothing → it tells you to try `--deep` (page further back) or
   `--refresh` (force-rebuild, e.g. for a brand-new thread), **and** falls back
   to an org-directory lookup: if the name belongs to someone you've simply
   never messaged, it prints their UserNo so you can start a thread with
   `send_now.py --mobile <UserNo>`. (This uses `teamplus.search_directory`;
   see the `dms` skill's "Directory search" section. To search the directory
   directly, use `dms/references/find_user.py`.)

## Flags

| Flag | Effect |
|------|--------|
| `--count N` | how many recent messages (default 30) |
| `--dm` / `--group` | restrict matching to that conversation type |
| `--json` | emit raw message objects instead of the table |
| `--refresh` | rebuild the index before resolving |
| `--deep` | page 8 inbox pages instead of 4 when refreshing |
| `--list` | print the cached index and exit |
| `--mobile N` / `--chat-id UUID` | skip resolution, fetch that handle directly |

## Output

```
# note寫作平台開發  (group 9c15de0f-…)        ← header on stderr (what got matched)
2026-06-22 11:07:51  → you  ✓  [張慧柔] 我想確認一下邏輯…
2026-06-22 11:09:36  you →  ✓  對，我覺得也要加入 "Admission Note"…
```

`→ you` = inbound, `you →` = you sent it, `✓` = read. In groups, inbound lines
are prefixed with `[sender name]`.

Exit codes: `0` ok · `1` no/empty result · `2` ambiguous (matches printed —
re-run with `--dm`/`--group` or a longer query).

## Relationship to the `dms` skill

`fetch-hx` is the **read-one-thread-fast** front door. For triage across the
whole inbox, drafting, sending, the ignore list, or **finding someone you've
never messaged** (`find_user.py`), use `dms` (`list_dms.py`, `send_now.py`,
`ignore.py`, `find_user.py`). Both share the same cookies/config
and `state/` directory. `hx.py`'s `SenderID → name` resolver and the directory
fallback both call `teamplus.contacts_by_userno` / `search_directory`, so the
contact-lookup logic lives in one place (`dms/references/teamplus.py`).

## Failure modes

- **Empty result / "wrong key?"** — cookies likely expired. Run `make refresh`
  from the project root.
- **Stale index** (renamed/new conversation not found) — `--refresh`, or
  `--deep` if the thread is old enough to be past page 4 of the inbox.
- **Ambiguous match** — exit 2 with the candidates listed; add `--dm`/`--group`
  or type more of the name.
