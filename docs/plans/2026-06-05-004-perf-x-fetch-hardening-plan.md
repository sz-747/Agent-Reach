---
title: X Fetch Hardening — Seven Optimizations for the X Content-Fetch Subsystem
status: active
date: 2026-06-05
type: perf / reliability / security
origin: docs/ideation (ce-ideate pass, 2026-06-05) — "make it more structurally less volatile, secure, efficient, and fast"
scope: agent_reach/x_fetch.py, scripts/x_board.py, agent_reach/integrations/mcp_server.py, agent_reach/config.py, agent_reach/doctor.py, agent_reach/cli.py
---

# X Fetch Hardening — Seven Optimizations

## Problem Frame

The X content-fetch subsystem (`agent_reach/x_fetch.py`) is the single code path that turns a
list of handles into normalized original posts by shelling out to the external `twitter-cli`
binary. Two consumers share it: `scripts/x_board.py` (HTML board) and
`agent_reach/integrations/mcp_server.py` (the `fetch_follows` / `fetch_user_posts` MCP tools).

It works today, but a `ce-ideate` pass against five risk axes surfaced four structural
weaknesses that this plan addresses as seven labeled optimizations (U1–U7):

- **A1 — Upstream coupling / backend interface.** The subsystem is hard-wired to one binary
  (`twitter-cli`) calling X's *internal* GraphQL API. A silent change to that binary's JSON
  shape degrades to an empty result with no signal; there is no backend seam, no version pin,
  and no canary.
- **A2 — Credentials / session.** Cookies live in `~/.agent-reach/config.yaml`. On Windows the
  intended `0o600` permission **silently drops to a plain file** (`config.py` `save()` falls back
  to `open()` on `OSError`). There is no OS-keychain option.
- **A3 — Fetch / concurrency.** `fetch_accounts` fetches handles **serially**
  (`x_fetch.py:557-560`), and per-article body fetches add another serial inner loop
  (`x_fetch.py:541-543`). N handles × M articles = a wall-clock cost that scales linearly when
  it could be bounded-parallel. The MCP seam is already async-ready
  (`mcp_server.py` wraps the call in `asyncio.to_thread`).
- **A4 — Caching / redundancy.** Every call re-fetches from scratch and **over-fetches**
  (`buffer = max(count * 2, count + 10)`, `x_fetch.py:498`). There is no TTL cache and no
  delta-fetch (`since_id`) to skip already-seen posts.
- **A5 — Failure / observability.** Per-handle failures are captured well (R5), but there is no
  **pre-flight auth check** — expired cookies produce N identical per-handle failures instead of
  one clear "your session expired" message — and no scheduled canary to detect upstream drift
  before a user hits it.

Each optimization is grounded in a specific, verified code anchor and preserves Agent-Reach's
glue-layer identity: **route and call upstream's public CLI, never modify or reimplement it.**

## Goals

- **Less volatile (A1):** survive upstream `twitter-cli` shape/behavior changes with a loud,
  actionable signal instead of silent empty results; make the backend swappable.
- **More secure (A2):** stop the silent Windows permission-drop on stored cookies; offer an
  OS-keychain backend.
- **More efficient & fast (A3/A4):** bounded-parallel fetch instead of serial; skip redundant
  work via TTL cache and delta-fetch.
- **More observable (A5):** one clear auth pre-flight failure; a canary that catches drift early.

## Scope Boundaries (Non-Goals)

- **NEVER modify upstream source.** All `twitter-cli` interaction stays through its public CLI
  (`user-posts`, `article`, `status`) via subprocess. No internal hacking. (CLAUDE.md rule.)
- **No reimplementation of fetching.** Agent-Reach remains a glue layer — U6's pluggable backend
  is an *interface* over the existing call, not a new scraper. A second backend (e.g. twscrape)
  is explicitly **deferred** — U6 ships the seam + the current `twitter-cli` backend only.
- **No new always-on runtime dependency.** `pydantic` (U2) and `keyring` (U4) ship as **optional
  extras** with dependency-free fallbacks so a default `pip install agent-reach` is unchanged.
- **No database / persistence layer.** U5's cache is a small on-disk JSON cache under
  `~/.agent-reach/`, not a datastore. The MCP tools remain stateless from the consumer's view.
- **No change to the stable Post JSON schema** consumers depend on (the 17-key set in
  `tests/test_mcp_fetch.py::POST_SCHEMA_KEYS`). U2 validates the *upstream* payload, not our
  output schema.
- **Cookie handling rules preserved:** Cookie-Editor export only, burner account, cookies never
  echoed/returned to callers (R8), passed to subprocess via env only.

## Requirements Traceability

