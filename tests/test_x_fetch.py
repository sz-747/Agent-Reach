# -*- coding: utf-8 -*-
"""Tests for the shared fetch + map layer (agent_reach/x_fetch.py).

These exercise the module via its package import path (the path the MCP server
uses), complementing tests/test_x_board.py which exercises the same code through
the ``import x_board`` back-compat surface.
"""

import json
import threading
import time

import pytest

from agent_reach import x_fetch
from agent_reach.x_fetch import (
    AccountResult,
    Post,
    XBoardError,
    build_subprocess_env,
    fetch_accounts,
    fetch_article_text,
    fetch_handle,
    filter_original_posts,
    normalize_post,
    parse_follow_list,
    post_to_dict,
    resolve_handles,
)

# The full stable JSON schema the MCP consumers depend on (kept in sync with
# tests/test_mcp_fetch.py::POST_SCHEMA_KEYS).
POST_SCHEMA_KEYS = {
    "id", "handle", "text", "created_at", "url",
    "likes", "retweets", "replies", "quotes", "views", "bookmarks",
    "media", "urls", "lang", "is_article", "article_title", "article_text",
}


def _tweet(tid="111", text="hello world", name="Display Name", screen="someone", **extra):
    d = {
        "id": tid,
        "text": text,
        "author": {"id": "1", "name": name, "screenName": screen},
        "metrics": {"likes": 5, "retweets": 2},
        "createdAtISO": "2026-06-05T10:00:00+00:00",
        "isRetweet": False,
    }
    d.update(extra)
    return d


def _envelope(items):
    return {"ok": True, "schema_version": "1", "data": items}


class _FakeProc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


# ── Post enrichment / positional compatibility ───────────────────────────────


class TestPostShape:
    def test_positional_construction_still_works(self):
        # Pre-existing call sites build Post with five positional args.
        post = Post("hi", "2026-06-05T11:00:00+00:00", 1, 2, "https://x.com/a/status/1")
        assert post.text == "hi"
        assert post.permalink == "https://x.com/a/status/1"
        assert post.id == ""
        assert post.handle == ""

    def test_normalize_post_populates_id_and_handle(self):
        post = normalize_post(_tweet(tid="12345", text="hi"), "OpenAI")
        assert post.id == "12345"
        assert post.handle == "OpenAI"
        assert post.permalink == "https://x.com/OpenAI/status/12345"
        assert post.text == "hi"
        assert post.likes == 5
        assert post.retweets == 2


# ── filter_original_posts (R4) ───────────────────────────────────────────────


class TestFilterOriginalPosts:
    def test_drops_reply_and_repost_keeps_original(self):
        items = [
            _tweet(tid="1", text="an original"),
            _tweet(tid="2", isRetweet=True),
            _tweet(tid="3", text="@friend a reply"),
        ]
        kept = filter_original_posts(items)
        assert [i["id"] for i in kept] == ["1"]


# ── resolve_handles ──────────────────────────────────────────────────────────


class TestResolveHandles:
    def test_cleans_explicit_list_without_reading_file(self, tmp_path):
        missing = tmp_path / "nope.txt"  # must NOT be read
        assert resolve_handles(["@A", "a", "# x", "b"], missing) == ["A", "b"]

    def test_falls_back_to_file_when_handles_empty(self, tmp_path):
        f = tmp_path / "follow.txt"
        f.write_text("@OpenAI\nsama\n", encoding="utf-8")
        assert resolve_handles(None, f) == ["OpenAI", "sama"]
        assert resolve_handles([], f) == ["OpenAI", "sama"]

    def test_missing_file_with_no_handles_raises(self, tmp_path):
        with pytest.raises(XBoardError):
            resolve_handles(None, tmp_path / "missing.txt")


# ── build_subprocess_env (R8) ────────────────────────────────────────────────


class TestBuildSubprocessEnv:
    def test_injects_cookies_and_utf8(self):
        env = build_subprocess_env("auth-x", "ct0-y")
        assert env["TWITTER_AUTH_TOKEN"] == "auth-x"
        assert env["TWITTER_CT0"] == "ct0-y"
        assert env["PYTHONUTF8"] == "1"


