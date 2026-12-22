"""Auto-dialing: a manager's run over the stages they picked, one lead after another.

The widget runs in the manager's browser and starts every call through the phone system the
client already has in amoCRM (Sipuni, UTeL, Zadarma ...), as if the manager clicked the number.
This module decides which lead comes next, remembers the calls, and reads how each call ended
from the call record the phone system writes into amoCRM (a `call_out` / `call_in` note with
`call_status` and `duration`). The manager can also tell the result by hand when the phone system
writes nothing.

A lead that does not answer is called again after `retry_minutes`, up to `max_attempts` calls in
its stage; then it moves to the "no answer" stage. A lead that answers is done in its stage. A lead
that comes to another stage starts again from zero. Two managers never get the same lead: the run
that takes it holds a lock until the call is over (or the lock runs out).

Everything is scoped by the amoCRM account id.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog
from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from autodial import history
from autodial.accounts import ClientPool
from autodial.amo import ops
from autodial.amo.client import AmoClient
from autodial.amo.errors import AmoError
from autodial.clock import Clock
from autodial.models import Call, DialSession, DialSettings, LeadDial

log = structlog.get_logger(__name__)

LOCK = timedelta(minutes=10)
# A run with no check-in from the widget for this long is closed (the browser was closed).
IDLE_END = timedelta(minutes=10)
# The phone system's records are read at most this often per call.
CHECK_EVERY = timedelta(seconds=6)
# A record up to this long before the call was started still counts (clocks differ a little).
NOTE_SLACK_S = 30
# A call nobody closed is closed as `unknown` after this long; the lead is not counted as tried.
PENDING_MAX = timedelta(minutes=30)
# How many leads one "next" request may look at and skip (no phone ...) before it gives up.
MAX_SKIPS = 10

RESULTS = ("answered", "no_answer", "busy", "failed", "no_phone", "unknown")
NOT_ANSWERED = ("no_answer", "busy", "failed")

NOTE_TEXT = {
    "uz": "Avto qöngiroq: {n} marta qöngiroq qilindi, javob bermadi.",
    "ru": "Автообзвон: {n} звонк(а/ов), клиент не ответил.",
    "en": "Auto-dial: called {n} time(s), no answer.",
}


# --- settings --------------------------------------------------------------------------------


DEFAULTS: dict[str, Any] = {
    "timezone": "Asia/Tashkent",
    "call_days": [1, 2, 3, 4, 5, 6, 7],
    "call_from": "09:00",
    "call_to": "18:00",
    "max_attempts": 3,
    "retry_minutes": 60,
    "no_answer_pipeline_id": None,
    "no_answer_status_id": None,
    "no_answer_note": True,
    "answered_pipeline_id": None,
    "answered_status_id": None,
    "scope": "own",
    "take_over": True,
    "user_ids": [],
    "order": "new",
    "ring_seconds": 45,
    # The phone system to press when the number offers several (UTeL, onlinePBX ...); "" = first.
    "phone_system": "",
}


def settings_out(row: DialSettings | None) -> dict[str, Any]:
    if row is None:
        return dict(DEFAULTS)
    return {key: getattr(row, key) for key in DEFAULTS}


async def load_settings(session: AsyncSession, account_id: int) -> dict[str, Any]:
    return settings_out(await session.get(DialSettings, account_id))


async def save_settings(
    session: AsyncSession, account_id: int, values: dict[str, Any], now: datetime
) -> None:
    clean = {key: values[key] for key in DEFAULTS if key in values}
    clean["updated_at"] = now
    await session.execute(
        insert(DialSettings)
        .values(account_id=account_id, **{**DEFAULTS, **clean})
        .on_conflict_do_update(index_elements=[DialSettings.account_id], set_=clean)
    )


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Tashkent")


def _hhmm(value: str) -> time:
    if value == "24:00":
        return time(23, 59, 59)
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def can_call_now(conf: dict[str, Any], now: datetime) -> bool:
    local = now.astimezone(zone(conf["timezone"]))
    if local.isoweekday() not in conf["call_days"]:
        return False
    return _hhmm(conf["call_from"]) <= local.time() < _hhmm(conf["call_to"])


def next_opening(conf: dict[str, Any], now: datetime) -> datetime | None:
    """When calling is allowed again (None: never, no day is on)."""
    tz = zone(conf["timezone"])
    local = now.astimezone(tz)
    start = _hhmm(conf["call_from"])
    for offset in range(0, 8):
        day = (local + timedelta(days=offset)).date()
        if day.isoweekday() not in conf["call_days"]:
            continue
        opening = datetime.combine(day, start, tzinfo=tz)
        if opening > local:
            return opening
        if offset == 0 and can_call_now(conf, now):
            return now
    return None


def may_dial(conf: dict[str, Any], user_id: int, is_admin: bool) -> bool:
    return is_admin or not conf["user_ids"] or user_id in conf["user_ids"]


# --- results from the phone system's call record --------------------------------------------


def classify(params: dict[str, Any]) -> tuple[str, int]:
    """(result, talk seconds) of an amoCRM call record's params.

    amoCRM's `call_status`: 1 left a voice message, 2 call back later, 3 not available,
    4 talked, 5 wrong number, 6 no answer, 7 busy. Phone systems that leave it out are read by
    the talk time."""
    try:
        status = int(params.get("call_status") or 0)
    except (TypeError, ValueError):
        status = 0
    try:
        duration = max(0, int(params.get("duration") or 0))
    except (TypeError, ValueError):
        duration = 0
    if status == 4:
        return "answered", duration
    if status in (1, 3, 6):
        return "no_answer", 0
    if status == 7:
        return "busy", 0
    if status == 5:
        return "failed", 0
    return ("answered", duration) if duration > 0 else ("no_answer", 0)


def _note_time(note: dict[str, Any]) -> int:
    try:
        return int(note.get("created_at") or 0)
    except (TypeError, ValueError):
        return 0


def _note_id(note: dict[str, Any]) -> int | None:
    try:
        return int(note["id"])
    except (KeyError, TypeError, ValueError):
        return None


def match_note(
    notes: list[dict[str, Any]], *, started: int, tail: str, used: frozenset[int] = frozenset()
) -> dict[str, Any] | None:
    """The first call record made after the call started, for this number when the record names
    one (`tail`: the last 9 digits of the number called, kept with the call). A record another
    call already took (`used`) is never taken again: two leads of one contact are called a few
    seconds apart, and the phone system puts both records on the contact."""
    found = []
    for note in notes:
        params = note.get("params") or {}
        if not isinstance(params, dict) or _note_time(note) < started - NOTE_SLACK_S:
            continue
        if _note_id(note) in used:
            continue
        number = str(params.get("phone") or "")
        if number and tail and not ops.same_number(number, tail):
            continue
        found.append(note)
    return min(found, key=_note_time) if found else None


# --- the engine ------------------------------------------------------------------------------


@dataclass
class Deps:
    sessions: async_sessionmaker[AsyncSession]
    clients: ClientPool
    clock: Clock
    # Account id -> last 9 digits of test numbers callable outside the hours (config).
    test_phones: dict[int, frozenset[str]] = field(default_factory=dict)
    # Call records read from amoCRM, kept a short time (who to call: `DialSession.pick`).
    calls: history.CallHistory = field(default_factory=history.CallHistory)


def _tail9(phone: str) -> str:
    return "".join(ch for ch in phone if ch.isdigit())[-9:]


def only_test_phones(phones: list[str], tests: frozenset[str]) -> bool:
    """Every number of the contact is a test number (a real client is never let through)."""
    return bool(phones) and all(_tail9(phone) in tests for phone in phones)


class DialError(Exception):
    """A request the widget made that cannot be done; `code` goes back to it."""

    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def session_out(run: DialSession) -> dict[str, Any]:
    return {
        "id": run.id,
        "user_id": run.user_id,
        "stages": run.stages,
        "scope": run.scope,
        "pick": run.pick,
        "paused": run.paused,
        "started_at": run.started_at.isoformat(),
        "ended_at": run.ended_at.isoformat() if run.ended_at else None,
    }


def call_out(call: Call) -> dict[str, Any]:
    return {
        "id": call.id,
        "lead_id": call.lead_id,
        "contact_id": call.contact_id,
        "phone_tail": call.phone_tail[-4:],
        "attempt": call.attempt,
        "started_at": call.started_at.isoformat(),
        "finished_at": call.finished_at.isoformat() if call.finished_at else None,
        "result": call.result,
        "result_source": call.result_source,
        "duration_s": call.duration_s,
        "action": call.action,
        "how": call.how,
    }


async def open_session(session: AsyncSession, account_id: int, user_id: int) -> DialSession | None:
    return await session.scalar(
        select(DialSession).where(
            DialSession.account_id == account_id,
            DialSession.user_id == user_id,
            DialSession.ended_at.is_(None),
        )
    )


async def start_session(
    deps: Deps,
    account_id: int,
    user_id: int,
    stages: list[list[int]],
    scope: str,
    pick: str = "all",
) -> DialSession:
    """Open the manager's run (or change the stages of the one already open)."""
    now = deps.clock.now()
    async with deps.sessions() as session:
        run = await open_session(session, account_id, user_id)
        if run is None:
            run = DialSession(
                account_id=account_id,
                user_id=user_id,
                stages=stages,
                scope=scope,
                pick=pick,
                started_at=now,
                last_seen_at=now,
                paused=False,
            )
            session.add(run)
        else:
            run.stages, run.scope, run.pick = stages, scope, pick
            run.paused, run.last_seen_at = False, now
        await session.commit()
        await session.refresh(run)
    log.info("dial_session_started", account_id=account_id, user_id=user_id, run_id=run.id)
    return run


