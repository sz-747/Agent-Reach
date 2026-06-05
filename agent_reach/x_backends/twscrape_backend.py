# -*- coding: utf-8 -*-
"""A ``twscrape``-backed implementation of the :class:`XFetchBackend` seam.

``twscrape`` (https://github.com/vladkens/twscrape) is a maintained, pure-Python
library that talks to X's internal API with the same ``auth_token`` + ``ct0``
cookie model as ``twitter-cli`` — making it the natural *second* source the U6
seam was built to hold. Unlike the default backend it runs **in-process**: there
is no subprocess to isolate a crash, so the two load-bearing module invariants are
preserved by different means:

* **never-raise (R5):** every per-handle failure — no usable account, unknown
  user, timeout — is captured on :class:`AccountResult.error`, never raised out of
  :meth:`TwscrapeBackend.fetch_handle`.
* **no-credential-return (R8):** cookies are seeded into ``twscrape``'s account
  store out-of-band (once, at first use) and never appear in returned domain objects.

``twscrape`` exposes only an async API, so each worker wraps its calls in a single
``asyncio.run(...)`` — keeping the synchronous seam, ``fetch_accounts``, and both
consumers byte-for-byte unchanged. The subprocess crash-isolation the default
backend relies on is replaced by a cooperative ``asyncio.wait_for`` timeout plus
the existing batch deadline in ``_fetch_accounts_concurrent`` (a hung call resolves
to a per-handle timeout error before the batch backstop fires).

This is an **opt-in** backend: ``twscrape`` ships only with the ``native-x`` extra
(``pip install agent-reach[native-x]``). Selecting it without the extra installed
produces one clear :class:`XBoardError` remediation message, not an opaque
``ImportError``.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any, List, Optional
from urllib.parse import quote as _urlquote

from loguru import logger

from agent_reach.x_fetch import (
    PREFLIGHT_TIMEOUT,
    AccountResult,
    Post,
    XBoardError,
    _short,
    _to_int,
    load_cookies,
)

# Remediation shown when the backend is selected but the extra is absent (KTD6).
_NATIVE_X_HINT = (
    "The 'twscrape' X backend is selected but not installed.\n"
    "  Fix: pip install agent-reach[native-x]\n"
    "  Or set x_backend back to twitter_cli (the default) in ~/.agent-reach/config.yaml."
)


def _load_twscrape() -> Any:
    """Import ``twscrape`` lazily, mapping its absence to a clear remediation.

    Kept as a module-level seam so tests can substitute a fake module without the
    real (heavy, async) dependency installed.
    """
    try:
        import twscrape  # type: ignore
    except ImportError as exc:
        raise XBoardError(_NATIVE_X_HINT) from exc
    return twscrape


def _default_db_path() -> Path:
    """SQLite account-state file, under ``~/.agent-reach/`` like cookies/config."""
    return Path.home() / ".agent-reach" / "twscrape.db"


# ── Pure mapping helpers (no twscrape import needed) ──────────────────────────


def _is_original_tweet(tw: Any) -> bool:
    """True for an original post — not a reply and not a retweet.

    Mirrors :func:`agent_reach.x_fetch.filter_original_posts`' intent against
    ``twscrape``'s typed model: drop anything carrying ``inReplyToTweetId`` or a
    ``retweetedTweet``.
    """
    return not getattr(tw, "inReplyToTweetId", None) and not getattr(tw, "retweetedTweet", None)


def filter_original_tweets(tweets: List[Any]) -> List[Any]:
    """Keep only original tweets — drop replies and retweets. Pure."""
    return [tw for tw in tweets if _is_original_tweet(tw)]


def _extract_media(tw: Any) -> List[dict]:
    """Pull photos/videos/gifs from a ``twscrape`` Tweet into the stable shape. Pure."""
    media = getattr(tw, "media", None)
    out: List[dict] = []
    if media is None:
        return out
    for photo in getattr(media, "photos", None) or []:
        url = str(getattr(photo, "url", "") or "")
        if url:
            out.append({"type": "photo", "url": url, "width": 0, "height": 0})
    for video in getattr(media, "videos", None) or []:
        url = str(getattr(video, "thumbnailUrl", "") or "")
        if url:
            out.append({"type": "video", "url": url, "width": 0, "height": 0})
    for gif in getattr(media, "animated", None) or []:
        url = str(getattr(gif, "thumbnailUrl", "") or "")
        if url:
            out.append({"type": "gif", "url": url, "width": 0, "height": 0})
    return out


def _extract_urls(tw: Any) -> List[str]:
    """Pull outbound links (expanded URLs) into a flat list of strings. Pure."""
    out: List[str] = []
    for link in getattr(tw, "links", None) or []:
        url = getattr(link, "url", None)
        if url:
            out.append(str(url))
    return out


def _created_at(tw: Any) -> str:
    """ISO-8601 string for the tweet's ``date`` (a ``datetime`` in twscrape)."""
    date = getattr(tw, "date", None)
    if date is None:
        return ""
    iso = getattr(date, "isoformat", None)
    return iso() if callable(iso) else str(date)


