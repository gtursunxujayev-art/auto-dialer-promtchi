from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Account(Base):
    """An amoCRM account (one tenant): OAuth tokens, meta and status.

    The id is amoCRM's account id. It connects through the public integration (amoМаркет) or
    through a private integration of its own, whose id and secret key are stored here. Tokens
    and the private secret are stored encrypted (`autodial.crypto`).
    """

    __tablename__ = "accounts"
    __table_args__ = (Index("ix_accounts_subdomain", "subdomain"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    subdomain: Mapped[str] = mapped_column(String(100))
    # The API host, as amoCRM gave it on install: acme.amocrm.ru, acme.kommo.com ...
    host: Mapped[str] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    access_token: Mapped[str | None] = mapped_column(Text)
    refresh_token: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ok | reconnect (amoCRM refused the refresh token: the account must install again)
    token_status: Mapped[str] = mapped_column(String(20), default="ok")
    refresh_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # public (amoМаркет) | private (the account's own integration, keys below)
    connection: Mapped[str] = mapped_column(String(10), default="public", server_default="public")
    private_client_id: Mapped[str | None] = mapped_column(String(64))
    private_client_secret: Mapped[str | None] = mapped_column(Text)  # encrypted
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Told the payment service about this tenant (so the owner sees it and its trial).
    tenant_registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # First install: the trial counts from here and survives a reinstall.
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    installed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    uninstalled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    meta_error: Mapped[str | None] = mapped_column(Text)
    webhook_registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    webhook_error: Mapped[str | None] = mapped_column(Text)


class DialSettings(Base):
    """An account's auto-dial settings, set by its amoCRM admins (`autodial.dialing`)."""

    __tablename__ = "dial_settings"

    account_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Tashkent")
    # Calls only on these weekdays (1 Monday .. 7 Sunday) and between these times, local time.
    # Uzbek law (from 1 November 2026): advertising calls only from 9:00 to 18:00.
    call_days: Mapped[list[int]] = mapped_column(JSONB, default=lambda: [1, 2, 3, 4, 5, 6, 7])
    call_from: Mapped[str] = mapped_column(String(5), default="09:00")
    call_to: Mapped[str] = mapped_column(String(5), default="18:00")
    # A lead that does not answer is called again after `retry_minutes`, up to `max_attempts`
    # calls in all; then it moves to the "no answer" stage (when one is set).
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    retry_minutes: Mapped[int] = mapped_column(Integer, default=60)
    no_answer_pipeline_id: Mapped[int | None] = mapped_column(BigInteger)
    no_answer_status_id: Mapped[int | None] = mapped_column(BigInteger)
    no_answer_note: Mapped[bool] = mapped_column(Boolean, default=True)
    # An answered lead moves here (None: it stays where it is).
    answered_pipeline_id: Mapped[int | None] = mapped_column(BigInteger)
    answered_status_id: Mapped[int | None] = mapped_column(BigInteger)
    # own: a manager calls only leads they are responsible for; all: any lead in the stages
    # picked (an answered lead then passes to the manager who talked, when `take_over`).
    scope: Mapped[str] = mapped_column(String(10), default="own")
    take_over: Mapped[bool] = mapped_column(Boolean, default=True)
    # Who may start calling (empty: every active user).
    user_ids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    # new: the newest leads first; old: the oldest first.
    order: Mapped[str] = mapped_column(String(10), default="new")
    # Seconds the widget waits for the phone system to report the call before asking the manager.
    ring_seconds: Mapped[int] = mapped_column(Integer, default=45)
    phone_system: Mapped[str] = mapped_column(String(40), default="")
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DialSession(Base):
    """One manager's calling run: from Start to Stop, over the stages they picked."""

    __tablename__ = "dial_sessions"
    __table_args__ = (
        Index("ix_dial_sessions_account_started", "account_id", "started_at"),
        # A manager has at most one open run.
        Index(
            "uq_dial_sessions_open",
            "account_id",
            "user_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    # [[pipeline id, status id], ...]
    stages: Mapped[list[list[int]]] = mapped_column(JSONB, default=list)
    scope: Mapped[str] = mapped_column(String(10), default="own")
    # Which leads of the stages: "all", "not_today" (no call today), "no_answer_3" / "_7" / "_30"
    # (called in those days, never answered). Hand calls count: read from amoCRM's call records.
    pick: Mapped[str] = mapped_column(String(20), default="all", server_default="all")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # The widget checks in while the run is open: the run's time ends at the last check-in when
    # the browser was closed without Stop.
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # stop (the manager) | idle (no check-in) | uninstalled | billing
    end_reason: Mapped[str | None] = mapped_column(String(20))


class Call(Base):
    """A call the widget started for a lead, and how it ended."""

    __tablename__ = "calls"
    __table_args__ = (
        Index("ix_calls_account_started", "account_id", "started_at"),
        Index("ix_calls_session", "session_id"),
        Index("ix_calls_lead", "account_id", "lead_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[int] = mapped_column(BigInteger)
    session_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    lead_id: Mapped[int] = mapped_column(BigInteger)
    contact_id: Mapped[int | None] = mapped_column(BigInteger)
    # Only the last digits are kept: enough to tell numbers apart in the log.
    phone_tail: Mapped[str] = mapped_column(String(12), default="")
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # pending | answered | no_answer | busy | failed | no_phone
    result: Mapped[str] = mapped_column(String(20), default="pending")
    # note (the phone system's call record in amoCRM) | manual (the manager) | timeout
    result_source: Mapped[str | None] = mapped_column(String(10))
    duration_s: Mapped[int] = mapped_column(Integer, default=0)
    note_id: Mapped[int | None] = mapped_column(BigInteger)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What was done with the lead after the call: moved_no_answer | moved_answered | taken_over
    action: Mapped[str | None] = mapped_column(String(20))
    # How the widget pressed the phone system's call button (tips | tel | manual ...).
    how: Mapped[str | None] = mapped_column(String(20))


class LeadDial(Base):
    """A lead's calling state in its current stage: tries so far and when it may be called again.
    A lead that comes to another stage starts again from zero."""

    __tablename__ = "lead_dials"
    __table_args__ = (Index("ix_lead_dials_lock", "account_id", "locked_until"),)

    account_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    lead_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    status_id: Mapped[int | None] = mapped_column(BigInteger)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # answered | no_answer | busy | failed | no_phone | given_up
    last_result: Mapped[str | None] = mapped_column(String(20))
    # Finished in this stage (answered, or out of tries): not called again here.
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    # The run calling it now: no other manager gets it until the lock runs out.
    locked_by: Mapped[int | None] = mapped_column(BigInteger)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Subscription(Base):
    """An account's Promtchi subscription, from the payment webhooks and the status API."""

    __tablename__ = "subscriptions"

    account_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    status: Mapped[str] = mapped_column(String(30), default="none")
    paid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Until when the payment service lets the widget work: later than `paid_until` while a
    # declined renewal is retried (its grace days).
    access_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_event: Mapped[str | None] = mapped_column(String(50))
    # `occurred_at` of the newest webhook event applied: an older one retried later is ignored.
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_delivery_id: Mapped[str | None] = mapped_column(String(100))
    # Discounts the owner gave this account, from the status API: [{months, percent, ends_at}].
    discounts: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    # A price rise the payment service announced: {period_months, old_amount_uzs,
    # new_amount_uzs, from}; the old price is kept until `from`. Shown to every user.
    price_change: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
