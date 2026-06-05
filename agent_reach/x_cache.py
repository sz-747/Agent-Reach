# -*- coding: utf-8 -*-
"""Backend-agnostic TTL cache + request coalescing for the X fetch seam.

This sits in front of :func:`agent_reach.x_fetch.fetch_accounts` so repeat reads
of the same ``(backend, handle, count)`` within a TTL window never hit X again,
and concurrent in-flight reads for the same handle collapse into a single
underlying fetch. Because it keys on the backend *name*, the cache survives any
future ``twitter_cli → twscrape → managed-provider`` swap untouched.

Two invariants:

* **Only successes are cached.** A per-handle error (rate-limit, timeout, unknown
  user) is never stored, so a transient failure can't pin a handle to an error for
  the whole TTL. Coalesced waiters still receive whatever the leader produced
  (success *or* error) without re-fetching — the TTL store just doesn't persist the
  error.
* **No credentials cached.** The module's R8 guarantee (cookies never appear in
  returned domain objects) means cached :class:`AccountResult` / :class:`Post`
  objects are credential-free by construction.

Setting ``x_cache_ttl = 0`` disables the cache entirely: every call goes straight
to the backend, restoring today's always-fetch behavior exactly.
"""

from __future__ import annotations

import threading
import time as _time
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Tuple

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids a circular import
    from agent_reach.x_fetch import AccountResult


def _now() -> float:
    """Monotonic clock seam (module-level so tests can monkeypatch expiry)."""
    return _time.monotonic()


class _InFlight:
    """A fetch in progress: waiters block on ``event`` then read ``result``."""

    __slots__ = ("event", "result")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None


class XCache:
    """Thread-safe TTL cache with single-flight request coalescing."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._store: Dict[Tuple[str, str, int], Tuple[float, "AccountResult"]] = {}
        self._inflight: Dict[Tuple[str, str, int], _InFlight] = {}

    @staticmethod
    def _key(backend_name: str, handle: str, count: int) -> Tuple[str, str, int]:
        return (backend_name, handle.lower(), int(count))

    def clear(self) -> None:
        """Drop all cached and in-flight state (used by tests)."""
        with self._lock:
            self._store.clear()
            self._inflight.clear()

    def get_or_fetch(
        self,
        backend_name: str,
        handles: List[str],
        count: int,
        fetch_misses: Callable[[List[str]], List["AccountResult"]],
        ttl: float,
    ) -> List["AccountResult"]:
        """Return one :class:`AccountResult` per handle, in input order.

        Fresh cache entries are served directly; genuine misses are fetched once
        via ``fetch_misses`` (which must accept the miss-handle sublist and return
        results in that same order); concurrent callers for the same key wait on
        the first caller rather than issuing a duplicate fetch.

        ``ttl <= 0`` bypasses the cache completely.
        """
        handles = list(handles)
        if ttl <= 0:
            return list(fetch_misses(handles))

        results: List[Any] = [None] * len(handles)
        leaders: List[Tuple[int, str, _InFlight, Tuple[str, str, int]]] = []
        waiters: List[Tuple[int, _InFlight]] = []
        mine: Dict[Tuple[str, str, int], _InFlight] = {}

        with self._lock:
            for i, handle in enumerate(handles):
                key = self._key(backend_name, handle, count)
                entry = self._store.get(key)
                if entry is not None and _now() < entry[0]:
                    results[i] = entry[1]
                    continue
                # Coalesce: onto a leader from this same batch, then onto a
                # concurrent call's in-flight fetch, else become a leader.
                inflight = mine.get(key) or self._inflight.get(key)
                if inflight is not None:
                    waiters.append((i, inflight))
                    continue
                inflight = _InFlight()
                self._inflight[key] = inflight
                mine[key] = inflight
                leaders.append((i, handle, inflight, key))

        self._run_leaders(leaders, fetch_misses, ttl, results)

        # Waiters resolve after their leader signalled (leaders, including any in
        # this same batch, are fully processed above before we reach here).
        for i, inflight in waiters:
            inflight.event.wait()
            results[i] = inflight.result

        return results

    def _run_leaders(
        self,
        leaders: List[Tuple[int, str, _InFlight, Tuple[str, str, int]]],
        fetch_misses: Callable[[List[str]], List["AccountResult"]],
        ttl: float,
        results: List[Any],
    ) -> None:
        """Fetch every leader's handle once, store successes, signal waiters.

        Events are always set (even on an unexpected fetch error) so coalesced
        waiters can never strand.
        """
        if not leaders:
            return
        miss_handles = [handle for (_, handle, _, _) in leaders]
        try:
            fetched = list(fetch_misses(miss_handles))
        except Exception:
            with self._lock:
                for _, _, inflight, key in leaders:
                    self._inflight.pop(key, None)
                    inflight.event.set()
            raise

        with self._lock:
            # Index defensively rather than zip(): a fetch_misses that returns
            # fewer results than handles must not silently drop trailing leaders —
            # that would strand any coalesced waiter (event never set) and leak the
            # key in _inflight forever. Short results fall back to None.
            for idx, (i, _, inflight, key) in enumerate(leaders):
                res = fetched[idx] if idx < len(fetched) else None
                results[i] = res
                inflight.result = res
                if res is not None and getattr(res, "error", None) is None:
                    self._store[key] = (_now() + ttl, res)
                self._inflight.pop(key, None)
                inflight.event.set()


# Process-wide singleton: coalescing only works if every fetch_accounts call
# shares one cache instance.
_CACHE = XCache()


def get_or_fetch(
    backend_name: str,
    handles: List[str],
    count: int,
    fetch_misses: Callable[[List[str]], List["AccountResult"]],
    ttl: float,
) -> List["AccountResult"]:
    """Module-level entry point delegating to the shared :class:`XCache`."""
    return _CACHE.get_or_fetch(backend_name, handles, count, fetch_misses, ttl)


def clear() -> None:
    """Reset the shared cache (used by tests and on config changes)."""
    _CACHE.clear()