async def get_run(session: AsyncSession, account_id: int, user_id: int, run_id: int) -> DialSession:
    run = await session.get(DialSession, run_id)
    if run is None or run.account_id != account_id or run.user_id != user_id:
        raise DialError("no_session", 404)
    if run.ended_at is not None:
        raise DialError("session_ended")
    return run


async def touch(
    deps: Deps, account_id: int, user_id: int, run_id: int, paused: bool | None
) -> DialSession:
    async with deps.sessions() as session:
        run = await get_run(session, account_id, user_id, run_id)
        run.last_seen_at = deps.clock.now()
        if paused is not None:
            run.paused = paused
        await session.commit()
        await session.refresh(run)
        return run


async def stop_session(deps: Deps, account_id: int, user_id: int, run_id: int) -> None:
    now = deps.clock.now()
    async with deps.sessions() as session:
        run = await get_run(session, account_id, user_id, run_id)
        await _end(session, run, now, "stop")
        await session.commit()


async def _end(session: AsyncSession, run: DialSession, at: datetime, reason: str) -> None:
    run.ended_at = max(at, run.started_at)
    run.end_reason = reason
    await session.execute(
        update(LeadDial)
        .where(LeadDial.account_id == run.account_id, LeadDial.locked_by == run.id)
        .values(locked_by=None, locked_until=None)
    )