| Req | Source | Addressed by |
|-----|--------|--------------|
| Less volatile to upstream change | focus hint; A1 | U2, U6, U7 |
| More secure credential storage | focus hint; A2 | U4 |
| Faster / more efficient fetch | focus hint; A3/A4 | U1, U5 |
| Clear failure on expired session | A5 | U3 |
| Early drift detection | A1/A5 | U7 |
| Preserve glue-layer identity | CLAUDE.md | all units (scope boundaries) |
| All upstream calls via public CLI | CLAUDE.md | U6 (Protocol wraps CLI), all |
| Stable Post schema unchanged | R-schema | U2 (validates input, not output) |

---

## Implementation Units

Each unit is labeled with the risk axis it closes (A1–A5), a confidence/effort estimate carried
from ideation, and its dependencies. Units are independent unless a dependency is named.

---

### U1 — Bounded async fan-out  ·  axis A3 (fetch/concurrency)  ·  conf 92% · effort Medium

**Goal.** Replace the serial handle loop and the serial per-article loop with a single
bounded-parallel wave so a batch of N handles (each with M articles) completes in ~max-latency
time instead of sum-of-latencies, without unbounded subprocess spawning.

**Files.**
- Modify: `agent_reach/x_fetch.py` — `fetch_accounts` (lines 547-560); fold the per-article loop
  (lines 541-543) into the same concurrency wave. Add an async core (`_fetch_handle_async`,
  `_fetch_article_text_async`) using `asyncio.create_subprocess_exec`, keep the existing
  synchronous `fetch_handle` / `fetch_article_text` as thin wrappers so x_board and existing tests
  keep working.
- Modify: `scripts/x_board.py` — replace its serial fetch loop with a call into the new
  concurrent `fetch_accounts` (board should not keep its own serial loop).
- Modify (no API change): `agent_reach/integrations/mcp_server.py` — already calls
  `fetch_accounts` via `await asyncio.to_thread(_run_fetch_follows, ...)`; confirm the new
  internally-async `fetch_accounts` is still invoked through the sync entrypoint so the seam is
  unchanged for callers.
- Test: `tests/test_x_fetch.py` (concurrency + bound), `tests/test_x_board.py` (board still
  renders), `tests/test_mcp_fetch.py` (MCP path unchanged).

**Approach.**
- Add an internal `asyncio` core that fans out handle fetches through an `asyncio.Semaphore`
  (default concurrency ~5, module constant `MAX_FETCH_CONCURRENCY = 5`, overridable). Each handle's
  article body fetches run inside the same bounded pool so total in-flight subprocesses stay
  capped across the whole batch, not per-handle.
- Keep `fetch_accounts(handles, count, timeout=60)` as the **public sync signature** (callers
  unchanged) — it runs the async core via `asyncio.run(...)`. Per-handle error capture (R5) is
  preserved: a failing handle still yields an `AccountResult` with `.error` set, never raising.
- Add a **batch deadline** (e.g. `batch_timeout = timeout + small slack` or an overall wall-clock
  budget) so one hung subprocess can't stall the whole wave; on deadline, outstanding handles get
  an `AccountResult.error = "batch deadline exceeded"`.
- Replace `subprocess.run` with `asyncio.create_subprocess_exec` in the async core; the existing
  `build_subprocess_env` env dict (which carries `CURL_CA_BUNDLE` etc. from the parent shell — see
  the `twitter-cli-ca-bundle` constraint) is passed through unchanged.

**Patterns to follow.**
- Error-capture-never-raise contract already in `fetch_handle` (`x_fetch.py:481-485` docstring;
  lines 505-533). Mirror it exactly in the async core.
- `mcp_server.py`'s `asyncio.to_thread` seam — do not break it; the sync `fetch_accounts` stays
  the call site.
- Env construction via `build_subprocess_env` (must remain `dict(os.environ)`-based so the
  school-network CA bundle still flows through).

**Test scenarios** (`tests/test_x_fetch.py` unless noted):
- *Happy path / parallelism:* monkeypatch the subprocess layer so each fake call sleeps a known
  amount; assert total elapsed for N handles ≈ one slot's time, not N× (proves concurrency).
- *Bound enforced:* instrument concurrent in-flight count; assert it never exceeds
  `MAX_FETCH_CONCURRENCY`.
- *Per-handle failure isolation:* one handle's fake subprocess raises / returns an error envelope;
  assert other handles still return posts and the bad one has `.error` set (R5 preserved).
- *Article fold-in:* a handle with article posts triggers article fetches inside the same wave;
  assert article bodies populate and in-flight bound still holds.
- *Batch deadline:* one fake handle hangs past the deadline; assert it gets a deadline error and
  the rest complete.
