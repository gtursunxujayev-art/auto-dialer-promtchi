"""Background work for the app's lifetime, for every installed account: meta refresh, billing
poll, and closing calling runs whose widget went quiet."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

import httpx
import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from autodial import dialing
from autodial.accounts import ClientPool
from autodial.amo.meta import fetch_meta, store_meta
from autodial.billing import (
    UNSET,
    discounts_of,
    fetch_status,
    parse_time,
    price_change_of,
    register_tenant,
    save_subscription,
)
from autodial.clock import Clock
from autodial.config import Settings
from autodial.models import Account

log = structlog.get_logger(__name__)

META_EVERY_S = 600.0
BILLING_EVERY_S = 3600.0
SWEEP_EVERY_S = 60.0


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


class Runtime:
    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        clients: ClientPool,
        clock: Clock,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.clients = clients
        self.clock = clock
        self.http = http or httpx.AsyncClient()
        self.deps = dialing.Deps(sessions, clients, clock, settings.test_phones)
        self._tasks: list[asyncio.Task[None]] = []

    async def _accounts(self) -> list[Account]:
        query = select(Account).where(Account.active.is_(True), Account.token_status == "ok")
        async with self.sessions() as session:
            return list((await session.scalars(query.order_by(Account.id))).all())

    async def _note(self, account_id: int, **values: object) -> None:
        async with self.sessions() as session:
            account = await session.get(Account, account_id)
            if account is not None:
                for key, value in values.items():
                    setattr(account, key, value)
                await session.commit()

    async def refresh_meta(self, account_id: int) -> bool:
        try:
            client = await self.clients.get(account_id)
            meta = await fetch_meta(client)
            if meta.account_id != account_id:
                raise ValueError("the token belongs to another account")
        except Exception as exc:
            log.warning("meta_refresh_failed", account_id=account_id, error=_error(exc))
            await self._note(account_id, meta_error=_error(exc))
            return False
        async with self.sessions() as session:
            await store_meta(session, meta, self.clock.now())
            await session.commit()
        return True

    async def setup_account(self, account_id: int) -> bool:
        """After an install: read the meta, tell the payment service."""
        await self.register_tenants(account_id)
        return await self.refresh_meta(account_id)

    async def register_tenants(self, account_id: int | None = None) -> None:
        """Register tenants the payment service has not confirmed yet (retried every meta tick).

        A reconnect (public or private) registers again, so the payment service learns the
        current connection; it keeps the tenant and its trial."""
        if not self.settings.billing_enabled:
            return
        async with self.sessions() as session:
            # Uninstalled and reconnecting accounts are sent too: the payment service stops
            # (uninstall) or holds (reconnect) their auto-payment.
            query = select(Account).where(Account.tenant_registered_at.is_(None))
            if account_id is not None:
                query = query.where(Account.id == account_id)
            pending = list((await session.scalars(query.order_by(Account.id))).all())
        for account in pending:
            if await register_tenant(self.http, self.settings, account):
                await self._mark_registered(account)

    async def _mark_registered(self, sent: Account) -> None:
        """Mark the tenant registered only if nothing it sent changed meanwhile: a rename or a
        reconnect during the request clears the mark again, and must not be overwritten."""
        async with self.sessions() as session:
            await session.execute(
                update(Account)
                .where(
                    Account.id == sent.id,
                    Account.tenant_registered_at.is_(None),
                    Account.subdomain == sent.subdomain,
                    Account.host == sent.host,
                    Account.connection == sent.connection,
                    Account.installed_at == sent.installed_at,
                    Account.active == sent.active,
                    Account.token_status == sent.token_status,
                )
                .values(tenant_registered_at=self.clock.now())
            )
            await session.commit()

    async def poll_billing(self, account_id: int | None = None) -> None:
        if not self.settings.billing_enabled:
            return
        for account in await self._accounts():
            if account_id is not None and account.id != account_id:
                continue
            body = await fetch_status(self.http, self.settings, account.subdomain, account.id)
            if body is None:
                continue
            async with self.sessions() as session:
                await save_subscription(
                    session,
                    account.id,
                    status=str(body.get("status") or "none"),
                    paid_until=parse_time(body.get("paid_until")),
                    access_until=parse_time(body.get("access_until")),
                    now=self.clock.now(),
                    checked=True,
                    discounts=discounts_of(body),
                    # Older payment services do not send it: leave what a webhook stored.
                    price_change=price_change_of(body) if "price_change" in body else UNSET,
                )
                await session.commit()

    async def _meta_tick(self) -> None:
        await self.register_tenants()
        for account in await self._accounts():
            await self.refresh_meta(account.id)

    async def _billing_tick(self) -> None:
        await self.poll_billing()

    async def reencrypt_tokens(self) -> int:
        """Re-encrypt stored tokens and private keys an older key wrote with the current one, so
        an old key (or a regenerated AMO_CLIENT_SECRET) can later be dropped. The plain values do
        not change. Returns how many values were rewritten."""
        cipher = self.clients.cipher
        changed = 0
        async with self.sessions() as session:
            rows = (await session.scalars(select(Account).with_for_update())).all()
            for account in rows:
                for field in ("access_token", "refresh_token", "private_client_secret"):
                    rotated = cipher.rotate(getattr(account, field))
                    if rotated is not None:
                        setattr(account, field, rotated)
                        changed += 1
            await session.commit()
        if changed:
            log.info("tokens_reencrypted", values=changed)
        return changed

    async def start(self) -> None:
        try:
            await self.reencrypt_tokens()
        except Exception as exc:  # noqa: BLE001 - tokens still open with the older key
            log.warning("reencrypt_failed", error=_error(exc))
        # The catch-up for every account (webhooks, payment status) runs in the background:
        # with many accounts it takes minutes, and the server must answer right after a restart.
        self._tasks = [
            asyncio.create_task(self._startup_jobs()),
            asyncio.create_task(self._every(META_EVERY_S, self._meta_tick)),
            asyncio.create_task(self._every(BILLING_EVERY_S, self._billing_tick)),
            asyncio.create_task(self._every(SWEEP_EVERY_S, self._sweep)),
        ]

    async def _sweep(self) -> None:
        await dialing.sweep(self.deps)

    async def _startup_jobs(self) -> None:
        try:
            for account in await self._accounts():
                await self.setup_account(account.id)
            await self.poll_billing()
        except Exception as exc:  # a database hiccup at start must not stop the service
            log.warning("startup_job_failed", error=_error(exc))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks = []
        await self.http.aclose()

    async def _every(self, seconds: float, job: Callable[[], Awaitable[object]]) -> None:
        while True:
            await asyncio.sleep(seconds)
            try:
                await job()
            except Exception as exc:  # a background job never dies
                log.warning("background_job_failed", error=type(exc).__name__)
