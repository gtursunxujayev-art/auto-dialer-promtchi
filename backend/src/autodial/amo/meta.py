"""The account's meta from amoCRM: account id, subdomain, users, pipelines and task types.

Read on install and every few minutes; stored on the account row so the widget works from the
database.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autodial.amo.client import AmoClient
from autodial.models import Account
from autodial.rename import host_for_subdomain

# amoCRM's fixed ids of the closing stages: 142 won, 143 lost.
CLOSED_STATUS_IDS = frozenset({142, 143})


@dataclass(frozen=True)
class Meta:
    account_id: int
    subdomain: str
    users: list[dict[str, Any]] = field(default_factory=list)
    pipelines: list[dict[str, Any]] = field(default_factory=list)
    task_types: list[dict[str, Any]] = field(default_factory=list)
    first_seen_at: datetime | None = None

    def user_name(self, user_id: int | None) -> str:
        for user in self.users:
            if user["id"] == user_id:
                return str(user["name"])
        return f"#{user_id}" if user_id else ""

    def active_user_ids(self) -> set[int]:
        return {int(u["id"]) for u in self.users if u.get("active", True)}

    def pipeline(self, pipeline_id: int) -> dict[str, Any] | None:
        return next((p for p in self.pipelines if p["id"] == pipeline_id), None)

    def open_statuses(self, pipeline_id: int | None = None) -> list[tuple[int, int]]:
        """(pipeline id, status id) of every open stage, in one pipeline or in all."""
        return [
            (p["id"], s["id"])
            for p in self.pipelines
            if pipeline_id is None or p["id"] == pipeline_id
            for s in p["statuses"]
            if s["id"] not in CLOSED_STATUS_IDS
        ]


def _users(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for u in raw:
        rights = u.get("rights") or {}
        out.append(
            {
                "id": int(u["id"]),
                "name": str(u.get("name") or u.get("email") or u["id"]),
                "active": rights.get("is_active", True) is not False,
                "is_admin": rights.get("is_admin") is True,
            }
        )
    return out


def _pipelines(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for p in sorted(raw, key=lambda p: p.get("sort", 0)):
        if p.get("is_archive"):
            continue
        statuses = (p.get("_embedded") or {}).get("statuses") or []
        out.append(
            {
                "id": int(p["id"]),
                "name": str(p.get("name", "")),
                "statuses": [
                    {
                        "id": int(s["id"]),
                        "name": str(s.get("name", "")),
                        "color": s.get("color"),
                        "closed": int(s["id"]) in CLOSED_STATUS_IDS,
                    }
                    for s in sorted(statuses, key=lambda s: s.get("sort", 0))
                ],
            }
        )
    return out


async def fetch_meta(client: AmoClient) -> Meta:
    account = await client.get("/api/v4/account", {"with": "task_types"})
    users = await client.get_all("/api/v4/users", "users")
    pipelines = await client.get("/api/v4/leads/pipelines")
    task_types = [
        {"id": int(t["id"]), "name": str(t.get("name", ""))}
        for t in ((account.get("_embedded") or {}).get("task_types") or [])
    ]
    return Meta(
        account_id=int(account["id"]),
        subdomain=str(account["subdomain"]).lower(),
        users=_users(users),
        pipelines=_pipelines(((pipelines or {}).get("_embedded") or {}).get("pipelines") or []),
        task_types=task_types,
    )


async def store_meta(session: AsyncSession, meta: Meta, now: datetime) -> bool:
    """Save the meta on its account row; False when the account is not installed."""
    account = await session.get(Account, meta.account_id)
    if account is None:
        return False
    if account.subdomain != meta.subdomain:
        # Renamed in amoCRM: the API host follows (the domain zone stays).
        host = host_for_subdomain(account.host, meta.subdomain)
        if host is not None:
            account.host = host
        account.tenant_registered_at = None  # the payment service hears the new name
    account.subdomain = meta.subdomain
    account.data = {
        "users": meta.users,
        "pipelines": meta.pipelines,
        "task_types": meta.task_types,
    }
    account.refreshed_at = now
    account.meta_error = None
    return True


async def load_meta(session: AsyncSession, account_id: int) -> Meta | None:
    """The stored meta of an installed account, or None (not installed, or not read yet)."""
    row = await session.scalar(
        select(Account).where(Account.id == account_id, Account.active.is_(True))
    )
    if row is None or row.refreshed_at is None:
        return None
    return Meta(
        account_id=row.id,
        subdomain=row.subdomain,
        users=row.data.get("users", []),
        pipelines=row.data.get("pipelines", []),
        task_types=row.data.get("task_types", []),
        first_seen_at=row.first_seen_at,
    )
