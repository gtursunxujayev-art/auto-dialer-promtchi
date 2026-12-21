import os
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from autodial import dialing
from autodial.accounts import ClientPool
from autodial.amo.meta import fetch_meta, store_meta
from autodial.amo.oauth import TokenSet
from autodial.config import Settings
from autodial.db import make_engine, make_session_factory
from autodial.models import Base
from autodial.web.app import create_app
from autodial.web.oauth import save_install
from tests.fake_amo import FakeAmo

TEST_DB = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://t:t@127.0.0.1:5432/autodial_test"
)
SECRET = "integration-secret-0123456789abcdef"
INTEGRATION = "int-uuid"
PAY_SECRET = "pay-secret"


@dataclass
class Deps:
    settings: Settings
    sessions: async_sessionmaker[AsyncSession]
    clients: ClientPool
    clock: "FixedClock"

    @property
    def dial(self) -> dialing.Deps:
        return dialing.Deps(self.sessions, self.clients, self.clock)


class FixedClock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.value

    def advance(self, **kwargs: float) -> None:
        self.value += timedelta(**kwargs)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "amo_client_id": INTEGRATION,
        "amo_client_secret": SECRET,
        "database_url": TEST_DB,
        "public_base_url": "https://dial.example.com",
        "_env_file": None,
    }
    values.update(overrides)
    return Settings(**values)


async def _no_sleep(_: float) -> None:
    return None


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = make_engine(TEST_DB, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield make_session_factory(engine)
    await engine.dispose()


@pytest.fixture
def amo() -> FakeAmo:
    return FakeAmo()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
async def pool(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    clock: FixedClock,
    amo: FakeAmo,
) -> AsyncIterator[ClientPool]:
    p = ClientPool(settings, sessions, clock, transport=amo.transport(), sleep=_no_sleep)
    yield p
    await p.aclose()


async def install(
    pool: ClientPool,
    clock: FixedClock,
    *,
    account_id: int = 555,
    subdomain: str = "acme",
    access: str = "token",
    hours: float = 24,
) -> None:
    """An installed account with tokens and its meta, as after the OAuth callback."""
    async with pool.sessions() as session:
        await save_install(
            session,
            account_id=account_id,
            subdomain=subdomain,
            host=f"{subdomain}.amocrm.ru",
            tokens=TokenSet(access, "refresh-1", clock.now() + timedelta(hours=hours)),
            pool=pool,
            now=clock.now(),
        )
        await session.commit()
    meta = await fetch_meta(await pool.get(account_id))
    async with pool.sessions() as session:
        await store_meta(session, meta, clock.now())
        await session.commit()


@pytest.fixture
async def deps(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    pool: ClientPool,
    clock: FixedClock,
) -> Deps:
    await install(pool, clock)
    return Deps(settings, sessions, pool, clock)


def widget_token(
    user_id: int = 11, account_id: int = 555, secret: str = SECRET, subdomain: str = "acme"
) -> str:
    return jwt.encode(
        {
            "exp": int(time.time()) + 600,
            "account_id": account_id,
            "client_uuid": INTEGRATION,
            "iss": f"https://{subdomain}.amocrm.ru",
            "user_id": user_id,
        },
        secret,
        algorithm="HS256",
    )


@pytest.fixture
async def http(deps: Deps) -> AsyncIterator[httpx.AsyncClient]:
    """The app (no background tasks) over the test database and the fake amoCRM."""
    app = create_app(
        deps.settings,
        start_background=False,
        session_factory=deps.sessions,
        clock=deps.clock,
        clients=deps.clients,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://dial.example.com") as c:
        c.app = app  # type: ignore[attr-defined]
        yield c
