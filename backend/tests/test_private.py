"""Private integrations (keys typed into the widget, stored per account), tenant registration
and discounts from the payment service."""

import json
import time
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import jwt
import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs

from autodial.accounts import ClientPool
from autodial.amo.meta import fetch_meta, store_meta
from autodial.billing import billing_state, register_tenant, save_subscription
from autodial.models import Account
from autodial.runtime import Runtime
from autodial.web.app import create_app
from autodial.web.oauth import uninstall_signature
from tests.conftest import INTEGRATION, SECRET, FixedClock, install, make_settings
from tests.fake_amo import FakeAmo

CONNECT = "/widget/api/private/connect"
UNINSTALL = "/oauth/amocrm/uninstall"
PRIVATE_ID = "private-int-0001"
PRIVATE_SECRET = "private-secret-0123456789abcdef0123"


def private_widget_token(
    user_id: int = 11,
    account_id: int = 555,
    secret: str = PRIVATE_SECRET,
    client_id: str = PRIVATE_ID,
    subdomain: str = "acme",
) -> str:
    return jwt.encode(
        {
            "exp": int(time.time()) + 600,
            "account_id": account_id,
            "client_uuid": client_id,
            "iss": f"https://{subdomain}.amocrm.ru",
            "user_id": user_id,
        },
        secret,
        algorithm="HS256",
    )


def long_lived(amo: FakeAmo, days: int = 365, start: float | None = None) -> str:
    exp = int((start if start is not None else time.time()) + days * 86400)
    token = jwt.encode({"exp": exp, "sub": "x"}, "amo-own-key-0123456789abcdef0123")
    amo.valid_tokens.add(token)
    return token


@pytest.fixture
async def fresh(pool: ClientPool, clock: FixedClock) -> AsyncIterator[httpx.AsyncClient]:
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


def _keys(token: str, **extra: Any) -> dict[str, Any]:
    return {
        "client_id": PRIVATE_ID,
        "client_secret": PRIVATE_SECRET,
        "long_lived_token": token,
        **extra,
    }


async def test_unknown_private_widget_asks_for_keys(fresh: httpx.AsyncClient) -> None:
    r = await fresh.get("/widget/api/meta", headers={"X-Auth-Token": private_widget_token()})
    assert r.status_code == 401 and r.json()["detail"] == "not_connected"
    # Any other bad token stays a plain 401.
    r = await fresh.get("/widget/api/meta", headers={"X-Auth-Token": "garbage"})
    assert r.status_code == 401 and r.json()["detail"] == "unauthorized"


async def _store_meta(pool: ClientPool, clock: FixedClock) -> None:
    meta = await fetch_meta(await pool.get(555))
    async with pool.sessions() as session:
        await store_meta(session, meta, clock.now())
        await session.commit()


async def test_connect_with_a_long_lived_token(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo, clock: FixedClock
) -> None:
    token = long_lived(amo)
    r = await fresh.post(
        CONNECT, json=_keys(token), headers={"X-Auth-Token": private_widget_token()}
    )
    assert r.status_code == 200, r.text
    assert r.json()["subdomain"] == "acme" and r.json()["expires_at"]
    account = await _account(pool)
    assert account is not None and account.active and account.connection == "private"
    assert account.private_client_id == PRIVATE_ID
    # Stored encrypted, never in plain text.
    assert PRIVATE_SECRET not in (account.private_client_secret or "")
    assert pool.cipher.decrypt(account.private_client_secret) == PRIVATE_SECRET
    assert pool.cipher.decrypt(account.access_token) == token and account.refresh_token is None
    assert amo.token_requests == []  # a long-lived token needs no exchange

    # From now on the widget's private token is accepted, and the account works (the meta is
    # read by the background setup, done here by hand).
    await _store_meta(pool, clock)
    meta = await fresh.get("/widget/api/meta", headers={"X-Auth-Token": private_widget_token()})
    assert meta.status_code == 200
    assert meta.json()["connection"] == "private" and meta.json()["reconnect"] is False
    client = await pool.get(555)
    assert (await client.get("/api/v4/account"))["id"] == 555


