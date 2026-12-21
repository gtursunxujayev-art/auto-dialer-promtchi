"""The amoCRM HTTP client: request spacing (rate limit), read retries, single-send writes.

Reads are retried on 5xx and network errors; writes are sent once (only a connection error,
where nothing left, is retried). Bodies and the token are never logged.
"""

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

import httpx
import structlog
from pydantic import SecretStr

from autodial.amo.errors import (
    AmoError,
    AmoUnavailable,
    NotFound,
    RateLimited,
    TokenInvalid,
    WriteMayHaveReached,
)

READ_ATTEMPTS = 3
BACKOFF_BASE_S = 0.5
MAX_RATE_LIMIT_WAITS = 5
MAX_RETRY_AFTER_S = 60.0
TIMEOUT_S = 30.0

log = structlog.get_logger(__name__)

Sleep = Callable[[float], Awaitable[None]]


class TokenProvider(Protocol):
    async def get(self) -> str:
        """A valid access token; raises `TokenInvalid` when there is none."""
        ...

    def invalidate(self) -> None:
        """amoCRM refused the current token: the next `get` refreshes it."""
        ...


class StaticToken:
    def __init__(self, token: SecretStr) -> None:
        self._token = token

    async def get(self) -> str:
        return self._token.get_secret_value()

    def invalidate(self) -> None:
        return None


def _where(method: str, path: str) -> str:
    return f"{method} {path.split('?', 1)[0]}"


def _retry_after(response: httpx.Response) -> float:
    try:
        value = float(response.headers.get("Retry-After", "1"))
    except ValueError:
        return 1.0
    if not math.isfinite(value) or value < 0:
        return 1.0
    return min(value, MAX_RETRY_AFTER_S)


class AmoClient:
    def __init__(
        self,
        base_url: str,
        token: SecretStr | TokenProvider,
        *,
        rate_per_s: float = 6.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._token: TokenProvider = StaticToken(token) if isinstance(token, SecretStr) else token
        self._sleep = sleep
        self._interval = 1.0 / rate_per_s
        self._lock = asyncio.Lock()
        self._next_slot = 0.0
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            transport=transport,
            follow_redirects=False,
            timeout=TIMEOUT_S,
        )
        self.token_invalid = False

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- reads -------------------------------------------------------------------

    async def get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        """GET with retries. The parsed JSON, or None for 204 (an empty list in amoCRM)."""
        where = _where("GET", path)
        failures = 0
        waits = 0
        while True:
            status: int | None
            try:
                response = await self._send("GET", path, params=params)
            except httpx.RequestError as exc:
                status, cause = None, type(exc).__name__
            else:
                status = response.status_code
                if status == 204:
                    return None
                if 200 <= status < 300:
                    return response.json()
                if status == 429:
                    if waits >= MAX_RATE_LIMIT_WAITS:
                        raise RateLimited(429, f"{where}: HTTP 429")
                    waits += 1
                    await self._sleep(_retry_after(response))
                    continue
                if status == 401:
                    self.token_invalid = True
                    self._token.invalidate()
                    raise TokenInvalid(f"{where}: HTTP 401")
                if status == 404:
                    raise NotFound(f"{where}: HTTP 404")
                if status < 500:
                    raise AmoError(status, f"{where}: HTTP {status}")
                cause = f"HTTP {status}"
            failures += 1
            if failures >= READ_ATTEMPTS:
                raise AmoUnavailable(status, f"{where}: {cause} after {failures} attempts")
            log.warning("amo_read_retry", request=where, cause=cause, attempt=failures)
            await self._sleep(BACKOFF_BASE_S * 2 ** (failures - 1))

    async def get_all(
        self, path: str, key: str, params: Mapping[str, Any] | None = None, max_pages: int = 50
    ) -> list[dict[str, Any]]:
        """Every `_embedded[key]` item of a paged list (limit 250), up to `max_pages` pages."""
        items: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            body = await self.get(path, {**(params or {}), "limit": 250, "page": page})
            if not isinstance(body, dict):
                break
            chunk = (body.get("_embedded") or {}).get(key) or []
            items.extend(chunk)
            if len(chunk) < 250 or not (body.get("_links") or {}).get("next"):
                break
        return items

    # --- writes ------------------------------------------------------------------

    async def write(self, method: str, path: str, json: Any) -> Any:
        """PATCH / POST once. Returns the parsed JSON (or None)."""
        where = _where(method, path)
        for connect_try in range(2):
            try:
                response = await self._send(method, path, json=json)
            except httpx.ConnectError as exc:
                if connect_try == 0:
                    continue
                raise AmoUnavailable(None, f"{where}: connection failed, not sent") from exc
            except httpx.RequestError as exc:
                raise WriteMayHaveReached(None, f"{where}: {type(exc).__name__}") from exc
            status = response.status_code
            if status < 400:
                try:
                    return response.json() if response.content else None
                except ValueError:
                    return None
            if status == 401:
                self.token_invalid = True
                self._token.invalidate()
                raise TokenInvalid(f"{where}: HTTP 401")
            if status == 429:
                await self._sleep(_retry_after(response))
                raise RateLimited(429, f"{where}: HTTP 429")
            if status == 404:
                raise NotFound(f"{where}: HTTP 404")
            if status < 500:
                raise AmoError(status, f"{where}: HTTP {status}")
            raise WriteMayHaveReached(status, f"{where}: HTTP {status}")
        raise AssertionError("unreachable")  # pragma: no cover

    # --- internals ---------------------------------------------------------------

    async def _wait_for_slot(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self._next_slot > now:
                await self._sleep(self._next_slot - now)
                now = time.monotonic()
            self._next_slot = max(now, self._next_slot) + self._interval

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> httpx.Response:
        token = await self._token.get()
        await self._wait_for_slot()
        response = await self._http.request(
            method,
            path,
            params=dict(params) if params is not None else None,
            json=json,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
        )
        if response.status_code != 401:
            self.token_invalid = False
        return response
