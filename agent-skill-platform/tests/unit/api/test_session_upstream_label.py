from __future__ import annotations

import pytest

from api import sessions


@pytest.mark.asyncio
async def test_session_persists_upstream_label():
    sid = sessions.new_session_id()
    await sessions.upsert(sid, {"project_name": "x", "upstream_label": "qwen-max"})
    meta = sessions.get(sid)
    assert meta.get("upstream_label") == "qwen-max"
