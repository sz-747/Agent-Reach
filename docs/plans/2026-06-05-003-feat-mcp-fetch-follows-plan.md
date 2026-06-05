---
title: "feat: MCP fetch_follows tool for reading X posts"
type: feat
status: completed
date: 2026-06-05
---

# feat: MCP fetch_follows tool for reading X posts

## Summary

Add two read-only MCP tools — `fetch_follows` and `fetch_user_posts` — to Agent-Reach's existing MCP server so a *consuming* AI agent can fetch recent original X (Twitter) posts for a follow-list (or an ad-hoc set of handles) and get them back as a stable JSON shape. No database or persistence: the tools return data; the consumer decides what to do with it. The fetch/map logic currently embedded in `scripts/x_board.py` is extracted into one shared package module so the HTML board and the new MCP tools share a single code path.

---

## Problem Frame

Today the only thing that returns real X data in this repo is `scripts/x_board.py`, and it renders to HTML for a human — there is no way for another agent to *call in* and get posts as data. The package's MCP server (`agent_reach/integrations/mcp_server.py`) exposes only `get_status`. The goal is to let another agent that installs `agent-reach` fetch posts for a chosen list of people and read them, with `count` and the people list controllable per call.

This deliberately bends Agent-Reach's "installer/doctor, NOT a wrapper" identity (per `CLAUDE.md`) toward returning data. That trade was reviewed and accepted for this personal X-edition fork (see KTD4).

---

## Requirements

### Fetch capability

- R1. `fetch_follows` returns recent original posts for either an ad-hoc `handles` list or, when `handles` is omitted, the saved follow-list at `~/.agent-reach/follow.txt`.
- R2. `fetch_user_posts` returns recent original posts for a single `handle`.
- R3. Posts are returned in a stable JSON schema the project owns — core fields `id`, `handle`, `text`, `created_at`, `url` (plus `likes`, `retweets`, already normalized by the board) — mapped from `twitter-cli`'s output so upstream field changes don't break consumers.
- R4. Only original posts are returned — replies and reposts/retweets are excluded (matching `scripts/x_board.py`).

### Robustness & safety

- R5. A per-handle fetch failure is returned as a structured error marker on that account; one bad handle never aborts the rest of the batch.
- R6. A whole-run setup failure (no cookies configured; follow-list missing or empty when no `handles` were passed) returns an actionable structured error object, not an exception/tool crash.
- R7. `count` is clamped server-side to `[1, 50]` per call to bound the response size injected into the consumer's context.
- R8. Credentials (`auth_token`, `ct0`) never appear in tool output.

### Integration & distribution

- R9. The two tools are exposed by the *existing* Agent-Reach MCP server alongside `get_status`.
- R10. `pip install agent-reach[mcp]` installs the MCP runtime dependency (the `mcp` extra is defined in `pyproject.toml`).
- R11. `scripts/x_board.py` keeps working unchanged (CLI usage and `tests/test_x_board.py` stay green) by consuming the shared module.
- R12. The README documents how a consuming agent registers and calls the tools.

---

## Key Technical Decisions

- KTD1 — Shared module location: `agent_reach/x_fetch.py` (inside the package). The fetch/map functions must be importable by *both* the packaged MCP server and `scripts/x_board.py`. `scripts/` is not packaged into the wheel (the `pyproject.toml` force-include is `agent_reach/scripts`, a different path), so the shared code must live in the package. `x_board.py` already imports `agent_reach.config`, so this adds no new coupling.
- KTD2 — Backward-compat by re-export: move the fetch/map names into `agent_reach/x_fetch.py`, then re-import them in `scripts/x_board.py` (`from agent_reach.x_fetch import ...`). `tests/test_x_board.py` imports `x_board` as a top-level module and pulls `Post`, `AccountResult`, `XBoardError`, `load_cookies`, `parse_follow_list`, `fetch_handle`, `filter_original_posts`, `normalize_post`, `extract_display_name` — all must remain importable from `x_board`. The render layer (`render_html`, `format_relative_time`, `format_absolute_time`, `_render_*`, `main`) stays in `x_board.py`.
- KTD3 — Stable JSON schema owned by us: serialize an `AccountResult` to `{handle, display_name, fetched_count, error, posts: [...]}` and a `Post` to `{id, handle, text, created_at, url, likes, retweets}` (`url` comes from the existing `permalink` field). Enrich the `Post` dataclass with `id` and `handle`, **appended as defaulted fields** so positional construction in existing tests is unaffected; `normalize_post` populates them by keyword. No raw upstream blob is carried — the normalized shape is the contract.
- KTD4 — Tools live in the existing server (`agent_reach/integrations/mcp_server.py`), the confirmed Option-1 decision. This nudges the project from "installer/doctor" toward a data-returning wrapper — an accepted `CLAUDE.md` identity tension for this fork. A separate server module was the considered alternative (kept the installer identity clean, more plumbing); rejected for simplicity.
- KTD5 — Response-size control: `count` defaults to 10 and is clamped to `[1, 50]`. The existing over-fetch buffer (`max(count*2, count+10)`) is reused so client-side original-post filtering still leaves enough. MCP results land in the consumer's context window, so unbounded counts are a context-bomb risk (see Risks).
- KTD6 — Input fallback and setup errors: `handles` is optional; `None`/empty falls back to the follow-list file. `load_cookies` / `parse_follow_list` raise `XBoardError` on setup problems — the MCP tool catches these and returns `{"ok": false, "error": "<message>"}` so the agent gets an actionable message instead of a tool crash.
- KTD7 — Auth handling mirrors the board: cookies are read via `agent_reach.config.Config`, injected into the `twitter-cli` subprocess env (`TWITTER_AUTH_TOKEN`/`TWITTER_CT0`), and never serialized into output.