async def test_connect_checks_every_key(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo
) -> None:
    token = long_lived(amo)
    good = private_widget_token()
    cases = [
        # wrong secret: the widget token's signature does not match
        (_keys(token, client_secret="wrong-secret-0123456789abcdef"), good, 400, "bad_secret"),
        # wrong integration id
        (_keys(token, client_id="another-int-0001"), good, 400, "bad_keys"),
        # both keys of another integration than the one whose widget sent the request
        (
            _keys(token, client_id="another-int-0001", client_secret="other-secret-0123456789ab"),
            good,
            400,
            "other_integration",
        ),
        # a token amoCRM does not accept
        (_keys("not-a-real-token-123"), good, 400, "bad_token"),
        # a token of another account
        (_keys(token), private_widget_token(account_id=777), 400, "other_account"),
        # not an administrator
        (_keys(token), private_widget_token(user_id=12), 403, "admin_only"),
        # neither or both of token and code
        ({"client_id": PRIVATE_ID, "client_secret": PRIVATE_SECRET}, good, 422, "token_or_code"),
        (_keys(token, auth_code="abc"), good, 422, "token_or_code"),
    ]
    for body, widget, status, code in cases:
        r = await fresh.post(CONNECT, json=body, headers={"X-Auth-Token": widget})
        assert (r.status_code, r.json()["detail"]) == (status, code), body
    assert await _account(pool) is None
    r = await fresh.post(CONNECT, json=_keys(token))  # no widget token at all
    assert r.status_code == 400


async def test_connect_with_an_authorization_code_then_refresh(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo, clock: FixedClock
) -> None:
    body = {"client_id": PRIVATE_ID, "client_secret": PRIVATE_SECRET, "auth_code": "def502"}
    r = await fresh.post(CONNECT, json=body, headers={"X-Auth-Token": private_widget_token()})
    assert r.status_code == 200, r.text
    [(host, exchange)] = amo.token_requests
    assert host == "acme.amocrm.ru"
    assert exchange["client_id"] == PRIVATE_ID and exchange["client_secret"] == PRIVATE_SECRET
    assert exchange["redirect_uri"] == "https://dial.example.com/oauth/amocrm/callback"
    # The refresh uses the account's own integration, not the public one.
    clock.advance(hours=24)
    await (await pool.get(555)).get("/api/v4/account")
    _, refresh = amo.token_requests[1]
    assert refresh["grant_type"] == "refresh_token" and refresh["client_id"] == PRIVATE_ID

    amo.token_status = 400
    body["auth_code"] = "expired-code"
    r = await fresh.post(CONNECT, json=body, headers={"X-Auth-Token": private_widget_token()})
    assert (r.status_code, r.json()["detail"]) == (400, "bad_code")


async def test_switching_public_to_private_keeps_the_tenant(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo, clock: FixedClock
) -> None:
    await install(pool, clock)
    before = await _account(pool)
    assert before is not None and before.connection == "public"
    clock.advance(days=2)
    r = await fresh.post(
        CONNECT, json=_keys(long_lived(amo)), headers={"X-Auth-Token": private_widget_token()}
    )
    assert r.status_code == 200
    after = await _account(pool)
    assert after is not None and after.connection == "private"
    assert after.first_seen_at == before.first_seen_at  # the trial does not start again

    # The public app's uninstall no longer switches the account off...
    public = {
        "account_id": "555",
        "client_uuid": INTEGRATION,
        "signature": uninstall_signature(SECRET, INTEGRATION, "555"),
    }
    assert (await fresh.get(UNINSTALL, params=public)).status_code == 200
    still = await _account(pool)
    assert still is not None and still.active
    # ...but the private integration's own (signed with its secret) does.
    bad = {"account_id": "555", "client_uuid": PRIVATE_ID, "signature": "0" * 64}
    assert (await fresh.get(UNINSTALL, params=bad)).status_code == 403
    private = {**bad, "signature": uninstall_signature(PRIVATE_SECRET, PRIVATE_ID, "555")}
    assert (await fresh.get(UNINSTALL, params=private)).status_code == 200
    gone = await _account(pool)
    assert gone is not None and not gone.active and gone.access_token is None