# ── fetch_accounts orchestration (R5) ────────────────────────────────────────


class TestFetchAccounts:
    def test_loads_cookies_once_and_fetches_each_handle(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")
        monkeypatch.setattr(x_fetch, "_preflight_auth", lambda *a, **k: None)
        seen = []

        def fake_fetch(handle, count, env, timeout=60, twitter_exe=None):
            seen.append((handle, count, env.get("TWITTER_AUTH_TOKEN"), twitter_exe))
            return AccountResult(handle, "@" + handle, [], None, 0)

        monkeypatch.setattr(x_fetch, "fetch_handle", fake_fetch)
        results = fetch_accounts(["a", "b"], 7)
        # Results stay in input order (the public contract); the fetch *order* is
        # no longer deterministic once U1 runs handles concurrently.
        assert [r.handle for r in results] == ["a", "b"]
        assert sorted(s[0] for s in seen) == ["a", "b"]
        assert all(s[1] == 7 for s in seen)               # count threaded through
        assert all(s[2] == "auth" for s in seen)          # cookies in env
        assert all(s[3] == "twitter" for s in seen)       # exe resolved once

    def test_no_cookies_raises(self, monkeypatch):
        def boom(*a, **k):
            raise XBoardError("No Twitter/X cookies found")

        monkeypatch.setattr(x_fetch, "load_cookies", boom)
        with pytest.raises(XBoardError):
            fetch_accounts(["a"], 5)

    def test_partial_failure_is_captured_not_raised(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")

        def fake_run(cmd, **kwargs):
            if cmd[1] == "status":  # the U3 auth pre-flight
                return _FakeProc(stdout="ok: true")
            handle = cmd[2]
            if handle == "bad":
                return _FakeProc(stdout="", stderr="boom", returncode=1)
            return _FakeProc(stdout=json.dumps(_envelope([_tweet(name=handle, screen=handle)])))

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        results = fetch_accounts(["good", "bad"], 5)
        by_handle = {r.handle: r for r in results}
        assert by_handle["good"].error is None
        assert by_handle["good"].fetched_count == 1
        assert by_handle["bad"].error is not None
        assert by_handle["bad"].posts == []


# ── U1: bounded-concurrent fan-out ───────────────────────────────────────────


class TestConcurrentFanout:
    def _quiet_preconditions(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")
        monkeypatch.setattr(x_fetch, "_preflight_auth", lambda *a, **k: None)

    def test_handles_fetched_concurrently(self, monkeypatch):
        # N == MAX_FETCH_CONCURRENCY handles each "take" 0.2s; concurrent wall
        # time is ~one slot (0.2s), not the serial sum (~1.0s).
        self._quiet_preconditions(monkeypatch)

        def slow_fetch(handle, count, env, timeout=60, twitter_exe=None):
            time.sleep(0.2)
            return AccountResult(handle, "@" + handle, [], None, 0)

        monkeypatch.setattr(x_fetch, "fetch_handle", slow_fetch)
        handles = [f"h{i}" for i in range(x_fetch.MAX_FETCH_CONCURRENCY)]
        start = time.perf_counter()
        results = fetch_accounts(handles, 5)
        elapsed = time.perf_counter() - start
        assert [r.handle for r in results] == handles      # input order preserved
        assert elapsed < 0.6, f"fan-out not concurrent (took {elapsed:.2f}s)"

    def test_in_flight_subprocess_count_is_bounded(self, monkeypatch):
        # More handles than the cap → the real fetch_handle runs, but concurrent
        # subprocess calls never exceed MAX_FETCH_CONCURRENCY.
        self._quiet_preconditions(monkeypatch)
        lock = threading.Lock()
        state = {"current": 0, "max": 0}

        def fake_run(cmd, **kwargs):
            with lock:
                state["current"] += 1
                state["max"] = max(state["max"], state["current"])
            time.sleep(0.05)
            with lock:
                state["current"] -= 1
            return _FakeProc(stdout=json.dumps(_envelope([_tweet(screen=cmd[2])])))

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        handles = [f"h{i}" for i in range(12)]
        results = fetch_accounts(handles, 5)
        assert len(results) == 12
        assert all(r.error is None for r in results)
        assert state["max"] <= x_fetch.MAX_FETCH_CONCURRENCY
        assert state["max"] >= 2  # actually ran in parallel, not serially

    def test_article_fetches_stay_within_bound(self, monkeypatch):
        # Article-bearing handles trigger a second `article` subprocess per post;
        # because those run inside each worker, total in-flight stays bounded.
        self._quiet_preconditions(monkeypatch)
        lock = threading.Lock()
        state = {"current": 0, "max": 0}

        def fake_run(cmd, **kwargs):
            with lock:
                state["current"] += 1
                state["max"] = max(state["max"], state["current"])
            time.sleep(0.03)
            with lock:
                state["current"] -= 1
            if cmd[1] == "article":
                return _FakeProc(stdout=json.dumps(
                    {"ok": True, "data": {"id": cmd[2], "articleText": "BODY"}}))
            items = [_tweet(tid="100", text="https://t.co/x", screen=cmd[2], articleTitle="Title")]
            return _FakeProc(stdout=json.dumps(_envelope(items)))

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        handles = [f"h{i}" for i in range(8)]
        results = fetch_accounts(handles, 5)
        assert all(r.posts[0].article_text == "BODY" for r in results)
        assert state["max"] <= x_fetch.MAX_FETCH_CONCURRENCY

    def test_one_hung_handle_hits_batch_deadline(self, monkeypatch):
        # A single slow handle must not stall the wave: it gets a deadline error
        # while the rest complete.
        self._quiet_preconditions(monkeypatch)
        monkeypatch.setattr(x_fetch, "BATCH_DEADLINE_SLACK", 0)

        def fetch(handle, count, env, timeout=60, twitter_exe=None):
            if handle == "slow":
                time.sleep(0.6)
            return AccountResult(handle, "@" + handle, [_tweet_post(handle)], None, 1)

        monkeypatch.setattr(x_fetch, "fetch_handle", fetch)
        results = fetch_accounts(["fast", "slow"], 5, timeout=0.2)
        by_handle = {r.handle: r for r in results}
        assert by_handle["fast"].error is None
        assert by_handle["fast"].posts
        assert by_handle["slow"].error is not None
        assert "deadline" in by_handle["slow"].error.lower()

    def test_worker_exception_becomes_account_error(self, monkeypatch):
        # If a worker somehow raises (fetch_handle is normally never-raise), the
        # batch still returns a captured per-handle error instead of blowing up.
        self._quiet_preconditions(monkeypatch)

        def boom(handle, count, env, timeout=60, twitter_exe=None):
            if handle == "bad":
                raise RuntimeError("unexpected")
            return AccountResult(handle, "@" + handle, [], None, 0)

        monkeypatch.setattr(x_fetch, "fetch_handle", boom)
        results = fetch_accounts(["ok", "bad"], 5)
        by_handle = {r.handle: r for r in results}
        assert by_handle["ok"].error is None
        assert by_handle["bad"].error is not None


def _tweet_post(handle):
    return Post("hi", "2026-06-05T10:00:00+00:00", 0, 0, f"https://x.com/{handle}/status/1")


# ── U3: auth pre-flight (_preflight_auth) ────────────────────────────────────


class TestAuthPreflight:
    def test_authenticated_proceeds_to_fanout(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")
        fetched = []

        def fake_run(cmd, **kwargs):
            if cmd[1] == "status":
                return _FakeProc(stdout="ok: true")
            fetched.append(cmd[2])
            return _FakeProc(stdout=json.dumps(_envelope([_tweet(screen=cmd[2])])))

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        results = fetch_accounts(["a", "b"], 5)
        assert fetched == ["a", "b"] or sorted(fetched) == ["a", "b"]
        assert all(r.error is None for r in results)

    def test_expired_session_raises_and_skips_fanout(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")
        fetched = []

        def fake_run(cmd, **kwargs):
            if cmd[1] == "status":
                return _FakeProc(stdout="status: not_authenticated", returncode=0)
            fetched.append(cmd[2])  # must never be reached
            return _FakeProc(stdout=json.dumps(_envelope([_tweet()])))

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        with pytest.raises(XBoardError) as exc:
            fetch_accounts(["a", "b"], 5)
        msg = str(exc.value).lower()
        assert "authenticated" in msg or "cookies" in msg
        assert "configure" in msg
        assert fetched == []  # the fan-out was never attempted

    def test_inconclusive_status_fails_open(self, monkeypatch):
        # A status probe that raises/times out must not block a working fetch.
        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")

        def fake_run(cmd, **kwargs):
            if cmd[1] == "status":
                raise x_fetch.subprocess.TimeoutExpired(cmd="twitter", timeout=15)
            return _FakeProc(stdout=json.dumps(_envelope([_tweet(screen=cmd[2])])))

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        results = fetch_accounts(["a"], 5)
        assert results[0].error is None
        assert results[0].posts

    def test_unknown_status_output_fails_open(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")

        def fake_run(cmd, **kwargs):
            if cmd[1] == "status":
                return _FakeProc(stdout="some unrelated banner", returncode=0)
            return _FakeProc(stdout=json.dumps(_envelope([_tweet(screen=cmd[2])])))

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        results = fetch_accounts(["a"], 5)
        assert results[0].error is None

    def test_no_exe_skips_preflight(self, monkeypatch):
        # Missing binary is a per-handle concern; pre-flight must not raise on it.
        ran = {"status": False}

        def fake_run(cmd, **kwargs):
            if cmd[1] == "status":
                ran["status"] = True
            return _FakeProc(stdout="ok: true")

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        x_fetch._preflight_auth({}, None)  # no exe → returns without running status
        assert ran["status"] is False


# ── parse_follow_list via the package path ───────────────────────────────────


class TestParseFollowListPackagePath:
    def test_dedupes_and_strips(self, tmp_path):
        f = tmp_path / "follow.txt"
        f.write_text("@OpenAI\n# note\nopenai\nsama\n", encoding="utf-8")
        assert parse_follow_list(f) == ["OpenAI", "sama"]


# ── fetch_handle smoke via package path ──────────────────────────────────────


class TestFetchHandlePackagePath:
    def test_success_normalizes_with_id_and_handle(self, monkeypatch):
        proc = _FakeProc(stdout=json.dumps(_envelope([_tweet(tid="42", text="yo")])))
        monkeypatch.setattr(x_fetch.subprocess, "run", lambda *a, **k: proc)
        res = fetch_handle("OpenAI", 5, {}, twitter_exe="twitter")
        assert res.error is None
        assert res.posts[0].id == "42"
        assert res.posts[0].handle == "OpenAI"
        assert res.posts[0].text == "yo"


# ── Rich-content enrichment (media / links / full metrics / lang) ─────────────


class TestPostEnrichment:
    def test_normalize_reads_rich_fields(self):
        item = _tweet(
            tid="9", text="hi",
            media=[{"type": "photo", "url": "https://pbs.x/img.jpg", "width": 1200, "height": 800}],
            urls=["https://example.com/post"],
            lang="en",
            metrics={"likes": 5, "retweets": 2, "replies": 3, "quotes": 1, "views": 1000, "bookmarks": 4},
        )
        p = normalize_post(item, "acct")
        assert (p.replies, p.quotes, p.views, p.bookmarks) == (3, 1, 1000, 4)
        assert p.media == [{"type": "photo", "url": "https://pbs.x/img.jpg", "width": 1200, "height": 800}]
        assert p.urls == ["https://example.com/post"]
        assert p.lang == "en"
        assert p.article_title == "" and p.article_text == ""

    def test_missing_rich_fields_default_safely(self):
        p = normalize_post({"id": "1", "text": "bare"}, "acct")
        assert p.media == [] and p.urls == [] and p.lang == ""
        assert (p.replies, p.quotes, p.views, p.bookmarks) == (0, 0, 0, 0)

    def test_malformed_media_entries_skipped(self):
        item = _tweet(tid="1", media=["not-a-dict", {"type": "photo"}, {"url": "https://ok/i.jpg"}])
        p = normalize_post(item, "acct")
        # only the entry carrying a url survives
        assert p.media == [{"type": "media", "url": "https://ok/i.jpg", "width": 0, "height": 0}]

    def test_post_to_dict_has_full_stable_schema(self):
        d = post_to_dict(normalize_post(_tweet(tid="1"), "acct"))
        assert set(d.keys()) == POST_SCHEMA_KEYS
        assert d["is_article"] is False


# ── X Article detection + body fetch ─────────────────────────────────────────


class TestFetchArticleText:
    def test_success_returns_body(self, monkeypatch):
        out = {"ok": True, "schema_version": "1",
               "data": {"id": "5", "articleTitle": "T", "articleText": "BODY"}}
        monkeypatch.setattr(x_fetch.subprocess, "run", lambda *a, **k: _FakeProc(stdout=json.dumps(out)))
        assert fetch_article_text("5", {}, twitter_exe="twitter") == "BODY"

    def test_error_envelope_returns_empty(self, monkeypatch):
        out = {"ok": False, "error": {"code": "not_found", "message": "no article"}}
        monkeypatch.setattr(x_fetch.subprocess, "run",
                            lambda *a, **k: _FakeProc(stdout=json.dumps(out), returncode=1))
        assert fetch_article_text("5", {}, twitter_exe="twitter") == ""

    def test_no_exe_returns_empty(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: None)
        assert fetch_article_text("5", {}, twitter_exe=None) == ""

    def test_empty_id_returns_empty(self):
        assert fetch_article_text("", {}, twitter_exe="twitter") == ""

    def test_timeout_returns_empty(self, monkeypatch):
        def boom(*a, **k):
            raise x_fetch.subprocess.TimeoutExpired(cmd="twitter", timeout=60)

        monkeypatch.setattr(x_fetch.subprocess, "run", boom)
        assert fetch_article_text("5", {}, twitter_exe="twitter") == ""


class TestFetchHandleArticles:
    def test_article_post_gets_body_via_extra_call(self, monkeypatch):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd[1])
            if cmd[1] == "user-posts":
                items = [_tweet(tid="100", text="https://t.co/x", articleTitle="The Long Game")]
                return _FakeProc(stdout=json.dumps(_envelope(items)))
            if cmd[1] == "article":
                out = {"ok": True, "data": {"id": cmd[2], "articleText": "FULL BODY HERE"}}
                return _FakeProc(stdout=json.dumps(out))
            return _FakeProc(stdout="{}")

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        res = fetch_handle("acct", 5, {}, twitter_exe="twitter")
        post = res.posts[0]
        assert post.article_title == "The Long Game"
        assert post.article_text == "FULL BODY HERE"
        assert "article" in calls  # the extra body call fired
        assert post_to_dict(post)["is_article"] is True

    def test_non_article_makes_no_extra_call(self, monkeypatch):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd[1])
            return _FakeProc(stdout=json.dumps(_envelope([_tweet(tid="1", text="normal")])))

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        res = fetch_handle("acct", 5, {}, twitter_exe="twitter")
        assert res.posts[0].article_text == ""
        assert calls == ["user-posts"]  # no article probe for ordinary posts

    def test_article_body_fetch_failure_is_non_fatal(self, monkeypatch):
        def fake_run(cmd, **kwargs):
            if cmd[1] == "article":
                return _FakeProc(stdout=json.dumps({"ok": False, "error": {"code": "not_found"}}), returncode=1)
            items = [_tweet(tid="100", text="https://t.co/x", articleTitle="Title Only")]
            return _FakeProc(stdout=json.dumps(_envelope(items)))

        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)
        res = fetch_handle("acct", 5, {}, twitter_exe="twitter")
        assert res.error is None  # the post still comes through
        assert res.posts[0].article_title == "Title Only"
        assert res.posts[0].article_text == ""  # body just empty


# ── U2: upstream payload drift detection ──────────────────────────────────────


class TestDriftDetection:
    # ── pure helpers: dependency-free fingerprint path ──
    def test_valid_items_are_not_drift_fingerprint(self):
        items = [_tweet(tid="1"), _tweet(tid="2")]
        assert x_fetch._drift_reason_fingerprint(items) is None

    def test_alternate_keys_pass_fingerprint(self):
        # raw x.com naming (id_str / full_text) must still be recognized as tweets
        items = [{"id_str": "1", "full_text": "hi"}, {"id_str": "2", "full_text": "yo"}]
        assert x_fetch._drift_reason_fingerprint(items) is None

    def test_all_malformed_is_drift_fingerprint(self):
        items = [{"foo": "bar"}, {"baz": 1}, "not-a-dict"]
        assert x_fetch._drift_reason_fingerprint(items) is not None

    def test_single_odd_entry_is_not_drift(self):
        # one weird entry among healthy tweets must not raise a false alarm
        items = [_tweet(tid="1"), _tweet(tid="2"), {"promo": True}]
        assert x_fetch._drift_reason_fingerprint(items) is None

    def test_strict_majority_required_for_drift(self):
        # exactly half malformed is NOT a strict majority → not drift
        items = [_tweet(tid="1"), _tweet(tid="2"), {"x": 1}, {"y": 2}]
        assert x_fetch._drift_reason_fingerprint(items) is None
        # one more bad tips it over the majority line → drift
        items.append({"z": 3})
        assert x_fetch._drift_reason_fingerprint(items) is not None

    def test_empty_payload_is_not_drift(self):
        assert x_fetch._detect_drift([]) is None

    # ── pydantic path (optional [validation] extra) ──
    def test_pydantic_path_matches_fingerprint_semantics(self):
        pytest.importorskip("pydantic")
        bad = [{"foo": "bar"}, {"baz": 1}]
        assert x_fetch._drift_reason_pydantic(bad) is not None
        good = [_tweet(tid="1"), {"id_str": "2", "full_text": "y"}]
        assert x_fetch._drift_reason_pydantic(good) is None

    # ── integration through fetch_handle (forced fingerprint path) ──
    def test_empty_account_stays_truthful_not_drift(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "_HAS_PYDANTIC", False)
        proc = _FakeProc(stdout=json.dumps(_envelope([])))
        monkeypatch.setattr(x_fetch.subprocess, "run", lambda *a, **k: proc)
        res = fetch_handle("acct", 5, {}, twitter_exe="twitter")
        assert res.posts == []
        assert "shape changed" not in (res.error or "")
        assert "empty" in (res.error or "").lower()

    def test_drifted_payload_sets_loud_error(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "_HAS_PYDANTIC", False)
        mangled = {"ok": True, "schema_version": "1", "data": [{"weird": 1}, {"also": 2}]}
        monkeypatch.setattr(x_fetch.subprocess, "run",
                            lambda *a, **k: _FakeProc(stdout=json.dumps(mangled)))
        res = fetch_handle("acct", 5, {}, twitter_exe="twitter")
        assert res.posts == []
        assert res.error is not None
        assert "shape changed" in res.error.lower()

    def test_valid_payload_still_normalizes(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "_HAS_PYDANTIC", False)
        proc = _FakeProc(stdout=json.dumps(_envelope([_tweet(tid="9", text="hi")])))
        monkeypatch.setattr(x_fetch.subprocess, "run", lambda *a, **k: proc)
        res = fetch_handle("acct", 5, {}, twitter_exe="twitter")
        assert res.error is None
        assert res.posts[0].id == "9"

    def test_drift_error_leaks_no_credentials(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "_HAS_PYDANTIC", False)
        mangled = {"ok": True, "data": [{"weird": 1}, {"x": 2}]}
        monkeypatch.setattr(x_fetch.subprocess, "run",
                            lambda *a, **k: _FakeProc(stdout=json.dumps(mangled)))
        res = fetch_handle("acct", 5, {}, twitter_exe="twitter")
        err = res.error or ""
        assert "auth_token" not in err and "ct0" not in err


# ── U6: pluggable fetch backend ───────────────────────────────────────────────


class _RecordingBackend:
    """A minimal XFetchBackend that records calls and returns canned domain objects.

    Satisfies the structural Protocol (fetch_handle / fetch_article_text /
    preflight) without shelling out — it ignores env/twitter_exe, as a non-CLI
    backend is allowed to.
    """

    name = "recording"

    def __init__(self, raises=None):
        self.handles_seen = []
        self.preflight_called = False
        self._raises = raises

    def fetch_handle(self, handle, count, env, timeout=60, twitter_exe=None):
        self.handles_seen.append(handle)
        if self._raises is not None:
            raise self._raises
        return AccountResult(handle, "@" + handle, [_tweet_post(handle)], None, 1)

    def fetch_article_text(self, tweet_id, env, timeout=60, twitter_exe=None):
        return ""

    def preflight(self, env, twitter_exe, timeout=x_fetch.PREFLIGHT_TIMEOUT):
        self.preflight_called = True


class TestPluggableBackend:
    def _quiet_auth(self, monkeypatch):
        # The cookie/binary preconditions are twitter-cli's; silence them so the
        # injected backend is what's under test, not auth plumbing.
        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")

    def test_default_backend_is_twitter_cli(self):
        from agent_reach.config import DEFAULT_X_BACKEND

        backend = x_fetch.get_backend(name=DEFAULT_X_BACKEND)
        assert isinstance(backend, x_fetch.TwitterCliBackend)
        assert backend.name == "twitter_cli"

    def test_no_config_key_resolves_to_default(self, tmp_path):
        from agent_reach.config import Config

        cfg = Config(config_path=tmp_path / "config.yaml")  # empty, no x_backend
        assert isinstance(x_fetch.get_backend(config=cfg), x_fetch.TwitterCliBackend)

    def test_default_backend_satisfies_protocol(self):
        assert isinstance(x_fetch.TwitterCliBackend(), x_fetch.XFetchBackend)
        assert isinstance(_RecordingBackend(), x_fetch.XFetchBackend)

    def test_explicit_backend_is_driven_by_fetch_accounts(self, monkeypatch):
        self._quiet_auth(monkeypatch)
        backend = _RecordingBackend()
        results = fetch_accounts(["a", "b"], 5, backend=backend)
        assert backend.preflight_called is True            # backend preflight ran
        assert sorted(backend.handles_seen) == ["a", "b"]  # both handles dispatched
        assert [r.handle for r in results] == ["a", "b"]   # input order preserved

    def test_backend_selected_via_config(self, monkeypatch, tmp_path):
        from agent_reach.config import Config

        monkeypatch.setitem(x_fetch._BACKENDS, "recording", _RecordingBackend)
        cfg = Config(config_path=tmp_path / "config.yaml")
        cfg.set("x_backend", "recording")
        assert isinstance(x_fetch.get_backend(config=cfg), _RecordingBackend)

    def test_unknown_backend_falls_back_to_default(self, tmp_path):
        from agent_reach.config import Config

        cfg = Config(config_path=tmp_path / "config.yaml")
        cfg.set("x_backend", "nonexistent-backend")
        assert isinstance(x_fetch.get_backend(config=cfg), x_fetch.TwitterCliBackend)

    def test_misbehaving_backend_error_is_captured_not_raised(self, monkeypatch):
        # A backend that raises (violating never-raise) must still surface as a
        # per-handle AccountResult.error — the orchestrator enforces R5.
        self._quiet_auth(monkeypatch)
        backend = _RecordingBackend(raises=RuntimeError("backend kaboom"))
        results = fetch_accounts(["a"], 5, backend=backend)  # must not raise
        assert results[0].error is not None
        assert results[0].posts == []

    def test_returns_domain_objects_never_raw_dicts(self, monkeypatch):
        # Anti-corruption boundary: fetch_accounts hands back our domain types.
        self._quiet_auth(monkeypatch)
        results = fetch_accounts(["openai"], 5, backend=_RecordingBackend())
        assert isinstance(results[0], AccountResult)
        assert results[0].posts and all(isinstance(p, Post) for p in results[0].posts)
