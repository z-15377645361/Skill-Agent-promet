"""Top-level test configuration.

Skips ``integration``- and ``eval``-marked tests by default — both hit real
external services and may be slow / costly. Run them explicitly with::

    pytest -m integration
    pytest -m eval
    pytest -m "integration or eval"

or by setting ``RUN_INTEGRATION=1`` / ``RUN_EVAL=1`` in the environment.
"""

from __future__ import annotations

import os

import pytest

_OPT_IN = {
    "integration": "RUN_INTEGRATION",
    "eval": "RUN_EVAL",
    "smoke": "RUN_SMOKE",
}


def _explicitly_requested(marker: str, config: pytest.Config) -> bool:
    env_flag = _OPT_IN.get(marker)
    if env_flag and os.environ.get(env_flag, "").strip().lower() in ("1", "true", "yes"):
        return True
    marker_expr = config.getoption("-m") or ""
    return marker in marker_expr


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for marker in _OPT_IN:
        if _explicitly_requested(marker, config):
            continue
        skip = pytest.mark.skip(
            reason=(
                f"{marker} test — run with `pytest -m {marker}` "
                f"or {_OPT_IN[marker]}=1"
            ),
        )
        for item in items:
            if marker in item.keywords:
                item.add_marker(skip)