- *MCP path unchanged* (`tests/test_mcp_fetch.py`): existing `TestFetchFollowsIntegration` still
  passes with the async core behind the sync entrypoint.
- *Board path* (`tests/test_x_board.py`): board still renders all accounts.

**Verification.** `pytest tests/ -v` green; a live multi-handle fetch (with the CA-bundle env set)
returns the same posts as before but measurably faster for ≥3 handles; concurrency never exceeds
the configured bound.

---

### U2 — Validate upstream payload at the boundary (drift detection)  ·  axis A1  ·  conf 85% · effort Medium

**Goal.** Detect when `twitter-cli`'s JSON shape changes (the silent-volatility failure mode):
a structurally-unexpected payload must produce a loud, captured `AccountResult.error` ("upstream
response shape changed") instead of a silent empty post list.

**Files.**
- Modify: `agent_reach/x_fetch.py` — at the parse boundary (`_items_from_payload`, line 262;
  `normalize_post`, line 369). Add a validation step between "extracted items" and "normalized
  posts." Distinguish *empty-but-valid* (account genuinely has no posts → existing truthful
  message at lines 528-533) from *invalid shape* (drift → new error).
- Modify: `pyproject.toml` — add optional extra `validation = ["pydantic>=2.0"]` and fold into
  `all`. Do **not** add to core `dependencies`.
- Test: `tests/test_x_fetch.py`.

**Approach.**
- Two-tier, dependency-light:
  - **Default (no pydantic):** a dependency-free **shape fingerprint** — assert each item is a dict
    carrying the minimal required keys the normalizer reads (`id`, `text`, author block, metrics
    block, `createdAtISO`/equivalent). If a non-trivial fraction of items fail the fingerprint,
    treat it as drift.
  - **Enhanced (pydantic installed):** a pydantic v2 model of the expected upstream item; a
    `ValidationError` on a populated payload is the drift signal.
- Critical distinction (already half-documented at `x_fetch.py:528-533`): **empty list = valid**
  ("account may be empty, protected, or suspended"), **malformed populated payload = drift error**.
  Validation only fires when there *are* items but they don't match the expected shape.
- On drift: `AccountResult.error = "X data shape changed — twitter-cli output no longer matches the expected schema (run `agent-reach canary`)."` and `logger.warning(...)` with a short payload
  fingerprint (never the raw cookie-bearing env, never full payload — keep it short via `_short`).

**Patterns to follow.**
- `_short` truncation helper (`x_fetch.py:238`) for any logged payload excerpt.
- The error-envelope handling already in `fetch_handle` (lines 511-525) — drift is a sibling of
  "ok: false", routed to the same `AccountResult.error` channel.
- Optional-extra pattern in `pyproject.toml` (`mcp = [...]`, `cookies = [...]`) with a runtime
  `try: import pydantic except ImportError:` guard, mirroring how the codebase already gates
  `browser-cookie3` / `mcp`.

**Test scenarios** (`tests/test_x_fetch.py`):
- *Valid payload passes:* well-formed items normalize as today (no behavior change).
- *Empty payload is NOT drift:* `data: []` → existing truthful empty message, `.error` is the
  "empty/protected/suspended" string, not a drift error.
- *Drift detected (fingerprint path):* populated items missing required keys → `.error` contains
  "shape changed"; pydantic not required for this test.
- *Drift detected (pydantic path):* `importorskip("pydantic")`; a populated-but-wrong payload
  raises `ValidationError` internally and is converted to the drift `.error`.
- *No credential leak:* the drift log/error never contains auth_token/ct0 (assert on the message).

**Verification.** `pytest tests/ -v` green with and without `pydantic` installed; feeding a
deliberately-mangled fixture payload yields a drift error, not `[]`.

---

### U3 — Auth pre-flight check  ·  axis A5/A2  ·  conf 90% · effort Low

**Goal.** Before fanning out, make one `twitter status` call. If the session is unauthenticated
(expired cookies), raise a single clear `XBoardError("cookies expired")` instead of returning N
identical per-handle failures.

**Files.**
- Modify: `agent_reach/x_fetch.py` — `fetch_accounts` (lines 547-560): after `load_cookies()` /
  `build_subprocess_env` / `resolve_twitter_exe`, add one status pre-flight before the fan-out.
  Add a small helper `_preflight_auth(env, twitter_exe, timeout)`.
- Test: `tests/test_x_fetch.py`.

**Approach.**
- Run `[twitter_exe, "status"]` once (short timeout, e.g. 15s) with the same env. Reuse the
  **existing status-parsing logic** from `agent_reach/channels/twitter.py::_check_twitter_cli`
  (lines 37-49): combine stdout+stderr, treat `"ok: true"` as authenticated and
  `"not_authenticated"` as expired/missing session.
