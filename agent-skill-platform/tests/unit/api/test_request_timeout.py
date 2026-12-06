"""``get_request_timeout`` default-path coverage.

Long-timeout projects (datavibe, datavibe_v2, pptx, ...) declare
``request_timeout_seconds`` in metadata.toml; that override path is
exercised by ``test_per_project_overrides.py``. This file pins the
*absence* path: arbitrary project names + None / "" still fall through
to ``_DEFAULT_REQUEST_TIMEOUT_SECONDS``. Without it, a refactor that
accidentally short-circuits the default branch (or reintroduces a
hardcoded project allow-set) goes unnoticed until a non-allow-listed
project quietly inherits the wrong ceiling.
"""

from __future__ import annotations

import pytest

from config import (
    _DEFAULT_REQUEST_TIMEOUT_SECONDS,
    get_request_timeout,
)


@pytest.mark.parametrize(
    "project",
    [
        None,
        "",
        "agent-skill-demo",
        # A project name that would have matched a naive prefix check
        # against historically-special "datavibe*" names must still get
        # the default — the platform must not hardcode project-name
        # heuristics here. Per-project tuning belongs in metadata.toml.
        "datavibe-research-experimental",
        "datavibe_v3_experimental",
    ],
)
def test_projects_without_override_get_default_timeout(project):
    assert get_request_timeout(project) == _DEFAULT_REQUEST_TIMEOUT_SECONDS