async def end_account_sessions(
    session: AsyncSession, account_id: int, at: datetime, reason: str
) -> int:
    runs = (
        await session.scalars(
            select(DialSession).where(
                DialSession.account_id == account_id, DialSession.ended_at.is_(None)
            )
        )
    ).all()
    for run in runs:
        await _end(session, run, at, reason)
    return len(runs)


async def _lock(
    session: AsyncSession, account_id: int, lead_id: int, status_id: int, run_id: int, now: datetime
) -> LeadDial | None:
    """Take the lead for this run, unless another run holds it. A lead found in another stage than
    its stored one starts again from zero."""
    fresh = {
        "status_id": status_id,
        "attempts": 0,
        "done": False,
        "next_at": None,
        "last_result": None,
    }
    stmt = (
        insert(LeadDial)
        .values(
            account_id=account_id,
            lead_id=lead_id,
            locked_by=run_id,
            locked_until=now + LOCK,
            **fresh,
        )
        .on_conflict_do_update(
            index_elements=[LeadDial.account_id, LeadDial.lead_id],
            set_={"locked_by": run_id, "locked_until": now + LOCK},
            where=or_(
                LeadDial.locked_until.is_(None),
                LeadDial.locked_until < now,
                LeadDial.locked_by == run_id,
            ),
        )
        .returning(LeadDial.lead_id)
    )
    taken = await session.scalar(stmt)
    if taken is None:
        return None
    row = await session.get(LeadDial, (account_id, lead_id), populate_existing=True)
    assert row is not None
    if row.status_id != status_id:
        for key, value in fresh.items():
            setattr(row, key, value)
    return row