async def test_expired_long_lived_token_asks_for_new_keys(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo, clock: FixedClock
) -> None:
    token = long_lived(amo, days=1, start=clock.now().timestamp())
    await fresh.post(CONNECT, json=_keys(token), headers={"X-Auth-Token": private_widget_token()})
    clock.value = clock.value + timedelta(days=3)
    with pytest.raises(Exception, match="connect the integration again"):
        await (await pool.get(555)).get("/api/v4/account")
    account = await _account(pool)
    assert account is not None and account.token_status == "reconnect"
    await _store_meta_raw(pool, clock)
    meta = await fresh.get("/widget/api/meta", headers={"X-Auth-Token": private_widget_token()})
    assert meta.json()["reconnect"] is True


async def _store_meta_raw(pool: ClientPool, clock: FixedClock) -> None:
    """The meta as an earlier background read left it (amoCRM refuses the token by now)."""
    meta = await fetch_meta(pool.client_for_token("acme.amocrm.ru", "token"))
    async with pool.sessions() as session:
        await store_meta(session, meta, clock.now())
        await session.commit()


def test_private_only_settings_need_an_encryption_key() -> None:
    with pytest.raises(ValidationError):
        make_settings(amo_client_id=None, amo_client_secret=None)
    with pytest.raises(ValidationError):
        make_settings(amo_client_id=None)
    s = make_settings(
        amo_client_id=None, amo_client_secret=None, token_encryption_key="k" * 43 + "="
    )
    assert not s.public_enabled and s.amo_webhook_key(555)


async def test_redirect_of_a_private_integration_explains_where_keys_go(
    fresh: httpx.AsyncClient,
) -> None:
    r = await fresh.get(
        "/oauth/amocrm/callback",
        params={"code": "x", "referer": "acme.amocrm.ru", "client_id": PRIVATE_ID},
    )
    assert r.status_code == 200 and "vidjet sozlamalarini" in r.text


