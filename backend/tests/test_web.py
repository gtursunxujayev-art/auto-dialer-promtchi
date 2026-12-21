import json
from collections.abc import AsyncIterator

import httpx
import pytest

from autodial.accounts import ClientPool
from autodial.billing import sign
from autodial.models import Subscription
from autodial.web.app import create_app
from tests.conftest import PAY_SECRET, Deps, FixedClock, install, make_settings, widget_token
from tests.fake_amo import PIPELINE, WORK


async def test_health(http: httpx.AsyncClient) -> None:
    assert (await http.get("/health/live")).json() == {"status": "ok"}
    body = (await http.get("/health")).json()
    assert body["database"] is True and body["status"] == "ok"
    # The page is public: it does not tell how many clients the service has.
    assert "accounts" not in body


def test_webhook_key_is_stable_and_secret() -> None:
    a, b = make_settings(), make_settings(amo_client_secret="another-secret-0123456789abcdef")
    assert a.amo_webhook_key(555) == make_settings().amo_webhook_key(555)
    assert a.amo_webhook_key(555) != b.amo_webhook_key(555)
    assert a.amo_webhook_key(555) != a.amo_webhook_key(556)
    assert a.amo_webhook_url(555).startswith("https://dial.example.com/hooks/amocrm/555/")


@pytest.fixture
async def billing_http(deps: Deps) -> AsyncIterator[httpx.AsyncClient]:
    settings = make_settings(payment_webhook_secret=PAY_SECRET)
    app = create_app(
        settings,
        start_background=False,
        session_factory=deps.sessions,
        clock=deps.clock,
        clients=deps.clients,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://dial.example.com"
    ) as c:
        yield c


def payment_body(subdomain: str = "acme", widget: str = "auto-dial") -> bytes:
    return json.dumps(
        {
            "event": "subscription.activated",
            "occurred_at": "2026-12-07T12:00:00+00:00",
            "widget": widget,
            "amo_subdomain": subdomain,
            "subscription": {
                "id": "s1",
                "status": "active",
                "paid_until": "2027-01-07T12:00:00+00:00",
            },
            "payment": None,
        }
    ).encode()


async def _sub(deps: Deps) -> Subscription | None:
    async with deps.sessions() as session:
        return await session.get(Subscription, 555)


async def test_payment_webhook_signed(billing_http: httpx.AsyncClient, deps: Deps) -> None:
    raw = payment_body()
    bad = await billing_http.post(
        "/hooks/promtchi", content=raw, headers={"X-Promtchi-Signature": sign("wrong", raw)}
    )
    assert bad.status_code == 401
    assert await _sub(deps) is None
    ok = await billing_http.post(
        "/hooks/promtchi",
        content=raw,
        headers={"X-Promtchi-Signature": sign(PAY_SECRET, raw), "X-Promtchi-Delivery": "9"},
    )
    assert ok.status_code == 200
    sub = await _sub(deps)
    assert sub is not None and sub.status == "active" and sub.paid_until is not None
    assert sub.last_delivery_id == "9"


async def test_older_payment_event_retried_late_is_ignored(
    billing_http: httpx.AsyncClient, deps: Deps
) -> None:
    """A delayed retry of an older event must not undo what a newer event set."""

    async def send(event: str, status: str, occurred_at: str) -> None:
        body = json.loads(payment_body())
        body.update(event=event, occurred_at=occurred_at)
        body["subscription"]["status"] = status
        raw = json.dumps(body).encode()
        r = await billing_http.post(
            "/hooks/promtchi", content=raw, headers={"X-Promtchi-Signature": sign(PAY_SECRET, raw)}
        )
        assert r.status_code == 200

    await send("subscription.activated", "active", "2026-12-10T10:00:00+00:00")
    await send("subscription.canceled", "canceled", "2026-12-10T12:00:00+00:00")
    await send("subscription.activated", "active", "2026-12-10T10:00:00+00:00")  # late retry
    sub = await _sub(deps)
    assert sub is not None and sub.status == "canceled"
    assert sub.last_event == "subscription.canceled"