def _due(row: LeadDial | None, status_id: int, run_id: int, now: datetime) -> bool:
    if row is None or row.status_id != status_id:
        return True  # never called here
    if row.locked_until is not None and row.locked_until > now and row.locked_by != run_id:
        return False
    if row.done:
        return False
    return row.next_at is None or row.next_at <= now


async def next_lead(deps: Deps, account_id: int, user_id: int, run_id: int) -> dict[str, Any]:
    """The next lead to call in the run, locked for it, with its contact's numbers; or why there is
    none now (`wait`: `paused`, `hours` with `opens_at`, `retry` with `next_at`, `empty`)."""
    now = deps.clock.now()
    async with deps.sessions() as session:
        run = await get_run(session, account_id, user_id, run_id)
        run.last_seen_at = now
        conf = await load_settings(session, account_id)
        await session.commit()
        stages = [(int(p), int(s)) for p, s in run.stages]
        scope = run.scope
        pick = run.pick if run.pick in history.PICKS else "all"
    if run.paused:
        return {"wait": "paused"}
    tests = deps.test_phones.get(account_id, frozenset())
    after_hours = not can_call_now(conf, now)
    if after_hours and not tests:
        return _hours(conf, now)
    client = await deps.clients.get(account_id)
    leads = await ops.stage_leads(
        client,
        stages,
        responsible_id=user_id if scope == "own" else None,
        newest_first=conf["order"] == "new",
    )
    if not leads:
        return _hours(conf, now) if after_hours else {"wait": "empty"}
    ids = [int(lead["id"]) for lead in leads]
    async with deps.sessions() as session:
        rows = {
            row.lead_id: row
            for row in (
                await session.scalars(
                    select(LeadDial).where(
                        LeadDial.account_id == account_id, LeadDial.lead_id.in_(ids)
                    )
                )
            ).all()
        }
    due = [
        lead
        for lead in leads
        if _due(rows.get(int(lead["id"])), int(lead.get("status_id") or 0), run_id, now)
    ]
    since = history.since_for(pick, now, _midnight(conf, now))
    skip_notes: frozenset[int] = frozenset()
    own: dict[int, list[history.Touch]] = {}
    if since is not None and due:
        skip_notes, own = await _own_calls(
            deps, account_id, run_id, [int(lead["id"]) for lead in due], since
        )
    skipped = 0
    async for lead in _picked(deps, client, account_id, due, pick, since, own, skip_notes, now):
        lead_id, status_id = int(lead["id"]), int(lead.get("status_id") or 0)
        checked = None
        if after_hours:
            # Outside the hours only the account's own test number may be called.
            checked = await _with_phones(client, lead)
            if checked is None or not only_test_phones(checked[1], tests):
                continue
        async with deps.sessions() as session:
            row = await _lock(session, account_id, lead_id, status_id, run_id, now)
            await session.commit()
        if row is None:
            continue  # another manager took it a moment ago
        found = checked or await _with_phones(client, lead)
        if found is None:
            await _skip_no_phone(deps, account_id, user_id, run_id, lead_id, now)
            skipped += 1
            if skipped >= MAX_SKIPS:
                break
            continue
        contact, phones = found
        return {
            "lead": {
                "id": lead_id,
                "name": str(lead.get("name") or ""),
                "price": lead.get("price"),
                "pipeline_id": lead.get("pipeline_id"),
                "status_id": status_id,
                "responsible_user_id": lead.get("responsible_user_id"),
            },
            "contact": {"id": int(contact["id"]), "name": str(contact.get("name") or "")},
            "phones": phones,
            "attempt": row.attempts + 1,
            "max_attempts": conf["max_attempts"],
        }
    if after_hours:
        return _hours(conf, now)
    waiting = [
        row.next_at
        for lead in leads
        if (row := rows.get(int(lead["id"]))) is not None
        and row.status_id == int(lead.get("status_id") or 0)
        and not row.done
        and row.next_at is not None
        and row.next_at > now
    ]
    if waiting:
        return {"wait": "retry", "next_at": min(waiting).isoformat()}
    return {"wait": "empty" if skipped < MAX_SKIPS else "skipped"}