async def test_tenant_registration_and_discounts(
    pool: ClientPool, clock: FixedClock, amo: FakeAmo
) -> None:
    settings = make_settings(payment_webhook_secret="pay")
    calls: list[dict[str, Any]] = []

    def payment(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer pay"
        if request.url.path == "/api/v1/tenants":
            calls.append(json.loads(request.content))
            return httpx.Response(201, json={"ok": True})
        return httpx.Response(
            200,
            json={
                "status": "none",
                "paid_until": None,
                "discounts": [
                    {"months": 12, "percent": 50, "ends_at": None},
                    {"months": 3, "percent": 10, "ends_at": "2026-12-01T00:00:00+00:00"},
                    {"months": 5, "percent": 10},
                ],
            },
        )

    await install(pool, clock)
    runtime = Runtime(
        settings,
        pool.sessions,
        pool,
        clock,
        http=httpx.AsyncClient(transport=httpx.MockTransport(payment)),
    )
    await runtime.register_tenants()
    [body] = calls
    assert body["widget"] == "auto-dial" and body["amo_account_id"] == 555
    assert body["connection"] == "public" and body["domain"] == "amocrm.ru"
    assert body["trial_until"].startswith("2026-12-14")
    await runtime.register_tenants()
    assert len(calls) == 1  # registered once

    await runtime.poll_billing()
    async with pool.sessions() as session:
        state = await billing_state(session, settings, clock.now(), 555, clock.now())
    # Only the running, valid discounts reach the widget.
    assert state.as_json()["discounts"] == [{"months": 12, "percent": 50, "ends_at": None}]
    await runtime.http.aclose()


async def test_register_tenant_off_without_billing(pool: ClientPool, clock: FixedClock) -> None:
    await install(pool, clock)
    account = await _account(pool)
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert await register_tenant(http, make_settings(), account) is False
    assert await register_tenant(http, make_settings(payment_webhook_secret="p"), account) is False
    await http.aclose()


async def test_payment_event_updates_discounts(pool: ClientPool, clock: FixedClock) -> None:
    await install(pool, clock)
    async with pool.sessions() as session:
        await save_subscription(
            session,
            555,
            status="none",
            paid_until=None,
            now=clock.now(),
            discounts=[{"months": 6, "percent": 20, "ends_at": None}],
        )
        await session.commit()
        state = await billing_state(
            session, make_settings(payment_webhook_secret="p"), clock.now(), 555, clock.now()
        )
    assert state.discounts == ({"months": 6, "percent": 20, "ends_at": None},)


async def test_keys_copied_with_spaces_or_invisible_characters_still_connect(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo
) -> None:
    token = long_lived(amo)
    body = {
        "client_id": f"  {PRIVATE_ID}\n",
        "client_secret": f"\u200b{PRIVATE_SECRET[:10]} {PRIVATE_SECRET[10:]}\u00a0",
        "long_lived_token": f'"{token[:40]}\n{token[40:]}"',
    }
    r = await fresh.post(CONNECT, json=body, headers={"X-Auth-Token": private_widget_token()})
    assert r.status_code == 200, r.text
    account = await _account(pool)
    assert account is not None
    assert pool.cipher.decrypt(account.private_client_secret) == PRIVATE_SECRET


async def test_a_refusal_says_its_reason_in_words_too(
    fresh: httpx.AsyncClient, amo: FakeAmo
) -> None:
    """A widget file older than a reason still shows the reason: the answer carries its text."""
    token = long_lived(amo)
    with capture_logs() as logs:
        r = await fresh.post(
            CONNECT,
            json=_keys(token, client_secret="Parol123"),
            headers={"X-Auth-Token": private_widget_token()},
        )
    assert r.status_code == 400
    assert r.json()["detail"] == "bad_secret"
    assert set(r.json()["message"]) == {"uz", "ru", "en"}
    assert "secret key" in r.json()["message"]["en"]
    (entry,) = [e for e in logs if e["event"] == "private_connect_token_refused"]
    # What the typed secret looks like (a short saved password here), never what it is.
    assert entry["secret_len"] == 8 and entry["secret_plain"] is True
    assert "Parol123" not in repr(logs)


async def test_a_correctly_signed_token_of_another_shape_still_connects(
    fresh: httpx.AsyncClient, amo: FakeAmo
) -> None:
    """A widget token signed with the right secret connects whatever extra claims it carries
    (a number in `sub` or `jti`) and with any HMAC size: only a wrong key is refused."""
    token = long_lived(amo)
    widget = jwt.encode(
        {
            "exp": int(time.time()) + 600,
            "account_id": 555,
            "client_uuid": PRIVATE_ID,
            "iss": "https://acme.amocrm.ru",
            "user_id": 11,
            "sub": 11,
            "jti": 12345,
            "aud": "https://elsewhere.example",
        },
        PRIVATE_SECRET,
        algorithm="HS512",
    )
    r = await fresh.post(CONNECT, json=_keys(token), headers={"X-Auth-Token": widget})
    assert r.status_code == 200, r.text


async def test_a_refused_token_logs_which_check_failed_and_its_shape(
    fresh: httpx.AsyncClient, amo: FakeAmo
) -> None:
    token = long_lived(amo)
    with capture_logs() as logs:
        r = await fresh.post(
            CONNECT,
            json=_keys(token, client_secret="wrong-secret-0123456789abcdef"),
            headers={"X-Auth-Token": private_widget_token()},
        )
    assert r.json()["detail"] == "bad_secret"
    (entry,) = [e for e in logs if e["event"] == "private_connect_token_refused"]
    assert entry["jwt_error"] == "InvalidSignatureError" and entry["token_alg"] == "HS256"
    assert "client_uuid:str" in entry["token_claims"] and "account_id:int" in entry["token_claims"]
    assert PRIVATE_ID not in repr(logs) and "wrong-secret" not in repr(logs)


def _amo_issued(amo: FakeAmo, aud: str = PRIVATE_ID, sub: str = "11", account_id: int = 555) -> str:
    """A long-lived token shaped like amoCRM's: the integration in `aud`, the user in `sub`."""
    exp = int(time.time()) + 365 * 86400
    claims = {"aud": aud, "sub": sub, "account_id": account_id, "exp": exp, "jti": "j"}
    token = jwt.encode(claims, "amo-own-key-0123456789abcdef0123")
    amo.valid_tokens.add(token)
    return token


async def test_an_old_pass_after_a_regenerated_key_still_connects(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo, clock: FixedClock
) -> None:
    # amoCRM keeps a widget pass for up to 30 minutes: after the secret key is regenerated the
    # page can still carry one signed with the old key. The long-lived token amoCRM issued for
    # this integration proves the keys instead, and the widget reloads for a new pass.
    old_pass = private_widget_token(secret="old-secret-before-regeneration-0123")
    with capture_logs() as logs:
        r = await fresh.post(
            CONNECT, json=_keys(_amo_issued(amo)), headers={"X-Auth-Token": old_pass}
        )
    assert r.status_code == 200, r.text
    assert r.json()["reload"] is True
    account = await _account(pool)
    assert account is not None and account.connection == "private"
    assert pool.cipher.decrypt(account.private_client_secret) == PRIVATE_SECRET
    (refused,) = [e for e in logs if e["event"] == "private_connect_token_refused"]
    assert refused["secret_len"] == len(PRIVATE_SECRET) and len(refused["secret_fp"]) == 8
    assert refused["token_left_s"] > 0  # how long the old pass still lives
    (done,) = [e for e in logs if e["event"] == "account_installed"]
    assert done["secret_confirmed"] is False
    assert PRIVATE_SECRET not in repr(logs)

    # The old pass is not accepted for the widget: it offers the keys form again, and says why
    # in the log; a new pass signed with the saved key works.
    await _store_meta(pool, clock)
    with capture_logs() as logs:
        stale = await fresh.get("/widget/api/meta", headers={"X-Auth-Token": old_pass})
    assert (stale.status_code, stale.json()["detail"]) == (401, "not_connected")
    assert any(e["event"] == "widget_private_signature_failed" for e in logs)
    ok = await fresh.get("/widget/api/meta", headers={"X-Auth-Token": private_widget_token()})
    assert ok.status_code == 200


async def test_a_good_pass_needs_no_reload(fresh: httpx.AsyncClient, amo: FakeAmo) -> None:
    r = await fresh.post(
        CONNECT, json=_keys(_amo_issued(amo)), headers={"X-Auth-Token": private_widget_token()}
    )
    assert r.status_code == 200 and r.json()["reload"] is False


async def test_a_wrong_secret_is_not_rescued_by_another_integrations_token(
    fresh: httpx.AsyncClient, pool: ClientPool, amo: FakeAmo
) -> None:
    old_pass = private_widget_token(secret="old-secret-before-regeneration-0123")
    for token in (
        _amo_issued(amo, aud="another-integration-01"),  # issued for another integration
        _amo_issued(amo, account_id=777),  # for another account
        long_lived(amo),  # names no integration
    ):
        r = await fresh.post(CONNECT, json=_keys(token), headers={"X-Auth-Token": old_pass})
        assert (r.status_code, r.json()["detail"]) == (400, "bad_secret"), token
    # A code cannot rescue it either: only amoCRM's long-lived token names the integration.
    r = await fresh.post(
        CONNECT,
        json={"client_id": PRIVATE_ID, "client_secret": PRIVATE_SECRET, "auth_code": "c0de"},
        headers={"X-Auth-Token": old_pass},
    )
    assert r.json()["detail"] == "bad_secret"
    assert await _account(pool) is None


async def test_the_rescue_still_needs_an_admin(fresh: httpx.AsyncClient, amo: FakeAmo) -> None:
    old_pass = private_widget_token(secret="old-secret-before-regeneration-0123")
    r = await fresh.post(
        CONNECT, json=_keys(_amo_issued(amo, sub="12")), headers={"X-Auth-Token": old_pass}
    )
    assert (r.status_code, r.json()["detail"]) == (403, "admin_only")
