"""Incoming webhooks: Promtchi payment events.

Only ids and statuses are logged.
"""

import json
from typing import Any

import structlog
from fastapi import APIRouter, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from autodial.billing import (
    EVENTS,
    SIGNATURE_HEADER,
    UNSET,
    discounts_of,
    is_repeat,
    is_stale,
    parse_time,
    price_change_of,
    save_subscription,
    signature_ok,
)
from autodial.clock import Clock
from autodial.config import Settings
from autodial.models import Account

log = structlog.get_logger(__name__)

router = APIRouter()

MAX_BODY_BYTES = 1024 * 1024


async def _read_body(request: Request) -> bytes | None:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            return None
    return bytes(body)


@router.post("/hooks/promtchi")
async def payment_webhook(request: Request) -> Response:
    """Signed subscription events from payment.promtchi.uz (X-Promtchi-Signature)."""
    state: Any = request.app.state
    settings: Settings = state.settings
    sessions: async_sessionmaker[AsyncSession] | None = state.session_factory
    clock: Clock = state.clock
    if settings.payment_webhook_secret is None:
        return Response(status_code=404)
    if sessions is None:
        return Response(status_code=503)
    raw = await _read_body(request)
    if raw is None:
        return Response(status_code=413)
    secret = settings.payment_webhook_secret.get_secret_value()
    if not signature_ok(secret, raw, request.headers.get(SIGNATURE_HEADER)):
        log.warning("payment_webhook_bad_signature")
        return Response(status_code=401)
    try:
        body = json.loads(raw)
    except ValueError:
        return Response(status_code=400)
    if not isinstance(body, dict) or body.get("event") not in EVENTS:
        return Response(status_code=200)  # unknown events are acknowledged and ignored
    if body.get("widget") != settings.payment_widget_slug:
        return Response(status_code=200)
    raw_sub = body.get("subscription")
    sub: dict[str, Any] = raw_sub if isinstance(raw_sub, dict) else {}
    async with sessions() as session:
        account_id = await _payment_account(session, body)
        if account_id is None:
            # Not installed here (yet), or the subdomain is ambiguous: the hourly status poll
            # picks it up by account id.
            return Response(status_code=200)
        if await is_repeat(session, account_id, request.headers.get("X-Promtchi-Delivery")):
            log.info("payment_event_repeat", account_id=account_id, payment_event=body["event"])
            return Response(status_code=200)  # this very delivery was applied already
        event_at = parse_time(body.get("occurred_at"))
        if await is_stale(session, account_id, event_at):
            log.info("payment_event_stale", account_id=account_id, payment_event=body["event"])
            return Response(status_code=200)  # a newer event already set the state
        await save_subscription(
            session,
            account_id,
            status=str(sub.get("status") or "none"),
            paid_until=parse_time(sub.get("paid_until")),
            access_until=parse_time(sub.get("access_until")),
            now=clock.now(),
            event=str(body["event"]),
            event_at=event_at,
            delivery_id=request.headers.get("X-Promtchi-Delivery"),
            discounts=discounts_of(body) if isinstance(body.get("discounts"), list) else None,
            price_change=price_change_of(body) if "price_change" in body else UNSET,
        )
        await session.commit()
    log.info("payment_event", account_id=account_id, payment_event=body["event"])
    return Response(status_code=200)


async def _payment_account(session: AsyncSession, body: dict[str, Any]) -> int | None:
    """The installed account a payment event is about: by amoCRM account id when the payment
    service sends it, else by subdomain, and only when exactly one installed account has it
    (subdomains can be renamed and reused)."""
    raw_id = body.get("amo_account_id")
    if isinstance(raw_id, int) or (isinstance(raw_id, str) and raw_id.isdigit()):
        account_id = await session.scalar(select(Account.id).where(Account.id == int(raw_id)))
        if account_id is None:
            log.info("payment_event_unknown_account", amo_account_id=int(raw_id))
        return account_id
    subdomain = str(body.get("amo_subdomain") or "").lower()
    ids = list(
        (
            await session.scalars(
                select(Account.id)
                .where(Account.subdomain == subdomain, Account.active.is_(True))
                .order_by(Account.id)
                .limit(2)
            )
        ).all()
    )
    if len(ids) != 1:
        log.info(
            "payment_event_unknown_account" if not ids else "payment_event_ambiguous_account",
            subdomain=subdomain,
        )
        return None
    return ids[0]
