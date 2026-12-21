"""Installed amoCRM accounts: their OAuth tokens and one amoCRM client per account.

Token refresh follows amoCRM's rules: the access token lives about a day and is refreshed a
minute before it expires; the refresh token is single-use, so a refresh runs under a row lock
(`SELECT ... FOR UPDATE`) and a second worker or instance picks up the stored result instead of
spending the token twice. A refused refresh marks the account `reconnect`; an unreachable amoCRM
backs off for five minutes.
"""

import asyncio
from datetime import datetime, timedelta

import httpx
import structlog
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from autodial.amo.client import AmoClient, Sleep
from autodial.amo.errors import AmoUnavailable, TokenInvalid
from autodial.amo.oauth import (
    OAuthApp,
    OAuthRejected,
    OAuthUnavailable,
    TokenSet,
    public_app,
    refresh_tokens,
)
from autodial.clock import Clock
from autodial.config import Settings
from autodial.crypto import TokenCipher
from autodial.models import Account

log = structlog.get_logger(__name__)

REFRESH_BEFORE = timedelta(seconds=60)
REFRESH_BACKOFF = timedelta(minutes=5)


def store_tokens(account: Account, cipher: TokenCipher, tokens: TokenSet) -> None:
    account.access_token = cipher.encrypt(tokens.access_token)
    if tokens.refresh_token:  # amoCRM may leave it out: the old one stays valid then
        account.refresh_token = cipher.encrypt(tokens.refresh_token)
    account.expires_at = tokens.expires_at
    if account.token_status != "ok":
        account.tenant_registered_at = None  # the payment service resumes renewals
    account.token_status = "ok"
    account.refresh_failed_at = None


def account_app(account: Account, cipher: TokenCipher, settings: Settings) -> OAuthApp | None:
    """The integration this account is connected through, or None when its keys are missing."""
    if account.connection == "private":
        secret = cipher.decrypt(account.private_client_secret)
        if not account.private_client_id or secret is None:
            return None
        return OAuthApp(account.private_client_id, secret, settings.oauth_redirect_url)
    return public_app(settings)


class AccountToken:
    """The access token of one account (`autodial.amo.client.TokenProvider`)."""

    def __init__(
        self,
        account_id: int,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        cipher: TokenCipher,
        http: httpx.AsyncClient,
        clock: Clock,
    ) -> None:
        self.account_id = account_id
        self._settings = settings
        self._sessions = sessions
        self._cipher = cipher
        self._http = http
        self._clock = clock
        self._lock = asyncio.Lock()
        self._token: str | None = None
        self._expires_at: datetime | None = None
        self._rejected: str | None = None  # the token amoCRM answered 401 to

    def _fresh(self, token: str | None, expires_at: datetime | None) -> bool:
        return (
            token is not None
            and token != self._rejected
            and expires_at is not None
            and expires_at - REFRESH_BEFORE > self._clock.now()
        )

    def invalidate(self) -> None:
        self._rejected = self._token

    async def get(self) -> str:
        if self._fresh(self._token, self._expires_at):
            assert self._token is not None
            return self._token
        async with self._lock:
            if self._fresh(self._token, self._expires_at):
                assert self._token is not None
                return self._token
            token, expires_at = await self._load_or_refresh()
            self._token, self._expires_at = token, expires_at
            return token

    async def _load_or_refresh(self) -> tuple[str, datetime]:
        now = self._clock.now()
        async with self._sessions() as session:
            account = await session.scalar(
                select(Account).where(Account.id == self.account_id).with_for_update()
            )
            if account is None or not account.active:
                raise TokenInvalid("account is not installed")
            if account.token_status != "ok":
                raise TokenInvalid("amoCRM access was revoked: install the integration again")
            stored = self._cipher.decrypt(account.access_token)
            if self._fresh(stored, account.expires_at):
                assert stored is not None and account.expires_at is not None
                return stored, account.expires_at
            if account.refresh_failed_at and now - account.refresh_failed_at < REFRESH_BACKOFF:
                raise AmoUnavailable(None, "token refresh is backing off")
            refresh = self._cipher.decrypt(account.refresh_token)
            app = account_app(account, self._cipher, self._settings)
            if refresh is None or app is None:
                account.token_status = "reconnect"
                account.tenant_registered_at = None  # renewals are held while it reconnects
                await session.commit()
                # A long-lived token (private integration) has no refresh token: new keys needed.
                raise TokenInvalid("no refresh token: connect the integration again")
            try:
                tokens = await refresh_tokens(self._http, app, account.host, refresh, now)
            except OAuthRejected:
                account.token_status = "reconnect"
                account.tenant_registered_at = None  # renewals are held while it reconnects
                await session.commit()
                log.warning("token_refresh_rejected", account_id=self.account_id)
                raise TokenInvalid("amoCRM refused the refresh token") from None
            except OAuthUnavailable as exc:
                account.refresh_failed_at = now
                await session.commit()
                log.warning("token_refresh_failed", account_id=self.account_id, error=str(exc))
                raise AmoUnavailable(None, f"token refresh failed: {exc}") from None
            store_tokens(account, self._cipher, tokens)
            await session.commit()
            log.info("token_refreshed", account_id=self.account_id)
            return tokens.access_token, tokens.expires_at


class ClientPool:
    """One `AmoClient` per account (each has its own rate limit), created on first use."""

    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        clock: Clock,
        *,
        http: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep | None = None,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.clock = clock
        self.cipher = TokenCipher(settings)
        self.http = http or httpx.AsyncClient(transport=transport)
        self._transport = transport
        self._sleep = sleep
        self._clients: dict[int, tuple[str, AmoClient]] = {}

    async def get(self, account_id: int) -> AmoClient:
        """The account's client; `TokenInvalid` when the account is not installed."""
        async with self.sessions() as session:
            host = await session.scalar(
                select(Account.host).where(Account.id == account_id, Account.active.is_(True))
            )
        if host is None:
            raise TokenInvalid("account is not installed")
        cached = self._clients.get(account_id)
        if cached is not None and cached[0] == host:
            return cached[1]
        token = AccountToken(
            account_id, self.settings, self.sessions, self.cipher, self.http, self.clock
        )
        extra = {"sleep": self._sleep} if self._sleep is not None else {}
        client = AmoClient(
            f"https://{host}",
            token,
            rate_per_s=self.settings.amo_requests_per_second,
            transport=self._transport,
            **extra,
        )
        if cached is not None:
            await cached[1].aclose()
        self._clients[account_id] = (host, client)
        return client

    def client_for_token(self, host: str, token: str) -> AmoClient:
        """A client for a token that is not stored yet (the install callback)."""
        extra = {"sleep": self._sleep} if self._sleep is not None else {}
        return AmoClient(
            f"https://{host}",
            SecretStr(token),
            rate_per_s=self.settings.amo_requests_per_second,
            transport=self._transport,
            **extra,
        )

    async def drop(self, account_id: int) -> None:
        cached = self._clients.pop(account_id, None)
        if cached is not None:
            await cached[1].aclose()

    async def aclose(self) -> None:
        for _, client in self._clients.values():
            await client.aclose()
        self._clients.clear()
        await self.http.aclose()