---

## High-Level Technical Design

The new module becomes the single fetch core; the HTML board and the MCP tools are two thin consumers of it.

```mermaid
flowchart TB
  cfg[Config<br/>~/.agent-reach/config.yaml<br/>auth_token + ct0]
  core[agent_reach/x_fetch.py<br/>load_cookies, resolve_handles,<br/>fetch_accounts, normalize_post,<br/>account_result_to_dict]
  cli[twitter-cli subprocess<br/>user-posts -n N --json]
  board[scripts/x_board.py<br/>render_html → x-board.html]
  mcp[integrations/mcp_server.py<br/>fetch_follows / fetch_user_posts]
  agent[consuming AI agent]

  cfg --> core
  core -->|spawn per handle| cli
  cli -->|JSON stdout| core
  core -->|AccountResult list| board
  core -->|AccountResult list| mcp
  mcp -->|stable JSON| agent
```

Per-call flow for `fetch_follows`: resolve handles (arg or file) → `load_cookies` → build subprocess env + resolve `twitter` exe once → `fetch_handle` per handle (never raises) → serialize each `AccountResult` → return `{"ok": true, "count": N, "accounts": [...]}`; on setup failure return `{"ok": false, "error": ...}`.

---

## Implementation Units

### U1. Extract the shared X-fetch module

- Goal: Move the fetch/map layer out of `scripts/x_board.py` into `agent_reach/x_fetch.py`, with `x_board.py` re-exporting the moved names. Enrich `Post` with `id` and `handle`.
- Requirements: R3, R4, R11
- Dependencies: none
- Files:
  - Create `agent_reach/x_fetch.py`
  - Modify `scripts/x_board.py` (remove moved bodies; re-import from `agent_reach.x_fetch`; keep render layer + `main`)
  - Create `tests/test_x_fetch.py`
  - Touch (verify, do not rewrite) `tests/test_x_board.py`, `tests/conftest.py`
- Approach: Relocate `XBoardError`, `Post`, `AccountResult`, `load_cookies`, `parse_follow_list`, `resolve_twitter_exe`, `_to_int`, `_short`, `_extract_json`, `_items_from_payload`, `_post_text`, `_is_repost`, `_is_reply`, `filter_original_posts`, `normalize_post`, `extract_display_name`, `fetch_handle`. Add to `Post`: `id: str = ""` and `handle: str = ""` appended after `permalink` (defaults preserve positional construction); populate both in `normalize_post`. Add two new helpers to support U2: `resolve_handles(handles, file)` (return passed handles cleaned/deduped, else `parse_follow_list(file)`) and `fetch_accounts(handles, count, timeout=60)` (does `load_cookies` + env + `resolve_twitter_exe` + loop, returns `list[AccountResult]`, raises `XBoardError` only on the cookie setup failure). Refactor `x_board.main` to call `fetch_accounts`.
- Execution note: Characterization-first — `tests/test_x_board.py` is the existing safety net. Run it before and after the move; it must pass unchanged.
- Patterns to follow: keep the existing docstrings and the `# ── layer ──` section banners; mirror the tolerant-parsing style already in `scripts/x_board.py`.
- Test scenarios:
  - All existing `tests/test_x_board.py` cases pass unchanged after the move (characterization). Covers R11.
  - `agent_reach.x_fetch.filter_original_posts` drops a reply (`in_reply_to_screen_name` set) and a repost (`isRetweet: true`) while keeping originals. Covers R4.
  - `normalize_post` on a camelCase tweet dict sets `id` and `handle`, derives `url` as `https://x.com/<handle>/status/<id>`, and preserves `text`/`likes`/`retweets`. Covers R3.
  - `Post("t","d",1,2,"link")` still constructs positionally (new fields default to `""`).
  - `resolve_handles(["@A","a","# x","b"], file)` returns `["A","b"]` (dedupe case-insensitive, drop comments) without reading the file; `resolve_handles(None, missing_file)` raises `XBoardError`.
