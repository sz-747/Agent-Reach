---
title: "feat: Add twscrape backend + backend-agnostic cache to X fetch"
status: completed
date: 2026-06-06
type: feat
origin: docs/ideation/2026-06-06-x-fetch-vendoring-explainer.html
---

# feat: Add twscrape backend + backend-agnostic cache to X fetch

## Summary

This plan implements the "shippable cluster" from the X-fetch ideation: give Agent-Reach a real
*second* X fetch source behind the `XFetchBackend` Protocol seam (U6) instead of being welded to the
`twitter-cli` subprocess, and put a backend-agnostic cache in front of the seam so repeat reads never
hit X at all.

Concretely it adds an opt-in `twscrape` backend (in-process, async-in-threadpool, cookie-seeded),
fences it as an optional `native-x` extra so the default `pip install` stays a pure glue layer, and
inserts a TTL + request-coalescing cache at the shared `fetch_accounts` entry point. The vendoring of
X's internal-GraphQL "defs" and the self-healing drift engine (ideation findings #1 and #2) are
explicitly **out of scope** here and deferred to follow-up work.

---

## Problem Frame

Today the entire X read path shells out to one external binary, `twitter-cli`, via `subprocess`
(`agent_reach/x_fetch.py`). The U6 work already built the seam to hold alternatives —
`XFetchBackend` (Protocol), `TwitterCliBackend`, `_BACKENDS`, `get_backend`, config `x_backend` /
`DEFAULT_X_BACKEND` — and its own docstring names "a real twscrape / managed-provider backend" as the
intended next plug-in. But no second backend exists, so the seam's "swappable" promise is currently
aspirational, and every consumer is one `twitter-cli` outage away from going dark.

Two concrete gaps:

1. **No alternative source.** If `twitter-cli` breaks or is unavailable, there is no other way to fetch.
   `twscrape` (maintained, same `auth_token`+`ct0` cookie model, pure-Python) is the natural drop-in
   the seam was designed for — but it is **fully async** and stores account state in SQLite, so the
   integration shape is non-trivial against a synchronous `ThreadPoolExecutor` host.
2. **No caching.** The two consumers (`scripts/x_board.py`, `agent_reach/integrations/mcp_server.py`)
   each fetch independently; nothing is reused. Every read is a live, credentialed hit on X — slower
   than necessary and adding avoidable ban-risk exposure on the burner account.

This plan closes both gaps while preserving the two load-bearing invariants of the module: **R5**
(per-handle failures are captured on `AccountResult.error`, never raised) and **R8** (credentials
travel in, never out in returned domain objects).

---

## Requirements