def tweet_to_post(tw: Any, handle: str) -> Post:
    """Map a ``twscrape.Tweet`` to the project's :class:`Post`. Pure.

    Long-form bodies arrive inline in ``rawContent`` (twscrape's note_tweet
    fallback), so the X-Article fields stay empty on this path — no separate
    article call is needed.
    """
    tweet_id = str(getattr(tw, "id", "") or "")
    permalink = str(getattr(tw, "url", "") or "")
    if not permalink:
        handle_path = _urlquote(handle, safe="")
        permalink = (
            f"https://x.com/{handle_path}/status/{tweet_id}"
            if tweet_id
            else f"https://x.com/{handle_path}"
        )
    return Post(
        text=str(getattr(tw, "rawContent", "") or ""),
        created_at=_created_at(tw),
        likes=_to_int(getattr(tw, "likeCount", 0)),
        retweets=_to_int(getattr(tw, "retweetCount", 0)),
        permalink=permalink,
        id=tweet_id,
        handle=handle,
        replies=_to_int(getattr(tw, "replyCount", 0)),
        quotes=_to_int(getattr(tw, "quoteCount", 0)),
        views=_to_int(getattr(tw, "viewCount", 0)),
        bookmarks=_to_int(getattr(tw, "bookmarkedCount", 0)),
        media=_extract_media(tw),
        urls=_extract_urls(tw),
        lang=str(getattr(tw, "lang", "") or ""),
        article_title="",
        article_text="",
    )


def _display_name(tweets: List[Any], handle: str) -> str:
    """Read the author display name off the first tweet's user; else ``@handle``."""
    for tw in tweets:
        user = getattr(tw, "user", None)
        if user is not None:
            name = getattr(user, "displayname", None) or getattr(user, "username", None)
            if name:
                return str(name)
    return "@" + handle


# ── Backend ───────────────────────────────────────────────────────────────────


