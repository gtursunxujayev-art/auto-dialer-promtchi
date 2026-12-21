"""Guards every response and the widget's request bodies (same as duplicate control, security
test 2026-12-17).

- Every response carries `X-Content-Type-Options: nosniff`, `Strict-Transport-Security` and
  `Referrer-Policy: no-referrer`. The service is an API loaded inside amoCRM, so nothing here
  stops it from being framed.
- A request to `/widget/` may carry a body of at most `MAX_WIDGET_BODY` bytes (project rule:
  payloads under 512 KB). The body is read before the route sees it, so a body without a
  `Content-Length` is held to the same limit; a larger one is answered 413 at once. A chunked
  body without `Content-Length` is refused with 411 (the widget's fetch always sends the length),
  and a body that does not arrive within `BODY_DEADLINE_S` is answered 408, so a slow sender
  can't hold a request open.
"""

import asyncio
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_WIDGET_BODY = 512 * 1024
BODY_DEADLINE_S = 30.0
LIMITED_PREFIX = "/widget/"
HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Strict-Transport-Security": "max-age=31536000",
    "Referrer-Policy": "no-referrer",
}
_TOO_LARGE = b'{"error":"too_large"}'
_LENGTH_REQUIRED = b'{"error":"length_required"}'
_TOO_SLOW = b'{"error":"body_timeout"}'


class Guards:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_guarded(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in HEADERS.items():
                    if name not in headers:
                        headers[name] = value
            await send(message)

        if not str(scope.get("path", "")).startswith(LIMITED_PREFIX):
            await self.app(scope, receive, send_guarded)
            return
        declared = _content_length(scope)
        if declared is not None and declared > MAX_WIDGET_BODY:
            await _refuse(send_guarded, 413, _TOO_LARGE)
            return
        if declared is None and _header(scope, b"transfer-encoding") is not None:
            await _refuse(send_guarded, 411, _LENGTH_REQUIRED)
            return
        body, more, disconnected = bytearray(), True, False
        try:
            async with asyncio.timeout(BODY_DEADLINE_S):
                while more:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        disconnected = True
                        break
                    body.extend(message.get("body", b""))
                    if len(body) > MAX_WIDGET_BODY:
                        await _refuse(send_guarded, 413, _TOO_LARGE)
                        return
                    more = bool(message.get("more_body", False))
        except TimeoutError:
            await _refuse(send_guarded, 408, _TOO_SLOW)
            return
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if disconnected or replayed:
                return {"type": "http.disconnect"} if disconnected else await receive()
            replayed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send_guarded)


def _header(scope: Scope, name: bytes) -> bytes | None:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            return bytes(value)
    return None


def _content_length(scope: Scope) -> int | None:
    value = _header(scope, b"content-length")
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


async def _refuse(send: Any, status: int, body: bytes) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