- Verification: `pytest tests/test_x_board.py tests/test_x_fetch.py -v` passes; `python scripts/x_board.py --help` still runs.

### U2. Add `fetch_follows` and `fetch_user_posts` MCP tools

- Goal: Expose the two read-only tools from the existing MCP server, returning the stable JSON schema with per-handle and whole-run error handling and a count cap.
- Requirements: R1, R2, R3, R5, R6, R7, R8, R9
- Dependencies: U1
- Files:
  - Modify `agent_reach/integrations/mcp_server.py`
  - Add serialization helpers `post_to_dict` / `account_result_to_dict` in `agent_reach/x_fetch.py`
  - Create `tests/test_mcp_fetch.py`
- Approach: In `list_tools`, add `fetch_follows` (`handles`: optional string array; `count`: integer, default 10) and `fetch_user_posts` (`handle`: required string; `count`: integer, default 10) alongside `get_status`. In `call_tool`, clamp `count` to `[1, 50]`; for `fetch_follows` call `resolve_handles` then `fetch_accounts`, wrapping `XBoardError` into `{"ok": false, "error": ...}`; serialize via `account_result_to_dict` into `{"ok": true, "count": N, "accounts": [...]}`. `fetch_user_posts` returns `{"ok": true, "account": {...}}` or the error object. Return everything as one `TextContent` JSON string. Because tool handlers do blocking subprocess work, run the fetch off the event loop (e.g. `asyncio.to_thread`) so the stdio server stays responsive.
- Patterns to follow: the existing `@server.list_tools()` / `@server.call_tool()` structure and `TextContent(type="text", text=json.dumps(...))` in `agent_reach/integrations/mcp_server.py`; subprocess/env handling from `scripts/x_board.py:main`.
- Test scenarios (mock `subprocess.run` and `shutil.which`/`resolve_twitter_exe`, mirroring `tests/test_twitter_channel.py`):
  - `fetch_follows(handles=["a","b"])` with a mocked success envelope → `ok: true`, two accounts, each post dict has exactly the schema keys (`id, handle, text, created_at, url, likes, retweets`). Covers R1, R3.
  - `fetch_follows()` with no `handles` reads a temp follow-list file (patched default path) and fetches those handles. Covers R1.
  - `fetch_user_posts(handle="a")` → `ok: true` with a single `account`. Covers R2.
  - Reply/repost items in the payload are excluded from returned posts. Covers R4.
  - One handle's subprocess returns non-zero / `{"ok": false}` envelope → that account has `error` set, sibling account still returns posts, overall `ok: true`. Covers R5.
  - No cookies configured (`load_cookies` raises) → `{"ok": false, "error": ...}`, no exception. Covers R6.
  - `handles` omitted and follow-list missing → `{"ok": false, "error": ...}`. Covers R6.
  - `count=999` clamps to 50; `count=0` clamps to 1 (assert the `-n` buffer passed to the subprocess reflects the clamp). Covers R7.
  - Serialized JSON for a successful fetch contains neither the auth_token nor ct0 fixture value. Covers R8.
  - `list_tools()` returns three tools including `get_status` (no regression). Covers R9.
- Verification: `pytest tests/test_mcp_fetch.py -v` passes; running `python -m agent_reach.integrations.mcp_server` with `mcp` installed starts without error.

### U3. Define the `mcp` packaging extra and bump version

