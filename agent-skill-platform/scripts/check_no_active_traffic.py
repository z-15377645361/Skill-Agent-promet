#!/usr/bin/env python3
"""Pre-deploy活动闸门: 确认线上没有在途任务 / 近期流量再放行重启部署.

Run INSIDE the running container (it reads /app/results + /app/logs)::

    podman exec -i agent-skill-platform python3 - < scripts/check_no_active_traffic.py

Exit 0 = GO（可安全替换容器）; exit 1 = NO-GO（有活儿，重启会打断，别部署）.

两道检查:
  1. **在途 turn**（DB ``turn_status``）—— ``running`` / ``queued`` /
     ``interrupted_resumable`` 任一存在即 NO-GO。容器替换会杀掉它们。
  2. **近 5 分钟 request 流量**（agent.log）—— 只数 request 关联标记
     （``[request-*]`` / ``[turn-*]`` / ``[session-usage]``），排除后台任务噪音
     （``[load-snapshot]`` / ``[results-cleanup-*]`` / ``[pool-evict]`` 等）。
     用日志自身最新行时间戳当 "now"，规避容器/宿主时区差。

注意: sync ``/chat`` 在途不写 ``turn_status``（见 docs/06），靠第 2 道日志流量
兜住——一个正在跑的 sync turn 必然在近几秒写过 ``[turn-*]`` 行。
"""

from __future__ import annotations

import datetime
import re
import sqlite3
import sys

WINDOW = datetime.timedelta(minutes=5)
_TS = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)")
# request-correlated markers only — never emitted by background tasks.
_REQ = re.compile(r"\[(request-|turn-|session-usage)")

nogo: list[str] = []

# ── 1. in-flight turns ───────────────────────────────────────────────────────
inflight = 0
try:
    conn = sqlite3.connect("/app/results/_sessions.db")
    inflight = conn.execute(
        "SELECT count(*) FROM sessions "
        "WHERE turn_status IN ('running','queued','interrupted_resumable')"
    ).fetchone()[0]
except sqlite3.Error as exc:  # DB unreadable → fail-closed (don't deploy blind)
    nogo.append(f"无法读取 session DB: {exc}")
if inflight:
    nogo.append(f"{inflight} 个在途 turn (running/queued/interrupted_resumable)")


# ── 2. recent request traffic ────────────────────────────────────────────────
def _parse_ts(line: str) -> datetime.datetime | None:
    m = _TS.match(line)
    return datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S") if m else None


newest: datetime.datetime | None = None
last_req: datetime.datetime | None = None
log_ok = False
try:
    with open("/app/logs/agent.log", errors="ignore") as fh:
        for line in fh.readlines()[-5000:]:  # tail is enough; background spams it
            ts = _parse_ts(line)
            if ts is None:
                continue
            newest = ts
            if _REQ.search(line):
                last_req = ts
    log_ok = True
except OSError as exc:
    nogo.append(f"无法读取 agent.log: {exc}")

req_age = None
if newest is None:
    # 日志可读但取不到任何时间戳（空 / 刚轮转 / 格式漂移）—— 定不出 "now",
    # 无法判断近期流量。与上面 DB 不可读一样 fail-closed,别静默放行。
    # (OSError 分支已记过自己的 nogo,这里只补 "读到了但解析不出" 的情况。)
    if log_ok:
        nogo.append("agent.log 无可解析时间戳,无法判断近期流量,fail-closed")
elif last_req is not None:
    req_age = (newest - last_req).total_seconds()
    if (newest - last_req) < WINDOW:
        nogo.append(f"近 {int(req_age)}s 内有 request 流量 (< {int(WINDOW.total_seconds())}s)")

# ── verdict ──────────────────────────────────────────────────────────────────
print(f"INFLIGHT_TURNS={inflight}")
print(f"LAST_REQUEST_AGE_S={int(req_age) if req_age is not None else 'none'}")
if nogo:
    print("NO-GO: " + "; ".join(nogo))
    sys.exit(1)
print("GO: 无在途任务、近 5 分钟无 request 流量,可安全部署")
sys.exit(0)
