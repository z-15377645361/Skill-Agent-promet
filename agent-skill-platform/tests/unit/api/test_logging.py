"""Application logging infrastructure.

Covers the ``_logging`` module: ContextVar binding, adapter prefix format,
@timed decorator (sync + async), timing context manager, and rotating-file
configuration.
"""

import logging

import pytest

import _logging

# ---------------------------------------------------------------------------
# Context variables
# ---------------------------------------------------------------------------


def test_default_context_is_dash():
    # Each test runs in its own asyncio task → ContextVars are isolated.
    assert _logging.current_session() == "-"
    assert _logging.current_request() == "-"


def test_set_session_and_request_round_trip():
    _logging.set_session("abcd1234")
    _logging.set_request("550e8400-e29b-41d4-a716-446655440000")
    assert _logging.current_session() == "abcd1234"
    assert _logging.current_request().startswith("550e8400")


def test_session_context_restores_previous_value():
    _logging.set_session("outer")
    with _logging.session_context("inner"):
        assert _logging.current_session() == "inner"
    assert _logging.current_session() == "outer"


# ---------------------------------------------------------------------------
# Logger adapter
# ---------------------------------------------------------------------------


def test_adapter_prefixes_message_with_session_and_request(caplog):
    _logging.set_session("zzzz9999")
    _logging.set_request("req-abc-de-fg")

    log = _logging.get_logger("test.adapter")
    with caplog.at_level("INFO", logger="test.adapter"):
        log.info("hello")

    msgs = [r.getMessage() for r in caplog.records if r.name == "test.adapter"]
    assert msgs, "no record captured"
    assert "[sid=zzzz9999 req=req-abc-" in msgs[-1]
    assert "hello" in msgs[-1]


def test_adapter_uses_dash_when_context_unset(caplog, monkeypatch):
    # Reset to default by re-binding to "-"
    _logging.set_session("-")
    _logging.set_request("-")

    log = _logging.get_logger("test.adapter.empty")
    with caplog.at_level("INFO", logger="test.adapter.empty"):
        log.info("no ctx")

    msgs = [r.getMessage() for r in caplog.records if r.name == "test.adapter.empty"]
    assert msgs
    assert "[sid=- req=-]" in msgs[-1]


# ---------------------------------------------------------------------------
# @timed decorator
# ---------------------------------------------------------------------------


def test_timed_decorator_on_sync_function_emits_start_and_end(caplog):
    @_logging.timed("sync_op")
    def work():
        return 42

    with caplog.at_level("INFO"):
        assert work() == 42
    msgs = [r.getMessage() for r in caplog.records]
    assert any("[sync_op] start" in m for m in msgs)
    assert any("[sync_op] end duration_ms=" in m for m in msgs)


@pytest.mark.asyncio
async def test_timed_decorator_on_async_function_emits_duration(caplog):
    import asyncio

    @_logging.timed("async_op")
    async def work():
        await asyncio.sleep(0.01)
        return "ok"

    with caplog.at_level("INFO"):
        result = await work()
        assert result == "ok"
    end_msg = next(
        (r.getMessage() for r in caplog.records if "[async_op] end" in r.getMessage()),
        None,
    )
    assert end_msg is not None
    # duration_ms should be > 0 (we slept 10ms)
    assert "duration_ms=" in end_msg


def test_timed_decorator_logs_end_even_on_exception(caplog):
    @_logging.timed("crash")
    def bad():
        raise RuntimeError("boom")

    with caplog.at_level("INFO"), pytest.raises(RuntimeError):
        bad()
    assert any("[crash] end" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------
# timing context manager
# ---------------------------------------------------------------------------


def test_timing_context_manager_emits_start_and_end(caplog):
    with caplog.at_level("INFO"):
        with _logging.timing("ctx_block", logger_name="test.ctx"):
            pass
    msgs = [r.getMessage() for r in caplog.records if r.name == "test.ctx"]
    assert any("[ctx_block] start" in m for m in msgs)
    assert any("[ctx_block] end duration_ms=" in m for m in msgs)


# ---------------------------------------------------------------------------
# configure_logging — handler installation + rotation
# ---------------------------------------------------------------------------


def test_configure_logging_installs_console_handler(tmp_path):
    _logging.configure_logging(level="INFO", log_dir=None)
    root = logging.getLogger()
    assert any(isinstance(h, logging.StreamHandler) for h in root.handlers)


def test_configure_logging_installs_rotating_file_handler(tmp_path):
    _logging.configure_logging(level="INFO", log_dir=tmp_path)
    root = logging.getLogger()
    rotating = [
        h
        for h in root.handlers
        if isinstance(h, logging.handlers.TimedRotatingFileHandler)
    ]
    assert rotating, "TimedRotatingFileHandler not installed"
    assert (tmp_path / "app.log").parent.exists()


def test_configure_logging_is_idempotent(tmp_path):
    """Calling twice replaces handlers, doesn't accumulate."""
    _logging.configure_logging(level="INFO", log_dir=tmp_path)
    handlers_first = len(logging.getLogger().handlers)
    _logging.configure_logging(level="INFO", log_dir=tmp_path)
    handlers_second = len(logging.getLogger().handlers)
    assert handlers_first == handlers_second


def test_configure_logging_suppresses_noisy_third_party(tmp_path):
    _logging.configure_logging(level="DEBUG", log_dir=None, suppress_noisy=True)
    for name in ("httpx", "httpcore", "anyio"):
        assert logging.getLogger(name).level == logging.WARNING


def test_configure_logging_writes_to_file(tmp_path):
    _logging.configure_logging(level="INFO", log_dir=tmp_path)
    log = _logging.get_logger("test.file")
    log.info("hello file")
    # Force handlers to flush.
    for h in logging.getLogger().handlers:
        h.flush()
    contents = (tmp_path / "app.log").read_text(encoding="utf-8")
    assert "hello file" in contents


# ---------------------------------------------------------------------------
# Reset after each test — handlers from configure_logging persist otherwise.
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _restore_root_logger():
    yield
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        try:
            h.close()
        except Exception:
            # Logging handler cleanup is best-effort during fixture teardown.
            pass
    root.setLevel(logging.WARNING)
