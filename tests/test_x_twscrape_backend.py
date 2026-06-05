# -*- coding: utf-8 -*-
"""Tests for the opt-in twscrape backend (agent_reach/x_backends/twscrape_backend.py).

``twscrape`` is an optional dependency and is *not* installed in CI, so every test
that needs a working backend injects a fake ``twscrape`` module (via the
``twscrape_module=`` constructor seam or by monkeypatching ``_load_twscrape``).
The selected-but-absent test deliberately uses the real, missing dependency.
"""

import asyncio
import types
from types import SimpleNamespace

import pytest

from agent_reach import x_fetch
from agent_reach.x_backends import twscrape_backend as tb
from agent_reach.x_backends.twscrape_backend import (
    TwscrapeBackend,
    filter_original_tweets,
    tweet_to_post,
)
from agent_reach.x_fetch import Post, XBoardError, XFetchBackend

# ── fake twscrape module ──────────────────────────────────────────────────────


class _NoAccountError(Exception):
    pass


def make_tweet(
    id="1", rawContent="hello world", likeCount=5, retweetCount=2, replyCount=1,
    quoteCount=3, viewCount=1000, bookmarkedCount=4, lang="en",
    inReplyToTweetId=None, retweetedTweet=None, url=None, date=None,
    displayname="Display Name", username="someone", media=None, links=None,
):
    user = SimpleNamespace(displayname=displayname, username=username)
    return SimpleNamespace(
        id=id, rawContent=rawContent, likeCount=likeCount, retweetCount=retweetCount,
        replyCount=replyCount, quoteCount=quoteCount, viewCount=viewCount,
        bookmarkedCount=bookmarkedCount, lang=lang, inReplyToTweetId=inReplyToTweetId,
        retweetedTweet=retweetedTweet, url=url or f"https://x.com/{username}/status/{id}",
        date=date, user=user, media=media, links=links,
    )


def build_fake_module(
    tweets=(), user_id="999", tweets_raises=None, user_raises=None,
    user_returns_none=False, tweet_sleep=0, add_account_raises=None,
):
    """Create a stand-in ``twscrape`` module with controllable behavior."""
    mod = types.ModuleType("twscrape")
    mod.NoAccountError = _NoAccountError
    added: list = []

    class FakePool:
        async def add_account(self, *args, cookies=None, **kwargs):
            added.append((args, cookies))
            if add_account_raises is not None:
                raise add_account_raises

    class FakeAPI:
        def __init__(self, db_path=None, raise_when_no_account=False, **kwargs):
            self.db_path = db_path
            self.raise_when_no_account = raise_when_no_account
            self.pool = FakePool()

        async def user_by_login(self, login):
            if user_raises is not None:
                raise user_raises
            if user_returns_none:
                return None
            return SimpleNamespace(id=user_id)

        async def user_tweets(self, uid, limit=20):
            if tweets_raises is not None:
                raise tweets_raises
            for tw in tweets:
                if tweet_sleep:
                    await asyncio.sleep(tweet_sleep)
                yield tw

    mod.API = FakeAPI
    mod._added = added  # type: ignore[attr-defined]
    return mod


@pytest.fixture
def quiet_cookies(monkeypatch):
    """Cookie load returns a fixed pair so seeding has no real config dependency."""
    monkeypatch.setattr(tb, "load_cookies", lambda *a, **k: ("AUTHTOK", "CT0TOK"))


def _backend(tmp_path, module, quiet_cookies=None):
    return TwscrapeBackend(db_path=tmp_path / "tw.db", twscrape_module=module)


# ── pure mapper / filter (test-first) ─────────────────────────────────────────