- On `not_authenticated`: raise `XBoardError` with the same remediation tone as `load_cookies`
  (point to `agent-reach configure twitter-cookies`, mention burner account / Cookie-Editor).
  This is a whole-run precondition failure → raise (consistent with the XBoardError contract at
  `x_fetch.py:53-58`), not a per-handle error.
- If `status` itself can't run (binary missing already handled by `resolve_twitter_exe`; transient
  status failure) → **do not block** the batch on an inconclusive pre-flight; log a debug note and
  proceed (fail-open so a flaky status call never masks a working fetch). Only a *definitive*
  `not_authenticated` raises.
- Consider extracting the twitter.py status-classification into a tiny shared helper to avoid
  duplicating the parse string in two places (optional; if extracted, keep it in
  `channels/twitter.py` and import it — do not move channel logic into x_fetch).

**Patterns to follow.**
- `channels/twitter.py::_check_twitter_cli` status parsing (lines 37-49) — reuse, don't reinvent.
- `XBoardError` precondition-raises contract (`x_fetch.py:53-58`, `load_cookies` at 85-90).
- `cli.py::_cmd_configure` already runs `twitter status` and checks `"ok: true"` (lines 1089-1097)
  — same signal, mirror it.

**Test scenarios** (`tests/test_x_fetch.py`):
- *Authenticated → proceeds:* fake status returns `ok: true`; fan-out runs normally.
- *Expired → single clear error:* fake status returns `not_authenticated`; `fetch_accounts`
  raises `XBoardError` whose message mentions cookies/expired and `configure`; assert the fan-out
  (handle fetches) was **never attempted** (counter stays 0, mirroring
  `test_mcp_fetch.py::test_empty_follow_file_errors`).
- *Inconclusive status fails open:* fake status raises / times out; assert the batch still
  proceeds to fetch (no spurious raise).
- *MCP surfaces it cleanly* (`tests/test_mcp_fetch.py`): an `XBoardError` from pre-flight becomes
  `{"ok": false, "error": "...cookies..."}` via the existing handling
  (`test_no_cookies_errors` pattern).

**Verification.** `pytest tests/ -v` green; with deliberately-bad cookies a live `fetch_follows`
returns one cookies-expired error, not N per-handle failures.

---

### U4 — keyring credential storage in Config  ·  axis A2 (credentials)  ·  conf 80% · effort Low-Medium

**Goal.** Fix the silent Windows permission-drop on stored cookies by offering an OS-keychain
(Windows Credential Locker / macOS Keychain / Secret Service) backend, with the YAML file as a
transparent fallback. `load_cookies` / `Config.get` callers need zero changes.

**Files.**
- Modify: `agent_reach/config.py` — `Config.save()` (lines 48-66, the `OSError`→plain-`open`
  perms-drop) and `Config.get()` (line 68). Route a defined set of **secret keys**
  (`twitter_auth_token`, `twitter_ct0`, and other credential keys) through keyring when available;
  keep non-secret config (proxy, tokens the user is fine having in YAML) in YAML as today.
- Modify: `pyproject.toml` — add optional extra `keyring = ["keyring>=24"]`, fold into `all`.
- Test: `tests/test_config.py`.

**Approach.**
- Add a small secret-accessor layer in `Config`:
  - `set(key, value)`: if `key` is a known secret AND `keyring` importable → `keyring.set_password(SERVICE, key, value)`; else fall back to YAML (current behavior).
  - `get(key)`: check `self.data` (YAML), then keyring (if available), then `os.environ` uppercase
    fallback (preserve the existing env-var precedence behavior at `config.py:68`+).
  - Define `SERVICE = "agent-reach"` and a `SECRET_KEYS` set so the routing is explicit.
- **Migration:** on `get` of a secret found only in YAML when keyring is available, optionally
  migrate it into keyring and scrub it from YAML on next `save` (gated, opt-in; do not surprise-
  delete on read). At minimum, document the migration path; keep it non-destructive by default.
- The Windows perms-drop fallback (`config.py:62-66`) stays for *non-secret* YAML, but secrets no
  longer rely on filesystem perms at all when keyring is present — closing A2's core hole.
- `load_cookies` (`x_fetch.py:64-91`) calls `config.get("twitter_auth_token")` /
  `config.get("twitter_ct0")` — **unchanged**; it transparently benefits.
- Benefits both Twitter and XHS credentials (shared `Config`).

**Patterns to follow.**
- Existing `Config.get` precedence (YAML → env). Insert keyring between them without breaking env
  fallback (tests and the `twitter-cli-ca-bundle` flow rely on env passthrough).
- Optional-import guard pattern (`try: import keyring except ImportError:`), same as `mcp` /
  `browser-cookie3` gating.
