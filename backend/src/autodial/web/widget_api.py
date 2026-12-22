"""The widget's API (`/widget/api`): account meta, dial settings, a manager's calling run, the
calls and the statistics.

Every route needs a verified amoCRM user and sees only that user's account. Changing the
settings needs an amoCRM admin. A manager sees their own runs, calls and numbers; an admin sees
everyone's.
"""

import re
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import urlencode

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select

from autodial import dialing
from autodial.amo.meta import Meta, load_meta
from autodial.billing import (
    billing_state,
    cancel_subscription,
    parse_time,
    recent_payment,
    save_subscription,
)
from autodial.models import Account, Call
from autodial.web.widget_auth import AdminUser, CurrentUser, WidgetUser

router = APIRouter(prefix="/widget/api")
log = structlog.get_logger(__name__)

_DIAG_TEXT = re.compile(r"[^A-Za-z0-9 _.:/#()<>=,'-]")


class DiagIn(BaseModel):
    """What the widget saw while drawing a page: callback names, whether it found its page area,
    a drawing error's message. Never data about leads or people."""

    event: str = Field(max_length=40)
    detail: str = Field(default="", max_length=300)


@router.post("/diag")
async def post_diag(body: DiagIn, user: CurrentUser) -> dict[str, bool]:
    # So a blank screen at a client tells us where it stopped without a browser console.
    log.info(
        "widget_diag",
        account_id=user.account_id,
        step=_DIAG_TEXT.sub("?", body.event),
        detail=_DIAG_TEXT.sub("?", body.detail),
    )
    return {"ok": True}


HHMM = r"^([01]\d|2[0-3]):[0-5]\d$|^24:00$"
Lang = Literal["uz", "ru", "en"]


async def _meta_or_503(request: Request, account_id: int) -> Meta:
    async with request.app.state.session_factory() as session:
        meta = await load_meta(session, account_id)
    if meta is None:
        raise HTTPException(503, "meta_unavailable")
    return meta


@router.get("/meta")
async def get_meta(request: Request, user: CurrentUser) -> dict[str, Any]:
    state = request.app.state
    settings = state.settings
    meta = await _meta_or_503(request, user.account_id)
    async with state.session_factory() as session:
        billing = await billing_state(
            session, settings, state.clock.now(), user.account_id, meta.first_seen_at
        )
        account = await session.get(Account, user.account_id)
    return {
        "subdomain": meta.subdomain,
        "is_admin": user.is_admin,
        "user_id": user.user_id,
        "users": meta.users,
        "pipelines": meta.pipelines,
        "billing": billing.as_json(),
        "pay_url": pay_urls(settings, meta.subdomain, user.account_id),
        # public (amoМаркет) | private (the account's own integration and keys)
        "connection": account.connection if account else "public",
        # amoCRM no longer accepts the stored tokens: install again or enter new private keys
        "reconnect": bool(account and account.token_status != "ok"),
    }


def pay_urls(settings: Any, subdomain: str, account_id: int) -> dict[str, str]:
    """The catalog's subscribe page per language. The amoCRM account id names the account at the
    payment service: a subdomain can be renamed."""
    catalog = str(settings.catalog_url).rstrip("/")
    query = urlencode(
        {"widget": settings.payment_widget_slug, "amo": subdomain, "amo_account_id": account_id}
    )
    return {
        lang: f"{catalog}{prefix}/subscribe/?{query}"
        for lang, prefix in (("uz", ""), ("ru", "/ru"), ("en", "/en"))
    }


@router.get("/notice")
async def get_notice(request: Request, user: CurrentUser) -> dict[str, Any]:
    """What the widget tells users on any amoCRM page: a failed auto-payment (a window once per
    user, and an entry in amoCRM's notification bell) until the account pays or uninstalls; a
    price rise ahead; a payment that just went through (`paid`, the bell of admins only).
    Cheap: no amoCRM call."""
    state = request.app.state
    settings = state.settings
    if not settings.billing_enabled:
        return {"show": False}
    now = state.clock.now()
    async with state.session_factory() as session:
        account = await session.get(Account, user.account_id)
        if account is None or not account.active:
            return {"show": False}
        billing = await billing_state(
            session, settings, now, user.account_id, account.first_seen_at
        )
        paid = await recent_payment(session, user.account_id, now)
    price = billing.price_change
    if not billing.payment_failed:
        # A price rise ahead: the widget tells each user once (it remembers per browser).
        quiet: dict[str, Any] = {"show": False}
        if price:
            quiet["price_change"] = price
        if paid:
            quiet["paid"] = paid
        if price or paid:
            quiet["is_admin"] = user.is_admin
        return quiet
    return {
        "show": True,
        "price_change": price,
        # True in the grace days: the widget still works; False once it has stopped.
        "active": billing.active,
        "access_until": billing.access_until.isoformat() if billing.access_until else None,
        # The period that was not renewed: names this failure (the widget tells it once).
        "paid_until": billing.paid_until.isoformat() if billing.paid_until else None,
        "is_admin": user.is_admin,
        "pay_url": pay_urls(settings, account.subdomain, user.account_id),
    }


