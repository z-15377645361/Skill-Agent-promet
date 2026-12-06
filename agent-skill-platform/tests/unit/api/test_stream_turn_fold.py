from api.runner.stream_turn_fold import StreamTurnEndState


def test_primary_turn_end_captures_completion_metadata_and_invalid_marker():
    state = StreamTurnEndState()

    state.apply_primary_turn_end(
        {
            "done": True,
            "duration_ms": 10,
            "cost_usd": 0.2,
            "sdk_session_id": "sdk-1",
            "parse_reason": "invalid_status",
        }
    )

    assert state.done_flag is True
    assert state.duration_ms == 10
    assert state.cost_usd == 0.2
    assert state.sdk_returned == "sdk-1"
    assert state.saw_invalid_marker is True


def test_retry_turn_end_accumulates_duration_without_promoting_done_by_default():
    state = StreamTurnEndState(done_flag=False, duration_ms=10, cost_usd=0.2)

    state.merge_retry_turn_end(
        {"done": True, "duration_ms": 5, "cost_usd": 0.3, "parse_reason": None}
    )

    assert state.done_flag is False
    assert state.duration_ms == 15
    assert state.cost_usd == 0.5
    assert state.saw_invalid_marker is False


def test_retry_turn_end_can_promote_done_for_outputs_retry():
    state = StreamTurnEndState()

    state.merge_retry_turn_end({"done": True, "duration_ms": 4}, promote_done=True)

    assert state.done_flag is True
    assert state.duration_ms == 4


def test_no_marker_parse_reason_is_not_invalid_marker():
    state = StreamTurnEndState()

    state.apply_primary_turn_end({"parse_reason": "no_marker"})

    assert state.saw_invalid_marker is False
