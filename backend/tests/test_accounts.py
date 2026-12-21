"""Many accounts: OAuth install and uninstall, token refresh, and isolation between accounts."""

import time
from collections.abc import AsyncIterator

import httpx
import jwt
import pytest

from autodial import dialing
from autodial.accounts import ClientPool
from autodial.amo.errors import TokenInvalid
from autodial.amo.oauth import account_host
from autodial.models import Account, DialSession
from autodial.web.app import create_app
from autodial.web.oauth import uninstall_signature
from tests.conftest import INTEGRATION, SECRET, Deps, FixedClock, install, widget_token
from tests.fake_amo import NEW, PIPELINE, FakeAmo

CALLBACK = "/oauth/amocrm/callback"
UNINSTALL = "/oauth/amocrm/uninstall"


@pytest.fixture
async def fresh(pool: ClientPool, clock: FixedClock) -> AsyncIterator[httpx.AsyncClient]:
    """The app with no account installed yet."""
    app = create_app(
        pool.settings,
        start_background=False,
        session_factory=pool.sessions,
        clock=clock,
        clients=pool,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://dial.example.com"
    ) as c:
        yield c


async def _account(pool: ClientPool, account_id: int = 555) -> Account | None:
    async with pool.sessions() as session:
        return await session.get(Account, account_id)


def test_account_host_accepts_only_amocrm_domains() -> None:
    assert account_host("acme.amocrm.ru") == "acme.amocrm.ru"
    assert account_host("https://Acme.kommo.com/leads") == "acme.kommo.com"
    for bad in ("evil.com", "acme.amocrm.ru.evil.com", "a.b.amocrm.ru", "", None, "amocrm.ru"):
        assert account_host(bad) is None


async def test_install_exchanges_the_code(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo
) -> None:
    response = await fresh.get(CALLBACK, params={"code": "c0de", "referer": "acme.amocrm.ru"})
    assert response.status_code == 200, response.text
    [(host, body)] = amo.token_requests
    assert host == "acme.amocrm.ru"
    assert body["grant_type"] == "authorization_code" and body["code"] == "c0de"
    assert body["client_id"] == INTEGRATION and body["client_secret"] == SECRET
    assert body["redirect_uri"] == "https://dial.example.com/oauth/amocrm/callback"
    account = await _account(pool)
    assert account is not None and account.active and account.subdomain == "acme"
    # Tokens are stored encrypted.
    assert account.access_token and "access-1" not in account.access_token
    assert pool.cipher.decrypt(account.access_token) == "access-1"


async def test_the_bare_address_takes_the_code_too(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo
) -> None:
    # An admin may give amoCRM this server's bare address as the redirect: the code still lands.
    response = await fresh.get("/", params={"code": "c0de", "referer": "acme.amocrm.ru"})
    assert response.status_code == 200, response.text
    assert [body["code"] for _, body in amo.token_requests] == ["c0de"]
    account = await _account(pool)
    assert account is not None and account.active
    # Without a code it is still the service's short description.
    assert (await fresh.get("/")).json()["status"] == "running"


async def test_a_private_integrations_code_is_answered_calmly(
    fresh: httpx.AsyncClient, amo: FakeAmo
) -> None:
    # amoCRM sends one when a private integration's widget is installed; its keys go in the
    # widget, so the answer is a plain page, not an error, on either address.
    for path in (CALLBACK, "/"):
        params = {"code": "c", "referer": "acme.amocrm.ru", "client_id": "someone-else"}
        response = await fresh.get(path, params={**params, "from_widget": "1"})
        assert response.status_code == 200 and "vidjet sozlamalarini" in response.text
    assert amo.token_requests == []  # nothing is exchanged with a secret that is not ours