- `FEATURE_REQUIREMENTS["twitter_xreach"] = ["twitter_auth_token", "twitter_ct0"]` — keep doctor's
  view of "configured" working whether the secret is in keyring or YAML (doctor must check both).

**Test scenarios** (`tests/test_config.py`):
- *keyring absent → YAML fallback:* monkeypatch import to fail; `set`/`get` round-trip via YAML
  exactly as today (no regression).
- *keyring present → secrets routed to keyring:* fake keyring backend; assert
  `set("twitter_auth_token", ...)` writes to keyring and **not** to `config.yaml` on disk; `get`
  reads it back.
- *env-var fallback preserved:* with neither YAML nor keyring set, `TWITTER_AUTH_TOKEN` env still
  resolves via `get` (protects the school-network/CI flow).
- *non-secret keys stay in YAML:* `set("bilibili_proxy", ...)` still lands in YAML regardless of
  keyring.
- *no secret written world-readable:* with keyring active, assert `config.yaml` contains no
  auth_token/ct0 string.

**Verification.** `pytest tests/ -v` green with and without `keyring`; on Windows with keyring
installed, cookies are stored in Credential Locker and `config.yaml` no longer contains them;
`agent-reach doctor` still reports Twitter as configured.

---

### U5 — TTL cache + since_id delta-fetch  ·  axis A4 (caching/redundancy)  ·  conf 78% · effort Medium

**Goal.** Stop redundant re-fetching: cache serialized results briefly, and (where the CLI
supports it) fetch only posts newer than the last seen id. Removes the blanket over-fetch.

**Files.**
- Create: `agent_reach/x_cache.py` — a small on-disk JSON cache under `~/.agent-reach/x-cache/`
  (or a single `x-cache.json`), keyed by `(handle, count)`, storing serialized `AccountResult`
  plus a fetch timestamp and the newest-seen `Post.id` high-water mark per handle.
- Modify: `agent_reach/x_fetch.py` — `fetch_handle` (lines 474-544): consult cache before
  fetching; persist after. Replace/condition the blanket over-fetch
  (`buffer = max(count*2, count+10)`, line 498) so it only over-fetches on a cold/expired entry.
- Modify (optional): `agent_reach/cli.py` — a tiny `agent-reach cache --clear` affordance (or fold
  into existing `uninstall`/config cleanup) so users can flush. Cache dir already removed by
  `uninstall` since it lives under `~/.agent-reach/` (lines 1340-1352).
- Test: `tests/test_x_cache.py` (new), `tests/test_x_fetch.py`.

**Approach.**
- **TTL cache:** default short TTL (e.g. 5 min, module constant `X_CACHE_TTL_SECONDS`). On a fresh
  hit within TTL for the same `(handle, count)`, return the cached serialized result without
  shelling out. TTL = 0 / env override disables caching (needed for tests and live debugging).
- **Delta-fetch (`since_id`), GATED:** persist the newest `Post.id` per handle. **Before relying on
  it, verify `twitter-cli user-posts` actually supports a `--since-id` / equivalent flag** (run
  `twitter user-posts --help`). If supported, pass it to fetch only newer posts and merge with
  cached older ones up to `count`. **If not supported, ship the TTL cache only** and leave delta
  as a documented follow-up — do not fake `since_id` client-side beyond what's correct.
- **Correctness guards:** cache stores our *serialized* schema (so a schema change invalidates via
  a `schema_version` stamp in the cache file); never cache error results as if successful; never
  cache across different cookie identities (key or namespace by a non-secret hash of the account,
  or simply scope the cache file to the single configured account — burner model means one account).
- Cache must never store cookies or env (R8). Only serialized public Post data + timestamps + ids.

**Patterns to follow.**
- Serialization already exists: `post_to_dict` (line 579), `account_result_to_dict` — reuse for
  cache (de)serialization so cache format == wire format.
- `~/.agent-reach/` convention (`DEFAULT_FOLLOW_FILE` at `x_fetch.py:42`; config dir in
  `config.py`). Write with restrictive perms where possible (mirror `config.py::save`).
- Over-fetch rationale comment (`x_fetch.py:497`) — preserve correctness of client-side
  original-post filtering when narrowing the buffer.

**Test scenarios** (`tests/test_x_cache.py`, `tests/test_x_fetch.py`):
- *Cold miss fetches + populates:* first call shells out and writes a cache entry.
- *Warm hit skips subprocess:* second call within TTL returns cached result; assert the subprocess
  layer was **not** invoked.
- *TTL expiry refetches:* advance a injectable clock past TTL; assert a new fetch occurs.
- *Errors not cached as success:* a fetch returning `.error` does not produce a warm hit that
  hides a now-recovered account.