async def test_payment_webhook_other_account_ignored(
    billing_http: httpx.AsyncClient, deps: Deps
) -> None:
    for raw in (payment_body(subdomain="other"), payment_body(widget="duplicate-control")):
        response = await billing_http.post(
            "/hooks/promtchi", content=raw, headers={"X-Promtchi-Signature": sign(PAY_SECRET, raw)}
        )
        assert response.status_code == 200
    assert await _sub(deps) is None


async def test_payment_webhook_off_without_secret(http: httpx.AsyncClient) -> None:
    raw = payment_body()
    response = await http.post(
        "/hooks/promtchi", content=raw, headers={"X-Promtchi-Signature": sign(PAY_SECRET, raw)}
    )
    assert response.status_code == 404


def auth(user_id: int) -> dict[str, str]:
    return {"X-Auth-Token": widget_token(user_id)}


async def test_widget_api_needs_a_valid_token(http: httpx.AsyncClient) -> None:
    assert (await http.get("/widget/api/meta")).status_code == 401
    bad = {"X-Auth-Token": widget_token(11, secret="nope")}
    assert (await http.get("/widget/api/meta", headers=bad)).status_code == 401
    other = {"X-Auth-Token": widget_token(11, account_id=1)}
    assert (await http.get("/widget/api/meta", headers=other)).status_code == 401


async def test_widget_meta(http: httpx.AsyncClient) -> None:
    body = (await http.get("/widget/api/meta", headers=auth(11))).json()
    assert body["is_admin"] is True
    assert body["billing"]["status"] == "off"
    assert [p["id"] for p in body["pipelines"]] == [PIPELINE]
    assert body["pay_url"]["uz"].startswith(
        "https://widget.promtchi.uz/subscribe/?widget=auto-dial&amo=acme&amo_account_id="
    )


async def test_settings_need_admin_and_known_stages(http: httpx.AsyncClient) -> None:
    body = {
        "call_days": [1, 2, 3, 4, 5],
        "call_from": "09:00",
        "call_to": "18:00",
        "max_attempts": 2,
        "retry_minutes": 15,
        "no_answer_pipeline_id": PIPELINE,
        "no_answer_status_id": WORK,
    }
    assert (await http.put("/widget/api/settings", json=body, headers=auth(12))).status_code == 403
    saved = await http.put("/widget/api/settings", json=body, headers=auth(11))
    assert saved.status_code == 200, saved.text
    assert saved.json()["settings"]["no_answer_status_id"] == WORK
    seen = (await http.get("/widget/api/settings", headers=auth(12))).json()
    assert seen["settings"]["max_attempts"] == 2 and seen["can_dial"] is True
    for bad in (
        {**body, "no_answer_status_id": 42},
        {**body, "no_answer_status_id": None},
        {**body, "call_from": "18:00", "call_to": "09:00"},
        {**body, "user_ids": [99]},
    ):
        response = await http.put("/widget/api/settings", json=bad, headers=auth(11))
        assert response.status_code == 422, bad


async def test_empty_stats(http: httpx.AsyncClient) -> None:
    body = (await http.get("/widget/api/stats", headers=auth(12))).json()
    assert body["users"] == [] and body["all"] is False
    assert (await http.get("/widget/api/calls", headers=auth(12))).json() == {"calls": []}


async def test_payment_event_found_by_account_id(
    billing_http: httpx.AsyncClient, deps: Deps
) -> None:
    """The amoCRM account id wins over the subdomain, which can be renamed."""
    body = json.loads(payment_body(subdomain="renamed"))
    body["amo_account_id"] = 555
    raw = json.dumps(body).encode()
    r = await billing_http.post(
        "/hooks/promtchi", content=raw, headers={"X-Promtchi-Signature": sign(PAY_SECRET, raw)}
    )
    assert r.status_code == 200
    sub = await _sub(deps)
    assert sub is not None and sub.status == "active"


async def test_payment_event_with_shared_subdomain_is_not_applied(
    billing_http: httpx.AsyncClient, deps: Deps, pool: ClientPool, clock: FixedClock
) -> None:
    await install(pool, clock, account_id=777, subdomain="acme")
    raw = payment_body()
    r = await billing_http.post(
        "/hooks/promtchi", content=raw, headers={"X-Promtchi-Signature": sign(PAY_SECRET, raw)}
    )
    assert r.status_code == 200
    assert await _sub(deps) is None
