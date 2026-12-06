"""Single source of truth for repo root path.

Both ``config`` and ``security.constants`` need to know where the repo lives
to resolve workspace dirs / audit log dirs / sanitisation regexes. This module
is the only place that computes it from ``__file__``; everything else imports
``REPO_ROOT`` from here.

Kept dependency-free so any module can import it without risking cycles.
"""

from __future__ import annotations

from pathlib import Path

# ``Path(__file__) → src/paths.py``, so one ``parent`` up is repo root.
REPO_ROOT: Path = Path(__file__).resolve().parent.parent
