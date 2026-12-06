"""Hub 错误类型：路由/服务层抛，app 层统一映射为 JSON。"""

from __future__ import annotations


class HubError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def not_found(code: str, message: str) -> HubError:
    return HubError(404, code, message)


def conflict(code: str, message: str) -> HubError:
    return HubError(409, code, message)


def bad_request(code: str, message: str) -> HubError:
    return HubError(422, code, message)
