"""Errors raised by the amoCRM client. Messages carry the method, path and status only."""


class AmoError(Exception):
    """An amoCRM request failed. `status` is the HTTP status, or None without an answer."""

    def __init__(self, status: int | None = None, message: str | None = None) -> None:
        self.status = status
        super().__init__(message or f"amoCRM request failed (HTTP {status})")


class TokenInvalid(AmoError):
    """amoCRM answered 401: the long-lived token is invalid or expired."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(401, message or "amoCRM token is invalid")


class RateLimited(AmoError):
    """amoCRM kept answering 429."""


class AmoUnavailable(AmoError):
    """5xx, timeouts or connection errors after all attempts."""


class NotFound(AmoError):
    """amoCRM answered 404 (or 204 for a single entity)."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(404, message or "amoCRM answered 404")


class WriteMayHaveReached(AmoError):
    """A write failed after it may have reached amoCRM."""
