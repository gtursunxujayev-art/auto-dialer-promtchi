"""The amoCRM calls of auto-dialing: read the leads of a stage, a contact's phones and the call
records the client's phone system writes; move a lead, change its responsible, add a note."""

from typing import Any

from autodial.amo.client import AmoClient
from autodial.amo.errors import NotFound

# At most this many leads of the picked stages are looked at per "next lead" (4 pages of 250).
STAGE_MAX_PAGES = 4
PAGE = 250
CALL_NOTE_TYPES = ("call_out", "call_in")


async def get_lead(client: AmoClient, lead_id: int) -> dict[str, Any]:
    body = await client.get(f"/api/v4/leads/{lead_id}", {"with": "contacts"})
    if not isinstance(body, dict):
        raise NotFound(f"lead {lead_id}")
    return body


def main_contact_id(lead: dict[str, Any]) -> int | None:
    contacts = (lead.get("_embedded") or {}).get("contacts") or []
    main = next((c for c in contacts if c.get("is_main")), contacts[0] if contacts else None)
    return int(main["id"]) if main and "id" in main else None


async def stage_leads(
    client: AmoClient,
    stages: list[tuple[int, int]],
    *,
    responsible_id: int | None,
    newest_first: bool,
    max_pages: int = STAGE_MAX_PAGES,
) -> list[dict[str, Any]]:
    """Leads in the given (pipeline, status) stages, newest or oldest first, optionally only
    those of one responsible user."""
    params: dict[str, Any] = {
        "with": "contacts",
        "order[created_at]": "desc" if newest_first else "asc",
    }
    for i, (pipeline_id, status_id) in enumerate(stages):
        params[f"filter[statuses][{i}][pipeline_id]"] = pipeline_id
        params[f"filter[statuses][{i}][status_id]"] = status_id
    if responsible_id is not None:
        params["filter[responsible_user_id][0]"] = responsible_id
    return await client.get_all("/api/v4/leads", "leads", params, max_pages=max_pages)


def phones_of(contact: dict[str, Any]) -> list[str]:
    """The contact's phone numbers, as typed, without blanks and repeats."""
    out: list[str] = []
    for field in contact.get("custom_fields_values") or []:
        if field.get("field_code") != "PHONE":
            continue
        for value in field.get("values") or []:
            phone = str(value.get("value") or "").strip()
            if phone and phone not in out and digits(phone):
                out.append(phone)
    return out[:10]


def digits(phone: str) -> str:
    return "".join(ch for ch in phone if ch.isdigit())


def same_number(a: str, b: str) -> bool:
    """Two numbers are the same when their last 9 digits match (998 90 123 45 67 = 90 123 45 67:
    country codes and leading 8 or 0 vary between phone systems)."""
    da, db = digits(a), digits(b)
    if len(da) < 7 or len(db) < 7:
        return False
    return da[-9:] == db[-9:]


async def get_contact(client: AmoClient, contact_id: int) -> dict[str, Any] | None:
    try:
        body = await client.get(f"/api/v4/contacts/{contact_id}")
    except NotFound:
        return None
    return body if isinstance(body, dict) else None


async def call_notes(
    client: AmoClient, entity: str, entity_id: int, since: int
) -> list[dict[str, Any]]:
    """Call records (incoming and outgoing) on a lead or contact changed since `since` (unix)."""
    params: dict[str, Any] = {"filter[updated_at][from]": since, "limit": PAGE}
    for i, kind in enumerate(CALL_NOTE_TYPES):
        params[f"filter[note_type][{i}]"] = kind
    try:
        body = await client.get(f"/api/v4/{entity}/{entity_id}/notes", params)
    except NotFound:
        return []
    if not isinstance(body, dict):
        return []
    return list((body.get("_embedded") or {}).get("notes") or [])


async def call_notes_of(
    client: AmoClient, entity: str, entity_ids: list[int], since: int, max_pages: int = 4
) -> list[dict[str, Any]]:
    """Call records (incoming and outgoing) changed since `since` (unix) on these leads or
    contacts: one paged read for a batch of them."""
    params: dict[str, Any] = {"filter[updated_at][from]": since}
    for i, kind in enumerate(CALL_NOTE_TYPES):
        params[f"filter[note_type][{i}]"] = kind
    for i, entity_id in enumerate(entity_ids):
        params[f"filter[entity_id][{i}]"] = entity_id
    return await client.get_all(f"/api/v4/{entity}/notes", "notes", params, max_pages=max_pages)


async def move_lead(client: AmoClient, lead_id: int, pipeline_id: int, status_id: int) -> None:
    await client.write(
        "PATCH",
        "/api/v4/leads",
        [{"id": lead_id, "pipeline_id": pipeline_id, "status_id": status_id}],
    )


async def set_lead_responsible(client: AmoClient, lead_id: int, user_id: int) -> None:
    await client.write("PATCH", "/api/v4/leads", [{"id": lead_id, "responsible_user_id": user_id}])


async def add_note(client: AmoClient, *, lead_id: int, text: str) -> None:
    await client.write(
        "POST",
        "/api/v4/leads/notes",
        [{"entity_id": lead_id, "note_type": "common", "params": {"text": text}}],
    )