- *Schema-version invalidation:* a cache file with an old `schema_version` is ignored.
- *Delta-fetch (only if flag supported):* `importorskip`-style guard or capability check; assert
  `--since-id` passed with the stored high-water mark and results merged to `count`.
- *Cache disabled via env/TTL=0:* always fetches (protects live debugging + other tests).
- *No secrets in cache file:* assert the on-disk cache contains no auth_token/ct0.

**Verification.** `pytest tests/ -v` green; repeated `fetch_user_posts` within TTL makes zero
subprocess calls; `twitter user-posts --help` checked and delta-fetch shipped only if supported
(otherwise documented as deferred in the unit's closing note).

---

### U6 — Pluggable backend Protocol  ·  axis A1 (upstream coupling)  ·  conf 72% · effort High

**Goal.** Put the fetch behind a typed `XFetchBackend` Protocol so the `twitter-cli` dependency
becomes one swappable implementation. This is the strategic keystone for "less volatile" — a
future backend (e.g. twscrape, a managed provider) can drop in without touching consumers. **Ships
the seam + the existing `twitter-cli` backend only; no second backend in this plan.**

**Files.**
- Modify: `agent_reach/x_fetch.py` — extract `fetch_handle` / `fetch_article_text` bodies behind a
  `class XFetchBackend(Protocol)` with methods `fetch_handle(...) -> AccountResult` and
  `fetch_article_text(...) -> str`. Provide `class TwitterCliBackend` implementing it from the
  current code. `fetch_accounts` selects a backend (default = `TwitterCliBackend`).
- Modify: `agent_reach/config.py` — optional `x_backend` config key (default `"twitter_cli"`) so
  the backend is config-selectable.
- Test: `tests/test_x_fetch.py` (Protocol conformance + selection).

**Approach.**
- Define the Protocol (PEP 544, `typing.Protocol`) covering exactly what consumers need —
  `fetch_handle` and `fetch_article_text`, both honoring the never-raise / `AccountResult.error`
  contract. The async core from U1 lives inside `TwitterCliBackend`.
- `fetch_accounts` resolves the backend once (config → default), then drives the U1 concurrency
  wave against `backend.fetch_handle`. Auth pre-flight (U3) becomes a backend capability
  (`backend.preflight()` optional method) — `TwitterCliBackend` implements it via `twitter status`;
  backends without a status concept can no-op.
- **Anti-corruption boundary:** the Protocol returns *our* `AccountResult` / `Post` types, never
  upstream-shaped data — U2's validation sits at the `TwitterCliBackend` boundary, so any backend
  must hand back already-validated domain objects. This is what makes the seam actually decouple us.
- Keep public `fetch_handle` / `fetch_accounts` functions as backward-compatible facades over the
  default backend so existing imports (`mcp_server.py` imports `fetch_accounts`, `fetch_handle`,
  etc.) and all current tests keep working unchanged.

**Patterns to follow.**
- The module already concentrates the call in `fetch_handle` / `fetch_article_text` — extraction is
  mechanical. Preserve every docstring contract (R5 never-raise, R8 no-credential-return).
- `mcp_server.py`'s import list (`DEFAULT_FETCH_COUNT, fetch_accounts, ...`) — keep these names
  exported so the seam is invisible to consumers.
- Optional-config pattern in `config.py` for `x_backend`.

**Test scenarios** (`tests/test_x_fetch.py`):
- *Default backend selected:* no config → `TwitterCliBackend`; behavior identical to pre-refactor
  (all existing x_fetch/mcp/board tests still pass — this is the primary safety net).
- *Protocol conformance:* a tiny fake backend implementing the Protocol is accepted by
  `fetch_accounts`; assert its `fetch_handle` is called and results flow through unchanged.
- *Backend selection via config:* set `x_backend` to the fake; assert it's used.
- *Contract preserved:* fake backend raising internally is still surfaced as `AccountResult.error`
  (the facade enforces never-raise even if a backend misbehaves).
- *Validated domain objects only:* assert `fetch_accounts` returns `AccountResult`/`Post`, never a
  raw upstream dict (anti-corruption boundary holds).

**Verification.** `pytest tests/ -v` green with **zero** changes to consumer call sites; a
one-line config switch routes to an alternate (test) backend; the default path is byte-for-byte
behavior-equivalent to today.

---

### U7 — Pin twitter-cli + doctor canary  ·  axis A1/A5  ·  conf 82% · effort Low-Medium

**Goal.** Catch upstream drift *before* a user hits it: pin a known-good `twitter-cli` version,
have `doctor` report the installed version, and add an `agent-reach canary` command that fetches a
known-busy handle through U2's validator and reports drift loudly.

**Files.**
- Modify: `agent_reach/cli.py` — register a new `canary` subparser (mirror the existing
  `sub.add_parser("doctor")` / `watch` pattern at lines 88-117) and add `_cmd_canary()` to the
  dispatch chain (lines 132-149).
- Modify: `agent_reach/doctor.py` — add a `twitter --version` check to the Twitter channel
  diagnostics (`check_all`), reporting installed vs pinned/known-good version; warn (not fail) on
  mismatch.
- Modify: `pyproject.toml` and/or `agent_reach/cli.py::_install_twitter_deps` (lines 654-674) —
  record the pinned/known-good `twitter-cli` version (a documented constant the installer targets
  and doctor compares against). Do **not** hard-fail on drift — Agent-Reach doesn't own the binary;
  pinning is advisory + observable.
- Test: `tests/test_doctor.py`, `tests/test_cli.py` (canary command parsing).

**Approach.**
- **Pin (advisory):** define `KNOWN_GOOD_TWITTER_CLI = "<version>"` (determined at implementation
  time via `twitter --version`). The installer (`_install_twitter_deps`) targets it; doctor
  compares the installed version and emits a `warn` status on mismatch with a hint. Never block —
  this respects "we route, we don't own upstream."
- **Doctor version line:** run `[twitter, "--version"]` (short timeout), parse, show in the report.
  Reuse doctor's existing per-channel status shape (`ok`/`warn`/`off`) and `format_report`.
- **`agent-reach canary`:** fetch a single, reliably-active public handle (configurable; a sensible
  default) at small `count` through the real fetch chain *with U2 validation on*. Outcomes:
  - posts returned + validate → `✅ canary ok (N posts)`,
  - empty but valid → `⚠️ canary returned no posts (account/cookies?)`,
  - drift error from U2 → `❌ upstream shape changed` with the captured fingerprint + remediation.
  Exit codes mirror the board's 0/1/2 convention so it's scriptable / cron-able.
- Canary is the *manual/scheduled* counterpart to U2's *inline* detection — same validator, run
  proactively. (A cron/scheduled invocation is left to the user; the command is the building block.)

**Patterns to follow.**
- Subparser registration + dispatch in `cli.py` (lines 56-149) — copy the `doctor`/`watch` shape
  exactly, including `_configure_logging`.
- `doctor.py::check_all` per-channel result dict (`status`/`name`/`message`) and `format_report`.
- `cli.py::_cmd_watch` (lines 1678-1740) as the model for a terse, scriptable status command with
  meaningful output only on problems.
- Version-consistency rule (CLAUDE.md): this unit adds a *third-party* version constant, distinct
  from Agent-Reach's own version (which must still match across `pyproject.toml`,
  `agent_reach/__init__.py`, `tests/test_cli.py`).

