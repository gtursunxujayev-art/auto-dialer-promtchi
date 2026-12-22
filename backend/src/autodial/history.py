"""Who was called when, to pick which leads of the stages a run calls.

The run's `pick` says which leads it calls:
- `all`: every lead of the stages;
- `not_today`: no call with the client today (calls made, whatever the result, and calls the
  client made that were answered; a missed call from the client still wants a call back);
- `no_answer_3` / `no_answer_7` / `no_answer_30`: called at least once in those days and no call
  in those days was answered.

Calls made by hand count too: they are read from the call records the phone system writes in
amoCRM (on the lead and on its contacts), with Auto-dial's own calls added. The run's own calls
never count, so its retries still happen. Records are read for a batch of leads and contacts at
once (amoCRM's filter by entity id) and kept for a short time per account.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from autodial.amo import ops
from autodial.amo.client import AmoClient

PICKS = ("all", "not_today", "no_answer_3", "no_answer_7", "no_answer_30")
# A lead's or contact's calls are read again after this long.
KEEP = timedelta(seconds=60)
# Leads or contacts per read (amoCRM's filter by entity id), and pages per read.
BATCH = 50
MAX_PAGES = 4


@dataclass(frozen=True)
class Touch:
    """One call with the client: when (unix), whether we called them, whether they talked."""

    at: int
    outgoing: bool
    answered: bool
    note_id: int | None = None


def touch_of(note: dict[str, Any]) -> Touch | None:
    from autodial.dialing import classify  # the engine reads call records the same way

    params = note.get("params") or {}
    if not isinstance(params, dict):
        return None
    try:
        at = int(note.get("created_at") or 0)
        note_id = int(note["id"]) if note.get("id") is not None else None
    except (TypeError, ValueError):
        return None
    result, _ = classify(params)
    return Touch(at, note.get("note_type") == "call_out", result == "answered", note_id)


def since_for(pick: str, now: datetime, midnight: datetime) -> int | None:
    """From when (unix) the calls matter for this pick; None = they don't."""
    if pick == "not_today":
        return int(midnight.timestamp())
    if pick.startswith("no_answer_"):
        return int((now - timedelta(days=int(pick.rsplit("_", 1)[1]))).timestamp())
    return None


def wanted(pick: str, touches: Iterable[Touch], since: int | None) -> bool:
    """Whether a lead with these calls is called by a run with this pick."""
    if pick == "all" or since is None:
        return True
    recent = [t for t in touches if t.at >= since]
    if pick == "not_today":
        return not any(t.outgoing or t.answered for t in recent)
    return any(t.outgoing for t in recent) and not any(t.answered for t in recent)


@dataclass
class _Seen:
    at: datetime
    since: int
    touches: dict[int, Touch] = field(default_factory=dict)  # note id -> touch


class CallHistory:
    """Call records read from amoCRM, kept in memory a short time per account (never shared
    between accounts)."""

    def __init__(self) -> None:
        # (account, entity, entity id) -> what was read
        self._seen: dict[tuple[int, str, int], _Seen] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    async def load(
        self,
        client: AmoClient,
        account_id: int,
        leads: list[dict[str, Any]],
        since: int,
        now: datetime,
    ) -> dict[str, dict[int, dict[int, Touch]]]:
        """The call records of these leads and their contacts since `since` (unix)."""
        wanted_ids = {"leads": [int(lead["id"]) for lead in leads], "contacts": []}
        for lead in leads:
            for contact in (lead.get("_embedded") or {}).get("contacts") or []:
                try:
                    wanted_ids["contacts"].append(int(contact["id"]))
                except (KeyError, TypeError, ValueError):
                    continue
        out: dict[str, dict[int, dict[int, Touch]]] = {"leads": {}, "contacts": {}}
        async with self._locks.setdefault(account_id, asyncio.Lock()):
            self._drop_old(now)
            for entity, ids in wanted_ids.items():
                ids = list(dict.fromkeys(ids))
                stale = [
                    i
                    for i in ids
                    if (seen := self._seen.get((account_id, entity, i))) is None
                    or seen.since > since
                    or now - seen.at >= KEEP
                ]
                for start in range(0, len(stale), BATCH):
                    batch = stale[start : start + BATCH]
                    fresh = {i: _Seen(at=now, since=since) for i in batch}
                    notes = await ops.call_notes_of(client, entity, batch, since, MAX_PAGES)
                    for note in notes:
                        touch = touch_of(note)
                        try:
                            entity_id = int(note.get("entity_id") or 0)
                        except (TypeError, ValueError):
                            continue
                        if touch is None or touch.note_id is None or entity_id not in fresh:
                            continue
                        fresh[entity_id].touches[touch.note_id] = touch
                    for i, seen in fresh.items():
                        self._seen[(account_id, entity, i)] = seen
                for i in ids:
                    seen = self._seen.get((account_id, entity, i))
                    if seen is not None:
                        out[entity][i] = seen.touches
        return out

    def _drop_old(self, now: datetime) -> None:
        old = [key for key, seen in self._seen.items() if now - seen.at >= KEEP * 10]
        for key in old:
            del self._seen[key]


def lead_touches(
    seen: dict[str, dict[int, dict[int, Touch]]],
    lead: dict[str, Any],
    own: Iterable[Touch],
    skip_notes: frozenset[int],
) -> list[Touch]:
    """Every call with the lead's client: records on the lead and its contacts, and Auto-dial's
    own calls (`own`), without the records of the run's own calls (`skip_notes`)."""
    out = [t for t in own]
    ids = [int(lead["id"])]
    for note_id, touch in (seen.get("leads", {}).get(ids[0]) or {}).items():
        if note_id not in skip_notes:
            out.append(touch)
    for contact in (lead.get("_embedded") or {}).get("contacts") or []:
        try:
            contact_id = int(contact["id"])
        except (KeyError, TypeError, ValueError):
            continue
        for note_id, touch in (seen.get("contacts", {}).get(contact_id) or {}).items():
            if note_id not in skip_notes:
                out.append(touch)
    return out
