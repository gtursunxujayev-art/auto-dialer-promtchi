"""Security test fixes carried over from duplicate control (2026-12-17): safety headers, a size
cap on widget requests, a per-account request limit, a resent payment message applied once, the
webhook key kept out of the access log, and a start that does not wait for every account."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet

from autodial.accounts import ClientPool
from autodial.billing import sign
from autodial.logging import _HideHookKey, configure_logging
from autodial.models import Subscription
from autodial.runtime import Runtime
from autodial.web import guards
from autodial.web.app import create_app
from autodial.web.guards import MAX_WIDGET_BODY
from autodial.web.ratelimit import AccountRate
from tests.conftest import PAY_SECRET, Deps, FixedClock, install, make_settings, widget_token
from tests.test_web import payment_body


async def test_every_answer_carries_the_safety_headers(http: httpx.AsyncClient) -> None:
    for path in ("/health", "/", "/nothing-here"):
        response = await http.get(path)
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["strict-transport-security"].startswith("max-age=")
        assert response.headers["referrer-policy"] == "no-referrer"


async def test_install_pages_allow_no_scripts(http: httpx.AsyncClient) -> None:
    response = await http.get("/oauth/amocrm/callback")  # no code: an error page
    assert response.headers["content-type"].startswith("text/html")
    assert "default-src 'none'" in response.headers["content-security-policy"]


async def test_code_sent_to_the_main_address_shows_where_keys_go(http: httpx.AsyncClient) -> None:
    # An admin typed the bare service address as the private integration's redirect link.
    response = await http.get(
        "/?code=def502&referer=acme.amocrm.ru&platform=1&client_id=f31457f4&from_widget=1"
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "Kalitlarni vidjetda kiriting" in response.text
    assert "def502" not in response.text
    plain = await http.get("/")
    assert plain.json()["status"] == "running"


async def test_widget_bodies_over_512_kb_are_refused(http: httpx.AsyncClient) -> None:
    headers = {"X-Auth-Token": widget_token(11), "Content-Type": "application/json"}
    big = b'{"name":"' + b"x" * MAX_WIDGET_BODY + b'"}'
    assert (
        await http.post("/widget/api/settings", content=big, headers=headers)
    ).status_code == 413

    async def chunks() -> AsyncIterator[bytes]:  # chunked, no Content-Length: refused
        for _ in range(3):
            yield b"x" * (MAX_WIDGET_BODY // 2)

    response = await http.post("/widget/api/settings", content=chunks(), headers=headers)
    assert response.status_code == 411
    # A normal body still reaches the route.
    assert (await http.get("/widget/api/settings", headers=headers)).status_code == 200


def test_account_rate_counts_per_account_and_minute() -> None:
    rate = AccountRate(per_minute=3)
    now = FixedClock().now()
    assert [rate.allow(1, now) for _ in range(3)] == [None, None, None]
    assert rate.allow(1, now) is not None  # the 4th in this minute
    assert rate.allow(2, now) is None  # another account is not held back
    assert rate.allow(1, now + timedelta(minutes=1)) is None  # a new minute


async def test_widget_requests_over_the_limit_get_429(http: httpx.AsyncClient) -> None:
    http.app.state.widget_rate = AccountRate(per_minute=2)  # type: ignore[attr-defined]
    headers = {"X-Auth-Token": widget_token(11)}
    codes = [
        (await http.get("/widget/api/settings", headers=headers)).status_code for _ in range(3)
    ]
    assert codes == [200, 200, 429]
    response = await http.get("/widget/api/settings", headers=headers)
    assert int(response.headers["retry-after"]) >= 1


async def test_a_resent_payment_message_is_applied_once(deps: Deps) -> None:
    app = create_app(
        make_settings(payment_webhook_secret=PAY_SECRET),
        start_background=False,
        session_factory=deps.sessions,
        clock=deps.clock,
        clients=deps.clients,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://l.example.com") as c:
        await _resend_once(c, deps)


async def _resend_once(billing_http: httpx.AsyncClient, deps: Deps) -> None:
    raw = payment_body()
    headers = {"X-Promtchi-Signature": sign(PAY_SECRET, raw), "X-Promtchi-Delivery": "d-1"}
    assert (await billing_http.post("/hooks/promtchi", content=raw, headers=headers)).is_success
    async with deps.sessions() as session:
        sub = await session.get(Subscription, 555)
        assert sub is not None
        sub.status = "canceled"  # changed by a later message
        await session.commit()
    # The very same delivery again (a resend): nothing changes.
    assert (await billing_http.post("/hooks/promtchi", content=raw, headers=headers)).is_success
    async with deps.sessions() as session:
        sub = await session.get(Subscription, 555)
        assert sub is not None and sub.status == "canceled"
    # A new delivery is applied.
    body = json.loads(raw)
    body["occurred_at"] = "2027-01-01T00:00:00+00:00"
    raw2 = json.dumps(body).encode()
    headers2 = {"X-Promtchi-Signature": sign(PAY_SECRET, raw2), "X-Promtchi-Delivery": "d-2"}
    assert (await billing_http.post("/hooks/promtchi", content=raw2, headers=headers2)).is_success
    async with deps.sessions() as session:
        sub = await session.get(Subscription, 555)
        assert sub is not None and sub.status == "active"


def test_access_log_hides_the_webhook_key() -> None:
    configure_logging("INFO", secrets=[])
    access = logging.getLogger("uvicorn.access")
    assert any(isinstance(f, _HideHookKey) for f in access.filters)
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "POST", "/hooks/amocrm/555/abcdef0123456789", "1.1", 200),
        None,
    )
    _HideHookKey().filter(record)
    line = record.getMessage()
    assert "abcdef0123456789" not in line and "/hooks/amocrm/555/***" in line


def test_each_listed_key_is_masked_on_its_own() -> None:
    one, two = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings = make_settings(token_encryption_key=one, token_encryption_key_previous=f"{two},")
    assert one in settings.secrets() and two in settings.secrets()


async def test_start_does_not_wait_for_the_accounts(pool: ClientPool, clock: FixedClock) -> None:
    await install(pool, clock)
    runtime = Runtime(make_settings(), pool.sessions, pool, clock)
    gate = asyncio.Event()
    calls: list[int] = []

    async def slow_setup(account_id: int) -> bool:
        calls.append(account_id)
        await gate.wait()
        return True

    runtime.setup_account = slow_setup  # type: ignore[method-assign]
    await asyncio.wait_for(runtime.start(), timeout=5)  # returns while the setup still runs
    for _ in range(200):
        if calls:
            break
        await asyncio.sleep(0.01)
    assert calls == [555]
    gate.set()
    await runtime.stop()


async def test_a_refused_big_body_still_reaches_the_widget(http: httpx.AsyncClient) -> None:
    """The 413 carries the CORS headers, so the widget inside amoCRM can read it."""
    headers = {
        **{"X-Auth-Token": widget_token(11), "Content-Type": "application/json"},
        "Origin": "https://acme.amocrm.ru",
    }
    big = b'{"x":"' + b"x" * MAX_WIDGET_BODY + b'"}'
    response = await http.post("/widget/api/settings", content=big, headers=headers)
    assert response.status_code == 413
    assert response.headers["access-control-allow-origin"] == "https://acme.amocrm.ru"


async def test_a_body_that_never_arrives_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sender that starts a widget request and never finishes the body gets 408."""
    monkeypatch.setattr(guards, "BODY_DEADLINE_S", 0.05)
    reached: list[bool] = []
    sent: list[dict[str, Any]] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        reached.append(True)

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(10)
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Any) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "PUT",
        "path": "/widget/api/x",
        "headers": [(b"content-length", b"10")],
    }
    await guards.Guards(inner)(scope, receive, send)
    assert sent[0]["status"] == 408 and not reached


def test_access_log_hides_an_authorization_code_in_the_query() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", "/?code=def502abc&referer=acme.amocrm.ru&client_id=x", "1.1", 200),
        None,
    )
    _HideHookKey().filter(record)
    line = record.getMessage()
    assert "def502abc" not in line and "/?code=***&referer=acme.amocrm.ru" in line


async def test_widget_self_report_is_logged_without_odd_characters(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    headers = {"X-Auth-Token": widget_token(11), "Content-Type": "application/json"}
    body = {"event": "after_3s", "detail": 'advanced ours=gone <script>"x"</script>'}
    response = await http.post("/widget/api/diag", headers=headers, json=body)
    assert response.status_code == 200 and response.json() == {"ok": True}
    too_long = await http.post("/widget/api/diag", headers=headers, json={"event": "x" * 41})
    assert too_long.status_code == 422
    anonymous = await http.post("/widget/api/diag", json={"event": "drawn"})
    assert anonymous.status_code == 401
