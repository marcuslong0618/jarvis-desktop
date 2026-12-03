"""API error type and JSON error envelope.

Every error the daemon emits has the same shape so the console can render it
without guessing:

    {"error": {"code": "workspace_not_found", "message": "工作区未登记"}}
"""
from __future__ import annotations

from typing import Any, Dict, Optional


class ApiError(Exception):
    """An expected, client-visible failure."""

    def __init__(self, status: int, code: str, message: str, detail: Optional[Any] = None) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.message = message
        self.detail = detail

    def to_payload(self) -> Dict[str, Any]:
        body: Dict[str, Any] = {"error": {"code": self.code, "message": self.message}}
        if self.detail is not None:
            body["error"]["detail"] = self.detail
        return body


class Unauthorized(ApiError):
    def __init__(self, message: str = "缺少或错误的令牌") -> None:
        super().__init__(401, "unauthorized", message)


class NotFound(ApiError):
    def __init__(self, code: str = "not_found", message: str = "资源不存在") -> None:
        super().__init__(404, code, message)


class Conflict(ApiError):
    def __init__(self, code: str = "conflict", message: str = "状态冲突") -> None:
        super().__init__(409, code, message)


class BadRequest(ApiError):
    def __init__(self, code: str = "invalid_request", message: str = "请求参数非法") -> None:
        super().__init__(400, code, message)
