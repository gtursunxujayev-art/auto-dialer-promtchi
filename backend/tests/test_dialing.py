"""A manager's calling run, end to end through the widget API and a fake amoCRM."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from autodial import dialing
from autodial.models import DialSession, LeadDial
from autodial.web.app import create_app
from tests.conftest import PAY_SECRET, Deps, make_settings, widget_token
from tests.fake_amo import NEW, PIPELINE, WORK, FakeAmo

NO_ANSWER = 1003  # a stage the fake amoCRM accepts in moves (meta does not check writes)


def auth(user_id: int) -> dict[str, str]:
    return {"X-Auth-Token": widget_token(user_id)}


async def start(http: httpx.AsyncClient, user_id: int = 12, **body: Any) -> int:
    payload = {"stages": [[PIPELINE, NEW]], **body}
    response = await http.post("/widget/api/dial/sessions", json=payload, headers=auth(user_id))
    assert response.status_code == 200, response.text
    return int(response.json()["session"]["id"])


async def next_lead(http: httpx.AsyncClient, run: int, user_id: int = 12) -> dict[str, Any]:
    response = await http.post(f"/widget/api/dial/sessions/{run}/next", headers=auth(user_id))
    assert response.status_code == 200, response.text
    return dict(response.json())


async def call(http: httpx.AsyncClient, run: int, got: dict[str, Any], user_id: int = 12) -> int:
    body = {
        "session_id": run,
        "lead_id": got["lead"]["id"],
        "contact_id": got["contact"]["id"],
        "phone": got["phones"][0],
    }
    response = await http.post("/widget/api/dial/calls", json=body, headers=auth(user_id))
    assert response.status_code == 201, response.text
    return int(response.json()["call"]["id"])


async def check(http: httpx.AsyncClient, call_id: int, user_id: int = 12) -> dict[str, Any]:
    response = await http.get(f"/widget/api/dial/calls/{call_id}", headers=auth(user_id))
    assert response.status_code == 200, response.text
    return dict(response.json()["call"])


async def settings(http: httpx.AsyncClient, **values: Any) -> None:
    body = {
        "call_days": [1, 2, 3, 4, 5, 6, 7],
        "call_from": "00:00",
        "call_to": "24:00",
        "max_attempts": 2,
        "retry_minutes": 30,
        **values,
    }
    response = await http.put("/widget/api/settings", json=body, headers=auth(11))
    assert response.status_code == 200, response.text


def ts(deps: Deps, seconds: float = 0) -> int:
    return int(deps.clock.now().timestamp() + seconds)


async def test_a_run_calls_own_leads_newest_first(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998 90 111 11 11"], created_at=100)
    amo.add_lead(2, responsible=12, phones=["+998 90 222 22 22"], created_at=200)
    amo.add_lead(3, responsible=13, phones=["+998 90 333 33 33"], created_at=300)
    amo.add_lead(4, responsible=12, status_id=WORK, phones=["+998 90 444"], created_at=400)
    run = await start(http)
    got = await next_lead(http, run)
    assert got["lead"]["id"] == 2  # lead 3 is another manager's, lead 4 in another stage
    assert got["phones"] == ["+998 90 222 22 22"] and got["attempt"] == 1


async def test_answered_call_is_done_and_not_called_again(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http)
    got = await next_lead(http, run)
    call_id = await call(http, run, got)
    assert (await check(http, call_id))["result"] == "pending"
    deps.clock.advance(seconds=40)
    amo.add_call_note("leads", 1, at=ts(deps), status=4, duration=95, phone="998901111111")
    done = await check(http, call_id)
    assert (done["result"], done["result_source"], done["duration_s"]) == ("answered", "note", 95)
    assert (await next_lead(http, run)) == {"wait": "empty"}


async def test_record_on_the_contact_counts_and_checks_are_spaced(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http)
    got = await next_lead(http, run)
    call_id = await call(http, run, got)
    await check(http, call_id)
    reads = amo.note_reads
    await check(http, call_id)  # asked again at once: amoCRM is not read again
    assert amo.note_reads == reads
    deps.clock.advance(seconds=10)
    # A record of another number, and an old one, are not this call.
    amo.add_call_note("contacts", 5001, at=ts(deps), status=4, duration=30, phone="998907777777")
    amo.add_call_note("contacts", 5001, at=ts(deps, -600), status=4, duration=30)
    amo.add_call_note("contacts", 5001, at=ts(deps), status=6, phone="+998 90 111 11 11")
    assert (await check(http, call_id))["result"] == "no_answer"


async def test_two_leads_of_one_contact_never_share_a_record(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    """Live on najotnur01 (2026-12-22): two leads of one contact, called seconds apart; UTeL put
    both records on the contact. The second call must wait for its own record."""
    await settings(http)
    amo.add_lead(2, responsible=12, contact=7000, created_at=100)
    # the same contact (added second, so it keeps its number)
    amo.add_lead(1, responsible=12, phones=["+998901111111"], contact=7000, created_at=200)
    run = await start(http)
    first = await next_lead(http, run)
    first_call = await call(http, run, first)
    deps.clock.advance(seconds=2)
    amo.add_call_note("contacts", 7000, at=ts(deps), status=6, phone="998901111111")
    deps.clock.advance(seconds=10)
    assert (await check(http, first_call))["result"] == "no_answer"
    second = await next_lead(http, run)
    assert second["lead"]["id"] != first["lead"]["id"]
    second_call = await call(http, run, second)
    deps.clock.advance(seconds=10)
    assert (await check(http, second_call))["result"] == "pending"  # the first record is taken
    amo.add_call_note("contacts", 7000, at=ts(deps), status=4, duration=40, phone="998901111111")
    deps.clock.advance(seconds=10)
    done = await check(http, second_call)
    assert done["result"] == "answered" and done["duration_s"] == 40


async def test_result_read_from_the_phone_widget_is_kept_as_such(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http)
    call_id = await call(http, run, await next_lead(http, run))
    response = await http.post(
        f"/widget/api/dial/calls/{call_id}/result",
        json={"result": "answered", "source": "phone", "duration": 42},
        headers=auth(12),
    )
    done = response.json()["call"]
    assert done["result"] == "answered" and done["result_source"] == "phone"
    assert done["duration_s"] == 42
    bad = await http.post(
        f"/widget/api/dial/calls/{call_id}/result",
        json={"result": "answered", "source": "x"},
        headers=auth(12),
    )
    assert bad.status_code == 422


async def test_no_answer_retries_then_moves_to_the_no_answer_stage(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http, no_answer_pipeline_id=PIPELINE, no_answer_status_id=WORK, max_attempts=2)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http)
    got = await next_lead(http, run)
    first = await call(http, run, got)
    response = await http.post(
        f"/widget/api/dial/calls/{first}/result",
        json={"result": "busy", "lang": "uz"},
        headers=auth(12),
    )
    assert response.json()["call"]["result"] == "busy"
    later = await next_lead(http, run)
    assert later["wait"] == "retry"  # the only lead waits 30 minutes
    deps.clock.advance(minutes=31)
    got = await next_lead(http, run)
    assert got["attempt"] == 2
    second = await call(http, run, got)
    deps.clock.advance(seconds=30)
    amo.add_call_note("leads", 1, at=ts(deps), status=6)
    result = await check(http, second)
    assert result["result"] == "no_answer" and result["action"] == "moved_no_answer"
    assert amo.leads[1]["status_id"] == WORK
    notes = amo.writes_to("POST", "/api/v4/leads/notes")
    assert notes and "2 marta" in notes[0][0]["params"]["text"]


async def test_a_lead_in_a_new_stage_starts_again(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http, max_attempts=1)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http, stages=[[PIPELINE, NEW], [PIPELINE, WORK]])
    got = await next_lead(http, run)
    call_id = await call(http, run, got)
    await http.post(
        f"/widget/api/dial/calls/{call_id}/result", json={"result": "no_answer"}, headers=auth(12)
    )
    assert (await next_lead(http, run)) == {"wait": "empty"}
    amo.leads[1]["status_id"] = WORK  # a manager moved it back for another round
    got = await next_lead(http, run)
    assert got["lead"]["id"] == 1 and got["attempt"] == 1


async def test_two_managers_never_get_the_same_lead(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http, scope="all")
    amo.add_lead(1, responsible=11, phones=["+998901111111"], created_at=200)
    amo.add_lead(2, responsible=11, phones=["+998902222222"], created_at=100)
    a = await start(http, 12, scope="all")
    b = await start(http, 13, scope="all")
    first = await next_lead(http, a, 12)
    second = await next_lead(http, b, 13)
    assert {first["lead"]["id"], second["lead"]["id"]} == {1, 2}
    # The lock runs out when nobody calls: then the other manager may take it.
    deps.clock.advance(minutes=11)
    again = await next_lead(http, b, 13)
    assert again["lead"]["id"] in (1, 2)


async def test_answered_lead_of_another_manager_passes_to_the_caller(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http, scope="all", answered_pipeline_id=PIPELINE, answered_status_id=WORK)
    amo.add_lead(1, responsible=11, phones=["+998901111111"])
    run = await start(http, 12, scope="all")
    got = await next_lead(http, run)
    call_id = await call(http, run, got)
    response = await http.post(
        f"/widget/api/dial/calls/{call_id}/result", json={"result": "answered"}, headers=auth(12)
    )
    assert response.json()["call"]["action"] == "moved_answered"
    assert amo.leads[1]["responsible_user_id"] == 12 and amo.leads[1]["status_id"] == WORK


async def test_own_scope_is_kept_when_the_admin_did_not_open_all_leads(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)  # scope own
    amo.add_lead(1, responsible=11, phones=["+998901111111"])
    run = await start(http, 12, scope="all")
    assert (await next_lead(http, run)) == {"wait": "empty"}


async def test_leads_without_a_phone_are_skipped(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, created_at=300)  # no contact
    amo.add_lead(2, responsible=12, phones=[], created_at=200)  # contact without a number
    amo.add_lead(3, responsible=12, phones=["+998903333333"], created_at=100)
    run = await start(http)
    got = await next_lead(http, run)
    assert got["lead"]["id"] == 3
    stats = (await http.get("/widget/api/stats", headers=auth(12))).json()
    assert stats["users"][0]["no_phone"] == 2


async def test_calls_wait_for_the_calling_hours(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http, call_from="09:00", call_to="18:00")
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    deps.clock.value = datetime(2026, 12, 7, 14, 30, tzinfo=UTC)  # 19:30 in Tashkent
    run = await start(http)
    got = await next_lead(http, run)
    assert got["wait"] == "hours"
    assert got["opens_at"].startswith("2026-12-08T09:00")


async def test_only_the_test_number_is_called_outside_the_hours(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    """The owner tries the widget in the evening: their own number rings, a real client never."""
    await settings(http, call_from="09:00", call_to="18:00")
    amo.add_lead(1, responsible=12, phones=["+998901111111"], created_at=300)  # a client
    amo.add_lead(2, responsible=12, phones=["+998934866366", "+998901111111"], created_at=200)
    amo.add_lead(3, responsible=12, phones=["+998 93 486 63 66"], created_at=100)  # the test lead
    deps.clock.value = datetime(2026, 12, 7, 14, 30, tzinfo=UTC)  # 19:30 in Tashkent
    deps.settings.after_hours_test_phones = "555:998934866366, 777:998901111111"
    try:
        run = await start(http)
        got = await next_lead(http, run)
        assert got["lead"]["id"] == 3
        call_id = await call(http, run, got)
        await http.post(
            f"/widget/api/dial/calls/{call_id}/result",
            json={"result": "answered"},
            headers=auth(12),
        )
        # Nothing else is offered before 09:00, the client leads stay untouched.
        got = await next_lead(http, run)
        assert got["wait"] == "hours" and got["opens_at"].startswith("2026-12-08T09:00")
    finally:
        deps.settings.after_hours_test_phones = ""


def test_test_phones_are_read_per_account() -> None:
    conf = make_settings(
        after_hours_test_phones=" 30409501:+998 93 486 63 66 ,bad,1:12, 30409501:998901111111"
    )
    assert conf.test_phones == {30409501: frozenset({"934866366", "901111111"})}
    assert dialing.only_test_phones(["+998934866366"], conf.test_phones[30409501])
    assert not dialing.only_test_phones(
        ["+998934866366", "+998905555555"], conf.test_phones[30409501]
    )
    assert not dialing.only_test_phones([], conf.test_phones[30409501])


async def test_paused_run_gives_nothing(http: httpx.AsyncClient, amo: FakeAmo) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http)
    response = await http.post(
        f"/widget/api/dial/sessions/{run}/ping", json={"paused": True}, headers=auth(12)
    )
    assert response.json()["session"]["paused"] is True
    assert (await next_lead(http, run)) == {"wait": "paused"}


async def test_only_allowed_users_may_call(http: httpx.AsyncClient) -> None:
    await settings(http, user_ids=[13])
    response = await http.post(
        "/widget/api/dial/sessions", json={"stages": [[PIPELINE, NEW]]}, headers=auth(12)
    )
    assert response.status_code == 403
    bad = await http.post(
        "/widget/api/dial/sessions", json={"stages": [[PIPELINE, 142]]}, headers=auth(13)
    )
    assert bad.status_code == 422


async def test_reload_finds_the_open_run_and_its_call(
    http: httpx.AsyncClient, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http)
    got = await next_lead(http, run)
    call_id = await call(http, run, got)
    current = (await http.get("/widget/api/dial/current", headers=auth(12))).json()
    assert current["session"]["id"] == run and current["call"]["id"] == call_id
    # A second call cannot start while one is open.
    body = {"session_id": run, "lead_id": 1, "phone": "+998901111111"}
    response = await http.post("/widget/api/dial/calls", json=body, headers=auth(12))
    assert response.status_code == 409
    assert (await http.post(f"/widget/api/dial/sessions/{run}/stop", headers=auth(12))).json()
    assert (await http.get("/widget/api/dial/current", headers=auth(12))).json()["session"] is None


async def test_stats_own_for_managers_everyone_for_admins(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    amo.add_lead(2, responsible=13, phones=["+998902222222"])
    for user_id in (12, 13):
        run = await start(http, user_id)
        got = await next_lead(http, run, user_id)
        call_id = await call(http, run, got, user_id)
        deps.clock.advance(minutes=3)
        amo.add_call_note("leads", got["lead"]["id"], at=ts(deps), status=4, duration=60)
        deps.clock.advance(seconds=10)
        await check(http, call_id, user_id)
        await http.post(f"/widget/api/dial/sessions/{run}/stop", headers=auth(user_id))
    own = (await http.get("/widget/api/stats", headers=auth(12))).json()
    assert [u["user_id"] for u in own["users"]] == [12] and own["all"] is False
    assert own["users"][0]["answered"] == 1 and own["users"][0]["talk_s"] == 60
    assert own["users"][0]["minutes"] == 3
    # A manager cannot look at someone else's numbers.
    peek = (await http.get("/widget/api/stats?user_id=13", headers=auth(12))).json()
    assert [u["user_id"] for u in peek["users"]] == [12]
    everyone = (await http.get("/widget/api/stats", headers=auth(11))).json()
    assert sorted(u["user_id"] for u in everyone["users"]) == [12, 13]
    assert everyone["total"]["calls"] == 2 and everyone["all"] is True
    calls = (await http.get("/widget/api/calls", headers=auth(12))).json()["calls"]
    assert [c["user_id"] for c in calls] == [12]


async def test_quiet_runs_close_and_free_their_leads(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http)
    got = await next_lead(http, run)
    await call(http, run, got)
    deps.clock.advance(minutes=31)
    await dialing.sweep(deps.dial)
    async with deps.sessions() as session:
        stored = await session.get(DialSession, run)
        lead = await session.get(LeadDial, (555, 1))
    assert stored is not None and stored.end_reason == "idle"
    assert lead is not None and lead.locked_by is None and lead.attempts == 0


@pytest.fixture
async def paid_http(deps: Deps) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        make_settings(payment_webhook_secret=PAY_SECRET),
        start_background=False,
        session_factory=deps.sessions,
        clock=deps.clock,
        clients=deps.clients,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://dial.example.com"
    ) as client:
        yield client


async def test_calling_stops_when_the_trial_is_over(
    paid_http: httpx.AsyncClient, deps: Deps
) -> None:
    payload = {"stages": [[PIPELINE, NEW]]}
    ok = await paid_http.post("/widget/api/dial/sessions", json=payload, headers=auth(12))
    assert ok.status_code == 200  # in the 7-day trial
    deps.clock.advance(days=8)
    late = await paid_http.post("/widget/api/dial/sessions", json=payload, headers=auth(12))
    assert late.status_code == 402


def test_classify_reads_status_then_talk_time() -> None:
    assert dialing.classify({"call_status": 4, "duration": 12}) == ("answered", 12)
    assert dialing.classify({"call_status": "6", "duration": 12}) == ("no_answer", 0)
    assert dialing.classify({"call_status": 7}) == ("busy", 0)
    assert dialing.classify({"duration": 5}) == ("answered", 5)
    assert dialing.classify({"duration": 0}) == ("no_answer", 0)


def test_calling_hours() -> None:
    conf = {**dialing.DEFAULTS, "call_days": [1, 2, 3, 4, 5]}
    monday_noon = datetime(2026, 12, 7, 7, 0, tzinfo=UTC)  # 12:00 Tashkent
    assert dialing.can_call_now(conf, monday_noon)
    friday_late = datetime(2026, 12, 11, 14, 0, tzinfo=UTC)  # 19:00 Tashkent
    assert not dialing.can_call_now(conf, friday_late)
    opens = dialing.next_opening(conf, friday_late)
    assert opens is not None and opens.isoformat().startswith("2026-12-14T09:00")
    assert opens - friday_late > timedelta(days=2)


async def test_skip_brings_the_lead_back_later_without_a_try(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http)
    got = await next_lead(http, run)
    skip = await http.post(
        f"/widget/api/dial/sessions/{run}/skip", json={"lead_id": 1}, headers=auth(12)
    )
    assert skip.status_code == 200
    assert (await next_lead(http, run))["wait"] == "retry"
    deps.clock.advance(minutes=31)
    again = await next_lead(http, run)
    assert again["lead"]["id"] == got["lead"]["id"] and again["attempt"] == 1
    call_id = await call(http, run, again)
    how = await http.post(
        f"/widget/api/dial/calls/{call_id}/how", json={"how": "tips"}, headers=auth(12)
    )
    assert how.status_code == 200
    assert (await check(http, call_id))["how"] == "tips"


DAY = 86_400


async def test_who_to_call_not_today_skips_leads_called_today(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    for lead_id in (1, 2, 3):
        amo.add_lead(lead_id, responsible=12, phones=[f"+99890{lead_id}000000"], created_at=lead_id)
    # 17:00 in Tashkent. Lead 3 was called by hand an hour ago (no answer); lead 2's client
    # talked yesterday evening, on the contact; lead 1 was never called.
    amo.add_call_note("leads", 3, at=ts(deps, -3600), status=6)
    amo.add_call_note("contacts", 5002, at=ts(deps, -20 * 3600), status=4, duration=30)
    run = await start(http, pick="not_today")
    assert (await next_lead(http, run))["lead"]["id"] == 2
    response = await http.get("/widget/api/dial/current", headers=auth(12))
    assert response.json()["session"]["pick"] == "not_today"


async def test_a_missed_call_from_the_client_today_still_wants_a_call_back(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901000000"])
    amo.add_call_note("leads", 1, at=ts(deps, -600), status=6, note_type="call_in")
    run = await start(http, pick="not_today")
    assert (await next_lead(http, run))["lead"]["id"] == 1


async def test_who_to_call_no_answer_in_the_last_days(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    for lead_id in (1, 2, 3, 4):
        amo.add_lead(lead_id, responsible=12, phones=[f"+99890{lead_id}000000"], created_at=lead_id)
    amo.add_call_note("contacts", 5001, at=ts(deps, -2 * DAY), status=6)  # missed 2 days ago
    amo.add_call_note("leads", 2, at=ts(deps, -5 * DAY), status=6)  # missed, then the client
    amo.add_call_note("leads", 2, at=ts(deps, -1 * DAY), status=4, duration=60, note_type="call_in")
    amo.add_call_note("leads", 3, at=ts(deps, -10 * DAY), status=7)  # busy 10 days ago
    # Lead 4 was never called: "no answer" needs at least one call.
    run = await start(http, pick="no_answer_3")
    assert (await next_lead(http, run))["lead"]["id"] == 1
    await start(http, pick="no_answer_7")
    assert (await next_lead(http, run))["lead"]["id"] == 1
    await start(http, pick="no_answer_30")
    assert (await next_lead(http, run))["lead"]["id"] == 3
    await start(http, pick="all")
    assert (await next_lead(http, run))["lead"]["id"] == 4


async def test_the_runs_own_calls_do_not_stop_its_retries(
    http: httpx.AsyncClient, deps: Deps, amo: FakeAmo
) -> None:
    await settings(http)
    amo.add_lead(1, responsible=12, phones=["+998901111111"])
    run = await start(http, pick="not_today")
    got = await next_lead(http, run)
    call_id = await call(http, run, got)
    deps.clock.advance(seconds=40)
    amo.add_call_note("leads", 1, at=ts(deps), status=6, phone="998901111111")
    assert (await check(http, call_id))["result"] == "no_answer"
    deps.clock.advance(minutes=31)
    again = await next_lead(http, run)
    assert (again["lead"]["id"], again["attempt"]) == (1, 2)
    # Another run today leaves the lead alone: it was called today.
    stopped = await http.post(f"/widget/api/dial/sessions/{run}/stop", headers=auth(12))
    assert stopped.status_code == 200, stopped.text
    other = await start(http, pick="not_today")
    assert "lead" not in await next_lead(http, other)


async def test_an_unknown_pick_is_refused(http: httpx.AsyncClient) -> None:
    response = await http.post(
        "/widget/api/dial/sessions",
        json={"stages": [[PIPELINE, NEW]], "pick": "yesterday"},
        headers=auth(12),
    )
    assert response.status_code == 422