def _midnight(conf: dict[str, Any], now: datetime) -> datetime:
    local = now.astimezone(zone(conf["timezone"]))
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


async def _own_calls(
    deps: Deps, account_id: int, run_id: int, lead_ids: list[int], since: int
) -> tuple[frozenset[int], dict[int, list[history.Touch]]]:
    """Auto-dial's own finished calls to these leads since `since` (other runs), and the call
    records this run's calls took (those never count against its own retries)."""
    start = datetime.fromtimestamp(since, tz=UTC)
    async with deps.sessions() as session:
        calls = (
            await session.scalars(
                select(Call).where(
                    Call.account_id == account_id,
                    or_(Call.lead_id.in_(lead_ids), Call.session_id == run_id),
                    Call.started_at >= start,
                )
            )
        ).all()
    skip = frozenset(c.note_id for c in calls if c.session_id == run_id and c.note_id is not None)
    own: dict[int, list[history.Touch]] = {}
    for call in calls:
        if call.session_id == run_id or call.result not in ("answered", *NOT_ANSWERED):
            continue
        touch = history.Touch(
            int(call.started_at.timestamp()), True, call.result == "answered", call.note_id
        )
        own.setdefault(call.lead_id, []).append(touch)
    return skip, own


async def _picked(
    deps: Deps,
    client: AmoClient,
    account_id: int,
    due: list[dict[str, Any]],
    pick: str,
    since: int | None,
    own: dict[int, list[history.Touch]],
    skip_notes: frozenset[int],
    now: datetime,
) -> AsyncIterator[dict[str, Any]]:
    """The due leads the run's pick lets through (who to call), read a batch at a time."""
    for start in range(0, len(due), history.BATCH):
        chunk = due[start : start + history.BATCH]
        if since is None:
            for lead in chunk:
                yield lead
            continue
        seen = await deps.calls.load(client, account_id, chunk, since, now)
        for lead in chunk:
            touches = history.lead_touches(seen, lead, own.get(int(lead["id"]), []), skip_notes)
            if history.wanted(pick, touches, since):
                yield lead


def _hours(conf: dict[str, Any], now: datetime) -> dict[str, Any]:
    opens = next_opening(conf, now)
    return {"wait": "hours", "opens_at": opens.isoformat() if opens else None}


async def _with_phones(
    client: AmoClient, lead: dict[str, Any]
) -> tuple[dict[str, Any], list[str]] | None:
    contact_id = ops.main_contact_id(lead)
    if contact_id is None:
        return None
    contact = await ops.get_contact(client, contact_id)
    if contact is None:
        return None
    phones = ops.phones_of(contact)
    return (contact, phones) if phones else None


async def _skip_no_phone(
    deps: Deps, account_id: int, user_id: int, run_id: int, lead_id: int, now: datetime
) -> None:
    async with deps.sessions() as session:
        row = await session.get(LeadDial, (account_id, lead_id))
        session.add(
            Call(
                account_id=account_id,
                session_id=run_id,
                user_id=user_id,
                lead_id=lead_id,
                started_at=now,
                finished_at=now,
                result="no_phone",
                result_source="check",
                attempt=(row.attempts if row else 0) + 1,
            )
        )
        if row is not None:
            row.done, row.last_result = True, "no_phone"
            row.locked_by, row.locked_until = None, None
        await session.commit()