async def test_install_refuses_bad_requests(fresh: httpx.AsyncClient, amo: FakeAmo) -> None:
    cases = [
        {"error": "access_denied"},
        {"code": "c", "referer": "evil.example.com"},
    ]
    for params in cases:
        assert (await fresh.get(CALLBACK, params=params)).status_code == 400
    assert amo.token_requests == []  # the secret never left for a foreign host
    amo.token_status = 400
    response = await fresh.get(CALLBACK, params={"code": "old", "referer": "acme.amocrm.ru"})
    assert response.status_code == 400


async def test_reinstall_keeps_the_trial_start(
    fresh: httpx.AsyncClient, pool: ClientPool, clock: FixedClock
) -> None:
    await fresh.get(CALLBACK, params={"code": "a", "referer": "acme.amocrm.ru"})
    first = await _account(pool)
    assert first is not None
    clock.advance(days=3)
    await fresh.get(CALLBACK, params={"code": "b", "referer": "acme.amocrm.ru"})
    again = await _account(pool)
    assert again is not None
    assert again.first_seen_at == first.first_seen_at
    assert again.installed_at == clock.now()


async def test_uninstall_needs_the_signature(http: httpx.AsyncClient, deps: Deps) -> None:
    good = {
        "account_id": "555",
        "client_uuid": INTEGRATION,
        "signature": uninstall_signature(SECRET, INTEGRATION, "555"),
    }
    for bad in ({**good, "signature": "0" * 64}, {**good, "client_uuid": "other"}, {}):
        assert (await http.get(UNINSTALL, params=bad)).status_code == 403
    account = await _account(deps.clients)
    assert account is not None and account.active

    run = await dialing.start_session(deps.dial, 555, 11, [[PIPELINE, NEW]], "own")
    assert (await http.get(UNINSTALL, params=good)).status_code == 200
    account = await _account(deps.clients)
    assert account is not None and not account.active
    assert account.access_token is None and account.refresh_token is None
    async with deps.sessions() as session:
        stored = await session.get(DialSession, run.id)
    assert stored is not None and stored.end_reason == "uninstalled"
    # The widget of an uninstalled account is refused.
    headers = {"X-Auth-Token": widget_token(11)}
    assert (await http.get("/widget/api/settings", headers=headers)).status_code == 401


async def test_token_is_refreshed_before_it_expires(
    pool: ClientPool, clock: FixedClock, amo: FakeAmo
) -> None:
    await install(pool, clock, hours=1)
    clock.advance(minutes=59, seconds=30)  # 30 s left: inside the refresh window
    client = await pool.get(555)
    await client.get("/api/v4/account")
    [(_, body)] = amo.token_requests
    assert body["grant_type"] == "refresh_token" and body["refresh_token"] == "refresh-1"
    account = await _account(pool)
    assert account is not None
    assert pool.cipher.decrypt(account.refresh_token) == "refresh-2"
    # The new token is used without another refresh.
    await client.get("/api/v4/account")
    assert len(amo.token_requests) == 1


async def test_rejected_token_is_refreshed_once(
    pool: ClientPool, clock: FixedClock, amo: FakeAmo
) -> None:
    await install(pool, clock)
    client = await pool.get(555)
    amo.valid_tokens.discard("token")  # revoked in amoCRM
    with pytest.raises(TokenInvalid):
        await client.get("/api/v4/account")
    await client.get("/api/v4/account")  # refreshed, then accepted
    assert len(amo.token_requests) == 1


async def test_refused_refresh_needs_a_reinstall(
    pool: ClientPool, clock: FixedClock, amo: FakeAmo
) -> None:
    await install(pool, clock, hours=1)
    clock.advance(hours=1)
    amo.token_status = 401
    client = await pool.get(555)
    with pytest.raises(TokenInvalid):
        await client.get("/api/v4/account")
    account = await _account(pool)
    assert account is not None and account.token_status == "reconnect"


