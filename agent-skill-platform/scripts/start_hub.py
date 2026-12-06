"""本地启动 Skill Hub。

    .venv/Scripts/python.exe scripts/start_hub.py            # 127.0.0.1:8100
    .venv/Scripts/python.exe scripts/start_hub.py --reload   # 开发热重载

环境变量优先级：进程环境 > ``var/hub/hub.env``（KEY=VALUE，支持 # 注释）。
生产用 Dockerfile.hub / deploy/skill-hub.compose.yml，不经这个脚本。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_SRC = _REPO / "src"
for path in (str(_SRC), str(_REPO)):
    if path not in sys.path:
        sys.path.insert(0, path)


def load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Skill Hub locally")
    parser.add_argument("--host", default=os.getenv("HUB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("HUB_PORT", "8100")))
    parser.add_argument("--env-file", default=str(_REPO / "var" / "hub" / "hub.env"))
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args(argv)

    load_env_file(Path(args.env_file))

    import uvicorn

    uvicorn.run(
        "src.hub.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