@router.post("/billing/cancel")
async def cancel_billing(request: Request, admin: AdminUser) -> dict[str, Any]:
    """An account admin stops the auto-payment. The paid period still runs to its end."""
    state = request.app.state
    settings = state.settings
    if not settings.billing_enabled:
        raise HTTPException(status_code=409, detail="billing_off")
    async with state.session_factory() as session:
        account = await session.get(Account, admin.account_id)
    if account is None or not account.active:
        raise HTTPException(status_code=404, detail="not_installed")
    if state.clients is None:
        raise HTTPException(status_code=503, detail="starting")
    body = await cancel_subscription(state.clients.http, settings, account.id, account.subdomain)
    if body is None:
        raise HTTPException(status_code=502, detail="cancel_failed")
    now = state.clock.now()
    async with state.session_factory() as session:
        await save_subscription(
            session,
            account.id,
            status=str(body.get("status") or "canceled"),
            paid_until=parse_time(body.get("paid_until")),
            access_until=parse_time(body.get("access_until")),
            now=now,
            checked=True,
        )
        await session.commit()
        billing = await billing_state(session, settings, now, account.id, account.first_seen_at)
    return {"billing": billing.as_json()}


# --- settings --------------------------------------------------------------------------------


class SettingsIn(BaseModel):
    timezone: str = Field(default="Asia/Tashkent", min_length=1, max_length=64)
    call_days: list[int] = Field(min_length=1, max_length=7)
    call_from: str = Field(pattern=HHMM)
    call_to: str = Field(pattern=HHMM)
    max_attempts: int = Field(ge=1, le=20)
    retry_minutes: int = Field(ge=1, le=7 * 24 * 60)
    no_answer_pipeline_id: int | None = Field(default=None, gt=0)
    no_answer_status_id: int | None = Field(default=None, gt=0)
    no_answer_note: bool = True
    answered_pipeline_id: int | None = Field(default=None, gt=0)
    answered_status_id: int | None = Field(default=None, gt=0)
    scope: Literal["own", "all"] = "own"
    take_over: bool = True
    user_ids: list[int] = Field(default_factory=list, max_length=500)
    order: Literal["new", "old"] = "new"
    ring_seconds: int = Field(default=45, ge=15, le=300)
    phone_system: str = Field(default="", max_length=40)

    @field_validator("call_days")
    @classmethod
    def _days(cls, value: list[int]) -> list[int]:
        if any(day < 1 or day > 7 for day in value):
            raise ValueError("weekday 1..7")
        return sorted(set(value))

    @field_validator("user_ids")
    @classmethod
    def _unique(cls, value: list[int]) -> list[int]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def _window(self) -> "SettingsIn":
        if self.call_from >= self.call_to:
            raise ValueError("call_from must be before call_to")
        for kind in ("no_answer", "answered"):
            pair = (getattr(self, f"{kind}_pipeline_id"), getattr(self, f"{kind}_status_id"))
            if (pair[0] is None) != (pair[1] is None):
                raise ValueError(f"{kind}: pipeline and stage go together")
        return self


def _stage_known(meta: Meta, pipeline_id: int, status_id: int) -> bool:
    pipeline = meta.pipeline(pipeline_id)
    return pipeline is not None and any(s["id"] == status_id for s in pipeline["statuses"])


@router.get("/settings")
async def get_settings(request: Request, user: CurrentUser) -> dict[str, Any]:
    async with request.app.state.session_factory() as session:
        conf = await dialing.load_settings(session, user.account_id)
    return {"settings": conf, "can_dial": dialing.may_dial(conf, user.user_id, user.is_admin)}


