"""``_POOL_MAX_SIZE`` LRU eviction in ``pool.cache_client``.

Companion to ``test_edge_cases.py:Pool invariants`` (TTL idle eviction +
``_in_use`` guard). This file focuses purely on the size cap path
introduced to bound subprocess count / FD usage.
"""

import asyncio

import pytest

from api.runner import pool as pool_mod


class _Stub:
    def __init__(self):
        self.disconnected = False

    async def disconnect(self):
        self.disconnected = True


@pytest.fixture(autouse=True)
def _reset_pool():
    pool_mod._pool.clear()
    pool_mod._pool_last_use.clear()
    pool_mod._in_use.clear()
    yield
    pool_mod._pool.clear()
    pool_mod._pool_last_use.clear()
    pool_mod._in_use.clear()


def test_cache_under_cap_admits_and_returns_true(monkeypatch):
    monkeypatch.setattr(pool_mod, "_POOL_MAX_SIZE", 2)
    s1, s2 = _Stub(), _Stub()
    admitted_1 = asyncio.run(pool_mod.cache_client("a", s1))  # type: ignore[arg-type]
    admitted_2 = asyncio.run(pool_mod.cache_client("b", s2))  # type: ignore[arg-type]
    assert admitted_1 is True
    assert admitted_2 is True
    assert set(pool_mod._pool) == {"a", "b"}
    # Under cap, no eviction happened — neither stub was disconnected.
    assert s1.disconnected is False
    assert s2.disconnected is False


def test_cache_at_cap_evicts_lru_idle(monkeypatch):
    """Oldest idle entry is evicted to admit a new client at cap."""
    monkeypatch.setattr(pool_mod, "_POOL_MAX_SIZE", 2)

    s1, s2, s3 = _Stub(), _Stub(), _Stub()
    # Insert with explicit last_use timestamps so the LRU pick is deterministic
    # — touch() is monotonic but real-clock ordering at microsecond granularity
    # is racy in CI.
    asyncio.run(pool_mod.cache_client("a", s1))  # type: ignore[arg-type]
    asyncio.run(pool_mod.cache_client("b", s2))  # type: ignore[arg-type]
    pool_mod._pool_last_use["a"] = 100.0  # oldest
    pool_mod._pool_last_use["b"] = 200.0

    admitted = asyncio.run(pool_mod.cache_client("c", s3))  # type: ignore[arg-type]

    assert admitted is True
    assert set(pool_mod._pool) == {"b", "c"}, "LRU 'a' should have been evicted"
    assert s1.disconnected is True, "evicted client must be disconnected"
    assert s2.disconnected is False
    assert s3.disconnected is False


def test_cache_at_cap_all_in_use_skips_caching(monkeypatch):
    """When every cached entry is mid-turn, refuse to evict and return False.

    Pool is best-effort — losing a cache slot just forces the next
    continuation onto the cold path, which is strictly safer than killing
    someone else's live turn.
    """
    monkeypatch.setattr(pool_mod, "_POOL_MAX_SIZE", 2)

    s1, s2, s3 = _Stub(), _Stub(), _Stub()
    asyncio.run(pool_mod.cache_client("a", s1))  # type: ignore[arg-type]
    asyncio.run(pool_mod.cache_client("b", s2))  # type: ignore[arg-type]
    pool_mod.mark_in_use("a")
    pool_mod.mark_in_use("b")

    admitted = asyncio.run(pool_mod.cache_client("c", s3))  # type: ignore[arg-type]

    assert admitted is False
    assert set(pool_mod._pool) == {"a", "b"}, "no eviction may happen"
    assert s1.disconnected is False
    assert s2.disconnected is False
    assert s3.disconnected is False


def test_cache_at_cap_picks_only_idle_victim(monkeypatch):
    """LRU candidate must skip in_use entries even when they're oldest."""
    monkeypatch.setattr(pool_mod, "_POOL_MAX_SIZE", 2)

    s_old_busy = _Stub()
    s_newer_idle = _Stub()
    s_new = _Stub()
    asyncio.run(pool_mod.cache_client("old_busy", s_old_busy))  # type: ignore[arg-type]
    asyncio.run(pool_mod.cache_client("newer_idle", s_newer_idle))  # type: ignore[arg-type]
    pool_mod._pool_last_use["old_busy"] = 100.0
    pool_mod._pool_last_use["newer_idle"] = 200.0
    pool_mod.mark_in_use("old_busy")

    admitted = asyncio.run(pool_mod.cache_client("new", s_new))  # type: ignore[arg-type]

    assert admitted is True
    assert "old_busy" in pool_mod._pool, "in_use session must not be evicted"
    assert "newer_idle" not in pool_mod._pool
    assert s_newer_idle.disconnected is True
    assert s_old_busy.disconnected is False


def test_cache_existing_session_updates_in_place_no_eviction(monkeypatch):
    """Re-caching an already-pooled session bypasses the cap check.

    Important: the cold path re-caches after every cold turn — if the cap
    check fired on re-cache, an established session at cap would be
    evicted by its own next continuation.
    """
    monkeypatch.setattr(pool_mod, "_POOL_MAX_SIZE", 2)

    s1, s2, s1_new = _Stub(), _Stub(), _Stub()
    asyncio.run(pool_mod.cache_client("a", s1))  # type: ignore[arg-type]
    asyncio.run(pool_mod.cache_client("b", s2))  # type: ignore[arg-type]

    # Re-cache "a" with a new client — must NOT evict "b".
    admitted = asyncio.run(pool_mod.cache_client("a", s1_new))  # type: ignore[arg-type]

    assert admitted is True
    assert pool_mod._pool["a"] is s1_new
    assert "b" in pool_mod._pool
    assert s2.disconnected is False


def test_lru_idle_session_returns_none_when_pool_empty():
    assert pool_mod._lru_idle_session() is None
