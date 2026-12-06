"""一条命令打开 Skill Hub 管理台，并自动带上本地 token。

    .venv/Scripts/python.exe scripts/open_hub_ui.py

token 从 ``var/hub/hub.env`` 读取，通过 URL fragment（``#token=...``）传给页面：
fragment 不会进入 HTTP 请求，也不会出现在 Hub 访问日志里；页面读取后会立即
用 ``history.replaceState`` 从地址栏移除。

打印出来的 URL 默认脱敏；要复制完整链接给同事用 ``--print``（慎用：等于给 token）。
"""

from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from pathlib import Path
from urllib.parse import quote

_REPO = Path(__file__).resolve().parents[1]


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def build_url(base: str, read_token: str, write_token: str) -> str:
    params = {"token": read_token}
    if write_token:
        params["write"] = write_token
    query = "&".join(f"{k}={quote(v, safe='')}" for k, v in params.items())
    return f"{base.rstrip('/')}/ui#{query}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Open the Skill Hub admin UI with local tokens")
    parser.add_argument("--hub", default=os.getenv("HUB_PUBLIC_URL", "http://127.0.0.1:8100"))
    parser.add_argument("--env-file", default=str(_REPO / "var" / "hub" / "hub.env"))
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--print", action="store_true", help="print the full URL (contains tokens)")
    args = parser.parse_args(argv)

    env = load_env(Path(args.env_file))
    read_token = env.get("HUB_READ_TOKEN", "").strip()
    write_token = env.get("HUB_WRITE_TOKEN", "").strip()
    if not read_token:
        print(f"no HUB_READ_TOKEN in {args.env_file}", file=sys.stderr)
        return 1

    url = build_url(args.hub, read_token, write_token)
    if args.print:
        print(url)
    else:
        print(f"{args.hub.rstrip('/')}/ui   (tokens loaded from {args.env_file})")
    if not args.no_browser:
        webbrowser.open(url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