class TwscrapeBackend:
    """In-process X fetch backend over the ``twscrape`` library (opt-in)."""

    name = "twscrape"

    def __init__(
        self,
        db_path: Any = None,
        config: Any = None,
        twscrape_module: Any = None,
    ) -> None:
        # Lazy import (or injected fake) — selecting this backend without the
        # ``native-x`` extra raises a clear remediation here, not deep in a fetch.
        self._twscrape = twscrape_module if twscrape_module is not None else _load_twscrape()
        self._db_path = str(db_path) if db_path else str(_default_db_path())
        self._config = config
        self._no_account_error = getattr(self._twscrape, "NoAccountError", None)
        self._api: Any = None
        self._seeded = False
        self._lock = threading.Lock()

    # -- account setup (cookie seed, once) --

    def _ensure_api(self) -> Any:
        """Build the twscrape ``API`` and seed the account once (thread-safe).

        ``twscrape`` opens a fresh SQLite connection per operation, so the seeded
        account written here is visible to every worker thread's own
        ``asyncio.run`` loop. Seeding is idempotent across process restarts that
        reuse the same DB file.
        """
        with self._lock:
            if self._api is None:
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
                self._api = self._twscrape.API(self._db_path, raise_when_no_account=True)
            if not self._seeded:
                # Bound the seed like the rest of the backend — an add_account that
                # blocks on I/O would otherwise stall every worker waiting on
                # ``self._lock`` until the batch deadline (no inner timeout here).
                asyncio.run(asyncio.wait_for(self._seed(), timeout=PREFLIGHT_TIMEOUT))
                self._seeded = True
            return self._api

    async def _seed(self) -> None:
        """Seed the burner account from cookies — no login (KTD3, R3/R8)."""
        auth_token, ct0 = load_cookies(self._config)
        cookies = f"auth_token={auth_token}; ct0={ct0}"
        try:
            await self._api.pool.add_account(
                "agent_reach", "x", "agent_reach@local", "x", cookies=cookies
            )
        except Exception as exc:  # noqa: BLE001 - benign dup vs. sanitized failure
            if "exist" in str(exc).lower():
                return  # account already seeded in a prior run — fine
            # twscrape's "invalid cookies" errors can echo the cookies= argument,
            # so never re-raise the raw exception — that would leak auth_token/ct0
            # into the captured AccountResult.error (R8). Raise a credential-free
            # error instead; ``from None`` also drops the leaky __context__ chain.
            raise RuntimeError("twscrape: failed to register account from cookies.") from None

    # -- XFetchBackend Protocol --

    def fetch_handle(
        self,
        handle: str,
        count: int,
        env: dict,
        timeout: int = 60,
        twitter_exe: Optional[str] = None,
    ) -> AccountResult:
        """Fetch one handle's recent original posts via twscrape (never raises, R5)."""
        fallback = "@" + handle
        try:
            # Only a definitive missing-cookie XBoardError is a whole-run
            # precondition allowed to propagate; any other setup failure (rejected
            # cookies, locked DB, seed timeout) is captured per-handle, never raised
            # raw out of fetch_handle (R5) and already sanitized of credentials (R8).
            api = self._ensure_api()
        except XBoardError:
            raise
        except Exception as exc:  # noqa: BLE001 - R5: setup failure is per-handle
            return AccountResult(
                handle, fallback, [], f"twscrape account setup failed: {_short(str(exc))}", 0
            )
        try:
            return asyncio.run(self._fetch_async(api, handle, count, timeout))
        except asyncio.TimeoutError:
            return AccountResult(handle, fallback, [], f"Timed out after {timeout}s.", 0)
        except Exception as exc:  # noqa: BLE001 - R5: capture, never propagate
            if self._is_no_account(exc):
                return AccountResult(
                    handle, fallback, [],
                    "twscrape: no usable account (rate-limited or auth-failed).", 0,
                )
            return AccountResult(handle, fallback, [], f"twscrape fetch failed: {_short(str(exc))}", 0)

    async def _fetch_async(
        self, api: Any, handle: str, count: int, timeout: int
    ) -> AccountResult:
        """The async fetch body, bounded by a cooperative per-handle timeout (R4)."""

        async def _inner() -> AccountResult:
            user = await api.user_by_login(handle)
            if user is None:
                return AccountResult(
                    handle, "@" + handle, [],
                    "User not found (may be suspended, renamed, or protected).", 0,
                )
            buffer = max(count * 2, count + 10)
            tweets: List[Any] = []
            async for tw in api.user_tweets(user.id, limit=buffer):
                tweets.append(tw)
            originals = filter_original_tweets(tweets)[:count]
            posts = [tweet_to_post(tw, handle) for tw in originals]
            display = _display_name(tweets, handle)
            return AccountResult(handle, display, posts, None, len(posts))

        return await asyncio.wait_for(_inner(), timeout=timeout)

    def fetch_article_text(
        self,
        tweet_id: str,
        env: dict,
        timeout: int = 60,
        twitter_exe: Optional[str] = None,
    ) -> str:
        """No separate article call — twscrape inlines the long-form body in
        ``rawContent`` (already mapped into ``Post.text``)."""
        return ""

    def preflight(
        self,
        env: dict,
        twitter_exe: Optional[str],
        timeout: int = PREFLIGHT_TIMEOUT,
    ) -> None:
        """Whole-run auth gate (fail-open on ambiguity, like ``_preflight_auth``).

        Building + seeding the account surfaces a *definitive* missing-cookie
        problem as :class:`XBoardError` (a whole-run precondition) before fan-out;
        any other hiccup is logged and tolerated so a flaky probe never masks an
        otherwise-working fetch.
        """
        try:
            self._ensure_api()
        except XBoardError:
            raise
        except Exception as exc:  # noqa: BLE001 - fail open
            logger.debug("twscrape preflight inconclusive ({}); proceeding.", exc)

    # -- helpers --

    def _is_no_account(self, exc: Exception) -> bool:
        """Classify a twscrape ``NoAccountError`` (rate-limited/auth-failed out)."""
        if self._no_account_error is not None and isinstance(exc, self._no_account_error):
            return True
        return "no account" in str(exc).lower()


def make_twscrape_backend() -> TwscrapeBackend:
    """Factory used by ``x_fetch._BACKENDS`` (lazy to avoid a circular import)."""
    return TwscrapeBackend()