async def test_unreachable_refresh_backs_off(
    pool: ClientPool, clock: FixedClock, amo: FakeAmo
) -> None:
    await install(pool, clock, hours=1)
    clock.advance(hours=1)
    amo.token_status = 503
    client = await pool.get(555)
    for _ in range(3):
        with pytest.raises(Exception, match="token refresh"):
            await client.get("/api/v4/account")
    assert len(amo.token_requests) == 1  # then waits five minutes
    clock.advance(minutes=5, seconds=1)
    amo.token_status = 200
    await client.get("/api/v4/account")
    assert len(amo.token_requests) == 2


async def test_accounts_see_only_their_own_settings(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    other = 777
    amo.account_id, amo.subdomain = other, "beta"
    await install(deps.clients, deps.clock, account_id=other, subdomain="beta")
    acme_headers = {"X-Auth-Token": widget_token(11)}
    beta_headers = {"X-Auth-Token": widget_token(11, account_id=other, subdomain="beta")}
    body = {
        "call_days": [1, 2, 3],
        "call_from": "10:00",
        "call_to": "17:00",
        "max_attempts": 5,
        "retry_minutes": 30,
    }
    response = await http.put("/widget/api/settings", json=body, headers=beta_headers)
    assert response.status_code == 200
    acme = (await http.get("/widget/api/settings", headers=acme_headers)).json()["settings"]
    beta = (await http.get("/widget/api/settings", headers=beta_headers)).json()["settings"]
    assert acme["max_attempts"] == 3 and beta["max_attempts"] == 5
    # Another account's run cannot be touched.
    run = await dialing.start_session(deps.dial, other, 11, [[PIPELINE, NEW]], "own")
    path = f"/widget/api/dial/sessions/{run.id}/stop"
    assert (await http.post(path, headers=acme_headers)).status_code == 404
    # A token whose issuer is another installed account's subdomain is refused (and renames
    # nothing), though a renamed account's new subdomain is followed (test_rename).
    mixed = {"X-Auth-Token": widget_token(11, account_id=other, subdomain="acme")}
    assert (await http.get("/widget/api/settings", headers=mixed)).status_code == 401


async def test_amocrm_com_accounts_can_use_the_widget(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    amo.account_id, amo.subdomain = 778, "global"
    await install(deps.clients, deps.clock, account_id=778, subdomain="global")
    async with deps.sessions() as session:
        account = await session.get(Account, 778)
        assert account is not None
        account.host = "global.amocrm.com"
        await session.commit()
    token = jwt.encode(
        {
            "exp": int(time.time()) + 600,
            "account_id": 778,
            "client_uuid": INTEGRATION,
            "iss": "https://global.amocrm.com",
            "user_id": 11,
        },
        SECRET,
        algorithm="HS256",
    )
    response = await http.get("/widget/api/settings", headers={"X-Auth-Token": token})
    assert response.status_code == 200


async def test_a_kommo_install_accepts_tokens_issued_by_its_amocrm_com_name(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    """amoCRM's Kommo testers (aas78, 17 Dec, seen in duplicate control): installed from
    <sub>.kommo.com, the widget's tokens name <sub>.amocrm.com. Same account, same host kept."""
    amo.account_id, amo.subdomain = 779, "aas78"
    await install(deps.clients, deps.clock, account_id=779, subdomain="aas78")
    async with deps.sessions() as session:
        account = await session.get(Account, 779)
        assert account is not None
        account.host = "aas78.kommo.com"
        await session.commit()
    token = jwt.encode(
        {
            "exp": int(time.time()) + 600,
            "account_id": 779,
            "client_uuid": INTEGRATION,
            "iss": "https://aas78.amocrm.com",
            "user_id": 11,
        },
        SECRET,
        algorithm="HS256",
    )
    response = await http.get("/widget/api/settings", headers={"X-Auth-Token": token})
    assert response.status_code == 200
    async with deps.sessions() as session:
        account = await session.get(Account, 779)
        assert account is not None
        assert account.host == "aas78.kommo.com"
