"""Install and uninstall of the public integration (amoМаркет), and uninstall of private ones.

Private integrations connect from the widget (`autodial.web.private`): amoCRM sends no code to
the redirect URI for an integration made inside the account, so a redirect from one only gets a
page that says where to enter its keys.

Install: amoCRM sends the admin's browser to the registered redirect URI with `code` and
`referer` (the account host). The code is exchanged for tokens at that host, the account row is
created or reactivated, then the account's meta is read and its webhook registered. A marketplace
install carries no state of ours, so none is required: a code only ever gives access to the
account that granted it.

Uninstall: amoCRM calls the uninstall hook with `account_id`, `client_uuid` and `signature` =
hex HMAC-SHA256("client_uuid|account_id", client secret) of the public integration, or of the
account's private one. The account is switched off and its tokens are wiped; rules, the log and
the trial clock stay for a reinstall.
"""

import hmac
from datetime import datetime
from hashlib import sha256
from html import escape
from typing import Any

import structlog
from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from autodial.accounts import ClientPool, store_tokens
from autodial.amo.errors import AmoError
from autodial.amo.oauth import (
    OAuthRejected,
    OAuthUnavailable,
    TokenSet,
    account_host,
    exchange_code,
    public_app,
)
from autodial.config import OAUTH_CALLBACK_PATH, UNINSTALL_PATH, Settings
from autodial.dialing import end_account_sessions
from autodial.models import Account

log = structlog.get_logger(__name__)

router = APIRouter()

_PAGES = {
    "ok": (
        "Lid taqsimlaş örnatildi",
        "Integratsiya ulandi. amoCRM-ga qayting va vidjet sozlamalarida qoidalarni qöşing.",
        "Интеграция подключена. Вернитесь в amoCRM и добавьте правила в настройках виджета.",
    ),
    "denied": (
        "Örnatiş bekor qilindi",
        "Ruxsat berilmadi. Qayta urinib köring.",
        "Доступ не предоставлен. Попробуйте ещё раз.",
    ),
    "bad": (
        "Örnatib bölmadi",
        "Havola notöğri yoki eskirgan. amoCRM-dan qayta örnating.",
        "Ссылка неверна или устарела. Установите интеграцию из amoCRM ещё раз.",
    ),
    "private": (
        "Kalitlarni vidjetda kiriting",
        "Bu şaxsiy integratsiya. amoCRM-da vidjet sozlamalarini oçing va integratsiya ID, "
        "maxfiy kalit va uzoq muddatli tokenni şu yerda kiriting.",
        "Это частная интеграция. Откройте настройки виджета в amoCRM и введите там ID "
        "интеграции, секретный ключ и долгосрочный токен.",
    ),
    "later": (
        "amoCRM javob bermadi",
        "Bir neça daqiqadan söng qayta urinib köring.",
        "amoCRM не ответил. Попробуйте через несколько минут.",
    ),
}


def _page(kind: str, status: int) -> HTMLResponse:
    title, uz, ru = (escape(x) for x in _PAGES[kind])
    body = f"""<!doctype html><html lang="uz"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;background:#0D1117;color:#E6EDF3;display:flex;
min-height:100vh;align-items:center;justify-content:center;margin:0}}main{{max-width:420px;
padding:32px;background:#1C2027;border-radius:12px}}h1{{color:#14C8B4;font-size:20px;
margin:0 0 12px}}p{{line-height:1.5;margin:8px 0}}</style></head><body><main>
<h1>{title}</h1><p>{uz}</p><p>{ru}</p></main></body></html>"""
    # Only its own inline style: no script, image, form or other source may load here.
    csp = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
    return HTMLResponse(body, status_code=status, headers={"Content-Security-Policy": csp})


async def save_install(
    session: AsyncSession,
    *,
    account_id: int,
    subdomain: str,
    host: str,
    tokens: TokenSet,
    pool: ClientPool,
    now: datetime,
    private_client_id: str | None = None,
    private_client_secret: str | None = None,
) -> Account:
    """Create or reactivate the account's tenant row. The same amoCRM account always maps to the
    same tenant: switching between public and private keeps its data and trial clock."""
    account = await session.get(Account, account_id, with_for_update=True)
    if account is None:
        account = Account(id=account_id, first_seen_at=now, data={})
        session.add(account)
    account.subdomain = subdomain
    account.host = host
    account.active = True
    account.installed_at = now
    account.uninstalled_at = None
    account.webhook_registered_at = None
    account.tenant_registered_at = None  # the payment service hears of the (re)connection
    if private_client_id is not None and private_client_secret is not None:
        account.connection = "private"
        account.private_client_id = private_client_id
        account.private_client_secret = pool.cipher.encrypt(private_client_secret)
    else:
        account.connection = "public"
        account.private_client_id = None
        account.private_client_secret = None
    store_tokens(account, pool.cipher, tokens)
    return account