Backend (findings #3, #4, #5):

- R1. A `twscrape`-backed implementation of `XFetchBackend` is selectable via config `x_backend = "twscrape"` (or `X_BACKEND` env var), returning the project's own `AccountResult` / `Post` domain objects — never `twscrape`-shaped objects.
- R2. The twscrape backend honors R5: every per-handle failure (no usable account, rate-limit exhaustion, unknown user, timeout) is captured on `AccountResult.error`, never raised out of `fetch_handle`.
- R3. The twscrape backend honors R8: cookies are seeded into twscrape out-of-band and never appear in returned `Post` / `AccountResult` objects.
- R4. The "one hung handle can't stall the batch" guarantee survives the move from subprocess to in-process: a hung twscrape call resolves to a per-handle timeout error within the per-handle `timeout`, without leaking past the batch deadline (finding #4).
- R5. `twscrape` is an **opt-in** dependency: the default `pip install` does not require it, the default backend stays `twitter_cli`, and selecting the twscrape backend without the extra installed produces one clear remediation message — not an opaque `ImportError` (finding #5).

Cache (finding #6):

- R6. A backend-agnostic cache sits in front of the fetch seam: identical `(backend, handle, count)` reads within a TTL window are served without re-fetching, regardless of which backend is active.
- R7. Concurrent in-flight requests for the same handle are coalesced into a single underlying fetch (request collapsing), so a fan-out and a board render firing together don't double-fetch.
- R8. Only successful results are cached; per-handle errors are not cached (a transient failure must not pin a handle to an error for the whole TTL). Cached objects are credential-free (R8 of the module holds by construction).
- R9. Caching is configurable and safely disablable (`x_cache_ttl = 0` disables it) without code changes.

---

## Key Technical Decisions

- KTD1 — Run twscrape's async API inside the existing threadpool, do not convert `x_fetch` to async.
  Each `ThreadPoolExecutor` worker wraps its twscrape calls in a single `asyncio.run(...)`. This keeps
  the synchronous `XFetchBackend` seam, `fetch_accounts`, and both consumers byte-for-byte unchanged —
  the only swap is "subprocess per handle" → "asyncio.run per handle." (twscrape exposes no sync
  wrapper; see origin research.)

- KTD2 — Replace subprocess crash-isolation with cooperative async timeout + the existing batch
  deadline (finding #4). Worker threads cannot be force-killed, so the backend wraps each fetch in
  `asyncio.wait_for(..., timeout)` and configures an httpx client timeout. A hung call therefore
  raises `TimeoutError` (mapped to a per-handle error) *before* the batch deadline backstop in
  `_fetch_accounts_concurrent` fires. Pure-Python httpx (no native extension that can segfault) makes
  this materially lower-risk than the deferred vendoring path would have been.

- KTD3 — Seed the twscrape account from cookies, no login. Use `pool.add_account(..., cookies="auth_token=…; ct0=…")`
  with `raise_when_no_account=True`, reusing `load_cookies`. Seed **once** at backend
  construction, not per handle. Account state lives in a dedicated SQLite file under
  `~/.agent-reach/` (configurable), keeping the git clone clean and matching the existing
  `~/.agent-reach/` convention. `raise_when_no_account=True` lets us distinguish "rate-limited/banned
  out" (error) from "user genuinely has 0 originals" (empty-but-ok).

- KTD4 — Map `twscrape.Tweet` → `Post` with a dedicated typed mapper; do **not** run the U2 drift
  fingerprint on twscrape output. The drift check exists to guard `twitter-cli`'s *untyped* JSON; a
  populated payload that no longer looks like tweets is meaningless for `twscrape`, which returns a
  typed model. Originals-only filter = drop tweets where `inReplyToTweetId` or `retweetedTweet` is set
  (mirrors `filter_original_posts`' intent). Long-form body arrives in `rawContent` via twscrape's
  note_tweet fallback, so a separate article call is not required for the twscrape path.

- KTD5 — Cache at the `fetch_accounts` boundary, keyed `(backend_name, handle, count)`, with a TTL and
  an in-flight coalescing map guarded by a lock. Cache only successes. This is the single shared entry
  point both consumers already call, so one insertion point covers both and stays backend-agnostic —
  the cache survives any future twitter-cli → twscrape → managed-provider swap untouched.

- KTD6 — The opt-in fence (finding #5) is three things, not new machinery: the optional `native-x`
  extra (packaging), the default backend staying `twitter_cli` (already true in `config.DEFAULT_X_BACKEND`),
  and a lazy `twscrape` import that raises `XBoardError` with a `pip install agent-reach[native-x]`
  hint when the backend is selected but absent. Default install remains pure glue.

---

## High-Level Technical Design

The cache and backend selection wrap the existing fan-out; the async boundary is contained inside the
twscrape backend's `fetch_handle`.

```mermaid
flowchart TB
  C["Consumers<br/>x_board.py / mcp_server.py"] --> FA["fetch_accounts()"]
  FA --> RB["resolve backend<br/>get_backend(): twitter_cli | twscrape"]
  FA --> CK{"cache layer<br/>(backend, handle, count)"}
  CK -->|hit, within TTL| HIT["return cached AccountResult"]
  CK -->|miss| CO{"in-flight?<br/>coalesce map"}
  CO -->|already fetching| WAIT["await the shared result"]
  CO -->|first| FO["_fetch_accounts_concurrent<br/>ThreadPoolExecutor (cap 5)"]
  FO --> B1["TwitterCliBackend<br/>subprocess per handle"]
  FO --> B2["TwscrapeBackend.fetch_handle<br/>asyncio.run + wait_for(timeout)"]
  B2 --> MAP["Tweet to Post mapper<br/>originals-only filter"]
  B1 --> R["AccountResult / Post<br/>(credential-free)"]
  MAP --> R
  R -->|success only| STORE["store in cache"]
  STORE --> C
```

---

## Output Structure

New files land alongside the existing X-fetch code:

```text
agent_reach/
  x_fetch.py              # modified: cache insertion in fetch_accounts; register twscrape backend
  x_cache.py              # new: backend-agnostic TTL + coalescing cache
  x_backends/
    __init__.py           # new
    twscrape_backend.py   # new: TwscrapeBackend (async-in-threadpool, cookie seed, Tweet→Post)
tests/
  test_x_twscrape_backend.py   # new
  test_x_cache.py              # new
```

The per-unit `**Files:**` sections remain authoritative; the implementer may adjust layout if a
cleaner split emerges (e.g. keeping the mapper in its own module).

---

## Implementation Units

### U1. Declare the optional `native-x` extra

**Goal:** Make `twscrape` an opt-in dependency so the default install stays pure glue (R5 / KTD6).

**Requirements:** R5

**Dependencies:** none

**Files:**
- `pyproject.toml` (modify)

**Approach:** Add `native-x = ["twscrape>=0.18"]` under `[project.optional-dependencies]`, and append
`twscrape>=0.18` to the existing `all` extra. Mirror the exact shape of the existing `validation` /
`mcp` extras. No core dependency changes — `twscrape` must not appear in `dependencies`.

**Patterns to follow:** The existing optional extras block in `pyproject.toml` (`browser`, `cookies`,
`mcp`, `validation`, `all`) and the pydantic-as-`[validation]`-extra precedent already used in
`x_fetch.py` (the lazy-import-or-fingerprint pattern).

**Test scenarios:** Test expectation: none — packaging metadata only. Verified by U2's
selected-but-absent error test and by a clean `pip install -e .[native-x]` resolving `twscrape`.

**Verification:** `pip install -e .[native-x]` installs `twscrape`; `pip install -e .` does not.

---

### U2. Add `TwscrapeBackend` behind `XFetchBackend`

**Goal:** A selectable, in-process twscrape backend that returns project domain objects and honors R5
/ R8 / the isolation guarantee (findings #3, #4; supports #5).

**Requirements:** R1, R2, R3, R4, R5

**Dependencies:** U1

**Files:**
- `agent_reach/x_backends/__init__.py` (create)
- `agent_reach/x_backends/twscrape_backend.py` (create)
- `agent_reach/x_fetch.py` (modify — register the backend in `_BACKENDS`)
- `tests/test_x_twscrape_backend.py` (create)

**Approach:**
- Implement a `TwscrapeBackend` class satisfying the `XFetchBackend` Protocol (`fetch_handle`,
  `fetch_article_text`, `preflight`), with `name = "twscrape"`.
- Lazy-import `twscrape` at construction; on `ImportError` raise `XBoardError` naming
  `pip install agent-reach[native-x]` (KTD6). Register the backend in `x_fetch._BACKENDS` keyed by
  `"twscrape"`.
- `fetch_handle` runs `asyncio.run(_fetch())` (KTD1). Inside, build/reuse an `API(db_path, raise_when_no_account=True)`,
  resolve the user via `user_by_login`, then `async for` over `user_tweets(user.id, limit=buffer)`,
  filtering originals (drop `inReplyToTweetId` / `retweetedTweet`, KTD4) and mapping each `Tweet` →
  `Post`. Wrap the whole coroutine in `asyncio.wait_for(..., timeout)` (KTD2/R4).
- Seed the account from `load_cookies` once at construction via `pool.add_account(..., cookies=...)`;
  SQLite path defaults under `~/.agent-reach/twscrape.db` (KTD3). Cookies never enter returned objects (R3/R8).
- `preflight`: a light check that an account is usable; **fail-open** on ambiguity exactly like
  `_preflight_auth` (a definitive "no usable account" may raise `XBoardError`; anything else returns).
- `fetch_article_text`: return the already-captured `rawContent` body (no separate call needed), or `""`.
- Map twscrape failures to per-handle errors (R2): the `raise_when_no_account` raise →
  `"twitter: no usable account (rate-limited or auth-failed)"`; unknown user → not-found message;
  `asyncio.TimeoutError` → `f"Timed out after {timeout}s."`. Never raise out of `fetch_handle`.

**Execution note:** Implement the Tweet→Post mapper and the originals filter test-first — they are pure
functions with a precise expected shape, ideal for locking down before the async plumbing.

**Patterns to follow:** `TwitterCliBackend` (the adapter shape, `name` attr, `_BACKENDS` registration,
`get_backend` resolution); `normalize_post` / `filter_original_posts` (target `Post` shape and
originals semantics); `_preflight_auth` (fail-open discipline); `load_cookies` /
`build_subprocess_env` (cookie sourcing, R8).

**Test scenarios** (mock the `twscrape.API` — do not hit the network):
- Maps a fake `Tweet` to a `Post`: `rawContent`→`text`, `likeCount`→`likes`, `retweetCount`→`retweets`,
  `replyCount`/`quoteCount`/`viewCount`/`bookmarkedCount` and `lang`, `id`, permalink, `handle` all populated.
- Originals filter: a batch containing a reply (`inReplyToTweetId` set) and a retweet (`retweetedTweet`
  set) yields only the original tweets.
- Cookie seed: `add_account` is called once with the cookies from a monkeypatched `load_cookies`, and
  no cookie value appears anywhere in the returned `AccountResult`/`Post` (R3/R8).
- No usable account → `AccountResult.error` is set with the rate-limited/auth message, not raised (R2).
- Unknown / suspended user → captured as a per-handle error, not raised.
- Hung fetch: a fake `user_tweets` that sleeps past `timeout` yields an `AccountResult` with a timeout
  error within ~`timeout`, and `fetch_handle` returns rather than hanging (R4).
- Selected-but-absent: constructing/resolving the backend when `twscrape` import fails raises
  `XBoardError` whose message contains `agent-reach[native-x]` (R5).
- `get_backend("twscrape")` returns a `TwscrapeBackend` instance; it satisfies `isinstance(b, XFetchBackend)`.

**Verification:** With the extra installed and `x_backend = "twscrape"`, `fetch_accounts(["someuser"], 5)`
returns original-post `Post`s through the twscrape path; with the extra absent, selecting it produces the
`native-x` remediation message; all module invariants (R5/R8) hold under the new tests.

---

### U3. Backend-agnostic TTL cache + request coalescing

**Goal:** Serve repeat and concurrent identical reads without re-fetching, independent of backend
(finding #6).

**Requirements:** R6, R7, R8, R9

**Dependencies:** none (integrates with U2 but does not require it)

**Files:**
- `agent_reach/x_cache.py` (create)
- `agent_reach/x_fetch.py` (modify — consult the cache inside `fetch_accounts`)
- `tests/test_x_cache.py` (create)

**Approach:**
- Implement a small thread-safe cache: a dict keyed `(backend_name, handle.lower(), count)` →
  `(expires_at, AccountResult)`, plus an in-flight map `key → Event`/`Future` guarded by a `threading.Lock`
  for request coalescing (KTD5). The threadpool makes thread-safety mandatory.
- TTL and on/off come from config: read `x_cache_ttl` (seconds; default e.g. 300, `0` disables) via
  `Config.get`. When disabled, `fetch_accounts` bypasses the cache entirely.
- Integrate in `fetch_accounts`: after resolving the backend and `count`, partition handles into cache
  hits (return directly, preserving input order) and misses; coalesce concurrent misses so only the
  first caller fetches and the rest await the shared result; fetch misses through the existing
  `_fetch_accounts_concurrent`; store **only** successful `AccountResult`s (those with `error is None`)
  (R8); reassemble in original input order.
- Cache stores credential-free domain objects only (the module's R8 already guarantees this) — no
  cookies, no env.

**Patterns to follow:** `fetch_accounts` ordering discipline (`results[i]` reassembly in
`_fetch_accounts_concurrent`); `clamp_count` / config access via `Config.get` (as `get_backend` does);
the module's "only whole-run preconditions raise" rule — cache logic must never introduce a new raise
on the per-handle path.

**Test scenarios:**
- Hit within TTL: two sequential `fetch_accounts` calls for the same `(handle, count)` invoke the
  backend once; the second returns the cached result.
- Miss after expiry: advancing time past the TTL (inject a monotonic clock) causes a re-fetch.
- Coalescing: two concurrent calls for the same handle trigger exactly one backend fetch and both
  receive the result (assert single underlying call via a counting fake backend).
- Errors not cached: a handle that returns `AccountResult.error` on first call is re-fetched on the
  next call (not pinned to the error) (R8).
- Disabled (`x_cache_ttl = 0`): every call goes straight to the backend; the cache is never consulted (R9).
- Key isolation: same handle under `x_backend = "twitter_cli"` vs `"twscrape"` are distinct cache
  entries; different `count` values are distinct entries.
- Order preserved: a mix of cached and freshly-fetched handles returns in input order.
- No credential leak: cached `AccountResult`/`Post` contain no `auth_token`/`ct0` values.

**Verification:** Repeated board renders / MCP fan-outs for the same follow-list within the TTL hit the
backend once; concurrent consumers coalesce; setting `x_cache_ttl = 0` restores today's always-fetch
behavior exactly.

---

### U4. Config + doctor wiring

**Goal:** Make the new knobs discoverable and the active backend / extra status visible (supports #5, #6).

**Requirements:** R5, R9

**Dependencies:** U2, U3

**Files:**
- `agent_reach/config.py` (modify — document `x_cache_ttl`; no behavior change to `DEFAULT_X_BACKEND`)
- `agent_reach/channels/twitter.py` (modify — doctor `check()` reports active backend + whether the twscrape extra is importable)
- `tests/test_twitter_channel.py` (modify)

**Approach:**
- `config.py`: `DEFAULT_X_BACKEND` already exists and stays `"twitter_cli"` (the opt-in fence, KTD6).
  Add a short documented note/constant for `x_cache_ttl`'s default so config has a single source of truth,
  mirroring the `DEFAULT_X_BACKEND` comment.
- `twitter.py` `check()`: when reporting status, also state which `x_backend` is active and, if it is
  `twscrape`, whether `twscrape` imports — surfacing a `pip install agent-reach[native-x]` hint when the
  backend is selected but the extra is missing (so `agent-reach doctor` catches the misconfiguration
  before a fetch does). Keep the existing twitter-cli/bird detection intact; this is additive.

**Patterns to follow:** `TwitterChannel._check_twitter_cli` (the `("ok"|"warn", message)` return shape
and remediation-hint style); `config.DEFAULT_X_BACKEND` (documented-default-constant pattern).

**Test scenarios:**
- `x_backend = "twscrape"` with the extra importable → doctor reports the twscrape backend active and "ok".
- `x_backend = "twscrape"` with the extra not importable → doctor returns a `"warn"` whose message
  contains `agent-reach[native-x]` (R5).
- Default (`x_backend` unset) → doctor behavior is unchanged from today (twitter-cli detection path) —
  regression guard.
- `x_cache_ttl` default resolves through `Config.get` when unset; an explicit `0` is read back as
  disabling (R9).

**Verification:** `agent-reach doctor` clearly states the active X backend and flags a
selected-but-uninstalled twscrape extra; default-config behavior is byte-for-byte unchanged.

---

## Scope Boundaries

In scope: the four units above — a twscrape backend behind the existing seam, the opt-in `native-x`
extra and selection fence, the in-process isolation guarantee, and a backend-agnostic cache.

### Deferred to Follow-Up Work

- Account-pool / multi-account rotation in the twscrape backend (twscrape supports it; today's single
  burner doesn't need it). The backend should not foreclose it, but it is not built here.
- A `doctor` sub-check that live-probes the twscrape session (vs. the static import/selected check in U4).
- Cache persistence across process restarts (this plan's cache is in-memory only).

### Outside this product's identity / this plan

- Ideation finding #1 — vendoring X's internal-GraphQL "defs" sliver (query IDs / feature flags) into
  the repo. Separate, larger, fragile; deferred by the confirmed scope decision.
- Ideation finding #2 — the self-healing drift engine + differential oracle. Depends on #1.
- Reimplementing X's internal API from scratch ("reverse engineering") — unnecessary and out of identity.

---

## Risks & Dependencies

- twscrape is itself drift-prone. It hits the same internal X API, so it can break on X deploys too —
  but it is actively maintained (v0.18.1, 2026-05-23) and the whole point of the seam + cache is that a
  break degrades to "fall back to `twitter_cli`" rather than going dark. Mitigation: default stays
  `twitter_cli`; twscrape is opt-in.
- Async-in-threadpool overhead: one `asyncio.run` per handle creates/tears down an event loop per fetch.
  Acceptable at the batch sizes here (cap-5 fan-out); if it ever matters, a per-worker persistent loop is
  a later optimization. Flagged, not pre-optimized.
- SQLite account-state file: twscrape opens a connection per op, so concurrent worker threads sharing one
  DB file are fine for reads; seed once at construction to avoid redundant writes (KTD3). Use a real file
  path, not `:memory:` (per-connection memory DBs don't share state).
- Losing subprocess isolation: mitigated by KTD2 (per-handle `asyncio.wait_for` + httpx timeout + batch
  deadline backstop). Pure-Python httpx removes the segfault risk that made isolation critical for a
  vendored client.
- ToS / account risk is unchanged from today (still cookie-driven reads on a burner); the cache *reduces*
  live-hit exposure (finding #6 side benefit).

External dependency: `twscrape>=0.18` (opt-in, via `native-x`). Requires Python >=3.10 (already the
project floor). Pulls in `httpx`, `aiosqlite`, `beautifulsoup4`, `fake-useragent`, `pyotp`, and `loguru`
(already a core dep).

---

## Sources & Research

- Origin ideation: `docs/ideation/2026-06-06-x-fetch-vendoring-explainer.html` (findings #3 twscrape
  backend, #4 keep isolation, #5 opt-in fence, #6 cache).
- twscrape integration brief (this session): async-only API (no sync wrapper) → `asyncio.run` per worker;
  cookie-seed without login via `pool.add_account(..., cookies=...)`; `raise_when_no_account=True` for
  error mapping; `Tweet` field set (`rawContent`, `likeCount`, `inReplyToTweetId`, `retweetedTweet`, …);
  current v0.18.1, Python >=3.10. Source: github.com/vladkens/twscrape, PyPI.
- Existing seam to extend: `agent_reach/x_fetch.py` (`XFetchBackend`, `TwitterCliBackend`, `_BACKENDS`,
  `get_backend`, `fetch_accounts`, `_fetch_accounts_concurrent`); `agent_reach/config.py`
  (`DEFAULT_X_BACKEND`); test patterns in `tests/test_x_fetch.py` (monkeypatch on `x_fetch` module-level
  names, `fetch_accounts` orchestration tests).
