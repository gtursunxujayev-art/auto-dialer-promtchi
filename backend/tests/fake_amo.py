"""An in-memory amoCRM for tests: enough of /api/v4 for auto-dialing."""

import json
from typing import Any
from urllib.parse import parse_qs

import httpx

PIPELINE = 100
NEW, WORK, WON = 1001, 1002, 142
USERS = [
    {"id": 11, "name": "Aziz", "rights": {"is_active": True, "is_admin": True}},
    {"id": 12, "name": "Bekzod", "rights": {"is_active": True, "is_admin": False}},
    {"id": 13, "name": "Dilnoza", "rights": {"is_active": True, "is_admin": False}},
    {"id": 14, "name": "Old", "rights": {"is_active": False, "is_admin": False}},
]


class FakeAmo:
    def __init__(self) -> None:
        self.account_id = 555
        self.subdomain = "acme"
        self.leads: dict[int, dict[str, Any]] = {}
        self.writes: list[tuple[str, str, Any]] = []
        self.fail_next: dict[str, int] = {}  # "PATCH /api/v4/leads" -> how many 500s
        # Call records the phone system wrote: {(entity, id): [note, ...]}
        self.notes: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.note_reads = 0
        self.token_requests: list[tuple[str, dict[str, Any]]] = []  # (host, body)
        self.token_status = 200
        self.hosts: list[str] = []  # the host of every request, in order
        self.gone_hosts: set[str] = set()  # old hosts of a renamed account: 404 there
        self.valid_tokens = {"token"}
        self.issued = 0
        self.contacts: dict[int, dict[str, Any]] = {}

    def add_lead(
        self,
        lead_id: int,
        *,
        status_id: int = NEW,
        responsible: int = 11,
        contact: int | None = None,
        phones: list[str] | None = None,
        created_at: int = 2_000_000_000,
    ) -> None:
        """A lead; with `phones` its main contact (id `contact` or lead id + 5000) has them."""
        if phones is not None and contact is None:
            contact = lead_id + 5000
        if contact is not None:
            self.contacts[contact] = {
                "id": contact,
                "name": f"Client {lead_id}",
                "custom_fields_values": [
                    {"field_code": "PHONE", "values": [{"value": p} for p in phones or []]}
                ]
                if phones
                else None,
            }
        self.leads[lead_id] = {
            "id": lead_id,
            "name": f"Deal {lead_id}",
            "pipeline_id": PIPELINE,
            "status_id": status_id,
            "responsible_user_id": responsible,
            "created_at": created_at,
            "price": 0,
            "_embedded": {"contacts": [{"id": contact, "is_main": True}] if contact else []},
        }

    def add_call_note(
        self,
        entity: str,
        entity_id: int,
        *,
        at: int,
        status: int | None,
        duration: int = 0,
        phone: str = "",
        note_type: str = "call_out",
    ) -> None:
        params: dict[str, Any] = {"duration": duration, "phone": phone}
        if status is not None:
            params["call_status"] = status
        self.notes.setdefault((entity, entity_id), []).append(
            {
                "id": 9000 + sum(len(v) for v in self.notes.values()),
                "note_type": note_type,
                "created_at": at,
                "updated_at": at,
                "params": params,
            }
        )

    def writes_to(self, method: str, path: str) -> list[Any]:
        return [body for m, p, body in self.writes if m == method and p == path]

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        key = f"{method} {path}"
        self.hosts.append(request.url.host)
        if request.url.host in self.gone_hosts:
            return httpx.Response(404)
        if self.fail_next.get(key):
            self.fail_next[key] -= 1
            return httpx.Response(500)
        if path == "/oauth2/access_token":
            return self._token(request)
        auth = request.headers.get("Authorization", "")
        if auth.removeprefix("Bearer ") not in self.valid_tokens:
            return httpx.Response(401)
        if method == "GET":
            return self._get(path, parse_qs(request.url.query.decode()))
        body = json.loads(request.content or b"null")
        self.writes.append((method, path, body))
        if method == "PATCH" and path == "/api/v4/leads":
            for item in body:
                self.leads[item["id"]].update({k: v for k, v in item.items() if k != "id"})
        return httpx.Response(200, json={"_embedded": {}})

    def _token(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.token_requests.append((request.url.host, body))
        if self.token_status != 200:
            return httpx.Response(self.token_status)
        self.issued += 1
        access = f"access-{self.issued}"
        self.valid_tokens.add(access)
        return httpx.Response(
            200,
            json={
                "token_type": "Bearer",
                "expires_in": 86400,
                "access_token": access,
                "refresh_token": f"refresh-{self.issued + 1}",
            },
        )

    def _get(self, path: str, query: dict[str, list[str]]) -> httpx.Response:
        if path == "/api/v4/account":
            return httpx.Response(
                200,
                json={
                    "id": self.account_id,
                    "subdomain": self.subdomain,
                    "_embedded": {"task_types": [{"id": 1, "name": "Связаться"}]},
                },
            )
        if path == "/api/v4/users":
            return httpx.Response(200, json={"_embedded": {"users": USERS}})
        if path.startswith("/api/v4/users/"):
            user_id = int(path.rsplit("/", 1)[1])
            user = next((u for u in USERS if u["id"] == user_id), None)
            return httpx.Response(200, json=user) if user else httpx.Response(204)
        if path == "/api/v4/leads/pipelines":
            return httpx.Response(
                200,
                json={
                    "_embedded": {
                        "pipelines": [
                            {
                                "id": PIPELINE,
                                "name": "Sotuv",
                                "sort": 1,
                                "_embedded": {
                                    "statuses": [
                                        {"id": NEW, "name": "Yangi", "sort": 10},
                                        {"id": WORK, "name": "Işda", "sort": 20},
                                        {"id": WON, "name": "Won", "sort": 30},
                                        {"id": 143, "name": "Lost", "sort": 40},
                                    ]
                                },
                            }
                        ]
                    }
                },
            )
        parts = path.split("/")
        if len(parts) == 5 and parts[4] == "notes":
            self.note_reads += 1
            since = int(query.get("filter[updated_at][from]", ["0"])[0])
            ids = {int(v[0]) for k, v in query.items() if k.startswith("filter[entity_id]")}
            kinds = {v[0] for k, v in query.items() if k.startswith("filter[note_type]")}
            notes = [
                {**n, "entity_id": entity_id}
                for (entity, entity_id), items in self.notes.items()
                if entity == parts[3] and (not ids or entity_id in ids)
                for n in items
                if n["updated_at"] >= since and (not kinds or n["note_type"] in kinds)
            ]
            if not notes:
                return httpx.Response(204)
            return httpx.Response(200, json={"_embedded": {"notes": notes}})
        if len(parts) == 6 and parts[5] == "notes" and parts[4].isdigit():
            self.note_reads += 1
            since = int(query.get("filter[updated_at][from]", ["0"])[0])
            notes = [
                n for n in self.notes.get((parts[3], int(parts[4])), []) if n["updated_at"] >= since
            ]
            if not notes:
                return httpx.Response(204)
            return httpx.Response(200, json={"_embedded": {"notes": notes}})
        if path.startswith("/api/v4/contacts/") and path.rsplit("/", 1)[1].isdigit():
            item = self.contacts.get(int(path.rsplit("/", 1)[1]))
            return httpx.Response(200, json=item) if item else httpx.Response(204)
        if path.startswith("/api/v4/leads/") and path.rsplit("/", 1)[1].isdigit():
            lead = self.leads.get(int(path.rsplit("/", 1)[1]))
            return httpx.Response(200, json=lead) if lead else httpx.Response(204)
        if path == "/api/v4/leads":
            stages = set()
            for i in range(100):
                pid = query.get(f"filter[statuses][{i}][pipeline_id]")
                sid = query.get(f"filter[statuses][{i}][status_id]")
                if not pid or not sid:
                    break
                stages.add((int(pid[0]), int(sid[0])))
            users = {int(v[0]) for k, v in query.items() if k.startswith("filter[responsible")}
            items = [
                x
                for x in self.leads.values()
                if (not stages or (x["pipeline_id"], x["status_id"]) in stages)
                and (not users or x["responsible_user_id"] in users)
            ]
            desc = query.get("order[created_at]", ["asc"])[0] == "desc"
            items.sort(key=lambda x: (x["created_at"], x["id"]), reverse=desc)
            if not items:
                return httpx.Response(204)
            return httpx.Response(200, json={"_embedded": {"leads": items}})
        return httpx.Response(404)
