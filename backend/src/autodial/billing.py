"""Promtchi subscription: signed webhooks from payment.promtchi.uz and its status API.

Billing is off when PAYMENT_WEBHOOK_SECRET is not set. With it, calling works while `paid_until`
is in the future (or in the grace days of a declined renewal), or during the trial:
BILLING_TRIAL_DAYS from the account's first install.
Everything is per amoCRM account; the payment service names the account by its amoCRM id
(`amo_account_id`) and its subdomain.
"""

import hashlib
import hmac
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from autodial.config import Settings
from autodial.models import Subscription

log = structlog.get_logger(__name__)

SIGNATURE_HEADER = "X-Promtchi-Signature"
EVENTS = {
    "subscription.activated",
    "subscription.renewed",
    "subscription.suspended",
    "subscription.canceled",
    "payment.failed",
    "discounts.updated",  # the owner gave or took back a discount: body carries `discounts`
    "price.changed",  # a price rise; the old price is kept until `price_change.from`
}

UNSET: Any = object()


def price_change_of(body: dict[str, Any]) -> dict[str, Any] | None:
    """The `price_change` of a status answer or event, cleaned (None: nothing announced)."""
    raw = body.get("price_change")
    if not isinstance(raw, dict):
        return None
    try:
        out = {
            "period_months": int(raw["period_months"]),
            "old_amount_uzs": int(raw["old_amount_uzs"]),
            "new_amount_uzs": int(raw["new_amount_uzs"]),
            "from": str(raw["from"])[:40],
        }
    except (KeyError, TypeError, ValueError):
        return None
    return out if parse_time(out["from"]) is not None else None


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def signature_ok(secret: str, body: bytes, given: str | None) -> bool:
    return bool(given) and hmac.compare_digest(sign(secret, body), str(given).strip().lower())


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


# The payment service's states after a declined renewal: past_due while it retries in the grace
# days, suspended after them.
FAILED_STATUSES = ("past_due", "suspended")


@dataclass(frozen=True)
class BillingState:
    enabled: bool
    active: bool
    status: str  # off | trial | active | canceled | suspended | expired | none ...
    paid_until: datetime | None
    trial_until: datetime | None
    trial_used: int | None = None
    trial_limit: int | None = None
    discounts: tuple[dict[str, Any], ...] = ()
    access_until: datetime | None = None  # set while a renewal is retried in the grace days
    # The auto-payment failed: every user is told until the account pays or uninstalls (the
    # widget keeps working for the grace days, then stops).
    payment_failed: bool = False
    # An announced price rise still ahead: {period_months, old_amount_uzs, new_amount_uzs, from}.
    price_change: dict[str, Any] | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "price_change": self.price_change,
            "access_until": self.access_until.isoformat() if self.access_until else None,
            "payment_failed": self.payment_failed,
            "discounts": list(self.discounts),
            "enabled": self.enabled,
            "active": self.active,
            "status": self.status,
            "paid_until": self.paid_until.isoformat() if self.paid_until else None,
            "trial_until": self.trial_until.isoformat() if self.trial_until else None,
            "trial_used": self.trial_used,
            "trial_limit": self.trial_limit,
        }


async def save_subscription(
    session: AsyncSession,
    account_id: int,
    *,
    status: str,
    paid_until: datetime | None,
    now: datetime,
    access_until: datetime | None = None,
    event: str | None = None,
    event_at: datetime | None = None,
    delivery_id: str | None = None,
    checked: bool = False,
    discounts: list[dict[str, Any]] | None = None,
    price_change: Any = UNSET,
) -> None:
    values: dict[str, Any] = {
        "status": status[:30],
        "paid_until": paid_until,
        "access_until": access_until,
        "updated_at": now,
    }
    if event is not None:
        values["last_event"] = event[:50]
    if event_at is not None:
        values["last_event_at"] = event_at
    if delivery_id is not None:
        values["last_delivery_id"] = delivery_id[:100]
    if checked:
        values["checked_at"] = now
    if discounts is not None:
        values["discounts"] = discounts
    if price_change is not UNSET:
        values["price_change"] = price_change
    await session.execute(
        insert(Subscription)
        .values(account_id=account_id, **values)
        .on_conflict_do_update(index_elements=[Subscription.account_id], set_=values)
    )


