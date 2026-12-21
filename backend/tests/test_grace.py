"""A declined renewal: the widget keeps working for the payment service's grace days, every user
is told, and the account's state (uninstalled, reconnecting) stops or holds the auto-payment."""

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from autodial.billing import cancel_subscription, sign
from autodial.models import Account, Subscription
from autodial.runtime import Runtime
from autodial.web import widget_api
from autodial.web.app import create_app
from tests.conftest import PAY_SECRET, Deps, make_settings, widget_token


def auth(user_id: int) -> dict[str, str]:
    return {"X-Auth-Token": widget_token(user_id)}


@pytest.fixture
async def billing_http(deps: Deps) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        make_settings(payment_webhook_secret=PAY_SECRET),
        start_background=False,
        session_factory=deps.sessions,
        clock=deps.clock,
        clients=deps.clients,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://dial.example.com"
    ) as c:
        yield c


async def _event(http: httpx.AsyncClient, event: str, sub: dict[str, Any], at: str) -> None:
    raw = json.dumps(
        {
            "event": event,
            "occurred_at": at,
            "widget": "auto-dial",
            "amo_account_id": 555,
            "amo_subdomain": "acme",
            "subscription": sub,
            "payment": None,
        }
    ).encode()
    response = await http.post(
        "/hooks/promtchi", content=raw, headers={"X-Promtchi-Signature": sign(PAY_SECRET, raw)}
    )
    assert response.status_code == 200


async def test_failed_renewal_keeps_working_in_grace_then_stops_but_still_tells(
    billing_http: httpx.AsyncClient, deps: Deps
) -> None:
    now = deps.clock.now()
    async with deps.sessions() as session:  # the trial is long over
        await session.execute(
            update(Account).where(Account.id == 555).values(first_seen_at=now - timedelta(days=60))
        )
        await session.commit()
    paid_until = now - timedelta(hours=2)
    grace_until = paid_until + timedelta(days=3)
    await _event(
        billing_http,
        "payment.failed",
        {
            "status": "past_due",
            "paid_until": paid_until.isoformat(),
            "access_until": grace_until.isoformat(),
            "grace_until": grace_until.isoformat(),
        },
        (now - timedelta(hours=1)).isoformat(),
    )
    meta = (await billing_http.get("/widget/api/meta", headers=auth(11))).json()
    assert meta["billing"]["active"] is True  # in the grace days
    assert meta["billing"]["status"] == "past_due" and meta["billing"]["payment_failed"] is True
    assert meta["pay_url"]["uz"].endswith("&amo_account_id=555")

    for user in (11, 12):  # every user, admin or not
        notice = (await billing_http.get("/widget/api/notice", headers=auth(user))).json()
        assert notice["show"] is True and notice["active"] is True
        assert notice["is_admin"] is (user == 11)
        assert notice["access_until"] == grace_until.isoformat()

    deps.clock.advance(days=3)  # past the grace days: the payment service suspends
    await _event(
        billing_http,
        "subscription.suspended",
        {"status": "suspended", "paid_until": paid_until.isoformat(), "access_until": None},
        (now + timedelta(days=3)).isoformat(),
    )
    meta = (await billing_http.get("/widget/api/meta", headers=auth(12))).json()
    assert meta["billing"]["active"] is False
    notice = (await billing_http.get("/widget/api/notice", headers=auth(12))).json()
    assert notice["show"] is True and notice["active"] is False

    assert notice["paid_until"] == paid_until.isoformat()  # names this failure

    # Paying again ends the notice; the payment itself is told (admins' bell, once).
    renewed_until = deps.clock.now() + timedelta(days=30)
    await _event(
        billing_http,
        "subscription.renewed",
        {"status": "active", "paid_until": renewed_until.isoformat()},
        (now + timedelta(days=4)).isoformat(),
    )
    assert (await billing_http.get("/widget/api/notice", headers=auth(12))).json() == {
        "show": False,
        "paid": {"until": renewed_until.isoformat()},
        "is_admin": False,
    }
    async with deps.sessions() as session:  # a week after the payment: nothing left to tell
        await session.execute(
            update(Subscription)
            .where(Subscription.account_id == 555)
            .values(last_event_at=deps.clock.now() - timedelta(days=8))
        )
        await session.commit()
    assert (await billing_http.get("/widget/api/notice", headers=auth(11))).json() == {
        "show": False
    }


async def test_no_notice_without_billing_or_when_paid(
    http: httpx.AsyncClient, billing_http: httpx.AsyncClient, deps: Deps
) -> None:
    assert (await http.get("/widget/api/notice", headers=auth(12))).json() == {"show": False}
    async with deps.sessions() as session:
        session.add(
            Subscription(
                account_id=555,
                status="active",
                paid_until=deps.clock.now() + timedelta(days=5),
                updated_at=deps.clock.now(),
            )
        )
        await session.commit()
    assert (await billing_http.get("/widget/api/notice", headers=auth(12))).json() == {
        "show": False
    }


