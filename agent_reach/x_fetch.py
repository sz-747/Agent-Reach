# -*- coding: utf-8 -*-
"""Shared X (Twitter) fetch + map layer.

This is the single code path that turns a list of handles into normalized,
display-ready original posts by calling the already-installed ``twitter-cli``
binary via subprocess. Two consumers share it:

* ``scripts/x_board.py`` — renders the results as a local HTML board.
* ``agent_reach/integrations/mcp_server.py`` — serializes the results as JSON
  for a consuming AI agent (the ``fetch_follows`` / ``fetch_user_posts`` tools).

It is a read-only glue layer: it never modifies upstream source, adds no new
runtime dependency for the fetch mechanics (``twitter-cli`` is an external
binary, not a Python import), and involves no LLM. The one third-party import is
``loguru`` — already a core Agent-Reach dependency — used only to make
best-effort failures (e.g. an X Article body that couldn't be fetched)
discoverable rather than silent. Cookies are loaded from
``~/.agent-reach/config.yaml`` exactly as ``agent-reach configure`` wrote them
and are passed to the subprocess via env vars only — they are never returned to
callers (R8).

Setup/precondition problems (missing cookies, missing follow-list) raise
:class:`XBoardError`. Per-handle fetch failures never raise — they are captured
on :class:`AccountResult.error` so one bad handle can't abort a batch (R5).
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, List, Optional, Protocol, Tuple, runtime_checkable
from urllib.parse import quote as _urlquote

from loguru import logger

# Optional drift-validation backend (U2). ``pydantic`` is an *optional* extra
# (``pip install agent-reach[validation]``); when it is absent we fall back to a
# dependency-free shape fingerprint. Either way, a populated-but-malformed
# upstream payload becomes a loud per-handle error instead of a silent empty list.
try:
    import pydantic as _pydantic  # noqa: F401  (presence probe only)

    _HAS_PYDANTIC = True
except ImportError:  # pragma: no cover - exercised via the no-pydantic test path
    _HAS_PYDANTIC = False

# Defaults live under ~/.agent-reach/ so the git clone stays clean.
DEFAULT_FOLLOW_FILE = Path.home() / ".agent-reach" / "follow.txt"
# Repo-relative pointer shown in error messages (not used to read at runtime).
SAMPLE_FOLLOW_FILE = "scripts/follow.sample.txt"

# Per-call post count: default and hard ceiling. The ceiling bounds how much an
# MCP response injects into a consuming agent's context window (a context-bomb
# guard); callers may ask for fewer.
DEFAULT_FETCH_COUNT = 10
MAX_FETCH_COUNT = 50

# Auth pre-flight (U3): how long the single ``twitter status`` probe may take
# before it is treated as inconclusive (and the batch proceeds anyway).
PREFLIGHT_TIMEOUT = 15

# Bounded fan-out (U1): how many handle fetches run concurrently. ``subprocess.run``
# releases the GIL while it waits on twitter-cli, so a thread pool buys real
# wall-clock concurrency; the cap keeps in-flight subprocesses bounded across the
# whole batch. Article body fetches run serially inside each :func:`fetch_handle`,
# so a worker holds at most one subprocess at a time — total in-flight therefore
# stays ≤ MAX_FETCH_CONCURRENCY whether the calls are user-posts or article bodies.
MAX_FETCH_CONCURRENCY = 5
# Extra wall-clock slack on top of the per-handle timeout before the whole batch
# is abandoned, so one hung handle can't stall the wave indefinitely.
BATCH_DEADLINE_SLACK = 10


class XBoardError(Exception):
    """A setup/precondition failure (missing cookies or follow-list).

    Raised only for whole-run problems that should stop before fetching. Per-handle
    fetch failures are captured on :class:`AccountResult`, never raised.
    """


# ── Input layer ──────────────────────────────────────────────────────────────


def load_cookies(config: Any = None) -> Tuple[str, str]:
    """Return ``(auth_token, ct0)`` from Agent-Reach config.

    Uses ``agent_reach.config.Config`` so it reads exactly what
    ``agent-reach configure twitter-cookies`` wrote, and inherits Config's
    uppercase env-var fallback (``TWITTER_AUTH_TOKEN`` / ``TWITTER_CT0``).

    Raises :class:`XBoardError` with a remediation hint when either is absent.
    """
    if config is None:
        try:
            from agent_reach.config import Config
        except ImportError as exc:  # pragma: no cover - environment guard
            raise XBoardError(
                "Could not import agent_reach. Run with the Agent-Reach "
                "venv interpreter (e.g. ~/.agent-reach-venv/Scripts/python.exe)."
            ) from exc
        config = Config()

    auth_token = config.get("twitter_auth_token")
    ct0 = config.get("twitter_ct0")
    if not auth_token or not ct0:
        raise XBoardError(
            "No Twitter/X cookies found in ~/.agent-reach/config.yaml.\n"
            '  Fix: agent-reach configure twitter-cookies "auth_token=...; ct0=..."\n'
            "  Export the header string from a dedicated/burner X account via Cookie-Editor."
        )
    return str(auth_token), str(ct0)


def _clean_handles(lines: Iterable[str]) -> List[str]:
    """Clean and de-duplicate a sequence of raw handle entries.

    Each entry is treated like a follow-list line: a leading ``@`` is optional,
    blank entries and lines starting with ``#`` are dropped, surrounding
    whitespace is trimmed. Handles are de-duplicated case-insensitively (X screen
    names are case-insensitive), keeping the first-seen spelling.
    """
    handles: List[str] = []
    seen: set = set()
    for raw in lines:
        line = (raw or "").strip()
        if not line or line.startswith("#"):
            continue
        handle = line.lstrip("@").strip()
        if not handle:
            continue
        key = handle.lower()
        if key in seen:
            continue
        seen.add(key)
        handles.append(handle)
    return handles


def parse_follow_list(path: Any) -> List[str]:
    """Parse a follow-list file into a clean, ordered, de-duplicated handle list.

    One handle per line; see :func:`_clean_handles` for the per-line rules.

    Raises :class:`XBoardError` naming the path and the sample file if missing.
    """
    p = Path(path).expanduser()
    if not p.exists():
        raise XBoardError(
            f"Follow-list not found: {p}\n"
            "  Create it with one @handle per line (blank lines and # comments are ignored).\n"
            f"  See {SAMPLE_FOLLOW_FILE} for an example you can copy."
        )
    return _clean_handles(p.read_text(encoding="utf-8").splitlines())


def resolve_handles(handles: Optional[Iterable[str]], file: Any) -> List[str]:
    """Resolve which handles to fetch: an explicit list, else the follow-list file.

    When ``handles`` is given and yields at least one valid entry after cleaning,
    that cleaned list is used and the file is not read. Otherwise the follow-list
    file is parsed (which raises :class:`XBoardError` if the file is missing).
    """
    if handles:
        cleaned = _clean_handles(handles)
        if cleaned:
            return cleaned
    return parse_follow_list(file)


# ── Data model ───────────────────────────────────────────────────────────────


@dataclass
class Post:
    """A single normalized, display-ready original post.

    The richer fields (``replies`` onward) are all appended last with defaults so
    existing positional construction — ``Post(text, created_at, likes, retweets,
    permalink)`` and ``Post(..., id, handle)`` — keeps working; :func:`normalize_post`
    populates the rest by keyword.

    ``media``/``urls`` and the extended metrics come free in the ``user-posts``
    payload (we previously discarded them). ``article_title`` is detected from the
    same payload; ``article_text`` (the full X Article body) requires one extra
    ``twitter article`` call and is filled in by :func:`fetch_handle`.
    """

    text: str
    created_at: str
    likes: int
    retweets: int
    permalink: str
    id: str = ""
    handle: str = ""
    replies: int = 0
    quotes: int = 0
    views: int = 0
    bookmarks: int = 0
    media: List[dict] = field(default_factory=list)
    urls: List[str] = field(default_factory=list)
    lang: str = ""
    article_title: str = ""
    article_text: str = ""


@dataclass
class AccountResult:
    """The fetch outcome for one handle — either posts or a human error reason."""

    handle: str
    display_name: str
    posts: List[Post] = field(default_factory=list)
    error: Optional[str] = None
    fetched_count: int = 0


# ── Fetch layer ──────────────────────────────────────────────────────────────


def resolve_twitter_exe() -> Optional[str]:
    """Locate the ``twitter`` executable.

    Prefers the binary next to the running interpreter (the venv's Scripts/bin
    dir, where ``pip install twitter-cli`` puts it) so it works even when the venv
    isn't "activated"; falls back to PATH.
    """
    exe_dir = Path(sys.executable).parent
    for name in ("twitter.exe", "twitter"):
        candidate = exe_dir / name
        if candidate.exists():
            return str(candidate)
    return shutil.which("twitter")


def build_subprocess_env(auth_token: str, ct0: str) -> dict:
    """Build the subprocess env carrying the X cookies to ``twitter-cli``.

    Cookies travel via env vars only — never via argv or output — so they cannot
    leak into rendered HTML or serialized JSON.
    """
    env = dict(os.environ)
    env["TWITTER_AUTH_TOKEN"] = auth_token
    env["TWITTER_CT0"] = ct0
    env["PYTHONUTF8"] = "1"
    return env


def _to_int(value: Any, default: int = 0) -> int:
    """Coerce a value to int, tolerating None and bad types."""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _short(text: Optional[str], limit: int = 200) -> str:
    """Collapse whitespace and truncate a (possibly multi-line) message."""
    collapsed = " ".join((text or "").split())
    if len(collapsed) > limit:
        return collapsed[:limit] + "..."
    return collapsed


def _extract_json(raw: str) -> Any:
    """Parse JSON from CLI output, trimming any leading non-JSON noise.

    Returns the parsed object, or ``None`` if nothing parseable is found.
    """
    if not raw:
        return None
    starts = [i for i in (raw.find("["), raw.find("{")) if i >= 0]
    if not starts:
        return None
    try:
        return json.loads(raw[min(starts):])
    except ValueError:
        return None


def _items_from_payload(data: Any) -> List[dict]:
    """Pull the list of tweet dicts out of twitter-cli's response envelope.

    twitter-cli wraps success as ``{"ok": true, "schema_version": "1",
    "data": [...]}``; tolerate a few alternative shapes and a bare list.
    """
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):
            return data["data"]
        for key in ("tweets", "results", "posts"):
            if isinstance(data.get(key), list):
                return data[key]
        return []
    if isinstance(data, list):
        return data
    return []


def _post_text(item: dict) -> str:
    """Best available post text. twitter-cli emits ``text``; ``full_text`` is the
    raw x.com field — prefer it when present (defensive)."""
    return item.get("full_text") or item.get("text") or ""


def _is_repost(item: dict) -> bool:
    """True if the item is a retweet/repost (not an original)."""
    if item.get("isRetweet") is True or item.get("is_retweet") is True:
        return True
    if item.get("retweetedBy") or item.get("retweeted_by"):
        return True
    if item.get("retweeted_status") or item.get("retweeted_status_result"):
        return True
    return _post_text(item).lstrip().startswith("RT @")


def _is_reply(item: dict) -> bool:
    """True if the item is a reply.

    twitter-cli's ``user-posts`` (the "Posts" tab) already excludes replies to
    others server-side and *discards* the raw ``in_reply_to_*`` fields. We still
    check those defensively (in case of a raw/alternate shape) and fall back to
    the leading-``@`` mention heuristic for anything that slips through.
    """
    if (
        item.get("in_reply_to_status_id_str")
        or item.get("in_reply_to_screen_name")
        or item.get("in_reply_to_user_id_str")
    ):
        return True
    return _post_text(item).lstrip().startswith("@")


def filter_original_posts(items: List[dict]) -> List[dict]:
    """Keep only original posts — drop replies and reposts. Pure."""
    originals = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if _is_repost(item) or _is_reply(item):
            continue
        originals.append(item)
    return originals


def _normalize_media(item: dict) -> List[dict]:
    """Pull the media list (photos/videos/gifs) into a clean, stable shape. Pure.

    twitter-cli emits ``media: [{type, url, width, height}, ...]``; missing or
    malformed entries are skipped so this never raises.
    """
    raw = item.get("media")
    out: List[dict] = []
    if isinstance(raw, list):
        for m in raw:
            if not isinstance(m, dict):
                continue
            url = str(m.get("url") or m.get("media_url_https") or "")
            if not url:
                continue
            out.append({
                "type": str(m.get("type") or "media"),
                "url": url,
                "width": _to_int(m.get("width")),
                "height": _to_int(m.get("height")),
            })
    return out


def _normalize_urls(item: dict) -> List[str]:
    """Pull outbound links into a flat list of URL strings. Pure.

    twitter-cli emits ``urls`` as a list of strings; tolerate the raw x.com shape
    (dicts with ``expanded_url``/``url``) defensively.
    """
    raw = item.get("urls")
    out: List[str] = []
    if isinstance(raw, list):
        for u in raw:
            if isinstance(u, str) and u:
                out.append(u)
            elif isinstance(u, dict):
                val = u.get("expanded_url") or u.get("expandedUrl") or u.get("url")
                if val:
                    out.append(str(val))
    return out


def normalize_post(item: dict, handle: str) -> Post:
    """Map a twitter-cli tweet dict to the :class:`Post` model. Pure.

    Tolerant of missing fields and of both the twitter-cli camelCase shape and a
    raw snake_case shape (counts default to 0). ``article_text`` is left empty
    here — it is an extra fetch and is filled in by :func:`fetch_handle`.
    """
    metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
    likes = _to_int(metrics.get("likes", item.get("favorite_count", item.get("favoriteCount"))))
    retweets = _to_int(metrics.get("retweets", item.get("retweet_count", item.get("retweetCount"))))
    replies = _to_int(metrics.get("replies", item.get("reply_count", item.get("replyCount"))))
    quotes = _to_int(metrics.get("quotes", item.get("quote_count", item.get("quoteCount"))))
    views = _to_int(metrics.get("views", item.get("view_count", item.get("viewCount"))))
    bookmarks = _to_int(metrics.get("bookmarks", item.get("bookmark_count", item.get("bookmarkCount"))))
    created_at = item.get("createdAtISO") or item.get("createdAt") or item.get("created_at") or ""
    tweet_id = str(item.get("id") or item.get("id_str") or "")
    # URL-encode the handle for the path segment so an unusual follow-list entry
    # can't produce a malformed link (handles are normally [A-Za-z0-9_] only).
    handle_path = _urlquote(handle, safe="")
    permalink = f"https://x.com/{handle_path}/status/{tweet_id}" if tweet_id else f"https://x.com/{handle_path}"
    article_title = str(item.get("articleTitle") or item.get("article_title") or "")
    return Post(
        text=_post_text(item),
        created_at=created_at,
        likes=likes,
        retweets=retweets,
        permalink=permalink,
        id=tweet_id,
        handle=handle,
        replies=replies,
        quotes=quotes,
        views=views,
        bookmarks=bookmarks,
        media=_normalize_media(item),
        urls=_normalize_urls(item),
        lang=str(item.get("lang") or ""),
        article_title=article_title,
        article_text="",
    )


def extract_display_name(items: List[dict], handle: str) -> str:
    """Read the author display name from the embedded author object; else @handle."""
    for item in items:
        if isinstance(item, dict):
            author = item.get("author")
            if isinstance(author, dict):
                name = author.get("name") or author.get("screenName") or author.get("screen_name")
                if name:
                    return str(name)
    return "@" + handle


def fetch_article_text(
    tweet_id: str,
    env: dict,
    timeout: int = 60,
    twitter_exe: Optional[str] = None,
) -> str:
    """Fetch an X Article's full body via ``twitter article <id>``.

    Returns the article body string, or ``""`` on any failure (no exe, timeout,
    non-zero exit, error envelope, missing field). Never raises — a missing body
    must not abort the surrounding post fetch, it just leaves ``article_text`` empty.

    This is a *second*, independent API call beyond ``user-posts``, so unlike a
    truthful "zero originals" result an empty body here can also mean the call
    itself failed (e.g. rate-limited). To keep that from being a silent
    degradation, every failure path logs a warning. An empty ``article_text`` on
    an ``is_article`` post may therefore indicate a logged fetch failure, not
    necessarily a genuinely empty article.

    twitter-cli wraps the article as ``{"ok": true, "data": {... "articleText": ...}}``;
    tolerate a bare object too. Success is keyed off that shape, not the exit code.
    """
    if not tweet_id:
        return ""
    exe = twitter_exe or resolve_twitter_exe()
    if not exe:
        return ""
    cmd = [exe, "article", str(tweet_id), "--json"]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, encoding="utf-8", errors="replace",
            env=env, timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        # Environmental only — the process couldn't run/finish. A programming
        # error (bad args, wrong types) should surface, not masquerade as no body.
        logger.warning("X Article body fetch could not run for {}: {}", tweet_id, exc)
        return ""
    data = _extract_json(proc.stdout or "")
    if not isinstance(data, dict) or data.get("ok") is False:
        logger.warning(
            "X Article body fetch failed for {} (rc={}): {}",
            tweet_id, proc.returncode, _short(proc.stderr or proc.stdout),
        )
        return ""
    payload = data.get("data") if isinstance(data.get("data"), dict) else data
    body = str(payload.get("articleText") or payload.get("article_text") or "")
    if not body:
        logger.debug("X Article {} returned an empty body.", tweet_id)
    return body


# ── Upstream drift detection (U2) ─────────────────────────────────────────────
#
# twitter-cli talks to X's *internal* GraphQL API, which can change shape without
# notice. When it does, the items in the payload stop carrying the identity fields
# the normalizer reads (id + text) — every post would silently normalize to an
# empty husk, indistinguishable from a genuinely empty account. Drift detection
# turns that silent degradation into a loud, truthful per-handle error so a stale
# mapping is discoverable instead of returning plausible-looking junk.

_DRIFT_ERROR = (
    "X data shape changed — twitter-cli output no longer matches the expected "
    "schema. Upstream may have updated; run `agent-reach doctor` to confirm."
)

# Lazily-built pydantic model (only when the optional extra is installed).
_UPSTREAM_MODEL: Any = None


def _looks_like_tweet(item: Any) -> bool:
    """Cheap, dependency-free fingerprint: does this item carry the identity keys
    the normalizer actually reads — an id and a text field, under either naming?"""
    if not isinstance(item, dict):
        return False
    has_id = "id" in item or "id_str" in item
    has_text = "text" in item or "full_text" in item
    return has_id and has_text


def _drift_message(bad: int, total: int) -> Optional[str]:
    """Flag drift only when a strict majority of a *populated* payload is
    unrecognizable, so the odd promo/pinned non-tweet entry can't trip a false
    alarm on an otherwise-healthy account. Returns ``None`` when not drift."""
    if total == 0 or bad * 2 <= total:
        return None
    return f"{bad}/{total} items did not match the expected tweet shape"


def _drift_reason_fingerprint(items: List[Any]) -> Optional[str]:
    """Dependency-free drift check using the :func:`_looks_like_tweet` fingerprint."""
    bad = sum(1 for item in items if not _looks_like_tweet(item))
    return _drift_message(bad, len(items))


def _upstream_model() -> Any:
    """Build (once) a lenient pydantic model mirroring the fingerprint contract:
    an id and a text field must be *present* (under either name); their value
    types are intentionally unconstrained — drift is about shape, not values."""
    global _UPSTREAM_MODEL
    if _UPSTREAM_MODEL is None:
        from pydantic import AliasChoices, BaseModel, ConfigDict, Field

        class _UpstreamTweet(BaseModel):
            model_config = ConfigDict(extra="allow")
            id: object = Field(validation_alias=AliasChoices("id", "id_str"))
            text: object = Field(validation_alias=AliasChoices("text", "full_text"))

        _UPSTREAM_MODEL = _UpstreamTweet
    return _UPSTREAM_MODEL


def _drift_reason_pydantic(items: List[Any]) -> Optional[str]:
    """pydantic-backed drift check (optional ``[validation]`` extra). Semantically
    identical to the fingerprint — same majority rule, same required keys."""
    import pydantic

    model = _upstream_model()
    bad = 0
    for item in items:
        try:
            model.model_validate(item)
        except pydantic.ValidationError:
            bad += 1
    return _drift_message(bad, len(items))


def _detect_drift(items: List[Any]) -> Optional[str]:
    """Return a short drift description for a *populated* payload whose items don't
    look like tweets, else ``None``. Uses pydantic when the optional
    ``[validation]`` extra is installed, otherwise the dependency-free fingerprint.

    An empty payload is **not** drift — a genuinely empty/protected account is
    handled by the caller's truthful empty-result message.
    """
    if not items:
        return None
    if _HAS_PYDANTIC:
        return _drift_reason_pydantic(items)
    return _drift_reason_fingerprint(items)


def fetch_handle(
    handle: str,
    count: int,
    env: dict,
    timeout: int = 60,
    twitter_exe: Optional[str] = None,
) -> AccountResult:
    """Fetch one handle's recent original posts via twitter-cli.

    Every failure mode (missing CLI, non-zero exit, timeout, unparseable output,
    API error envelope, empty result) is captured as ``AccountResult.error`` —
    this never raises so one bad handle can't abort the whole batch (R5).
    """
    fallback_name = "@" + handle
    exe = twitter_exe or resolve_twitter_exe()
    if not exe:
        return AccountResult(
            handle, fallback_name, [],
            "twitter CLI not found. Run with the Agent-Reach venv, "
            "or install it with: pip install twitter-cli",
            0,
        )

    # Over-fetch so client-side filtering still leaves enough originals.
    buffer = max(count * 2, count + 10)
    cmd = [exe, "user-posts", handle, "-n", str(buffer), "--json"]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, encoding="utf-8", errors="replace",
            env=env, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return AccountResult(handle, fallback_name, [], f"Timed out after {timeout}s.", 0)
    except Exception as exc:  # pragma: no cover - defensive
        return AccountResult(handle, fallback_name, [], f"Failed to run twitter CLI: {exc}", 0)

    data = _extract_json(proc.stdout or "")
    # Structured error envelope: {"ok": false, "error": {"code","message"}}
    if isinstance(data, dict) and data.get("ok") is False:
        err = data.get("error") or {}
        message = err.get("message") or err.get("code") or "Unknown API error."
        return AccountResult(handle, fallback_name, [], _short(message), 0)
    # A non-zero exit is a failure unless twitter-cli explicitly reported success
    # (ok: true). This catches the case where the CLI exits non-zero but still
    # emitted parseable-but-non-success JSON on stdout.
    succeeded = isinstance(data, dict) and data.get("ok") is True
    if proc.returncode != 0 and not succeeded:
        message = _short(proc.stderr or proc.stdout) or f"twitter CLI exited with code {proc.returncode}."
        return AccountResult(handle, fallback_name, [], message, 0)
    if data is None:
        message = _short(proc.stderr or proc.stdout) or f"twitter CLI exited with code {proc.returncode}."
        return AccountResult(handle, fallback_name, [], message, 0)

    items = _items_from_payload(data)
    if not items:
        return AccountResult(
            handle, fallback_name, [],
            "No posts returned (the account may be empty, protected, or suspended).",
            0,
        )

    # A populated-but-unrecognizable payload means twitter-cli's output shape
    # drifted from what the normalizer expects — surface it loudly rather than
    # returning empty husks. (No secrets in the log: only the count/handle.)
    drift = _detect_drift(items)
    if drift is not None:
        logger.warning("Upstream X payload shape drift for @{}: {}", handle, _short(drift))
        return AccountResult(handle, fallback_name, [], _DRIFT_ERROR, 0)

    display_name = extract_display_name(items, handle)
    originals = filter_original_posts(items)
    posts = [normalize_post(item, handle) for item in originals][:count]
    # X Article posts carry only a t.co link in `text`; the body is a separate
    # fetch. Only the kept originals that are actually articles trigger a call, so
    # the extra API cost is bounded (typically zero — articles are rare).
    for post in posts:
        if post.article_title:
            post.article_text = fetch_article_text(post.id, env, timeout=timeout, twitter_exe=exe)
    return AccountResult(handle, display_name, posts, None, len(posts))


def _preflight_auth(
    env: dict,
    twitter_exe: Optional[str],
    timeout: int = PREFLIGHT_TIMEOUT,
) -> None:
    """Fail fast on an expired/missing X session before fanning out (U3).

    Runs ``twitter status`` once with the same cookie env the fetch will use. A
    *definitive* ``not_authenticated`` raises :class:`XBoardError` — a whole-run
    precondition, like missing cookies — so an expired session produces one clear
    message instead of N identical per-handle failures.

    Every other outcome **fails open** (returns silently so the batch proceeds):
    a missing binary (handled per-handle by :func:`fetch_handle`), a timeout, a
    transient error, or any output that isn't an explicit ``not_authenticated``.
    A flaky status probe must never mask an otherwise-working fetch.

    The ``not_authenticated`` / ``ok: true`` status-string contract mirrors the
    canonical parser in ``agent_reach/channels/twitter.py::_check_twitter_cli``.
    """
    if not twitter_exe:
        return
    try:
        proc = subprocess.run(
            [twitter_exe, "status"], capture_output=True,
            encoding="utf-8", errors="replace", env=env, timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.debug("Auth pre-flight could not run ({}); proceeding.", exc)
        return
    output = (proc.stdout or "") + (proc.stderr or "")
    if "not_authenticated" in output:
        raise XBoardError(
            "X session is not authenticated — your cookies are missing or expired.\n"
            '  Fix: agent-reach configure twitter-cookies "auth_token=...; ct0=..."\n'
            "  Export a fresh header string from a dedicated/burner X account via Cookie-Editor."
        )
    # "ok: true" or any unrecognized output → proceed (fail-open).


# ── Pluggable fetch backend (U6, axis A1) ─────────────────────────────────────
#
# The fetch is wired to one upstream today: the ``twitter-cli`` binary. To keep
# Agent-Reach from being permanently welded to that single source, the fetch sits
# behind a small typed seam — :class:`XFetchBackend`. :func:`fetch_accounts`
# drives whichever backend is selected (config ``x_backend``; default
# ``twitter_cli``) instead of touching the binary directly.
#
# This ships the *seam plus the existing twitter-cli backend only* — no second
# backend (a real twscrape / managed-provider backend is a separate, future
# plan). The point is the anti-corruption boundary: a backend always returns
# *our* :class:`AccountResult` / :class:`Post` domain objects — already
# drift-validated (U2), never upstream-shaped dicts — so a future swap cannot leak
# upstream's shape into consumers. The default backend is a thin adapter over the
# module-level functions above, so every existing call site and test keeps working
# unchanged (monkeypatching ``x_fetch.fetch_handle`` / ``_preflight_auth`` still
# takes effect through it).


@runtime_checkable
class XFetchBackend(Protocol):
    """The seam every X fetch source must satisfy (PEP 544 structural Protocol).

    Implementations honor the two load-bearing contracts of this module:

    * **never-raise (R5):** :meth:`fetch_handle` captures every failure on
      ``AccountResult.error`` rather than raising, so one bad handle can't abort a
      batch. (:func:`_fetch_accounts_concurrent` enforces this even if a backend
      misbehaves and raises anyway.)
    * **no-credential-return (R8):** secrets reach the backend out-of-band (the
      twitter-cli backend reads them from ``env``) and never appear in the returned
      domain objects.

    ``env`` and ``twitter_exe`` are twitter-cli *transport* details; a backend that
    doesn't shell out (e.g. a future HTTP/library backend) may ignore them.
    """

    def fetch_handle(
        self, handle: str, count: int, env: dict,
        timeout: int = 60, twitter_exe: Optional[str] = None,
    ) -> AccountResult: ...

    def fetch_article_text(
        self, tweet_id: str, env: dict,
        timeout: int = 60, twitter_exe: Optional[str] = None,
    ) -> str: ...

    def preflight(
        self, env: dict, twitter_exe: Optional[str],
        timeout: int = PREFLIGHT_TIMEOUT,
    ) -> None:
        """Whole-run auth gate; raise :class:`XBoardError` to stop before fan-out."""
        ...


class TwitterCliBackend:
    """Default backend: the existing ``twitter-cli`` code path (U6).

    A thin adapter that delegates to the module-level functions, so monkeypatching
    ``x_fetch.fetch_handle`` / ``fetch_article_text`` / ``_preflight_auth`` (as the
    tests do) and every existing import keep working byte-for-byte. The drift
    validation (U2) and the auth pre-flight (U3) live inside that delegated code —
    which is exactly the backend boundary the seam promises.
    """

    name = "twitter_cli"

    def fetch_handle(
        self, handle: str, count: int, env: dict,
        timeout: int = 60, twitter_exe: Optional[str] = None,
    ) -> AccountResult:
        return fetch_handle(handle, count, env, timeout=timeout, twitter_exe=twitter_exe)

    def fetch_article_text(
        self, tweet_id: str, env: dict,
        timeout: int = 60, twitter_exe: Optional[str] = None,
    ) -> str:
        return fetch_article_text(tweet_id, env, timeout=timeout, twitter_exe=twitter_exe)

    def preflight(
        self, env: dict, twitter_exe: Optional[str],
        timeout: int = PREFLIGHT_TIMEOUT,
    ) -> None:
        _preflight_auth(env, twitter_exe, timeout=timeout)


def _twscrape_backend_factory() -> "XFetchBackend":
    """Lazily construct the opt-in twscrape backend.

    Imported on demand (not at module load) to avoid a circular import — the
    backend module imports this module's domain objects — and so the optional
    ``twscrape`` dependency is only touched when the backend is actually selected.
    Selecting it without the ``native-x`` extra raises :class:`XBoardError` with a
    ``pip install agent-reach[native-x]`` hint, surfaced here at resolution time.
    """
    from agent_reach.x_backends.twscrape_backend import make_twscrape_backend

    return make_twscrape_backend()


# Known backends, keyed by the name used in config (``x_backend``). Each value is a
# zero-arg factory returning a backend instance. ``twitter_cli`` (the default) is a
# class; ``twscrape`` is an opt-in factory that lazy-imports its optional dependency.
_BACKENDS = {
    TwitterCliBackend.name: TwitterCliBackend,
    "twscrape": _twscrape_backend_factory,
}


def get_backend(name: Optional[str] = None, config: Any = None) -> XFetchBackend:
    """Resolve the configured fetch backend (default :class:`TwitterCliBackend`).

    Resolution order: an explicit ``name`` → the ``x_backend`` config key (or the
    ``X_BACKEND`` env var, via :meth:`Config.get`) → the default. An unknown name
    falls back to the default with a warning rather than raising — Agent-Reach is a
    glue layer, and an unrecognized backend name shouldn't harden into a crash.
    """
    from agent_reach.config import DEFAULT_X_BACKEND

    if name is None:
        if config is None:
            try:
                from agent_reach.config import Config

                config = Config()
            except Exception:  # pragma: no cover - config read is best-effort here
                config = None
        name = config.get("x_backend", DEFAULT_X_BACKEND) if config is not None else DEFAULT_X_BACKEND
    factory = _BACKENDS.get(str(name).lower())
    if factory is None:
        logger.warning("Unknown x_backend {!r}; falling back to {!r}.", name, DEFAULT_X_BACKEND)
        factory = _BACKENDS[DEFAULT_X_BACKEND]
    return factory()


def _fetch_accounts_concurrent(
    handles: List[str],
    count: int,
    env: dict,
    twitter_exe: Optional[str],
    timeout: int,
    backend: XFetchBackend,
) -> List[AccountResult]:
    """Fetch every handle through a bounded thread pool, preserving input order.

    Each handle runs ``backend.fetch_handle`` (the default backend's is the
    synchronous twitter-cli :func:`fetch_handle`) in a worker thread;
    ``subprocess.run`` releases the GIL while it waits, so N handles complete in
    roughly one slot's wall-clock time instead of the sum. In-flight subprocesses
    stay capped at :data:`MAX_FETCH_CONCURRENCY` (article body fetches run serially
    inside each worker, so a worker holds at most one).

    Never raises (R5): a worker that somehow errors — including a misbehaving
    backend that raises instead of returning an error result — or a handle still
    running past the batch deadline, is captured as an ``AccountResult.error`` so
    one bad or hung handle can't abort or stall the batch.
    """
    workers = max(1, min(MAX_FETCH_CONCURRENCY, len(handles)))
    batch_deadline = timeout + BATCH_DEADLINE_SLACK
    results: List[AccountResult] = [None] * len(handles)  # type: ignore[list-item]
    pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=workers, thread_name_prefix="x-fetch"
    )
    try:
        future_to_index = {
            pool.submit(
                backend.fetch_handle, handle, count, env, timeout=timeout, twitter_exe=twitter_exe
            ): i
            for i, handle in enumerate(handles)
        }
        _, not_done = concurrent.futures.wait(future_to_index, timeout=batch_deadline)
        for future, i in future_to_index.items():
            handle = handles[i]
            if future in not_done:
                future.cancel()
                results[i] = AccountResult(
                    handle, "@" + handle, [],
                    f"Batch deadline exceeded ({batch_deadline}s) before this handle finished.",
                    0,
                )
                continue
            try:
                results[i] = future.result()
            except Exception as exc:  # pragma: no cover - fetch_handle is itself never-raise
                results[i] = AccountResult(
                    handle, "@" + handle, [], f"Failed to run twitter CLI: {exc}", 0
                )
    finally:
        # Don't block the batch on a hung subprocess: stragglers finish (or are
        # cancelled if unstarted) in the background. ``cancel_futures`` needs
        # py3.9+, which Agent-Reach targets (3.10+).
        pool.shutdown(wait=False, cancel_futures=True)
    return results


def fetch_accounts(
    handles: Iterable[str],
    count: int,
    timeout: int = 60,
    backend: Optional[XFetchBackend] = None,
) -> List[AccountResult]:
    """Fetch recent original posts for several handles, sharing one auth + env.

    Resolves the fetch backend once (an explicit ``backend`` wins, else the
    config-selected one via :func:`get_backend`; default
    :class:`TwitterCliBackend`), loads cookies once (raising :class:`XBoardError`
    if absent), resolves the ``twitter`` binary once, runs a single backend auth
    pre-flight (raising :class:`XBoardError` on a definitively expired session),
    then fetches the handles through a bounded-concurrent fan-out
    (:func:`_fetch_accounts_concurrent`). Results stay in input order. Per-handle
    failures are captured on each :class:`AccountResult`; only whole-run
    preconditions (cookies, auth) raise.

    The cookie/env/binary preconditions are twitter-cli's; they remain here because
    that is the only backend that ships today. A future non-cookie backend would
    move them behind the seam.
    """
    backend = backend if backend is not None else get_backend()
    handles = list(handles)
    auth_token, ct0 = load_cookies()
    env = build_subprocess_env(auth_token, ct0)
    twitter_exe = resolve_twitter_exe()
    backend.preflight(env, twitter_exe)
    if not handles:
        return []

    # Backend-agnostic cache in front of the fan-out: fresh (backend, handle,
    # count) reads are served without re-fetching and concurrent identical reads
    # coalesce into one fetch. ``x_cache_ttl = 0`` disables it (always-fetch).
    from agent_reach import x_cache

    def _fetch_misses(miss_handles: List[str]) -> List[AccountResult]:
        return _fetch_accounts_concurrent(
            miss_handles, count, env, twitter_exe, timeout, backend
        )

    return x_cache.get_or_fetch(
        getattr(backend, "name", "unknown"),
        handles,
        count,
        _fetch_misses,
        _get_cache_ttl(),
    )


def _get_cache_ttl() -> int:
    """Resolve the X-fetch cache TTL (seconds) from config; default 300, 0 = off."""
    try:
        from agent_reach.config import DEFAULT_X_CACHE_TTL, Config

        cfg = Config()
    except Exception:  # pragma: no cover - config read is best-effort
        from agent_reach.config import DEFAULT_X_CACHE_TTL

        return DEFAULT_X_CACHE_TTL
    return _to_int(cfg.get("x_cache_ttl", DEFAULT_X_CACHE_TTL), DEFAULT_X_CACHE_TTL)


# ── Serialization (stable JSON schema owned by this project) ──────────────────


def clamp_count(count: Any, default: int = DEFAULT_FETCH_COUNT) -> int:
    """Clamp a requested post count to ``[1, MAX_FETCH_COUNT]``.

    Tolerates ``None`` and non-numeric input (falls back to ``default``).
    """
    n = _to_int(count, default)
    if n < 1:
        return 1
    if n > MAX_FETCH_COUNT:
        return MAX_FETCH_COUNT
    return n


def post_to_dict(post: Post) -> dict:
    """Serialize a :class:`Post` to the stable schema consumers depend on.

    Core fields ``id``/``handle``/``text``/``created_at``/``url`` insulate
    consumers from twitter-cli's shape. The remaining fields are additive:
    the full metric set, attached ``media``/``urls``, ``lang``, and the X Article
    fields. ``is_article`` is a convenience flag derived from ``article_title``;
    ``article_text`` carries the full long-form body (empty for normal posts).

    Note: an ``is_article`` post with an empty ``article_text`` is ambiguous —
    it usually means a genuinely empty body, but can also mean the separate body
    fetch failed (see :func:`fetch_article_text`, which logs every such failure).
    """
    return {
        "id": post.id,
        "handle": post.handle,
        "text": post.text,
        "created_at": post.created_at,
        "url": post.permalink,
        "likes": post.likes,
        "retweets": post.retweets,
        "replies": post.replies,
        "quotes": post.quotes,
        "views": post.views,
        "bookmarks": post.bookmarks,
        "media": post.media,
        "urls": post.urls,
        "lang": post.lang,
        "is_article": bool(post.article_title or post.article_text),
        "article_title": post.article_title,
        "article_text": post.article_text,
    }


def account_result_to_dict(result: AccountResult) -> dict:
    """Serialize an :class:`AccountResult`, carrying its per-handle error marker."""
    return {
        "handle": result.handle,
        "display_name": result.display_name,
        "fetched_count": result.fetched_count,
        "error": result.error,
        "posts": [post_to_dict(p) for p in result.posts],
    }