async def is_stale(session: AsyncSession, account_id: int, event_at: datetime | None) -> bool:
    """True for an event older than the newest one applied (a delayed retry of an old delivery).

    The payment service stamps each event with `occurred_at` when it is made, so a retried older
    delivery must not overwrite the state a newer one set.
    """
    if event_at is None:
        return False
    newest = await session.scalar(
        select(Subscription.last_event_at).where(Subscription.account_id == account_id)
    )
    return newest is not None and event_at < newest


async def is_repeat(session: AsyncSession, account_id: int, delivery_id: str | None) -> bool:
    """True when this delivery (the `X-Promtchi-Delivery` id) is the one applied last for the
    account: a resend of the same message changes nothing, so it is not applied again."""
    if not delivery_id:
        return False
    last = await session.scalar(
        select(Subscription.last_delivery_id).where(Subscription.account_id == account_id)
    )
    return last is not None and last == delivery_id[:100]


async def billing_state(
    session: AsyncSession,
    settings: Settings,
    now: datetime,
    account_id: int,
    first_seen_at: datetime | None,
) -> BillingState:
    if not settings.billing_enabled:
        return BillingState(False, True, "off", None, None)
    sub = await session.scalar(select(Subscription).where(Subscription.account_id == account_id))
    state = await _billing_state(session, settings, now, account_id, first_seen_at, sub)
    offers = current_discounts(sub.discounts if sub else None, now)
    if offers:
        state = replace(state, discounts=offers)
    if sub is not None and sub.status in FAILED_STATUSES:
        state = replace(state, payment_failed=True)
    change = sub.price_change if sub is not None else None
    starts = parse_time(change.get("from")) if isinstance(change, dict) else None
    if starts is not None and starts > now and sub is not None and sub.status != "canceled":
        state = replace(state, price_change=change)
    return state


# A paid (or gifted) period that started this recently is told to the account's admins once, in
# amoCRM's notification bell (the widget remembers per user which period it told).
PAID_NOTICE_DAYS = 7
PAID_EVENTS = ("subscription.activated", "subscription.renewed")


async def recent_payment(
    session: AsyncSession, account_id: int, now: datetime
) -> dict[str, Any] | None:
    """`{"until": paid_until}` when the account's last subscription event was a payment (first
    one or a renewal) in the last `PAID_NOTICE_DAYS` days and that period is running."""
    sub = await session.scalar(select(Subscription).where(Subscription.account_id == account_id))
    if sub is None or sub.status != "active" or sub.last_event not in PAID_EVENTS:
        return None
    if sub.paid_until is None or sub.paid_until <= now or sub.last_event_at is None:
        return None
    if sub.last_event_at < now - timedelta(days=PAID_NOTICE_DAYS):
        return None
    return {"until": sub.paid_until.isoformat()}


def current_discounts(raw: object, now: datetime) -> tuple[dict[str, Any], ...]:
    """The discounts still running, cleaned to {months, percent, ends_at} (as the widget shows)."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        months, percent = item.get("months"), item.get("percent")
        if months not in (1, 3, 6, 12) or not isinstance(percent, int) or not 0 < percent <= 100:
            continue
        ends_at = parse_time(item.get("ends_at"))
        if ends_at is not None and ends_at <= now:
            continue
        out.append(
            {
                "months": months,
                "percent": percent,
                "ends_at": ends_at.isoformat() if ends_at else None,
            }
        )
    return tuple(sorted(out, key=lambda d: d["months"]))


def discounts_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The `discounts` list of a status answer, as stored (bounded: a handful per account)."""
    raw = body.get("discounts")
    return [d for d in raw if isinstance(d, dict)][:20] if isinstance(raw, list) else []


async def _billing_state(
    session: AsyncSession,
    settings: Settings,
    now: datetime,
    account_id: int,
    first_seen_at: datetime | None,
    sub: Subscription | None,
) -> BillingState:
    paid_until = sub.paid_until if sub else None
    trial_until = (
        first_seen_at + timedelta(days=settings.billing_trial_days)
        if first_seen_at and settings.billing_trial_days
        else None
    )
    if paid_until and paid_until > now:
        return BillingState(
            True,
            True,
            sub.status if sub else "active",
            paid_until,
            trial_until,
            access_until=sub.access_until if sub else None,
        )
    access_until = sub.access_until if sub else None
    if paid_until and access_until and access_until > now:
        # A declined renewal is being retried: the service keeps working for the grace days.
        status = sub.status if sub else "past_due"
        return BillingState(True, True, status, paid_until, trial_until, access_until=access_until)
    if trial_until and trial_until > now:
        return BillingState(True, True, "trial", paid_until, trial_until)
    if sub is None or sub.status == "none":
        status = "none"
    elif sub.status == "active":
        status = "expired"  # active on paper, but paid_until has passed
    else:
        status = sub.status
    return BillingState(True, False, status, paid_until, trial_until)