async def test_tenant_state_follows_uninstall_and_reconnect(deps: Deps) -> None:
    sent: list[dict[str, Any]] = []

    async def payment(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(201, json={"ok": True})

    runtime = Runtime(
        make_settings(payment_webhook_secret="pay"),
        deps.sessions,
        deps.clients,
        deps.clock,
        http=httpx.AsyncClient(transport=httpx.MockTransport(payment)),
    )

    async def mark(**values: Any) -> None:
        async with deps.sessions() as session:
            await session.execute(
                update(Account).where(Account.id == 555).values(tenant_registered_at=None, **values)
            )
            await session.commit()

    await runtime.register_tenants()
    await mark(token_status="reconnect")
    await runtime.register_tenants()
    await mark(token_status="ok", active=False)  # uninstalled
    await runtime.register_tenants()
    await runtime.register_tenants()  # registered: nothing more is sent
    assert [(b["amo_account_id"], b["state"]) for b in sent] == [
        (555, "active"),
        (555, "reconnect"),
        (555, "uninstalled"),
    ]


async def test_admin_cancels_the_auto_payment(
    billing_http: httpx.AsyncClient, deps: Deps, monkeypatch: pytest.MonkeyPatch
) -> None:
    paid_until = deps.clock.now() + timedelta(days=20)
    calls: list[tuple[int, str]] = []

    async def fake_cancel(_http: Any, _settings: Any, account_id: int, subdomain: str) -> Any:
        calls.append((account_id, subdomain))
        return {"status": "canceled", "paid_until": paid_until.isoformat(), "access_until": None}

    monkeypatch.setattr(widget_api, "cancel_subscription", fake_cancel)
    denied = await billing_http.post("/widget/api/billing/cancel", headers=auth(12))
    assert denied.status_code == 403  # admins only
    response = await billing_http.post("/widget/api/billing/cancel", headers=auth(11))
    assert response.status_code == 200, response.text
    billing = response.json()["billing"]
    assert billing["status"] == "canceled" and billing["active"] is True  # paid days run out
    assert calls == [(555, "acme")]
    async with deps.sessions() as session:
        sub = await session.get(Subscription, 555)
    assert sub is not None and sub.status == "canceled"


async def test_cancel_call_to_the_payment_service() -> None:
    seen: list[httpx.Request] = []

    async def payment(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if json.loads(request.content)["amo_account_id"] == 1:
            return httpx.Response(404, json={"detail": "no_subscription"})
        return httpx.Response(200, json={"status": "canceled"})

    settings = make_settings(payment_webhook_secret="pay")
    async with httpx.AsyncClient(transport=httpx.MockTransport(payment)) as http:
        assert await cancel_subscription(http, settings, 555, "acme") == {"status": "canceled"}
        assert await cancel_subscription(http, settings, 1, "other") is None
    assert seen[0].url.path == "/api/v1/tenants/cancel"
    assert seen[0].headers["Authorization"] == "Bearer pay"
    assert json.loads(seen[0].content) == {
        "widget": "auto-dial",
        "amo_account_id": 555,
        "subdomain": "acme",
    }
    assert await cancel_subscription(httpx.AsyncClient(), make_settings(), 555, "acme") is None


async def test_price_rise_is_announced_until_it_starts(
    billing_http: httpx.AsyncClient, deps: Deps
) -> None:
    now = deps.clock.now()
    starts = now + timedelta(days=2)
    change = {
        "period_months": 1,
        "old_amount_uzs": 99000,
        "new_amount_uzs": 119000,
        "from": starts.isoformat(),
    }
    raw = json.dumps(
        {
            "event": "price.changed",
            "occurred_at": now.isoformat(),
            "widget": "auto-dial",
            "amo_account_id": 555,
            "subscription": {
                "status": "active",
                "paid_until": (now + timedelta(days=20)).isoformat(),
            },
            "price_change": change,
        }
    ).encode()
    response = await billing_http.post(
        "/hooks/promtchi", content=raw, headers={"X-Promtchi-Signature": sign(PAY_SECRET, raw)}
    )
    assert response.status_code == 200
    meta = (await billing_http.get("/widget/api/meta", headers=auth(12))).json()
    assert meta["billing"]["price_change"] == change
    notice = (await billing_http.get("/widget/api/notice", headers=auth(12))).json()
    assert notice == {"show": False, "price_change": change, "is_admin": False}

    # A later event without the key keeps it; once the new price starts it is no longer shown.
    await _event(
        billing_http,
        "subscription.renewed",
        {"status": "active", "paid_until": (now + timedelta(days=30)).isoformat()},
        (now + timedelta(minutes=5)).isoformat(),
    )
    assert (await billing_http.get("/widget/api/notice", headers=auth(12))).json()["price_change"]
    deps.clock.advance(days=2, minutes=1)
    notice = (await billing_http.get("/widget/api/notice", headers=auth(12))).json()
    assert "price_change" not in notice and notice["paid"]  # the renewal is still news


async def test_failed_renewal_before_the_period_ends_keeps_its_deadline(
    billing_http: httpx.AsyncClient, deps: Deps
) -> None:
    now = deps.clock.now()
    paid_until = now + timedelta(hours=3)
    grace_until = paid_until + timedelta(days=3)
    await _event(
        billing_http,
        "payment.failed",
        {
            "status": "past_due",
            "paid_until": paid_until.isoformat(),
            "access_until": grace_until.isoformat(),
        },
        now.isoformat(),
    )
    billing = (await billing_http.get("/widget/api/meta", headers=auth(11))).json()["billing"]
    assert billing["payment_failed"] is True
    assert billing["access_until"] == grace_until.isoformat()
