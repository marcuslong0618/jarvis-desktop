"""Background proxy for the JME memory system (local today, remote Linux later).

The upstream routes are **not invented** — they mirror the real JME router
registration in ``jme/app/main.py``:

    GET    /api/v1/health                      (unauthenticated)
    GET    /api/v1/memories?page&page_size     -> {data: [...], meta: {...}}
    GET    /api/v1/memories/search?q=          -> {data: [...], meta: {...}}
    GET    /api/v1/memories/{id}               -> {data: {...}}
    POST   /api/v1/memories                    -> 201 {data: {...}}  (direct write gate)
    PATCH  /api/v1/memories/{id}
    DELETE /api/v1/memories/{id}               -> needs forget approval upstream

JME authenticates with ``X-API-Token`` (or ``Authorization: Bearer``); we send
``X-API-Token`` so the desktop console's own bearer token is never forwarded.

Failure policy (contract 2.2): an unreachable JME is a *normal* state. Every
read returns HTTP 200 with ``{connected: false, reason, target_url}`` instead of
raising 500, so the console can render a degraded screen.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import httpx

from ..errors import ApiError, BadRequest
from ..security import redact_text

URL_RE = re.compile(r"^https?://[^\s]{1,400}$")
MEMORY_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
MAX_LIMIT = 100
DEFAULT_LIMIT = 50
MEMORY_TYPES = ("PROFILE", "SEMANTIC", "EPISODIC", "PROJECT", "WORKING", "REFLECTION")
MAX_CONTENT = 100_000


def _hash_fingerprint(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


class JmeProxy:
    """Thin, defensive HTTP client for the JME API."""

    def __init__(self, store, transport: Optional[httpx.BaseTransport] = None) -> None:
        self.store = store
        self._transport = transport

    # ------------------------------------------------------------------ plumbing
    def _base_url(self) -> str:
        url = str(self.store.config.jme_base_url or "").strip().rstrip("/")
        if not url or not URL_RE.match(url):
            raise BadRequest("invalid_jme_url", "jme_base_url 必须是以 http(s):// 开头的地址")
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https"):
            raise BadRequest("invalid_jme_url", "jme_base_url 仅支持 http/https")
        return url

    def _client(self) -> httpx.Client:
        headers = {"Accept": "application/json", "User-Agent": "jarvis-desktop/1.0"}
        token = self.store.jme_token()
        if token:
            headers["X-API-Token"] = token
        return httpx.Client(
            timeout=float(self.store.config.jme_timeout_seconds or 10.0),
            headers=headers,
            follow_redirects=False,
            transport=self._transport,
        )

    def _target(self) -> str:
        try:
            return self._base_url()
        except ApiError:
            return str(self.store.config.jme_base_url or "")

    @staticmethod
    def _upstream_message(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            return redact_text(response.text[:200])
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict) and error.get("message"):
                return redact_text(str(error["message"]))
            if payload.get("detail"):
                return redact_text(str(payload["detail"]))
        return redact_text(str(payload)[:200])

    def _raise_for_status(self, response: httpx.Response, *, action: str) -> None:
        if response.status_code < 400:
            return
        message = self._upstream_message(response)
        status = response.status_code
        if status in (401, 403):
            raise ApiError(
                status,
                "upstream_forbidden",
                f"JME 拒绝该操作（{action}）: {message}",
            )
        if status == 404:
            raise ApiError(404, "upstream_not_found", f"JME 未找到资源: {message}")
        if status == 422:
            raise ApiError(422, "upstream_invalid", f"JME 参数校验失败: {message}")
        if status == 409:
            raise ApiError(409, "upstream_conflict", f"JME 状态冲突: {message}")
        raise ApiError(502, "upstream_error", f"JME 返回 {status}: {message}")


    def ping(self, timeout: float = 1.5) -> bool:
        """Cheap connectivity probe used by ``GET /api/v1/health`` (never raises)."""
        try:
            base = self._base_url()
        except ApiError:
            return False
        try:
            with httpx.Client(timeout=timeout, transport=self._transport) as client:
                response = client.get(f"{base}/api/v1/health")
            return response.status_code < 400
        except httpx.HTTPError:
            return False

    # --------------------------------------------------------------------- status
    def status(self) -> Dict[str, Any]:
        target = self._target()
        try:
            base = self._base_url()
        except ApiError as exc:
            return {"connected": False, "reason": exc.message, "target_url": target, "stats": {}}
        try:
            with self._client() as client:
                response = client.get(f"{base}/api/v1/health")
        except httpx.HTTPError as exc:
            return {
                "connected": False,
                "reason": redact_text(f"{type(exc).__name__}: {exc}")[:300],
                "target_url": target,
                "stats": {},
            }
        if response.status_code >= 400:
            return {
                "connected": False,
                "reason": f"健康检查返回 {response.status_code}",
                "target_url": target,
                "stats": {},
            }
        payload: Dict[str, Any] = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = {}
        stats: Dict[str, Any] = {}
        try:
            with self._client() as client:
                listing = client.get(f"{base}/api/v1/memories", params={"page": 1, "page_size": 1})
            if listing.status_code < 400:
                body = listing.json()
                meta = body.get("meta") if isinstance(body, dict) else None
                if isinstance(meta, dict):
                    stats["total_memories"] = int(meta.get("total") or 0)
            else:
                stats["listing_error"] = f"HTTP {listing.status_code}"
        except (httpx.HTTPError, ValueError):
            stats["listing_error"] = "unreachable"
        return {
            "connected": True,
            "reason": None,
            "target_url": target,
            "upstream": {
                "status": payload.get("status"),
                "version": payload.get("version"),
                "database": payload.get("database"),
            },
            "stats": stats,
        }

    # ----------------------------------------------------------------------- list
    @staticmethod
    def _clamp(value: Any, default: int, low: int, high: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(low, min(parsed, high))

    def list_items(
        self,
        q: Optional[str] = None,
        limit: Any = DEFAULT_LIMIT,
        offset: Any = 0,
        memory_type: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Dict[str, Any]:
        limit = self._clamp(limit, DEFAULT_LIMIT, 1, MAX_LIMIT)
        offset = self._clamp(offset, 0, 0, 10_000_000)
        page = offset // limit + 1
        query = (q or "").strip()
        if len(query) > 500:
            raise BadRequest("invalid_request", "q 长度不得超过 500")
        params: Dict[str, Any] = {"page": page, "page_size": limit}
        if memory_type:
            if memory_type not in MEMORY_TYPES:
                raise BadRequest("invalid_request", f"memory_type 必须是 {list(MEMORY_TYPES)} 之一")
            params["memory_type"] = memory_type
        if status:
            params["status"] = status
        target = self._target()
        try:
            base = self._base_url()
        except ApiError as exc:
            return self._offline(target, exc.message, limit, offset, query)
        path = "/api/v1/memories/search" if query else "/api/v1/memories"
        if query:
            params["q"] = query
        try:
            with self._client() as client:
                response = client.get(f"{base}{path}", params=params)
        except httpx.HTTPError as exc:
            return self._offline(target, redact_text(f"{type(exc).__name__}: {exc}")[:300], limit, offset, query)
        if response.status_code >= 400:
            return self._offline(
                target, f"JME 返回 {response.status_code}: {self._upstream_message(response)}", limit, offset, query
            )
        try:
            body = response.json()
        except ValueError:
            return self._offline(target, "JME 返回非 JSON 响应", limit, offset, query)
        items, meta = self._extract_list(body)
        total = int(meta.get("total") or len(items))
        return {
            "connected": True,
            "reason": None,
            "target_url": target,
            "items": items,
            "limit": limit,
            "offset": offset,
            "total": total,
            "page": int(meta.get("page") or page),
            "page_size": int(meta.get("page_size") or limit),
            "query": query,
        }

    def _offline(self, target: str, reason: str, limit: int, offset: int, query: str) -> Dict[str, Any]:
        return {
            "connected": False,
            "reason": reason or "JME 不可达",
            "target_url": target,
            "items": [],
            "limit": limit,
            "offset": offset,
            "total": 0,
            "page": offset // max(limit, 1) + 1,
            "page_size": limit,
            "query": query,
        }

    @staticmethod
    def _extract_list(body: Any) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        meta: Dict[str, Any] = {}
        if isinstance(body, dict):
            raw_items = body.get("data")
            if isinstance(raw_items, list):
                items = [item for item in raw_items if isinstance(item, dict)]
            elif isinstance(raw_items, dict):
                items = [raw_items]
            raw_meta = body.get("meta")
            if isinstance(raw_meta, dict):
                meta = raw_meta
        elif isinstance(body, list):
            items = [item for item in body if isinstance(item, dict)]
        return items, meta

    # ------------------------------------------------------------------- mutation
    def _request_mutation(
        self, method: str, path: str, *, action: str, json_body: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        target = self._target()
        try:
            base = self._base_url()
        except ApiError as exc:
            raise ApiError(503, "jme_unreachable", f"JME 地址不可用: {exc.message}", {"target_url": target})
        try:
            with self._client() as client:
                response = client.request(method, f"{base}{path}", json=json_body)
        except httpx.HTTPError as exc:
            raise ApiError(
                503,
                "jme_unreachable",
                f"JME 不可达: {redact_text(str(exc))[:200]}",
                {"target_url": target},
            )
        self._raise_for_status(response, action=action)
        try:
            body = response.json()
        except ValueError:
            raise ApiError(502, "upstream_error", "JME 返回非 JSON 响应")
        if isinstance(body, dict) and isinstance(body.get("data"), dict):
            return body["data"]
        if isinstance(body, dict):
            return body
        raise ApiError(502, "upstream_error", "JME 响应格式非预期")

    def create_item(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        body = self._validated_create(payload or {})
        return self._request_mutation("POST", "/api/v1/memories", action="新增记忆", json_body=body)

    def update_item(self, memory_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not MEMORY_ID_RE.match(str(memory_id or "")):
            raise BadRequest("invalid_request", "memory id 非法")
        body = self._validated_update(payload or {})
        if not body:
            raise BadRequest("invalid_request", "没有需要更新的字段")
        return self._request_mutation(
            "PATCH", f"/api/v1/memories/{memory_id}", action="编辑记忆", json_body=body
        )

    def delete_item(
        self,
        memory_id: str,
        forget_request_id: Optional[str] = None,
        confirmation_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """DELETE proxies JME's approved-forget transport (JW-01).

        JME refuses an unapproved delete with 403 ``forget_approval_required``;
        we surface that verbatim rather than pretending the memory is gone.
        """
        if not MEMORY_ID_RE.match(str(memory_id or "")):
            raise BadRequest("invalid_request", "memory id 非法")
        body = {
            "forget_request_id": forget_request_id or "",
            "confirmation_token": confirmation_token or "",
        }
        return self._request_mutation(
            "DELETE", f"/api/v1/memories/{memory_id}", action="删除记忆", json_body=body
        )

    def get_item(self, memory_id: str) -> Dict[str, Any]:
        if not MEMORY_ID_RE.match(str(memory_id or "")):
            raise BadRequest("invalid_request", "memory id 非法")
        target = self._target()
        try:
            base = self._base_url()
        except ApiError as exc:
            raise ApiError(503, "jme_unreachable", f"JME 地址不可用: {exc.message}", {"target_url": target})
        try:
            with self._client() as client:
                response = client.get(f"{base}/api/v1/memories/{memory_id}")
        except httpx.HTTPError as exc:
            raise ApiError(503, "jme_unreachable", f"JME 不可达: {redact_text(str(exc))[:200]}")
        self._raise_for_status(response, action="查询记忆")
        try:
            body = response.json()
        except ValueError:
            raise ApiError(502, "upstream_error", "JME 返回非 JSON 响应")
        if isinstance(body, dict) and isinstance(body.get("data"), dict):
            return body["data"]
        raise ApiError(502, "upstream_error", "JME 响应格式非预期")

    # ----------------------------------------------------------------- validation
    @staticmethod
    def _validated_create(payload: Dict[str, Any]) -> Dict[str, Any]:
        memory_type = str(payload.get("memory_type") or "SEMANTIC").upper()
        if memory_type not in MEMORY_TYPES:
            raise BadRequest("invalid_request", f"memory_type 必须是 {list(MEMORY_TYPES)} 之一")
        content = str(payload.get("content") or "").strip()
        if not content:
            raise BadRequest("invalid_request", "content 不能为空")
        if len(content) > MAX_CONTENT:
            raise BadRequest("invalid_request", f"content 长度不得超过 {MAX_CONTENT}")
        body: Dict[str, Any] = {"memory_type": memory_type, "content": content}
        summary = payload.get("summary")
        if summary is not None:
            body["summary"] = str(summary)[:5000]
        for field, low, high in (("importance", 0.0, 10.0), ("confidence", 0.0, 1.0)):
            if payload.get(field) is not None:
                try:
                    value = float(payload[field])
                except (TypeError, ValueError):
                    raise BadRequest("invalid_request", f"{field} 必须是数字")
                if not low <= value <= high:
                    raise BadRequest("invalid_request", f"{field} 必须在 {low}..{high}")
                body[field] = value
        if payload.get("status"):
            body["status"] = str(payload["status"]).upper()
        if payload.get("source_id"):
            body["source_id"] = str(payload["source_id"])[:128]
        if payload.get("expires_at"):
            body["expires_at"] = str(payload["expires_at"])
        if isinstance(payload.get("metadata"), dict):
            body["metadata"] = payload["metadata"]
        return body

    @staticmethod
    def _validated_update(payload: Dict[str, Any]) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if "content" in payload:
            content = str(payload.get("content") or "").strip()
            if not content:
                raise BadRequest("invalid_request", "content 不能为空")
            if len(content) > MAX_CONTENT:
                raise BadRequest("invalid_request", f"content 长度不得超过 {MAX_CONTENT}")
            body["content"] = content
        if "summary" in payload:
            body["summary"] = str(payload.get("summary") or "")[:5000]
        for field, low, high in (("importance", 0.0, 10.0), ("confidence", 0.0, 1.0)):
            if field in payload and payload[field] is not None:
                try:
                    value = float(payload[field])
                except (TypeError, ValueError):
                    raise BadRequest("invalid_request", f"{field} 必须是数字")
                if not low <= value <= high:
                    raise BadRequest("invalid_request", f"{field} 必须在 {low}..{high}")
                body[field] = value
        if payload.get("status"):
            body["status"] = str(payload["status"]).upper()
        if "source_id" in payload:
            body["source_id"] = str(payload.get("source_id") or "")[:128] or None
        if "expires_at" in payload:
            body["expires_at"] = payload.get("expires_at") or None
        if isinstance(payload.get("metadata"), dict):
            body["metadata"] = payload["metadata"]
        return body


def fingerprint(text: str) -> str:
    """Stable, non-reversible fingerprint used in audit records."""
    return _hash_fingerprint(text)
