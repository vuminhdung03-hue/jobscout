"""One hardened HTTP client for every source.

Protections:
- host allowlist + https only (no SSRF via a bad config entry)
- no redirects (a redirect could point off the allowlist)
- timeouts, response-size cap, bounded concurrency
- retry with backoff on 429/5xx, honoring Retry-After (capped)
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import random
from typing import Any
from urllib.parse import urlsplit

import httpx

from .settings import Settings

log = logging.getLogger(__name__)

# Exact hosts, or ".suffix" entries for ATSs that give each company its own subdomain
# (e.g. nvidia.wd5.myworkdayjobs.com). Suffix entries only match a strict subdomain.
ALLOWED_HOSTS = frozenset({
    "boards-api.greenhouse.io",
    "api.lever.co",
    "api.eu.lever.co",
    "api.ashbyhq.com",
    "api.smartrecruiters.com",
    "apply.workable.com",
    ".recruitee.com",
    ".myworkdayjobs.com",
})
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_RETRY_AFTER = 60.0


class FetchError(Exception):
    pass


class NotFound(FetchError):
    """Board doesn't exist (wrong slug or company left that ATS)."""


class SafeHTTP:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None,
                 allowed_hosts: frozenset[str] = ALLOWED_HOSTS) -> None:
        self.s = settings
        self.allowed_hosts = allowed_hosts
        self._sem = asyncio.Semaphore(settings.max_concurrency)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.http_timeout),
            headers={"User-Agent": settings.user_agent, "Accept": "application/json"},
            follow_redirects=False,
            limits=httpx.Limits(max_connections=settings.max_concurrency * 2),
            transport=transport,
        )

    async def __aenter__(self) -> "SafeHTTP":
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.aclose()

    def _check_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != "https":
            raise FetchError(f"refusing non-https url: {url}")
        if not self._host_allowed(parts.hostname or ""):
            raise FetchError(f"host not in allowlist: {parts.hostname}")

    def _host_allowed(self, host: str) -> bool:
        if host in self.allowed_hosts and not host.startswith("."):
            return True
        return any(
            entry.startswith(".") and host.endswith(entry)
            and all(host[: -len(entry)].split("."))     # non-empty labels in front
            for entry in self.allowed_hosts
        )

    async def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        return await self._request_json("GET", url, params=params)

    async def post_json(self, url: str, payload: dict[str, Any]) -> Any:
        """POST a JSON body. Only for read-only search endpoints (e.g. Workday's job search)."""
        return await self._request_json("POST", url, payload=payload)

    async def _request_json(self, method: str, url: str, params: dict[str, Any] | None = None,
                            payload: dict[str, Any] | None = None) -> Any:
        self._check_url(url)
        attempt = 0
        while True:
            async with self._sem:
                try:
                    body, status, headers = await self._fetch_capped(method, url, params, payload)
                except httpx.TransportError as e:
                    status, headers, body = None, {}, b""
                    err: Exception | None = e
                else:
                    err = None

            if status == 404:
                raise NotFound(url)
            if status is not None and 200 <= status < 300:
                try:
                    return json.loads(body)
                except ValueError as e:
                    raise FetchError(f"invalid JSON from {url}") from e
            if status is not None and status not in RETRY_STATUS:
                raise FetchError(f"HTTP {status} from {url}")

            attempt += 1
            if attempt > self.s.max_retries:
                raise FetchError(f"gave up on {url} after {attempt} tries ({status or err})")
            delay = self._backoff(attempt, headers.get("retry-after"))
            log.warning("retry %s in %.1fs (%s)", url, delay, status or type(err).__name__)
            await asyncio.sleep(delay)

    async def _fetch_capped(self, method, url, params, payload):
        async with self._client.stream(method, url, params=params, json=payload) as r:
            if 300 <= r.status_code < 400:
                raise FetchError(f"unexpected redirect from {url}")
            chunks, size = [], 0
            async for chunk in r.aiter_bytes():
                size += len(chunk)
                if size > self.s.max_response_bytes:
                    raise FetchError(f"response from {url} exceeds {self.s.max_response_bytes} bytes")
                chunks.append(chunk)
            return b"".join(chunks), r.status_code, r.headers

    @staticmethod
    def _backoff(attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                delay = float(retry_after)
            except ValueError:
                delay = math.nan
            if math.isfinite(delay):            # "nan"/"inf" would crash or hang asyncio.sleep
                return min(max(delay, 0.0), MAX_RETRY_AFTER)
        return min(2 ** attempt, 30) + random.uniform(0, 1)