@router.put("/settings")
async def put_settings(request: Request, body: SettingsIn, admin: AdminUser) -> dict[str, Any]:
    state = request.app.state
    meta = await _meta_or_503(request, admin.account_id)
    for kind in ("no_answer", "answered"):
        pipeline_id = getattr(body, f"{kind}_pipeline_id")
        status_id = getattr(body, f"{kind}_status_id")
        if pipeline_id and status_id and not _stage_known(meta, pipeline_id, status_id):
            raise HTTPException(422, "unknown_stage")
    known = {int(u["id"]) for u in meta.users}
    if any(uid not in known for uid in body.user_ids):
        raise HTTPException(422, "unknown_user")
    dialing.zone(body.timezone)  # an unknown zone falls back to Tashkent
    async with state.session_factory() as session:
        await dialing.save_settings(session, admin.account_id, body.model_dump(), state.clock.now())
        await session.commit()
        conf = await dialing.load_settings(session, admin.account_id)
    return {"settings": conf}


# --- the calling run ---------------------------------------------------------------------------


def _deps(request: Request) -> dialing.Deps:
    state = request.app.state
    if state.clients is None:
        raise HTTPException(503, "starting")
    return dialing.Deps(
        state.session_factory,
        state.clients,
        state.clock,
        state.settings.test_phones,
        state.call_history,
    )


def _fail(exc: dialing.DialError) -> HTTPException:
    return HTTPException(exc.status, exc.code)


async def _may_call(request: Request, user: WidgetUser) -> dict[str, Any]:
    """The account's settings, once this user may call now (paid or trial, allowed user)."""
    state = request.app.state
    async with state.session_factory() as session:
        account = await session.get(Account, user.account_id)
        if account is None or not account.active:
            raise HTTPException(404, "not_installed")
        billing = await billing_state(
            session, state.settings, state.clock.now(), user.account_id, account.first_seen_at
        )
        conf = await dialing.load_settings(session, user.account_id)
    if not billing.active:
        raise HTTPException(402, "billing_inactive")
    if not dialing.may_dial(conf, user.user_id, user.is_admin):
        raise HTTPException(403, "not_allowed")
    return conf


class StartIn(BaseModel):
    stages: list[tuple[int, int]] = Field(min_length=1, max_length=100)
    scope: Literal["own", "all"] = "own"
    # Who to call: everyone, not called today, or no answer in the last 3, 7 or 30 days.
    pick: Literal["all", "not_today", "no_answer_3", "no_answer_7", "no_answer_30"] = "all"


@router.get("/dial/current")
async def current_run(request: Request, user: CurrentUser) -> dict[str, Any]:
    """The manager's open run and its unfinished call, so a reloaded page picks up where it was."""
    async with request.app.state.session_factory() as session:
        run = await dialing.open_session(session, user.account_id, user.user_id)
        call = None
        if run is not None:
            call = await session.scalar(
                select(Call).where(Call.session_id == run.id, Call.result == "pending")
            )
    return {
        "session": dialing.session_out(run) if run else None,
        "call": dialing.call_out(call) if call else None,
    }


@router.post("/dial/sessions")
async def start_run(request: Request, body: StartIn, user: CurrentUser) -> dict[str, Any]:
    conf = await _may_call(request, user)
    meta = await _meta_or_503(request, user.account_id)
    stages = list(dict.fromkeys(body.stages))
    for pipeline_id, status_id in stages:
        if status_id in (142, 143) or not _stage_known(meta, pipeline_id, status_id):
            raise HTTPException(422, "unknown_stage")
    scope = body.scope if conf["scope"] == "all" or user.is_admin else "own"
    run = await dialing.start_session(
        _deps(request), user.account_id, user.user_id, [list(s) for s in stages], scope, body.pick
    )
    return {"session": dialing.session_out(run)}


class PingIn(BaseModel):
    paused: bool | None = None


@router.post("/dial/sessions/{run_id}/ping")
async def ping_run(
    request: Request, run_id: int, body: PingIn, user: CurrentUser
) -> dict[str, Any]:
    try:
        run = await dialing.touch(
            _deps(request), user.account_id, user.user_id, run_id, body.paused
        )
    except dialing.DialError as exc:
        raise _fail(exc) from None
    return {"session": dialing.session_out(run)}


@router.post("/dial/sessions/{run_id}/stop")
async def stop_run(request: Request, run_id: int, user: CurrentUser) -> dict[str, Any]:
    try:
        await dialing.stop_session(_deps(request), user.account_id, user.user_id, run_id)
    except dialing.DialError as exc:
        raise _fail(exc) from None
    return {"ok": True}


@router.post("/dial/sessions/{run_id}/next")
async def next_lead(request: Request, run_id: int, user: CurrentUser) -> dict[str, Any]:
    await _may_call(request, user)
    try:
        return await dialing.next_lead(_deps(request), user.account_id, user.user_id, run_id)
    except dialing.DialError as exc:
        raise _fail(exc) from None