class TestTweetToPost:
    def test_maps_core_and_metric_fields(self):
        tw = make_tweet(id="42", rawContent="the body", likeCount=10, retweetCount=7)
        post = tweet_to_post(tw, "OpenAI")
        assert isinstance(post, Post)
        assert post.id == "42"
        assert post.handle == "OpenAI"
        assert post.text == "the body"
        assert post.likes == 10
        assert post.retweets == 7
        assert (post.replies, post.quotes, post.views, post.bookmarks) == (1, 3, 1000, 4)
        assert post.lang == "en"
        assert post.permalink == "https://x.com/someone/status/42"

    def test_builds_permalink_when_url_missing(self):
        tw = make_tweet(id="9")
        tw.url = ""  # force a genuinely empty url (note_tweet / partial payloads)
        post = tweet_to_post(tw, "Acct")
        assert post.permalink == "https://x.com/Acct/status/9"

    def test_created_at_from_datetime(self):
        from datetime import datetime, timezone

        tw = make_tweet(date=datetime(2026, 6, 5, 10, 0, 0, tzinfo=timezone.utc))
        post = tweet_to_post(tw, "a")
        assert post.created_at.startswith("2026-06-05T10:00:00")

    def test_media_and_urls_extracted(self):
        media = SimpleNamespace(
            photos=[SimpleNamespace(url="https://pbs.x/p.jpg")],
            videos=[SimpleNamespace(thumbnailUrl="https://pbs.x/v.jpg")],
            animated=[],
        )
        links = [SimpleNamespace(url="https://example.com/post")]
        post = tweet_to_post(make_tweet(media=media, links=links), "a")
        assert {"type": "photo", "url": "https://pbs.x/p.jpg", "width": 0, "height": 0} in post.media
        assert {"type": "video", "url": "https://pbs.x/v.jpg", "width": 0, "height": 0} in post.media
        assert post.urls == ["https://example.com/post"]

    def test_article_fields_empty_on_twscrape_path(self):
        post = tweet_to_post(make_tweet(), "a")
        assert post.article_title == "" and post.article_text == ""


class TestFilterOriginalTweets:
    def test_drops_reply_and_retweet_keeps_original(self):
        tweets = [
            make_tweet(id="1"),
            make_tweet(id="2", inReplyToTweetId="123"),
            make_tweet(id="3", retweetedTweet=SimpleNamespace(id="rt")),
        ]
        kept = filter_original_tweets(tweets)
        assert [t.id for t in kept] == ["1"]

    def test_empty_in_empty_out(self):
        assert filter_original_tweets([]) == []


# ── fetch_handle integration (mocked twscrape) ────────────────────────────────


