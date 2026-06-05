# -*- coding: utf-8 -*-
"""Tests for the backend-agnostic TTL cache + request coalescing (x_cache.py).

Most behavior is exercised against a fresh :class:`XCache` with a fake clock and a
counting fetch function, so the tests are deterministic and don't depend on wall
time. A few cases drive it through ``fetch_accounts`` to prove the integration.
"""

import threading
import time

import pytest

from agent_reach import x_cache, x_fetch
from agent_reach.x_cache import XCache
from agent_reach.x_fetch import AccountResult, Post


def _ok(handle):
    return AccountResult(handle, "@" + handle, [Post("hi", "", 0, 0, "u")], None, 1)


def _err(handle):
    return AccountResult(handle, "@" + handle, [], "boom", 0)


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(x_cache, "_now", c)
    return c


def _counting(results_by_handle, counter):
    """A fetch_misses fn that records how many handles it actually fetched."""

    def fetch(miss_handles):
        counter["calls"] += 1
        counter["handles"] += len(miss_handles)
        return [results_by_handle(h) for h in miss_handles]

    return fetch


# ── TTL behavior ──────────────────────────────────────────────────────────────


class TestTTL:
    def test_hit_within_ttl_fetches_once(self, clock):
        cache = XCache()
        counter = {"calls": 0, "handles": 0}
        fetch = _counting(_ok, counter)
        r1 = cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=300)
        r2 = cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=300)
        assert [x.handle for x in r1] == ["a"]
        assert [x.handle for x in r2] == ["a"]
        assert counter["handles"] == 1  # second call served from cache

    def test_miss_after_expiry_refetches(self, clock):
        cache = XCache()
        counter = {"calls": 0, "handles": 0}
        fetch = _counting(_ok, counter)
        cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=300)
        clock.advance(301)
        cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=300)
        assert counter["handles"] == 2  # expired → fetched again

    def test_disabled_ttl_zero_always_fetches(self, clock):
        cache = XCache()
        counter = {"calls": 0, "handles": 0}
        fetch = _counting(_ok, counter)
        cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=0)
        cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=0)
        assert counter["handles"] == 2  # cache never consulted
        # And nothing was stored.
        assert cache._store == {}


# ── only-successes / key isolation / ordering ─────────────────────────────────


class TestCachePolicy:
    def test_errors_are_not_cached(self, clock):
        cache = XCache()
        counter = {"calls": 0, "handles": 0}
        fetch = _counting(_err, counter)
        cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=300)
        cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=300)
        assert counter["handles"] == 2  # error result re-fetched, not pinned

    def test_key_isolation_by_backend_and_count(self, clock):
        cache = XCache()
        counter = {"calls": 0, "handles": 0}
        fetch = _counting(_ok, counter)
        cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=300)
        cache.get_or_fetch("twscrape", ["a"], 5, fetch, ttl=300)     # different backend
        cache.get_or_fetch("twitter_cli", ["a"], 10, fetch, ttl=300)  # different count
        assert counter["handles"] == 3  # three distinct keys, no false hits

    def test_handle_case_insensitive_key(self, clock):
        cache = XCache()
        counter = {"calls": 0, "handles": 0}
        fetch = _counting(_ok, counter)
        cache.get_or_fetch("twitter_cli", ["OpenAI"], 5, fetch, ttl=300)
        cache.get_or_fetch("twitter_cli", ["openai"], 5, fetch, ttl=300)
        assert counter["handles"] == 1  # same handle, different case → one fetch

    def test_order_preserved_with_mixed_hits(self, clock):
        cache = XCache()
        counter = {"calls": 0, "handles": 0}
        fetch = _counting(_ok, counter)
        # Prime "b" only.
        cache.get_or_fetch("twitter_cli", ["b"], 5, fetch, ttl=300)
        out = cache.get_or_fetch("twitter_cli", ["a", "b", "c"], 5, fetch, ttl=300)
        assert [x.handle for x in out] == ["a", "b", "c"]  # input order preserved
        # "b" was a hit; only a and c fetched the second time.
        assert counter["handles"] == 3

    def test_short_fetch_result_does_not_strand_inflight(self, clock):
        # A fetch_misses that returns fewer results than handles must not strand
        # the trailing leaders: their in-flight keys are released and a None fills
        # the gap, rather than blocking forever / leaking the key.
        cache = XCache()

        def short_fetch(miss_handles):
            return [_ok(miss_handles[0])]  # only the first of N handles

        out = cache.get_or_fetch("twitter_cli", ["a", "b", "c"], 5, short_fetch, ttl=300)
        assert out[0].handle == "a"
        assert out[1] is None and out[2] is None  # gaps, not a hang
        assert cache._inflight == {}  # every leader key released

    def test_no_credential_leak_in_cached_objects(self, clock):
        cache = XCache()
        counter = {"calls": 0, "handles": 0}
        fetch = _counting(_ok, counter)
        out = cache.get_or_fetch("twitter_cli", ["a"], 5, fetch, ttl=300)
        blob = repr(out) + repr(cache._store)
        assert "auth_token" not in blob and "ct0" not in blob