**Test scenarios** (`tests/test_doctor.py`, `tests/test_cli.py`):
- *Doctor reports version:* fake `twitter --version`; assert the report includes it.
- *Version mismatch → warn, not fail:* faked installed ≠ known-good; assert `warn` status, channel
  still usable.
- *Canary ok:* monkeypatch fetch chain to return valid posts; `_cmd_canary` exits 0 with success
  text.
- *Canary drift:* fetch chain returns U2 drift error; `_cmd_canary` exits non-zero (2) with
  "shape changed" + remediation.
- *Canary empty-but-valid:* exits with the distinct "no posts" warning (1), not a drift error.
- *CLI parsing:* `agent-reach canary` is a recognized subcommand (`tests/test_cli.py`).

**Verification.** `pytest tests/ -v` green; `agent-reach doctor` shows the twitter-cli version;
`agent-reach canary` returns ok against a live busy handle and returns a loud drift error against a
mangled fixture; the Agent-Reach version still matches in all three required places.

---

## Sequencing & Dependencies

```
Phase 1 (highest value-to-effort, independent — ship first):
  U3  Auth pre-flight        [A5, Low]      ── independent
  U1  Bounded async fan-out  [A3, Medium]   ── independent (touches fetch_accounts; do before U6)

Phase 2 (volatility + security — independent of each other):
  U2  Payload validation     [A1, Medium]   ── independent; consumed by U6 & U7
  U4  keyring storage        [A2, Low-Med]  ── independent (config.py only)

Phase 3 (efficiency):
  U5  TTL cache + since_id    [A4, Medium]   ── builds on U1's fetch path; uses existing serializers

Phase 4 (strategic keystone — last; absorbs U1/U2/U3):
  U6  Pluggable backend       [A1, High]     ── depends on U1 (async core moves into backend),
                                                U2 (validation = backend boundary),
                                                U3 (preflight = backend capability)

Cross-cutting (do alongside U2, finalize after U6):
  U7  Pin + doctor + canary   [A1/A5, Low-Med] ── depends on U2 (canary reuses the validator)
```