async def skip_lead(deps: Deps, account_id: int, user_id: int, run_id: int, lead_id: int) -> None:
    """The manager skips the lead without calling: it comes back after `retry_minutes`, and the
    skip is not counted as a try."""
    now = deps.clock.now()
    async with deps.sessions() as session:
        run = await get_run(session, account_id, user_id, run_id)
        conf = await load_settings(session, account_id)
        row = await session.get(LeadDial, (account_id, lead_id))
        if row is None or row.locked_by != run.id:
            raise DialError("lead_not_taken")
        row.locked_by, row.locked_until = None, None
        row.next_at = now + timedelta(minutes=conf["retry_minutes"])
        run.last_seen_at = now
        await session.commit()


async def start_call(
    deps: Deps,
    account_id: int,
    user_id: int,
    run_id: int,
    lead_id: int,
    contact_id: int | None,
    phone: str,
) -> Call:
    """The widget is starting a call to the lead it was given: remember it."""
    now = deps.clock.now()
    async with deps.sessions() as session:
        run = await get_run(session, account_id, user_id, run_id)
        row = await session.get(LeadDial, (account_id, lead_id))
        if row is None or row.locked_by != run.id:
            raise DialError("lead_not_taken")
        pending = await session.scalar(
            select(Call).where(Call.session_id == run.id, Call.result == "pending")
        )
        if pending is not None:
            raise DialError("call_in_progress")
        call = Call(
            account_id=account_id,
            session_id=run.id,
            user_id=user_id,
            lead_id=lead_id,
            contact_id=contact_id,
            phone_tail=ops.digits(phone)[-9:],
            attempt=row.attempts + 1,
            started_at=now,
            result="pending",
        )
        session.add(call)
        row.locked_until = now + LOCK
        run.last_seen_at = now
        await session.commit()
        await session.refresh(call)
    return call


async def set_how(deps: Deps, account_id: int, user_id: int, call_id: int, how: str) -> None:
    """How the widget started the call (which way of pressing the phone system's button worked):
    kept to see on live accounts which ways work."""
    async with deps.sessions() as session:
        call = await _own_call(session, account_id, user_id, call_id)
        call.how = how[:20]
        await session.commit()


async def _own_call(session: AsyncSession, account_id: int, user_id: int, call_id: int) -> Call:
    call = await session.get(Call, call_id)
    if call is None or call.account_id != account_id or call.user_id != user_id:
        raise DialError("no_call", 404)
    return call


async def check_call(
    deps: Deps,
    account_id: int,
    user_id: int,
    call_id: int,
    lang: str = "uz",
) -> Call:
    """The call as it stands; a pending call is looked up in the phone system's records first."""
    now = deps.clock.now()
    async with deps.sessions() as session:
        call = await _own_call(session, account_id, user_id, call_id)
        if call.result != "pending" or (
            call.checked_at is not None and now - call.checked_at < CHECK_EVERY
        ):
            return call
        call.checked_at = now
        await session.commit()
        lead_id, contact_id, started = call.lead_id, call.contact_id, call.started_at
        tail = call.phone_tail
    found = await find_record(deps, account_id, lead_id, contact_id, started, tail)
    if found is None:
        async with deps.sessions() as session:
            return await _own_call(session, account_id, user_id, call_id)
    result, duration, note_id = found
    return await finish_call(
        deps,
        account_id,
        user_id,
        call_id,
        result,
        "note",
        duration=duration,
        note_id=note_id,
        lang=lang,
    )


async def find_record(
    deps: Deps,
    account_id: int,
    lead_id: int,
    contact_id: int | None,
    started: datetime,
    tail: str,
) -> tuple[str, int, int | None] | None:
    """(result, talk seconds, note id) from the phone system's record of the call in amoCRM.

    amoCRM puts the record on the lead, or on the contact when the contact has several open
    leads, so both are read."""
    client = await deps.clients.get(account_id)
    since = int(started.timestamp()) - NOTE_SLACK_S
    places = [("leads", lead_id)] + ([("contacts", contact_id)] if contact_id else [])
    for entity, entity_id in places:
        try:
            notes = await ops.call_notes(client, entity, entity_id, since)
        except AmoError as exc:
            log.warning("call_notes_failed", account_id=account_id, error=type(exc).__name__)
            continue
        ids = [i for note in notes if (i := _note_id(note)) is not None]
        used: frozenset[int] = frozenset()
        if ids:
            async with deps.sessions() as session:
                used = frozenset(
                    note_id
                    for note_id in (
                        await session.scalars(
                            select(Call.note_id).where(
                                Call.account_id == account_id, Call.note_id.in_(ids)
                            )
                        )
                    ).all()
                    if note_id is not None
                )
        note = match_note(notes, started=int(started.timestamp()), tail=tail, used=used)
        if note is not None:
            result, duration = classify(note.get("params") or {})
            note_id = note.get("id")
            return result, duration, int(note_id) if note_id else None
    return None