async def fetch_status(
    http: httpx.AsyncClient, settings: Settings, subdomain: str, account_id: int | None = None
) -> dict[str, Any] | None:
    """The payment service's view of an account, or None when it cannot be read."""
    if settings.payment_webhook_secret is None:
        return None
    url = str(settings.payment_base_url).rstrip("/") + "/api/v1/subscriptions/status"
    try:
        response = await http.get(
            url,
            params={
                "widget": settings.payment_widget_slug,
                "amo": subdomain,
                # preferred by the payment service: subdomains can be renamed
                **({"amo_account_id": str(account_id)} if account_id is not None else {}),
            },
            headers={
                "Authorization": f"Bearer {settings.payment_webhook_secret.get_secret_value()}"
            },
            timeout=15,
        )
    except httpx.HTTPError as exc:
        log.warning("billing_status_unreachable", account_id=account_id, error=type(exc).__name__)
        return None
    if response.status_code != 200:
        log.warning("billing_status_failed", account_id=account_id, status=response.status_code)
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def tenant_state(account: Any) -> str:
    if not account.active:
        return "uninstalled"
    return "active" if account.token_status == "ok" else "reconnect"


async def cancel_subscription(
    http: httpx.AsyncClient, settings: Settings, account_id: int, subdomain: str
) -> dict[str, Any] | None:
    """The client's admin stops renewals from the widget. The payment service's subscription
    answer, or None when it could not be reached or there is nothing to cancel."""
    if settings.payment_webhook_secret is None:
        return None
    url = str(settings.payment_base_url).rstrip("/") + "/api/v1/tenants/cancel"
    try:
        response = await http.post(
            url,
            json={
                "widget": settings.payment_widget_slug,
                "amo_account_id": account_id,
                "subdomain": subdomain,
            },
            headers={
                "Authorization": f"Bearer {settings.payment_webhook_secret.get_secret_value()}"
            },
            timeout=15,
        )
    except httpx.HTTPError as exc:
        log.warning("billing_cancel_unreachable", account_id=account_id, error=type(exc).__name__)
        return None
    if response.status_code != 200:
        log.warning("billing_cancel_failed", account_id=account_id, status=response.status_code)
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


async def register_tenant(
    http: httpx.AsyncClient,
    settings: Settings,
    account: Any,
) -> bool:
    """Tell the payment service about a tenant (a new public install or private connection), so
    the owner sees it with its trial in the admin panel and can give it discounts or months.
    True once the payment service has it; it answers the same for a tenant it already knows."""
    if settings.payment_webhook_secret is None:
        return False
    url = str(settings.payment_base_url).rstrip("/") + "/api/v1/tenants"
    trial_until = (
        account.first_seen_at + timedelta(days=settings.billing_trial_days)
        if settings.billing_trial_days
        else None
    )
    host = str(account.host)
    body = {
        "widget": settings.payment_widget_slug,
        "amo_account_id": account.id,
        "subdomain": account.subdomain,
        "domain": host.split(".", 1)[1] if "." in host else "amocrm.ru",
        "connection": account.connection,
        "trial_until": trial_until.isoformat() if trial_until else None,
        # The payment service never charges an uninstalled widget and holds renewals while the
        # account needs reconnecting.
        "state": tenant_state(account),
    }
    try:
        response = await http.post(
            url,
            json=body,
            headers={
                "Authorization": f"Bearer {settings.payment_webhook_secret.get_secret_value()}"
            },
            timeout=15,
        )
    except httpx.HTTPError as exc:
        log.warning("tenant_register_unreachable", account_id=account.id, error=type(exc).__name__)
        return False
    if response.status_code not in (200, 201):
        log.warning("tenant_register_failed", account_id=account.id, status=response.status_code)
        return False
    return True