**Dependency summary.**
- **U1, U2, U3, U4 are mutually independent** — can be done in any order / parallelized (different
  primary files: U4 is `config.py`; U1/U3 are `fetch_accounts`; U2 is the parse boundary).
  *Caveat:* U1 and U3 both edit `fetch_accounts` (`x_fetch.py:547-560`) — sequence them (U3 then
  U1, or U1 then U3) or do in one branch; not a clean parallel pair.
- **U5 depends on U1** (caches around the new fetch path) — do after U1.
- **U6 depends on U1 + U2 + U3** — it relocates the async core (U1) into `TwitterCliBackend`, makes
  U2 the backend boundary, and U3 a backend capability. Do U6 **last** so it absorbs settled code
  rather than chasing moving targets.
- **U7 depends on U2** (canary reuses the drift validator). Doctor/version parts of U7 are
  independent and can land early; the `canary` command lands after U2.

**Recommended first PR:** U3 + U1 together (one branch, `feat/x-fetch-concurrency-preflight`) —
highest immediate value (clear auth errors + faster fetch), both in `fetch_accounts`, smallest blast
radius. Then U2, U4 in parallel; U7 after U2; U5 after U1; U6 last.

## Risks & Mitigations

| Risk | Unit | Mitigation |
|------|------|-----------|
| Async refactor breaks the never-raise (R5) contract | U1 | Keep sync `fetch_accounts` signature; mirror existing per-handle error capture; dedicated isolation test |
| New always-on dependency creeps in | U2, U4 | `pydantic`/`keyring` as **optional extras** with dependency-free fallbacks; tests run both with and without |
| Validation false-positives on legitimately-empty accounts | U2 | Explicit empty-vs-malformed distinction; empty list is valid, only populated-but-wrong is drift |
| Pre-flight masks a working fetch when `status` is flaky | U3 | Fail-open: only a definitive `not_authenticated` raises; inconclusive status proceeds |
| keyring unavailable / locked on some machines | U4 | YAML + env fallback preserved; non-destructive migration |
| `twitter-cli` lacks `--since-id` | U5 | Capability-checked; ship TTL cache only if unsupported, document delta as deferred |
| Stale cache serves outdated posts | U5 | Short TTL, `schema_version` invalidation, env/TTL=0 disable, never cache errors-as-success |
| Backend extraction subtly changes behavior | U6 | Default backend must be byte-for-byte equivalent; full existing suite is the safety net; facades keep import names |
| Pinning fights upstream updates / breaks installs | U7 | Advisory only — warn, never block; Agent-Reach doesn't own the binary |
| Secret leaks into logs/cache/canary output | U2,U5,U7 | R8 enforced by tests: assert no auth_token/ct0 in any error, log, cache file, or canary output |
| Agent-Reach drifts from "installer/doctor, not a wrapper" identity | all | Scope boundaries: route & call only; U6 is an interface over the existing CLI call, not a new scraper |

## Cross-Cutting Verification (every unit)

- `pytest tests/ -v` — all tests pass (CLAUDE.md hard rule before any commit).
- `ruff check .` — clean (line-length 100, E/F/I).
- Optional extras tested **both installed and absent** (U2 pydantic, U4 keyring).
- No credential ever appears in output, logs, cache, or canary text (R8) — assert in tests.
- Live smoke (with `CURL_CA_BUNDLE`/`SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE` exported per the
  school-network constraint) confirms real fetch still works.
- Each unit on its own branch → PR (Flow A direct-push to x-crawl/main is acceptable for this
  personal X-edition fork; never push to upstream Panniantong main directly).
- Agent-Reach's own version stays matched across `pyproject.toml`, `agent_reach/__init__.py`,
  `tests/test_cli.py` (U7 adds a *separate* third-party version constant — do not conflate).

## Deferred to Implementation

- **U5 `since_id`:** confirmed only at implementation time via `twitter user-posts --help`. If the
  flag is absent, ship TTL cache and document delta-fetch as a follow-up.
- **U6 second backend (twscrape / managed provider):** explicitly out of scope here — this plan
  ships only the seam + `TwitterCliBackend`. A real second backend is a future plan.
- **U7 scheduled canary:** the `agent-reach canary` *command* ships here; wiring it to a cron /
  scheduled task is left to the user/operator.
- **U3 status-helper extraction:** whether to extract `_check_twitter_cli`'s parse into a shared
  helper vs. duplicate the small check — decide during implementation based on churn.
- **Exact concurrency bound (U1), TTL (U5), default canary handle (U7):** sensible defaults named
  above; tune at implementation time.