async def finish_call(
    deps: Deps,
    account_id: int,
    user_id: int,
    call_id: int,
    result: str,
    source: str,
    *,
    duration: int = 0,
    note_id: int | None = None,
    lang: str = "uz",
) -> Call:
    """Close a pending call with its result and do what follows for the lead: done when answered
    (passed to the manager who talked, moved to the "answered" stage when set); when not, try again
    later, or after the last try move it to the "no answer" stage with a note."""
    now = deps.clock.now()
    async with deps.sessions() as session:
        call = await _own_call(session, account_id, user_id, call_id)
        if call.result != "pending":
            return call  # already closed (a record arrived, or the manager told it)
        conf = await load_settings(session, account_id)
        run = await session.get(DialSession, call.session_id)
        row = await session.get(LeadDial, (account_id, call.lead_id), with_for_update=True)
        call.result, call.result_source = result, source
        call.finished_at, call.duration_s, call.note_id = now, duration, note_id
        follow: list[str] = []
        if result == "unknown":
            if row is not None and row.locked_by == call.session_id:
                row.locked_by, row.locked_until = None, None
        elif row is not None:
            row.attempts += 1
            row.last_call_at, row.last_result = now, result
            row.locked_by, row.locked_until = None, None
            if result == "answered":
                row.done = True
                follow.append("answered")
            elif row.attempts >= conf["max_attempts"]:
                row.done, row.last_result = True, "given_up"
                follow.append("given_up")
            else:
                row.next_at = now + timedelta(minutes=conf["retry_minutes"])
        await session.commit()
        attempts = row.attempts if row is not None else call.attempt
        scope = run.scope if run is not None else "own"
    if follow:
        action = await _follow_up(
            deps, account_id, user_id, call.lead_id, follow[0], conf, scope, attempts, lang
        )
        if action:
            async with deps.sessions() as session:
                stored = await session.get(Call, call_id)
                if stored is not None:
                    stored.action = action
                await session.commit()
    async with deps.sessions() as session:
        return await _own_call(session, account_id, user_id, call_id)


async def _follow_up(
    deps: Deps,
    account_id: int,
    user_id: int,
    lead_id: int,
    what: str,
    conf: dict[str, Any],
    scope: str,
    attempts: int,
    lang: str,
) -> str | None:
    """The amoCRM writes after a call; failures are logged, the call's result stays."""
    try:
        client = await deps.clients.get(account_id)
        if what == "answered":
            action = None
            if scope == "all" and conf["take_over"]:
                lead = await ops.get_lead(client, lead_id)
                if int(lead.get("responsible_user_id") or 0) != user_id:
                    await ops.set_lead_responsible(client, lead_id, user_id)
                    action = "taken_over"
            if conf["answered_pipeline_id"] and conf["answered_status_id"]:
                await ops.move_lead(
                    client, lead_id, conf["answered_pipeline_id"], conf["answered_status_id"]
                )
                action = "moved_answered"
            return action
        action = None
        if conf["no_answer_note"]:
            text = NOTE_TEXT.get(lang, NOTE_TEXT["uz"]).format(n=attempts)
            await ops.add_note(client, lead_id=lead_id, text=text)
        if conf["no_answer_pipeline_id"] and conf["no_answer_status_id"]:
            await ops.move_lead(
                client, lead_id, conf["no_answer_pipeline_id"], conf["no_answer_status_id"]
            )
            action = "moved_no_answer"
        return action or "given_up"
    except Exception as exc:  # noqa: BLE001 - the call is recorded either way
        log.warning(
            "dial_follow_up_failed", account_id=account_id, what=what, error=type(exc).__name__
        )
        return "failed_" + ("answered" if what == "answered" else "no_answer")


