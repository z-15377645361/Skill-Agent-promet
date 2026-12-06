"""uvicorn 入口：``uvicorn src.hub.main:app --host 127.0.0.1 --port 8100``。"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
_REPO = _SRC.parent
for path in (str(_SRC), str(_REPO)):
    if path not in sys.path:
        sys.path.insert(0, path)

from hub.app import create_app  # noqa: E402

app = create_app()

__all__ = ["app"]


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("hub.app:app", host="127.0.0.1", port=8100)