# ── coalescing ────────────────────────────────────────────────────────────────


class TestCoalescing:
    def test_concurrent_same_handle_fetches_once(self, clock):
        cache = XCache()
        started = threading.Event()
        release = threading.Event()
        counter = {"calls": 0, "handles": 0}
        lock = threading.Lock()

        def slow_fetch(miss_handles):
            with lock:
                counter["calls"] += 1
                counter["handles"] += len(miss_handles)
            started.set()
            release.wait(2)  # hold the leader so the second caller must coalesce
            return [_ok(h) for h in miss_handles]

        out_box = {}

        def call(tag):
            out_box[tag] = cache.get_or_fetch("twitter_cli", ["a"], 5, slow_fetch, ttl=300)

        t1 = threading.Thread(target=call, args=("first",))
        t1.start()
        assert started.wait(2)  # leader is now inside the fetch, holding the key
        t2 = threading.Thread(target=call, args=("second",))
        t2.start()
        time.sleep(0.1)  # give the waiter time to coalesce onto the leader
        release.set()
        t1.join(2)
        t2.join(2)
        assert counter["handles"] == 1  # exactly one underlying fetch
        assert out_box["first"][0].handle == "a"
        assert out_box["second"][0].handle == "a"  # waiter got the shared result


# ── integration through fetch_accounts ────────────────────────────────────────


class TestFetchAccountsIntegration:
    def _quiet(self, monkeypatch):
        monkeypatch.setattr(x_fetch, "load_cookies", lambda *a, **k: ("auth", "ct0"))
        monkeypatch.setattr(x_fetch, "resolve_twitter_exe", lambda: "twitter")
        monkeypatch.setattr(x_fetch, "_preflight_auth", lambda *a, **k: None)

    def test_default_ttl_caches_across_calls(self, monkeypatch):
        self._quiet(monkeypatch)
        monkeypatch.setattr(x_fetch, "_get_cache_ttl", lambda: 300)
        seen = []

        def fake_fetch(handle, count, env, timeout=60, twitter_exe=None):
            seen.append(handle)
            return _ok(handle)

        monkeypatch.setattr(x_fetch, "fetch_handle", fake_fetch)
        x_fetch.fetch_accounts(["a", "b"], 5)
        x_fetch.fetch_accounts(["a", "b"], 5)
        assert sorted(seen) == ["a", "b"]  # second call fully served from cache

    def test_ttl_zero_restores_always_fetch(self, monkeypatch):
        self._quiet(monkeypatch)
        monkeypatch.setattr(x_fetch, "_get_cache_ttl", lambda: 0)
        seen = []

        def fake_fetch(handle, count, env, timeout=60, twitter_exe=None):
            seen.append(handle)
            return _ok(handle)

        monkeypatch.setattr(x_fetch, "fetch_handle", fake_fetch)
        x_fetch.fetch_accounts(["a"], 5)
        x_fetch.fetch_accounts(["a"], 5)
        assert seen == ["a", "a"]  # cache disabled → fetched both times


class TestGetCacheTtl:
    def test_default_when_unset(self, tmp_path, monkeypatch):
        from agent_reach.config import DEFAULT_X_CACHE_TTL, Config

        # _get_cache_ttl builds its own Config(); point it at an empty temp file.
        monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.yaml")
        assert x_fetch._get_cache_ttl() == DEFAULT_X_CACHE_TTL

    def test_explicit_zero_read_back(self, tmp_path, monkeypatch):
        from agent_reach.config import Config

        monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.yaml")
        cfg = Config(config_path=tmp_path / "config.yaml")
        cfg.set("x_cache_ttl", 0)
        assert x_fetch._get_cache_ttl() == 0