@router.get(OAUTH_CALLBACK_PATH)
async def oauth_callback(
    request: Request,
    code: str | None = None,
    referer: str | None = None,
    client_id: str | None = None,
    error: str | None = None,
) -> Response:
    state: Any = request.app.state
    settings: Settings = state.settings
    pool: ClientPool | None = state.clients
    if error or not code:
        return _page("denied", 400)
    app = public_app(settings)
    if app is None or (client_id is not None and client_id != app.client_id):
        # A private integration's code (amoCRM sends one when its widget is installed): its keys
        # are typed into the widget instead, so this is not an error for amoCRM to report.
        log.info(
            "oauth_private_code",
            path=request.url.path,
            from_widget=request.query_params.get("from_widget") == "1",
        )
        return _page("private", 200)
    host = account_host(referer)
    if host is None or pool is None or len(code) > 4096:
        log.warning("oauth_bad_request", has_host=host is not None)
        return _page("bad", 400)
    now = state.clock.now()
    try:
        tokens = await exchange_code(pool.http, app, host, code, now)
    except OAuthRejected:
        log.warning("oauth_code_rejected")
        return _page("bad", 400)
    except OAuthUnavailable as exc:
        log.warning("oauth_exchange_failed", error=str(exc))
        return _page("later", 502)
    client = pool.client_for_token(host, tokens.access_token)
    try:
        account = await client.get("/api/v4/account")
        account_id = int(account["id"])
        subdomain = str(account["subdomain"]).lower()
    except (AmoError, KeyError, TypeError, ValueError) as exc:
        log.warning("oauth_account_read_failed", error=type(exc).__name__)
        return _page("later", 502)
    finally:
        await client.aclose()
    async with state.session_factory() as session:
        await save_install(
            session,
            account_id=account_id,
            subdomain=subdomain,
            host=host,
            tokens=tokens,
            pool=pool,
            now=now,
        )
        await session.commit()
    await pool.drop(account_id)
    log.info("account_installed", account_id=account_id, connection="public")
    runtime = getattr(state, "runtime", None)
    if runtime is not None:
        await runtime.setup_account(account_id)  # failures are retried by the meta loop
    return _page("ok", 200)


def uninstall_signature(secret: str, client_uuid: str, account_id: str) -> str:
    return hmac.new(secret.encode(), f"{client_uuid}|{account_id}".encode(), sha256).hexdigest()


@router.api_route(UNINSTALL_PATH, methods=["GET", "POST"])
async def oauth_uninstall(
    request: Request,
    account_id: str = "",
    client_uuid: str = "",
    signature: str = "",
) -> Response:
    state: Any = request.app.state
    settings: Settings = state.settings
    if not (account_id.isascii() and account_id.isdigit() and len(account_id) <= 18):
        log.warning("uninstall_bad_signature")
        return Response(status_code=403)
    target = int(account_id)
    app = public_app(settings)
    connection = "public"
    secret: str | None = None
    if app is not None and hmac.compare_digest(client_uuid.encode(), app.client_id.encode()):
        secret = app.client_secret
    elif client_uuid and state.clients is not None:
        # A private integration: its secret is stored with the account it belongs to.
        async with state.session_factory() as session:
            row = await session.scalar(
                select(Account).where(
                    Account.id == target,
                    Account.connection == "private",
                    Account.private_client_id == client_uuid,
                )
            )
        if row is not None:
            secret = state.clients.cipher.decrypt(row.private_client_secret)
            connection = "private"
    expected = uninstall_signature(secret, client_uuid, account_id) if secret else ""
    if not expected or not hmac.compare_digest(
        signature.strip().lower().encode(), expected.encode()
    ):
        log.warning("uninstall_bad_signature")
        return Response(status_code=403)
    now = state.clock.now()
    async with state.session_factory() as session:
        # Only the connection that was removed: removing the public app from an account that
        # has since connected privately (or the other way round) leaves the account working.
        result = await session.execute(
            update(Account)
            .where(Account.id == target, Account.connection == connection)
            .values(
                active=False,
                access_token=None,
                refresh_token=None,
                expires_at=None,
                uninstalled_at=now,
                webhook_registered_at=None,
                tenant_registered_at=None,  # the payment service stops the auto-payment
            )
        )
        if not result.rowcount:
            log.info("uninstall_other_connection", account_id=target, connection=connection)
            return Response(status_code=200)
        await end_account_sessions(session, target, now, "uninstalled")
        await session.commit()
    if state.clients is not None:
        await state.clients.drop(target)
    log.info("account_uninstalled", account_id=target, connection=connection)
    runtime = getattr(state, "runtime", None)
    if runtime is not None:
        try:
            await runtime.register_tenants(target)  # failures are retried by the meta loop
        except Exception as exc:  # noqa: BLE001 - the uninstall itself has succeeded
            log.warning("uninstall_tenant_notice_failed", account_id=target, error=str(exc))
    return Response(status_code=200)
