"""Prometheus 指标出口 —— HTTP 层（请求数 / 延迟，按路由模板）+ 进程指标。

单 uvicorn 进程，prometheus_client 标准 registry 即可。

``HTTPMetricsMiddleware`` 是**纯 ASGI** 中间件（不用 ``BaseHTTPMiddleware`` —— 后者
缓冲响应体会破坏 SSE，本服务 SSE-first，绝不能用，同 ``observability.RequestIDMiddleware``
的取舍）。``/metrics`` 由 ``main`` 用普通路由 + ``generate_latest`` 暴露（公开，无 auth
依赖，像 /health；Prometheus 经内网 IP 抓取）。

标签纪律：只放有限集合（method / path-路由模板 / status），路由模板而非原始 path，
防 session_id 等把基数撑爆。
"""

from __future__ import annotations

import contextlib
import time
from collections import OrderedDict

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP 请求数",
    ["method", "path", "status"],
)
_HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP 请求耗时（秒）",
    ["method", "path"],
)

# --- 业务运营指标（低基数：project/skill/new_user）---
_BIZ_LOGINS = Counter("biz_logins_total", "登录次数", ["new_user"])
_BIZ_SESSIONS_STARTED = Counter("biz_sessions_started_total", "发起会话数", ["project", "skill"])
# 报告份数：仅 final 角色算「报告」（artifact 等附件不算）；同一次产出多格式只 +1。
# 故意不带格式/角色标签——一份报告就是一份，不按 html/markdown 拆。
_BIZ_REPORTS = Counter("biz_reports_total", "产出报告份数")
# 重启续跑恢复的 turn 数，按结局打点（done / failed / timeout）。运维据此看「这次
# 重启捞回了多少 turn」以及失败/超时占比。
_BIZ_TURNS_RECOVERED = Counter(
    "biz_turns_recovered_total",
    "重启续跑恢复的 turn 数",
    ["outcome"],
)

# 活跃用户「最后访问时间」（unix 秒），按 user_id 打点（/auth/me 每次访问 set 当前时间）。
# DAU = 近 24h 有访问的去重用户，在查询侧算：
#   count(count by (user_id) (biz_user_last_seen_seconds >= time() - 86400))
# 用 gauge 存时间戳而非 counter：counter 单调持久，increase() 看不到「从无到有」那一跳，
# 会漏掉「只访问一次」的用户（尤其重启后 24h 内），导致 DAU 偏低；gauge+时间戳比较不受此影响。
# ⚠️ user_id 进 label 是对上面「低基数」原则的**有意例外**——为查询侧去重 DAU。
# 用户量小可接受；规模大需警惕基数（每个 user 一条常驻 series）。
_BIZ_USER_LAST_SEEN = Gauge(
    "biz_user_last_seen_seconds",
    "用户最后访问时间（unix 秒，按 user_id）",
    ["user_id"],
)
_BIZ_USER_LAST_SEEN_MAX_USERS = 10_000
_BIZ_USER_LAST_SEEN_LRU: OrderedDict[str, None] = OrderedDict()


def biz_login(new_user: bool) -> None:
    with contextlib.suppress(Exception):
        _BIZ_LOGINS.labels(new_user="true" if new_user else "false").inc()


def biz_session_started(project: str, skill: str) -> None:
    with contextlib.suppress(Exception):
        _BIZ_SESSIONS_STARTED.labels(project=project or "-", skill=skill or "-").inc()


def biz_turn_recovered(outcome: str) -> None:
    """重启续跑恢复一个 turn +1，outcome ∈ {done, failed, timeout}。永不抛。"""
    with contextlib.suppress(Exception):
        _BIZ_TURNS_RECOVERED.labels(outcome=outcome).inc()


def biz_report() -> None:
    """产出一份最终报告 +1（调用方已确保是 final 角色、且多格式只调一次）。永不抛。"""
    with contextlib.suppress(Exception):
        _BIZ_REPORTS.inc()


def biz_user_active(user_id: int) -> None:
    """访问即活跃：记下该 user_id 的最后访问时间（由 /auth/me 调用）。永不抛。"""
    with contextlib.suppress(Exception):
        user_key = str(user_id)
        _BIZ_USER_LAST_SEEN_LRU.pop(user_key, None)
        _BIZ_USER_LAST_SEEN_LRU[user_key] = None
        while len(_BIZ_USER_LAST_SEEN_LRU) > _BIZ_USER_LAST_SEEN_MAX_USERS:
            evicted_user_id, _ = _BIZ_USER_LAST_SEEN_LRU.popitem(last=False)
            _BIZ_USER_LAST_SEEN.remove(evicted_user_id)
        _BIZ_USER_LAST_SEEN.labels(user_id=user_key).set(time.time())


def _observe(method: str, path: str, status: int, dur_s: float) -> None:
    with contextlib.suppress(Exception):
        _HTTP_REQUESTS.labels(method=method, path=path, status=str(status)).inc()
        _HTTP_DURATION.labels(method=method, path=path).observe(dur_s)


def render_metrics() -> tuple[bytes, str]:
    """返回 (body, content_type)，供普通路由返回。"""
    return generate_latest(), CONTENT_TYPE_LATEST


class HTTPMetricsMiddleware:
    """纯 ASGI：按路由模板 / method / 状态码记 HTTP 指标。不缓冲响应体（SSE 安全）。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("path", "").startswith("/metrics"):
            await self.app(scope, receive, send)
            return
        start = time.monotonic()
        status = {"code": 500}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            route = scope.get("route")
            path = getattr(route, "path", None) or "__unmatched__"
            _observe(scope.get("method", "?"), path, status["code"], time.monotonic() - start)
