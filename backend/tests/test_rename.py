"""An amoCRM account renamed (acme -> newname): the account is found by its id, and the API host,
the subdomain and the payment link follow the new name."""

import json

import httpx
import jwt
from sqlalchemy import select

from autodial import dialing
from autodial.accounts import ClientPool
from autodial.amo.meta import fetch_meta, store_meta
from autodial.models import Account, Subscription
from autodial.rename import follow_rename
from autodial.runtime import Runtime
from autodial.web.oauth import uninstall_signature
from tests.conftest import (
    INTEGRATION,
    SECRET,
    Deps,
    FixedClock,
    install,
    make_settings,
    widget_token,
)
from tests.fake_amo import FakeAmo

OLD, NEW_HOST = "acme.amocrm.ru", "newname.amocrm.ru"


async def _account(deps: Deps) -> Account:
    async with deps.sessions() as session:
        row = await session.get(Account, 555)
        assert row is not None
        return row


def _rename(amo: FakeAmo) -> None:
    amo.subdomain = "newname"
    amo.gone_hosts.add(OLD)
    amo.hosts.clear()


async def test_widget_token_of_the_new_name_is_accepted_and_moves_the_host(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    _rename(amo)
    headers = {"X-Auth-Token": widget_token(11, subdomain="newname")}
    response = await http.get("/widget/api/meta", headers=headers)
    assert response.status_code == 200
    # The admin read went to the new host (the old one answers 404 now).
    assert response.json()["is_admin"] is True
    assert amo.hosts and set(amo.hosts) == {NEW_HOST}
    row = await _account(deps)
    assert (row.subdomain, row.host) == ("newname", NEW_HOST)
    body = (await http.get("/widget/api/meta", headers=headers)).json()
    assert body["pay_url"]["uz"].endswith("&amo=newname&amo_account_id=555")


async def test_old_name_token_still_works_before_the_rename(http: httpx.AsyncClient) -> None:
    headers = {"X-Auth-Token": widget_token(11)}
    assert (await http.get("/widget/api/meta", headers=headers)).status_code == 200


def _token_from(issuer: str) -> str:
    claims = jwt.decode(widget_token(11), SECRET, algorithms=["HS256"])
    claims["iss"] = f"https://{issuer}"
    return jwt.encode(claims, SECRET, algorithm="HS256")


async def test_a_token_from_outside_amocrm_is_refused(http: httpx.AsyncClient, deps: Deps) -> None:
    for issuer in ("evil.example.com", "newname.amocrm.ru.evil.com", "amocrm.ru"):
        headers = {"X-Auth-Token": _token_from(issuer)}
        assert (await http.get("/widget/api/meta", headers=headers)).status_code == 401
    row = await _account(deps)
    assert (row.subdomain, row.host) == ("acme", OLD)


async def test_another_accounts_token_never_renames(http: httpx.AsyncClient, deps: Deps) -> None:
    token = widget_token(11, account_id=1, subdomain="newname")
    assert (await http.get("/widget/api/meta", headers={"X-Auth-Token": token})).status_code == 401
    assert (await _account(deps)).host == OLD


async def test_meta_with_a_new_subdomain_moves_the_host(deps: Deps, amo: FakeAmo) -> None:
    amo.subdomain = "newname"  # the old host still answers here, as it may for a while
    meta = await fetch_meta(await deps.clients.get(555))
    async with deps.sessions() as session:
        assert await store_meta(session, meta, deps.clock.now())
        await session.commit()
    row = await _account(deps)
    assert (row.subdomain, row.host) == ("newname", NEW_HOST)


async def test_rename_retries_a_refresh_that_failed_on_the_old_host(
    deps: Deps, amo: FakeAmo
) -> None:
    _rename(amo)
    deps.clock.advance(hours=25)  # the access token expired: a refresh is needed
    async with deps.sessions() as session:
        row = await session.get(Account, 555)
        assert row is not None
        row.token_status = "reconnect"  # the refresh went to the old host and was refused
        assert await follow_rename(session, 555, NEW_HOST)
        await session.commit()
    row = await _account(deps)
    assert row.token_status == "ok"
    client = await deps.clients.get(555)
    assert (await client.get("/api/v4/account"))["subdomain"] == "newname"
    assert [host for host, _ in amo.token_requests] == [NEW_HOST]


async def test_same_name_on_another_amocrm_domain_keeps_the_host(deps: Deps) -> None:
    async with deps.sessions() as session:
        assert not await follow_rename(session, 555, "acme.kommo.com")
        assert not await follow_rename(session, 555, "not a host")
    assert (await _account(deps)).host == OLD


async def test_uninstall_rename_reinstall_is_the_same_tenant(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    """Settings, the trial clock and the subscription stay with the account id, not the name."""
    async with deps.sessions() as session:
        await dialing.save_settings(session, 555, {"max_attempts": 7}, deps.clock.now())
        session.add(Subscription(account_id=555, status="active", updated_at=deps.clock.now()))
        await session.commit()
    first_seen = (await _account(deps)).first_seen_at
    uninstall = {
        "account_id": "555",
        "client_uuid": INTEGRATION,
        "signature": uninstall_signature(SECRET, INTEGRATION, "555"),
    }
    assert (await http.get("/oauth/amocrm/uninstall", params=uninstall)).status_code == 200
    assert not (await _account(deps)).active

    _rename(amo)
    deps.clock.advance(days=3)
    response = await http.get(
        "/oauth/amocrm/callback", params={"code": "again", "referer": NEW_HOST}
    )
    assert response.status_code == 200, response.text

    row = await _account(deps)
    assert row.active and (row.subdomain, row.host) == ("newname", NEW_HOST)
    assert row.first_seen_at == first_seen  # the trial does not start again
    assert row.tenant_registered_at is None  # the payment service hears the new name
    async with deps.sessions() as session:
        assert (await session.get(Subscription, 555)).status == "active"  # type: ignore[union-attr]
        accounts = (await session.scalars(select(Account))).all()
    assert [a.id for a in accounts] == [555]  # no second tenant
    headers = {"X-Auth-Token": widget_token(11, subdomain="newname")}
    conf = (await http.get("/widget/api/settings", headers=headers)).json()["settings"]
    assert conf["max_attempts"] == 7


async def test_a_rename_tells_the_payment_service_again(deps: Deps) -> None:
    async with deps.sessions() as session:
        row = await session.get(Account, 555)
        assert row is not None
        row.tenant_registered_at = deps.clock.now()
        assert await follow_rename(session, 555, NEW_HOST)
        await session.commit()
    assert (await _account(deps)).tenant_registered_at is None


async def test_a_rename_during_registration_is_sent_on_the_next_round(
    pool: ClientPool, clock: FixedClock
) -> None:
    """The payment service got the old name: the mark the rename cleared must stay clear."""
    sent: list[str] = []

    async def payment(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["subdomain"])
        if len(sent) == 1:  # renamed while the first registration is on its way
            async with pool.sessions() as session:
                assert await follow_rename(session, 555, NEW_HOST)
                await session.commit()
        return httpx.Response(201, json={"ok": True})

    await install(pool, clock)
    runtime = Runtime(
        make_settings(payment_webhook_secret="pay"),
        pool.sessions,
        pool,
        clock,
        http=httpx.AsyncClient(transport=httpx.MockTransport(payment)),
    )
    await runtime.register_tenants()
    await runtime.register_tenants()
    await runtime.register_tenants()
    assert sent == ["acme", "newname"]
    async with pool.sessions() as session:
        row = await session.get(Account, 555)
        assert row is not None and row.tenant_registered_at is not None
