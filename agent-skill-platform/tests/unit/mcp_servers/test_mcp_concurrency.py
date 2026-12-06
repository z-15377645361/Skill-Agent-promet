"""Proof tests: the in-process MCP tool handlers (``knowledge_qa.ask`` /
``online_search.search``) execute concurrently when the SDK dispatches several
tool_use blocks at once — they do NOT serialize.

Why pin this: the platform's ``_TOOL_DISPATCH_POLICY`` and the raised
``KB_MAX_PARALLEL`` only buy real wall-clock speedup if the tool scripts honour
concurrency at the event-loop level. A future refactor that swaps
``await asyncio.sleep`` for a blocking ``time.sleep``, adds a module-level
lock/semaphore, or shares one connection-pool-capped client would silently
re-serialize the fan-out — these tests fail loudly when that happens.

Proof = the peak concurrency gauge (``_load_metrics``) reaches N: all N handlers
were simultaneously in-flight inside their scope. This is deterministic and
**immune to machine load** — blocking ``time.sleep``, a shared lock/semaphore,
or a pool-capped client all drop the peak below N and fail here.

> An earlier companion assertion measured wall-clock (``elapsed < N×delay``).
> It was removed: it proved nothing the peak gauge doesn't already prove, and it
> false-positived under CPU contention — when the box is saturated, ``asyncio
> .sleep`` wakeups stretch and a genuinely-concurrent run can exceed the bound
> without any serialization. A timing bound can always be defeated by enough
> CPU starvation; the peak gauge cannot.

Convention follows ``test_online_search_schema.py``: sync test fns wrap an
async body with ``asyncio.run`` (no pytest-asyncio dependency), and tools are
invoked through the ``@tool`` wrapper's ``.handler`` attribute.
"""

from __future__ import annotations

import asyncio

import _load_metrics
import mcp_servers.knowledge_qa as kq
import mcp_servers.online_search as os_

# Per-handler injected latency: the overlap window. Each handler awaits this
# inside its concurrency scope so all N are in-flight at once and the peak gauge
# can observe N. Kept small to keep the suite fast (concurrent run ≈ one delay).
_DELAY_S = 0.5
_N = 5


def test_kb_ask_handlers_run_concurrently(monkeypatch):
    """``knowledge_qa.ask``: N concurrent calls overlap rather than queue.

    Latency is injected in ``_poll_job`` — the real bottleneck, where the
    handler waits between polls via ``await asyncio.sleep``. ``_submit_job`` is
    stubbed so no network is hit and credentials need not be real.
    """
    monkeypatch.setattr(kq, "_BASE_URL", "http://kb.fake")
    monkeypatch.setattr(kq, "_AUTH_TOKEN", "fake-token")

    async def _fake_submit(client, question, database):
        return "job-fake"

    async def _fake_poll(client, job_id):
        await asyncio.sleep(_DELAY_S)
        return {"result": f"answer for {job_id}", "usage": {"total_tokens": 1}}

    monkeypatch.setattr(kq, "_submit_job", _fake_submit)
    monkeypatch.setattr(kq, "_poll_job", _fake_poll)

    async def _run():
        _load_metrics.reset_for_tests()
        return await asyncio.gather(
            *(kq.ask.handler({"question": f"q{i}", "database": "db"}) for i in range(_N))
        )

    results = asyncio.run(_run())

    # All succeeded — serialization would surface as timeouts/errors here.
    assert len(results) == _N
    assert all(not r.get("is_error") for r in results), results

    # Proof — peak in-flight reached N: all N were inside kb_scope at once.
    # Serialization (blocking sleep / lock / pool cap) would hold this below N.
    assert _load_metrics._kb_peak == _N, f"peak={_load_metrics._kb_peak}, expected {_N}"


def test_online_search_handlers_run_concurrently(monkeypatch):
    """``online_search.search``: N concurrent calls overlap rather than queue.

    Latency is injected at ``_call_online_search`` — the awaited network span
    the handler brackets with the search concurrency gauge.
    """

    async def _fake_call(query):
        await asyncio.sleep(_DELAY_S)
        return f"result for {query}"

    monkeypatch.setattr(os_, "_call_online_search", _fake_call)

    async def _run():
        _load_metrics.reset_for_tests()
        return await asyncio.gather(
            *(os_.search.handler({"query": f"q{i}"}) for i in range(_N))
        )

    results = asyncio.run(_run())

    assert len(results) == _N
    assert all(not r.get("is_error") for r in results), results
    assert _load_metrics._search_peak == _N, (
        f"peak={_load_metrics._search_peak}, expected {_N}"
    )