class TestFetchHandle:
    def test_success_returns_original_posts_trimmed(self, tmp_path, quiet_cookies):
        tweets = [
            make_tweet(id="1", rawContent="first"),
            make_tweet(id="2", inReplyToTweetId="x"),     # reply → dropped
            make_tweet(id="3", rawContent="second"),
            make_tweet(id="4", rawContent="third"),
        ]
        backend = _backend(tmp_path, build_fake_module(tweets=tweets))
        res = backend.fetch_handle("someone", 2, {}, twitter_exe=None)
        assert res.error is None
        assert [p.id for p in res.posts] == ["1", "3"]  # originals only, trimmed to 2
        assert res.fetched_count == 2
        assert res.display_name == "Display Name"

    def test_cookie_seed_once_and_no_leak(self, tmp_path, quiet_cookies):
        module = build_fake_module(tweets=[make_tweet(id="1")])
        backend = _backend(tmp_path, module)
        res1 = backend.fetch_handle("a", 5, {}, twitter_exe=None)
        backend.fetch_handle("b", 5, {}, twitter_exe=None)
        # add_account called exactly once despite two fetches (seeded once).
        assert len(module._added) == 1
        _, cookies = module._added[0]
        assert "auth_token=AUTHTOK" in cookies and "ct0=CT0TOK" in cookies
        # No credential value leaks into returned domain objects (R3/R8).
        blob = repr(res1)
        assert "AUTHTOK" not in blob and "CT0TOK" not in blob

    def test_no_usable_account_is_captured_not_raised(self, tmp_path, quiet_cookies):
        module = build_fake_module(tweets_raises=_NoAccountError("no account available"))
        backend = _backend(tmp_path, module)
        res = backend.fetch_handle("a", 5, {}, twitter_exe=None)  # must not raise
        assert res.posts == []
        assert res.error is not None
        assert "no usable account" in res.error.lower()

    def test_unknown_user_is_captured_not_raised(self, tmp_path, quiet_cookies):
        module = build_fake_module(user_returns_none=True)
        backend = _backend(tmp_path, module)
        res = backend.fetch_handle("ghost", 5, {}, twitter_exe=None)
        assert res.posts == []
        assert res.error is not None
        assert "not found" in res.error.lower()

    def test_hung_fetch_times_out_within_timeout(self, tmp_path, quiet_cookies):
        # A tweet stream that sleeps far past the timeout must resolve to a
        # per-handle timeout error rather than hanging (R4).
        module = build_fake_module(tweets=[make_tweet(id="1")], tweet_sleep=5)
        backend = _backend(tmp_path, module)
        import time

        start = time.perf_counter()
        res = backend.fetch_handle("a", 5, {}, timeout=1, twitter_exe=None)
        elapsed = time.perf_counter() - start
        assert res.error is not None
        assert "timed out" in res.error.lower()
        assert elapsed < 4, f"timeout not enforced (took {elapsed:.2f}s)"

    def test_generic_failure_is_captured_not_raised(self, tmp_path, quiet_cookies):
        module = build_fake_module(user_raises=RuntimeError("kaboom"))
        backend = _backend(tmp_path, module)
        res = backend.fetch_handle("a", 5, {}, twitter_exe=None)
        assert res.error is not None
        assert res.posts == []

    def test_seed_failure_is_captured_not_raised(self, tmp_path, quiet_cookies):
        # A non-duplicate add_account failure (rejected cookies, locked DB) is an
        # account-setup error — it must be captured per-handle (R5), never raised
        # raw out of fetch_handle.
        module = build_fake_module(add_account_raises=RuntimeError("seed boom"))
        backend = _backend(tmp_path, module)
        res = backend.fetch_handle("a", 5, {}, twitter_exe=None)  # must not raise
        assert res.posts == []
        assert res.error is not None
        assert "account setup failed" in res.error.lower()

    def test_seed_failure_does_not_leak_cookies(self, tmp_path, quiet_cookies):
        # twscrape's "invalid cookies" errors can echo the cookies= argument; the
        # captured error must never carry auth_token/ct0 values (R8).
        leaky = RuntimeError("invalid cookies: auth_token=AUTHTOK; ct0=CT0TOK")
        module = build_fake_module(add_account_raises=leaky)
        backend = _backend(tmp_path, module)
        res = backend.fetch_handle("a", 5, {}, twitter_exe=None)
        assert res.error is not None
        assert "AUTHTOK" not in repr(res) and "CT0TOK" not in repr(res)


# ── opt-in fence + registration ───────────────────────────────────────────────


class TestOptInFence:
    def test_selected_but_absent_raises_native_x_hint(self, monkeypatch):
        # Simulate the extra being absent: _load_twscrape raises as it would on
        # a real ImportError.
        def boom():
            raise XBoardError(tb._NATIVE_X_HINT)

        monkeypatch.setattr(tb, "_load_twscrape", boom)
        with pytest.raises(XBoardError) as exc:
            TwscrapeBackend()
        assert "agent-reach[native-x]" in str(exc.value)

    def test_real_missing_dependency_message(self):
        # twscrape is genuinely not installed in CI — construction must raise the
        # remediation, never a bare ImportError.
        pytest.importorskip  # noqa: B018 - documents intent; no skip, we WANT absence
        try:
            import twscrape  # noqa: F401

            pytest.skip("twscrape is installed in this environment")
        except ImportError:
            pass
        with pytest.raises(XBoardError) as exc:
            TwscrapeBackend()
        assert "native-x" in str(exc.value)

    def test_get_backend_resolves_twscrape(self, monkeypatch):
        monkeypatch.setattr(tb, "_load_twscrape", lambda: build_fake_module())
        backend = x_fetch.get_backend(name="twscrape")
        assert isinstance(backend, TwscrapeBackend)
        assert isinstance(backend, XFetchBackend)
        assert backend.name == "twscrape"

    def test_satisfies_protocol(self, monkeypatch):
        monkeypatch.setattr(tb, "_load_twscrape", lambda: build_fake_module())
        assert isinstance(TwscrapeBackend(), XFetchBackend)