async def sweep(deps: Deps) -> None:
    """Close runs whose widget went quiet and calls nobody closed; free stale locks."""
    now = deps.clock.now()
    async with deps.sessions() as session:
        idle = (
            await session.scalars(
                select(DialSession).where(
                    DialSession.ended_at.is_(None), DialSession.last_seen_at < now - IDLE_END
                )
            )
        ).all()
        for run in idle:
            await _end(session, run, run.last_seen_at, "idle")
        await session.commit()
        stale = (
            await session.scalars(
                select(Call).where(Call.result == "pending", Call.started_at < now - PENDING_MAX)
            )
        ).all()
        pending = [(c.account_id, c.user_id, c.id) for c in stale]
    for account_id, user_id, call_id in pending:
        try:
            await finish_call(deps, account_id, user_id, call_id, "unknown", "timeout")
        except Exception as exc:  # noqa: BLE001 - one account must not stop the sweep
            log.warning("dial_sweep_failed", account_id=account_id, error=type(exc).__name__)


# --- statistics ------------------------------------------------------------------------------


async def stats(
    session: AsyncSession,
    account_id: int,
    since: datetime,
    until: datetime,
    user_id: int | None,
) -> dict[str, Any]:
    """Per manager: runs, minutes in runs, calls, answered, not answered, talk time, leads given
    up and leads with no phone. `user_id` limits it to one manager."""
    call_filter = [
        Call.account_id == account_id,
        Call.started_at >= since,
        Call.started_at <= until,
    ]
    run_filter = [
        DialSession.account_id == account_id,
        DialSession.started_at >= since,
        DialSession.started_at <= until,
    ]
    if user_id is not None:
        call_filter.append(Call.user_id == user_id)
        run_filter.append(DialSession.user_id == user_id)
    rows: dict[int, dict[str, Any]] = {}

    def row(uid: int) -> dict[str, Any]:
        return rows.setdefault(
            uid,
            {
                "user_id": uid,
                "runs": 0,
                "minutes": 0,
                "calls": 0,
                "answered": 0,
                "not_answered": 0,
                "talk_s": 0,
                "given_up": 0,
                "no_phone": 0,
                "last_run_at": None,
            },
        )

    runs = (await session.scalars(select(DialSession).where(*run_filter))).all()
    for run in runs:
        out = row(run.user_id)
        out["runs"] += 1
        end = run.ended_at or run.last_seen_at
        out["minutes"] += max(0, int((end - run.started_at).total_seconds() // 60))
        started = run.started_at.isoformat()
        if out["last_run_at"] is None or started > out["last_run_at"]:
            out["last_run_at"] = started
    calls = (await session.scalars(select(Call).where(*call_filter))).all()
    for call in calls:
        out = row(call.user_id)
        if call.result == "no_phone":
            out["no_phone"] += 1
            continue
        if call.result in ("pending", "unknown"):
            continue
        out["calls"] += 1
        if call.result == "answered":
            out["answered"] += 1
            out["talk_s"] += call.duration_s
        else:
            out["not_answered"] += 1
        if call.action in ("moved_no_answer", "given_up", "failed_no_answer"):
            out["given_up"] += 1
    users = sorted(rows.values(), key=lambda r: (-r["calls"], r["user_id"]))
    total = {
        key: sum(r[key] for r in users)
        for key in ("runs", "minutes", "calls", "answered", "not_answered", "talk_s", "given_up")
    }
    return {"users": users, "total": total}


async def recent_calls(
    session: AsyncSession, account_id: int, user_id: int | None, limit: int
) -> list[dict[str, Any]]:
    query = select(Call).where(Call.account_id == account_id)
    if user_id is not None:
        query = query.where(Call.user_id == user_id)
    rows = (await session.scalars(query.order_by(Call.id.desc()).limit(limit))).all()
    return [{**call_out(c), "user_id": c.user_id} for c in rows]
