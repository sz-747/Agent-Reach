# -*- coding: utf-8 -*-
"""Tests for the MCP fetch tools (agent_reach/integrations/mcp_server.py).

The tool *logic* lives in module-level helpers (_run_fetch_follows /
_run_fetch_user_posts) so it is testable without the ``mcp`` package installed.
The list_tools wiring test is guarded by importorskip("mcp").
"""

import json

import pytest

from agent_reach.integrations import mcp_server
from agent_reach.x_fetch import AccountResult, Post

POST_SCHEMA_KEYS = {
    "id", "handle", "text", "created_at", "url",
    "likes", "retweets", "replies", "quotes", "views", "bookmarks",
    "media", "urls", "lang", "is_article", "article_title", "article_text",
}


def _post(handle="OpenAI", tid="1", text="hello"):
    return Post(text, "2026-06-05T10:00:00+00:00", 5, 2, f"https://x.com/{handle}/status/{tid}", tid, handle)


def _account(handle="OpenAI", posts=None, error=None):
    posts = posts or []
    return AccountResult(handle, "@" + handle, posts, error, len(posts))


# ── fetch_follows ─────────────────────────────────────────────────────────────


class TestFetchFollows:
    def test_with_handles_returns_stable_schema(self, monkeypatch):
        monkeypatch.setattr(
            mcp_server, "fetch_accounts",
            lambda handles, count: [_account(h, posts=[_post(h)]) for h in handles],
        )
        out = mcp_server._run_fetch_follows({"handles": ["a", "b"]})
        assert out["ok"] is True
        assert out["count"] == 2
        assert [a["handle"] for a in out["accounts"]] == ["a", "b"]
        assert set(out["accounts"][0]["posts"][0].keys()) == POST_SCHEMA_KEYS

    def test_no_handles_uses_follow_file(self, tmp_path, monkeypatch):
        follow = tmp_path / "follow.txt"
        follow.write_text("@OpenAI\nsama\n", encoding="utf-8")
        monkeypatch.setattr(mcp_server, "DEFAULT_FOLLOW_FILE", follow)
        captured = {}

        def fake_fetch(handles, count):
            captured["handles"] = handles
            return [_account(h) for h in handles]

        monkeypatch.setattr(mcp_server, "fetch_accounts", fake_fetch)
        out = mcp_server._run_fetch_follows({})
        assert out["ok"] is True
        assert captured["handles"] == ["OpenAI", "sama"]

    def test_empty_follow_file_errors(self, tmp_path, monkeypatch):
        follow = tmp_path / "follow.txt"
        follow.write_text("# only comments\n\n", encoding="utf-8")
        monkeypatch.setattr(mcp_server, "DEFAULT_FOLLOW_FILE", follow)
        called = {"n": 0}
        monkeypatch.setattr(mcp_server, "fetch_accounts",
                            lambda *a, **k: called.__setitem__("n", called["n"] + 1) or [])
        out = mcp_server._run_fetch_follows({})
        assert out["ok"] is False
        assert "follow-list" in out["error"]
        assert called["n"] == 0  # never attempted a fetch

    def test_missing_follow_file_errors(self, tmp_path, monkeypatch):
        monkeypatch.setattr(mcp_server, "DEFAULT_FOLLOW_FILE", tmp_path / "nope.txt")
        out = mcp_server._run_fetch_follows({})
        assert out["ok"] is False
        assert out["error"]

    def test_no_cookies_errors(self, monkeypatch):
        def boom(handles, count):
            raise mcp_server.XBoardError("No Twitter/X cookies found in ~/.agent-reach/config.yaml")

        monkeypatch.setattr(mcp_server, "fetch_accounts", boom)
        out = mcp_server._run_fetch_follows({"handles": ["a"]})
        assert out["ok"] is False
        assert "cookies" in out["error"].lower()

    def test_partial_failure_carried_per_account(self, monkeypatch):
        monkeypatch.setattr(
            mcp_server, "fetch_accounts",
            lambda handles, count: [
                _account("good", posts=[_post("good")]),
                _account("bad", error="rate limited"),
            ],
        )
        out = mcp_server._run_fetch_follows({"handles": ["good", "bad"]})
        assert out["ok"] is True
        by_handle = {a["handle"]: a for a in out["accounts"]}
        assert by_handle["good"]["error"] is None
        assert by_handle["good"]["posts"]
        assert by_handle["bad"]["error"] == "rate limited"
        assert by_handle["bad"]["posts"] == []

    def test_count_clamped_high(self, monkeypatch):
        captured = {}
        monkeypatch.setattr(mcp_server, "fetch_accounts",
                            lambda handles, count: captured.update(count=count) or [_account("a")])
        mcp_server._run_fetch_follows({"handles": ["a"], "count": 999})
        assert captured["count"] == mcp_server.MAX_FETCH_COUNT

    def test_count_clamped_low(self, monkeypatch):
        captured = {}
        monkeypatch.setattr(mcp_server, "fetch_accounts",
                            lambda handles, count: captured.update(count=count) or [_account("a")])
        mcp_server._run_fetch_follows({"handles": ["a"], "count": 0})
        assert captured["count"] == 1

    def test_no_credentials_in_serialized_output(self, monkeypatch):
        monkeypatch.setattr(mcp_server, "fetch_accounts",
                            lambda handles, count: [_account(h, posts=[_post(h)]) for h in handles])
        out = mcp_server._run_fetch_follows({"handles": ["a"]})
        blob = json.dumps(out)
        assert "auth_token" not in blob
        assert "ct0" not in blob