class SkipIn(BaseModel):
    lead_id: int = Field(gt=0)


@router.post("/dial/sessions/{run_id}/skip")
async def skip_lead(
    request: Request, run_id: int, body: SkipIn, user: CurrentUser
) -> dict[str, Any]:
    try:
        await dialing.skip_lead(_deps(request), user.account_id, user.user_id, run_id, body.lead_id)
    except dialing.DialError as exc:
        raise _fail(exc) from None
    return {"ok": True}


class CallIn(BaseModel):
    session_id: int = Field(gt=0)
    lead_id: int = Field(gt=0)
    contact_id: int | None = Field(default=None, gt=0)
    phone: str = Field(min_length=3, max_length=40)


@router.post("/dial/calls", status_code=201)
async def start_call(request: Request, body: CallIn, user: CurrentUser) -> dict[str, Any]:
    await _may_call(request, user)
    try:
        call = await dialing.start_call(
            _deps(request),
            user.account_id,
            user.user_id,
            body.session_id,
            body.lead_id,
            body.contact_id,
            body.phone,
        )
    except dialing.DialError as exc:
        raise _fail(exc) from None
    return {"call": dialing.call_out(call)}


@router.get("/dial/calls/{call_id}")
async def get_call(
    request: Request, call_id: int, user: CurrentUser, lang: Lang = "uz"
) -> dict[str, Any]:
    # No phone number in the address: addresses end up in logs.
    try:
        call = await dialing.check_call(
            _deps(request), user.account_id, user.user_id, call_id, lang
        )
    except dialing.DialError as exc:
        raise _fail(exc) from None
    return {"call": dialing.call_out(call)}


class HowIn(BaseModel):
    how: str = Field(min_length=1, max_length=20, pattern=r"^[a-z_]+$")


@router.post("/dial/calls/{call_id}/how")
async def set_how(request: Request, call_id: int, body: HowIn, user: CurrentUser) -> dict[str, Any]:
    try:
        await dialing.set_how(_deps(request), user.account_id, user.user_id, call_id, body.how)
    except dialing.DialError as exc:
        raise _fail(exc) from None
    return {"ok": True}


class ResultIn(BaseModel):
    result: Literal["answered", "no_answer", "busy", "failed"]
    lang: Lang = "uz"
    # "manual": the manager told it; "phone": the phone system's widget in the page showed the
    # call end (UTeL) and the phone system wrote no record in amoCRM.
    source: Literal["manual", "phone"] = "manual"
    duration: int = Field(default=0, ge=0, le=86_400)


@router.post("/dial/calls/{call_id}/result")
async def set_result(
    request: Request, call_id: int, body: ResultIn, user: CurrentUser
) -> dict[str, Any]:
    """How the call ended when the phone system wrote no record of it: told by the manager, or
    read by the widget from the phone system's own phone in the page."""
    try:
        call = await dialing.finish_call(
            _deps(request),
            user.account_id,
            user.user_id,
            call_id,
            body.result,
            body.source,
            duration=body.duration if body.result == "answered" else 0,
            lang=body.lang,
        )
    except dialing.DialError as exc:
        raise _fail(exc) from None
    return {"call": dialing.call_out(call)}


# --- statistics --------------------------------------------------------------------------------


@router.get("/stats")
async def get_stats(
    request: Request, user: CurrentUser, days: int = 7, user_id: int | None = None
) -> dict[str, Any]:
    """Each manager sees their own numbers; an admin sees everyone (or one manager)."""
    state = request.app.state
    days = max(1, min(days, 90))
    now = state.clock.now()
    async with state.session_factory() as session:
        conf = await dialing.load_settings(session, user.account_id)
        local = now.astimezone(dialing.zone(conf["timezone"]))
        start_of_day = local.replace(hour=0, minute=0, second=0, microsecond=0)
        since = start_of_day - timedelta(days=days - 1)
        who = user_id if user.is_admin else user.user_id
        out = await dialing.stats(session, user.account_id, since, now, who)
    return {**out, "since": since.isoformat(), "days": days, "all": user.is_admin and not user_id}


@router.get("/calls")
async def get_calls(request: Request, user: CurrentUser, limit: int = 50) -> dict[str, Any]:
    async with request.app.state.session_factory() as session:
        calls = await dialing.recent_calls(
            session,
            user.account_id,
            None if user.is_admin else user.user_id,
            max(1, min(limit, 200)),
        )
    return {"calls": calls}
