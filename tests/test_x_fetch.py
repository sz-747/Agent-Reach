# -*- coding: utf-8 -*-
"""Tests for the shared fetch + map layer (agent_reach/x_fetch.py).

These exercise the module via its package import path (the path the MCP server
uses), complementing tests/test_x_board.py which exercises the same code through
the ``import x_board`` back-compat surface.
"""

import json

import pytest

from agent_reach import x_fetch
from agent_reach.x_fetch import (
    AccountResult,
    Post,
    XBoardError,
    build_subprocess_env,
    fetch_accounts,
    fetch_handle,
    filter_original_posts,
    normalize_post,
    parse_follow_list,
    resolve_handles,
)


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
        seen = []

        def fake_fetch(handle, count, env, timeout=60, twitter_exe=None):
            seen.append((handle, count, env.get("TWITTER_AUTH_TOKEN"), twitter_exe))
            return AccountResult(handle, "@" + handle, [], None, 0)

        monkeypatch.setattr(x_fetch, "fetch_handle", fake_fetch)
        results = fetch_accounts(["a", "b"], 7)
        assert [r.handle for r in results] == ["a", "b"]
        assert [s[0] for s in seen] == ["a", "b"]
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
