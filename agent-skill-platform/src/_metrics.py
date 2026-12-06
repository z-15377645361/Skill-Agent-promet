"""Prometheus 出口——平台请求指标。companion 到 ``_request_timing`` /
``_request_usage`` / ``_load_metrics``。

单 uvicorn 进程（见 ``_load_metrics`` 顶部）→ prometheus_client 标准 registry
即可，无需 multiprocess 模式。指标值复用 ``_request_timing.finalize`` 的每请求
收尾，不另起遍历。

标签纪律：只放**有限集合**（entrypoint / outcome），**严禁** session_id / user /
原始 skill 名 / 任何内部标识符——既防泄漏（指标对 Prometheus 可读）也防基数爆炸
（每条 series ~3-4KB，无界标签直接 OOM）。tokens-by-model 留待需要时另接 usage 路径。

``outcome`` 是请求**终态**（``ok`` / ``error``），供错误率（RED）口径用——批量经
``request_timing_scope`` 捕获异常判定，流式由 ``close_reason=="errored"`` 判定。
**刻意不是**工作流态（completed/active/in_progress/...）：那个仍留在 ``[request-summary]``
日志的 ``status=`` 字段，业务态≠请求成败，混用会让错误率失真。

``/metrics`` 由 ``api.app`` 挂载，落在 ``BearerTokenMiddleware`` 之后（不在 auth
``_BYPASS_PATHS`` 内）——Prometheus 抓取须带 ``API_AUTH_TOKEN``。
"""

from __future__ import annotations

import time

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Histogram,
    generate_latest,
)

_REQUESTS = Counter(
    "skill_requests_total",
    "平台请求总数",
    ["entrypoint", "outcome"],
)
_LATENCY = Histogram(
    "skill_request_seconds",
    "平台请求耗时（秒）",
    ["entrypoint"],
)

# HTTP 层指标：按【路由模板 + method + 状态码】统计，覆盖所有端点（不只 skill 入口）。
# path 用路由模板（/sessions/{session_id}/chat）而非原始 path —— 否则 session_id 把
# 基数撑爆。未匹配路由归入 "__unmatched__"。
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


def observe_request(entrypoint: str, outcome: str, total_ms: int) -> None:
    """在每请求收尾处记一笔（由 ``_request_timing.finalize`` 调用）。

    ``outcome`` 为请求终态 ``ok`` / ``error``（见模块 docstring）。
    永不抛——监控埋点绝不能影响请求路径（同 ``_load_metrics`` 的 no-op-safe 约定）。
    """
    try:
        _REQUESTS.labels(entrypoint=entrypoint, outcome=outcome).inc()
        _LATENCY.labels(entrypoint=entrypoint).observe(total_ms / 1000.0)
    except Exception:
        # Metrics collection must never affect request handling.
        pass


def _observe_http(method: str, path: str, status: int, dur_s: float) -> None:
    try:
        _HTTP_REQUESTS.labels(method=method, path=path, status=str(status)).inc()
        _HTTP_DURATION.labels(method=method, path=path).observe(dur_s)
    except Exception:
        # Metrics collection must never affect request handling.
        pass


class HTTPMetricsMiddleware:
    """纯 ASGI 中间件——按路由模板/method/状态码记 HTTP 指标。

    刻意【不用】Starlette ``BaseHTTPMiddleware``：那个会缓冲响应体、破坏 SSE 流式端点
    （/chat/stream）。这里只包 ``send`` 抓 ``http.response.start`` 的状态码，不碰响应体。
    挂在 FastAPI 中间件栈内（路由解析后 ``scope['route']`` 才有模板）；故 auth 层 401
    （在 app 外的 ``BearerTokenMiddleware``）不计入——那是 app 之前的拒绝。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path", "").startswith("/metrics"):
            await self.app(scope, receive, send)
            return
        start = time.monotonic()
        status = {"code": 500}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            route = scope.get("route")
            path = getattr(route, "path", None) or "__unmatched__"
            _observe_http(
                scope.get("method", "?"), path, status["code"], time.monotonic() - start
            )


def render_metrics() -> tuple[bytes, str]:
    """返回 (body, content_type)，供 api.app 用普通路由返回。

    刻意【不用】``make_asgi_app()``：它会按 Accept-Encoding 自带 gzip，叠加 app 的
    ``GZipMiddleware`` 会双重 gzip（两个 Content-Encoding 头），Prometheus 只解一层
    报 ``\\x1f invalid start token``。这里返回纯文本，压缩交给 GZipMiddleware 单次处理。
    """
    return generate_latest(), CONTENT_TYPE_LATEST
