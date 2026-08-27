from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any

import httpx

from .config import Settings, ZoneConfig

logger = logging.getLogger(__name__)


class ApiError(RuntimeError):
    """An upstream API request failed."""


class TokenUnavailable(ApiError):
    """The configured user token is absent or has been invalidated."""


class UpstreamAuthError(ApiError):
    """The upstream rejected the configured token."""


class UpstreamPermissionError(ApiError):
    """The token is valid but lacks the requested permission."""


@dataclass
class _CacheEntry:
    expires_at: float
    value: Any


class TokenManager:
    def __init__(self, token: str | None):
        self._token = token.strip() if token else None
        self._invalid = False
        self._lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        return bool(self._token) and not self._invalid

    async def require(self) -> str:
        async with self._lock:
            if not self._token or self._invalid:
                raise TokenUnavailable("服务 token 不可用，请联系管理员更换 token")
            return self._token

    async def invalidate(self) -> None:
        async with self._lock:
            self._invalid = True

    async def replace(self, token: str) -> None:
        cleaned = token.strip()
        if not cleaned:
            raise ValueError("token 不能为空")
        async with self._lock:
            self._token = cleaned
            self._invalid = False


class ApiClient:
    def __init__(self, settings: Settings, token_manager: TokenManager):
        self.settings = settings
        self.token_manager = token_manager
        self._semaphore = asyncio.Semaphore(settings.max_concurrency)
        self._cache: dict[str, _CacheEntry] = {}
        self._cache_lock = asyncio.Lock()

    @staticmethod
    def make_headers(sign_key: str, token: str) -> dict[str, str]:
        timestamp = str(int(time.time() * 1000))
        salt = secrets.token_hex(6)
        digest = hashlib.md5(f"{sign_key}{timestamp}{salt}".encode()).hexdigest()
        return {
            "Content-Type": "application/x-www-form-urlencoded",
            "usertoken": token,
            "salt": salt,
            "sign": f"{timestamp}-{digest}",
        }

    @staticmethod
    def _cache_key(zone: str, method: str, path: str, params: dict[str, Any] | None) -> str:
        return json.dumps([zone, method.upper(), path, params or {}], sort_keys=True, ensure_ascii=False)

    async def _cached_get(self, key: str) -> Any | None:
        async with self._cache_lock:
            entry = self._cache.get(key)
            if entry and entry.expires_at > time.monotonic():
                return entry.value
            if entry:
                self._cache.pop(key, None)
        return None

    async def _store_get(self, key: str, value: Any) -> None:
        async with self._cache_lock:
            self._cache[key] = _CacheEntry(time.monotonic() + self.settings.cache_ttl, value)

    async def request(
        self,
        zone: str,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        config: ZoneConfig | None = self.settings.zones.get(zone)
        if not config:
            raise ApiError(f"未知 API 分区: {zone}")
        if not config.sign_key:
            raise ApiError(f"API 分区 {zone} 未配置签名密钥")

        method = method.upper()
        key = self._cache_key(zone, method, path, params) if method == "GET" else None
        if key:
            cached = await self._cached_get(key)
            if cached is not None:
                return cached

        token = await self.token_manager.require()
        headers = self.make_headers(config.sign_key, token)
        url = f"{config.base_url.rstrip('/')}/{path.lstrip('/')}"

        last_timeout: Exception | None = None
        response = None
        trust_env = os.getenv("IGUAT_TRUST_ENV", "0").strip().lower() in {"1", "true", "yes"}
        for attempt in range(2):
            try:
                async with self._semaphore:
                    async with httpx.AsyncClient(timeout=config.timeout, trust_env=trust_env) as client:
                        response = await client.request(method, url, params=params, data=data, headers=headers)
                break
            except httpx.TimeoutException as exc:
                last_timeout = exc
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                raise ApiError("上游接口请求超时（已重试 1 次）") from exc
            except httpx.HTTPError as exc:
                raise ApiError("上游接口暂时不可用") from exc
        if response is None:
            raise ApiError("上游接口没有返回响应") from last_timeout

        if response.status_code in {401, 403}:
            await self.token_manager.invalidate()
            raise UpstreamAuthError("服务 token 已失效，请联系管理员更换 token")

        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError("上游接口返回了无效数据") from exc

        status = payload.get("status") if isinstance(payload, dict) else None
        if status in {401, 403, 505}:
            await self.token_manager.invalidate()
            raise UpstreamAuthError("服务 token 已失效，请联系管理员更换 token")
        if status == 402:
            raise UpstreamPermissionError("当前 token 没有访问该查询的权限")
        if response.status_code >= 400:
            raise ApiError(f"上游接口返回 HTTP {response.status_code}")
        if isinstance(payload, dict) and status is not None and status != 200:
            raise ApiError(str(payload.get("msg") or f"上游接口状态异常: {status}"))

        value = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
        if key:
            await self._store_get(key, value)
        return value