# ── fetch_user_posts ──────────────────────────────────────────────────────────


class TestFetchUserPosts:
    def test_single_handle(self, monkeypatch):
        captured = {}

        def fake_fetch(handles, count):
            captured["handles"] = handles
            return [_account(handles[0], posts=[_post(handles[0])])]

        monkeypatch.setattr(mcp_server, "fetch_accounts", fake_fetch)
        out = mcp_server._run_fetch_user_posts({"handle": "@OpenAI"})
        assert out["ok"] is True
        assert captured["handles"] == ["OpenAI"]  # @ stripped
        assert out["account"]["handle"] == "OpenAI"
        assert set(out["account"]["posts"][0].keys()) == POST_SCHEMA_KEYS

    def test_requires_handle(self, monkeypatch):
        called = {"n": 0}
        monkeypatch.setattr(mcp_server, "fetch_accounts",
                            lambda *a, **k: called.__setitem__("n", called["n"] + 1) or [])
        out = mcp_server._run_fetch_user_posts({})
        assert out["ok"] is False
        assert "handle" in out["error"].lower()
        assert called["n"] == 0

    def test_no_cookies_errors(self, monkeypatch):
        def boom(handles, count):
            raise mcp_server.XBoardError("No Twitter/X cookies found")

        monkeypatch.setattr(mcp_server, "fetch_accounts", boom)
        out = mcp_server._run_fetch_user_posts({"handle": "OpenAI"})
        assert out["ok"] is False

    def test_empty_result_is_truthful_not_indexerror(self, monkeypatch):
        # Internal invariant guard: if fetch_accounts ever returns no result for
        # the handle, surface a truthful error instead of raising IndexError.
        monkeypatch.setattr(mcp_server, "fetch_accounts", lambda handles, count: [])
        out = mcp_server._run_fetch_user_posts({"handle": "OpenAI"})
        assert out["ok"] is False
        assert "OpenAI" in out["error"]


# ── End-to-end through the real fetch chain (only subprocess mocked) ──────────


class TestFetchFollowsIntegration:
    def test_filters_to_originals_through_real_chain(self, monkeypatch):
        from agent_reach import x_fetch

        def _tweet(tid, text, **extra):
            d = {
                "id": tid, "text": text,
                "author": {"name": "Acct", "screenName": "acct"},
                "metrics": {"likes": 1, "retweets": 0},
                "createdAtISO": "2026-06-05T10:00:00+00:00", "isRetweet": False,
            }
            d.update(extra)
            return d

        def fake_run(cmd, **kwargs):
            items = [
                _tweet("1", "an original"),
                _tweet("2", "RT @x: a repost", isRetweet=True),
                _tweet("3", "@friend a reply"),
            ]
            class P:
                stdout = json.dumps({"ok": True, "schema_version": "1", "data": items})
                stderr = ""
                returncode = 0
            return P()

        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")
        monkeypatch.setattr(x_fetch.subprocess, "run", fake_run)

        out = mcp_server._run_fetch_follows({"handles": ["acct"]})
        assert out["ok"] is True
        posts = out["accounts"][0]["posts"]
        assert [p["text"] for p in posts] == ["an original"]
        assert posts[0]["url"] == "https://x.com/acct/status/1"


# ── Tool registration (requires mcp) ─────────────────────────────────────────


class TestToolList:
    def test_build_tool_list_exposes_all_tools(self):
        pytest.importorskip("mcp")
        names = {t.name for t in mcp_server.build_tool_list()}
        assert names == {"get_status", "fetch_follows", "fetch_user_posts"}

    def test_create_server_smoke(self):
        pytest.importorskip("mcp")
        server = mcp_server.create_server()
        assert server is not None