- Goal: Make `pip install agent-reach[mcp]` work (it's referenced in the server's error message but no `mcp` extra exists today) and bump the package version for the new feature.
- Requirements: R10
- Dependencies: U2
- Files: Modify `pyproject.toml`, `agent_reach/__init__.py`
- Approach: Add `mcp = ["mcp[cli]>=1.0"]` under `[project.optional-dependencies]` (the `all` extra already bundles it; this adds the standalone extra the code already advertises). Bump `version` `1.4.0 → 1.5.0` in `pyproject.toml` and `__version__` in `agent_reach/__init__.py`. Note: `CLAUDE.md` lists `tests/test_cli.py` as a third version location, but it currently asserts only the `"Agent Reach v"` prefix (no literal version pin) — the two real locations are `pyproject.toml` and `agent_reach/__init__.py`. Add a literal pin only if desired.
- Patterns to follow: existing `[project.optional-dependencies]` entries in `pyproject.toml`.
- Test scenarios:
  - Test expectation: none — packaging/metadata only. Validate manually with `pip install -e .[mcp]` and confirm `agent-reach version` prints `v1.5.0`. Optionally add a `test_version_matches_pyproject` check that `agent_reach.__version__` equals the `pyproject.toml` version.
- Verification: `pip install -e .[mcp]` resolves; `agent-reach version` shows `v1.5.0`; `pytest tests/ -v` stays green.

### U4. Document MCP usage for consuming agents

- Goal: Add a README section explaining how another agent registers the Agent-Reach MCP server and calls the two tools.
- Requirements: R12
- Dependencies: U2, U3
- Files: Modify `README.md`
- Approach: Add a "Use from another agent (MCP)" section after "X Board". Cover prerequisites (`pip install agent-reach[mcp]`, `twitter-cli` installed, cookies configured via `agent-reach configure twitter-cookies`); registration for Claude Code (`claude mcp add agent-reach -- python -m agent_reach.integrations.mcp_server`) and the `config/mcporter.json` `command` form; the two tool signatures with the `handles`/`count` parameters and the follow-list fallback; an example JSON response shape; and a one-line note that responses land in the agent's context so small `count` values are preferred (KTD5). Reuse the existing security framing (cookies local, burner account).
- Patterns to follow: the current X-edition `README.md` section style (status banner, fenced examples, small flag/parameter tables).
- Test scenarios:
  - Test expectation: none — documentation only.
- Verification: README renders; commands match the implemented tool names, parameters, and module path.

---

## Scope Boundaries

- In scope: the two read-only MCP tools, the shared-fetch extraction, the `mcp` extra, version bump, and README docs.
- Out of scope (no behavior change): any database/persistence or write-back, changes to the X Board's user-facing behavior or HTML output, new platforms beyond X, and a separate/standalone MCP server module.

### Deferred to Follow-Up Work

- Incremental / sync-cursor state (a `fetch_new_posts` that remembers `last_seen_id` per handle) — explicitly out for this pass; would be the one legitimately plugin-owned bit of storage if added later.
- Updating the installed agent skill (`agent_reach/skill/SKILL.md`) to mention the MCP tools.
- A `search` MCP tool over `twitter-cli search`.

---

## Risks & Dependencies

- twitter-cli output drift: a field rename upstream would break mapping. Mitigated by the normalize layer and the project-owned schema (KTD3); the existing tolerant parsing already handles camelCase/snake_case.
- MCP response size / context bombs: large `count` or long posts inflate the consumer's context. Mitigated by the `[1, 50]` clamp (KTD5, R7) and the README note to prefer small counts. Bulk export is the wrong job for an MCP tool — noted, not solved here.
- Identity tension (`CLAUDE.md` "not a wrapper"): accepted for this fork (KTD4).
- Runtime prerequisites: the `mcp` package must be installed (server already exits with an install hint if missing) and `twitter` must be resolvable in the server process — `resolve_twitter_exe` checks the interpreter-adjacent binary then PATH.
- Account safety: cookie-driven access carries X ban risk; use a dedicated/burner account (unchanged from the X Board guidance).

---

## Sources / Research

- `scripts/x_board.py` — the fetch/map logic being extracted (fetch layer at `fetch_handle`, mapping at `normalize_post`/`filter_original_posts`, cookie load at `load_cookies`).
- `agent_reach/integrations/mcp_server.py` — the existing low-level `mcp.server.Server` pattern (`list_tools`/`call_tool`, `TextContent`) the new tools extend.
- `agent_reach/config.py` — `Config.get` with uppercase-env fallback; the cookie source of truth.
- `tests/test_x_board.py` + `tests/conftest.py` — the characterization net and the `scripts/`-on-`sys.path` import mechanism that constrains the extraction (KTD2).
- `tests/test_twitter_channel.py` — the `subprocess.run`/`shutil.which` mocking pattern to mirror in `tests/test_mcp_fetch.py`.
