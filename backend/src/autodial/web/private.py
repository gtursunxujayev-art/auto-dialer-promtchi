"""Connecting an account through its own private amoCRM integration.

A client (or we, to test a change before amoМаркет approves it) makes a private integration in
their amoCRM account, uploads the same widget archive and types its keys into the widget form:
the integration id, the secret key, and a long-lived token (or a 20-minute authorization code).
The keys are checked before anything is stored:

1. the request carries the widget's disposable token, which amoCRM signed with this
   integration's secret key: a valid signature proves the id and secret are right, and names
   the account, its host and the user;
2. the long-lived token (or the tokens from the code) must read `/api/v4/account` of that same
   account, and the user must be an amoCRM administrator;
3. the account's tenant row is created or reactivated with `connection = private`; the secret
   and tokens are stored encrypted. Nothing goes to the environment.

Errors are short codes the widget translates.
"""

import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from autodial.accounts import ClientPool
from autodial.amo.errors import AmoError
from autodial.amo.oauth import (
    OAuthApp,
    OAuthRejected,
    OAuthUnavailable,
    TokenSet,
    account_host,
    exchange_code,
)
from autodial.config import Settings
from autodial.web.oauth import save_install
from autodial.web.widget_auth import (
    DISPOSABLE_TOKEN_HEADER,
    AuthError,
    _is_int,
    _issuer_host,
    _within_rate,
    decode_disposable_token,
    token_shape,
    unverified_claims,
)

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/widget/api/private")

# A long-lived token without a readable expiry is checked again after this long.
UNKNOWN_EXPIRY = timedelta(days=365)


class ConnectIn(BaseModel):
    client_id: str = Field(min_length=8, max_length=64)
    client_secret: str = Field(min_length=8, max_length=256)
    long_lived_token: str | None = Field(default=None, max_length=16384)
    auth_code: str | None = Field(default=None, max_length=16384)

    @field_validator("client_id", "client_secret", "long_lived_token", "auth_code", mode="before")
    @classmethod
    def _clean(cls, value: object) -> object:
        """None of these keys ever holds a space, a line break, an invisible character or
        quotes, but a copy from amoCRM's page, a chat or a note can bring them along."""
        if not isinstance(value, str):
            return value
        return _JUNK.sub("", value).strip("\"'«»“”‘’`") or None


# Spaces, line breaks, tabs, zero-width and no-break spaces, the BOM.
_JUNK = re.compile(r"[\s\u200b-\u200f\u2060\ufeff\u00a0]+")

# Every refusal also carries its text, so a widget file older than a new reason still shows the
# reason in words instead of a general error. Keys: the codes below; values: uz, ru, en.
MESSAGES: dict[str, dict[str, str]] = {
    "bad_secret": {
        "uz": "Maxfiy kalit bu integratsiyaga mos kelmadi. Uni integratsiyaning "
        "«Kalitlar va kiriş» bölimidan qaytadan nusxalab qöying (brauzer saqlagan parolni emas).",
        "ru": "Секретный ключ не подходит к этой интеграции. Скопируйте его заново на вкладке "
        "«Ключи и доступы» интеграции (не сохранённый браузером пароль).",
        "en": "The secret key does not match this integration. Copy it again from the "
        "integration's Keys and scopes tab (not a password your browser saved).",
    },
    "other_integration": {
        "uz": "Bu kalitlar boşqa integratsiyaniki. Ayni şu vidjet arxivi yuklangan "
        "integratsiyaning ID, maxfiy kalit va tokenini kiriting.",
        "ru": "Эти ключи от другой интеграции. Введите ID, секретный ключ и токен той интеграции, "
        "в которую загружен этот архив виджета.",
        "en": "These keys belong to another integration. Enter the ID, secret key and token of "
        "the integration this widget archive was uploaded to.",
    },
    "bad_keys": {
        "uz": "Integratsiya ID notöğri. Uni «Kalitlar va kiriş» bölimidan qaytadan nusxalang.",
        "ru": "Неверный ID интеграции. Скопируйте его заново на вкладке «Ключи и доступы».",
        "en": "The integration ID is wrong. Copy it again from the Keys and scopes tab.",
    },
    "expired": {
        "uz": "Sahifa eskirgan. Sahifani yangilang va qayta urinib köring.",
        "ru": "Страница устарела. Обновите страницу и попробуйте ещё раз.",
        "en": "The page is out of date. Reload the page and try again.",
    },
    "bad_token": {
        "uz": "amoCRM bu tokenni qabul qilmadi. Yangi uzoq muddatli token yarating.",
        "ru": "amoCRM не принял этот токен. Создайте новый долгосрочный токен.",
        "en": "Kommo did not accept this token. Create a new long-lived token.",
    },
    "bad_code": {
        "uz": "Kod notöğri yoki eskirgan (20 daqiqa). Yangi kod oling.",
        "ru": "Код неверный или устарел (20 минут). Получите новый код.",
        "en": "The code is wrong or expired (20 minutes). Get a new code.",
    },
    "other_account": {
        "uz": "Token boşqa amoCRM hisobiga tegişli.",
        "ru": "Токен принадлежит другому аккаунту amoCRM.",
        "en": "The token belongs to another Kommo account.",
    },
    "admin_only": {
        "uz": "Kalitlarni faqat amoCRM administratori kirita oladi.",
        "ru": "Ключи может ввести только администратор amoCRM.",
        "en": "Only a Kommo administrator can enter the keys.",
    },
    "token_or_code": {
        "uz": "Integratsiya ID, maxfiy kalit va token (yoki kod) maydonlarini töldiring.",
        "ru": "Заполните ID интеграции, секретный ключ и токен (или код).",
        "en": "Fill in the integration ID, secret key and token (or code).",
    },
    "amo_unavailable": {
        "uz": "amoCRM javob bermadi. Bir neça daqiqadan söng qayta urinib köring.",
        "ru": "amoCRM не ответил. Попробуйте через несколько минут.",
        "en": "Kommo did not answer. Please try again in a few minutes.",
    },
    "not_ready": {
        "uz": "Server endigina işga tuşmoqda. Bir daqiqadan söng qayta urinib köring.",
        "ru": "Сервер только запускается. Попробуйте через минуту.",
        "en": "The server is just starting. Please try again in a minute.",
    },
}


class Refusal(Exception):
    """A refused connect: answered as `{"detail": code, "message": {uz, ru, en}}`."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def refusal_response(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, Refusal)
    return JSONResponse(
        status_code=exc.status, content={"detail": exc.code, "message": MESSAGES.get(exc.code)}
    )


def _fail(status: int, code: str) -> Refusal:
    log.warning("private_connect_refused", reason=code)
    return Refusal(status, code)


def _shape(secret: str) -> dict[str, object]:
    """What a typed secret looks like, never what it is: amoCRM's are 64 letters and digits, so
    a short one or one with other characters was not copied from the integration (a saved
    password a browser filled in, a cut-off copy)."""
    return {
        "secret_len": len(secret),
        "secret_plain": secret.isascii() and secret.isalnum(),
        # 8 hex characters of its SHA-256: tells two tries apart (same key pasted again or not)
        # without revealing anything usable.
        "secret_fp": hashlib.sha256(secret.encode()).hexdigest()[:8],
    }


def _token_owner(token: str) -> tuple[str | None, int | None, int | None]:
    """(integration id, account id, user id) a long-lived token names, read without its
    signature: amoCRM itself checks the token when it is used right after. amoCRM's access
    tokens carry the integration id in `aud`, the user in `sub` and the account in
    `account_id`."""
    claims = unverified_claims(token) or {}
    aud = claims.get("aud")
    sub = claims.get("sub")
    account = claims.get("account_id")
    return (
        aud if isinstance(aud, str) else None,
        int(sub) if isinstance(sub, str) and sub.isdigit() else (sub if _is_int(sub) else None),
        account if _is_int(account) else None,
    )


def token_expiry(token: str, now: datetime) -> datetime:
    """When a long-lived token ends: its own `exp` claim (it is a JWT), read without checking
    the signature (only amoCRM can check it, and does on every call)."""
    try:
        exp = jwt.decode(token, options={"verify_signature": False}).get("exp")
    except jwt.PyJWTError:
        exp = None
    if isinstance(exp, int | float) and not isinstance(exp, bool):
        return datetime.fromtimestamp(exp, tz=UTC)
    return now + UNKNOWN_EXPIRY


def _unverified(token: str) -> tuple[str | None, str | None]:
    """The integration id and issuer host a widget token claims, read WITHOUT checking its
    signature: only to tell the user which mistake they made, never to trust anything."""
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return None, None
    uuid = claims.get("client_uuid")
    return (str(uuid) if isinstance(uuid, str) else None), account_host(
        _issuer_host(claims.get("iss"))
    )


@router.post("/connect")
async def connect(request: Request, body: ConnectIn) -> dict[str, Any]:
    state: Any = request.app.state
    settings: Settings = state.settings
    pool: ClientPool | None = state.clients
    if pool is None:
        raise _fail(503, "not_ready")
    if bool(body.long_lived_token) == bool(body.auth_code):
        raise _fail(422, "token_or_code")
    now = state.clock.now()

    # 1. The widget token proves the keys and names the account, host and user.
    unconfirmed = False
    try:
        claims = decode_disposable_token(
            request.headers.get(DISPOSABLE_TOKEN_HEADER, ""),
            secret=body.client_secret,
            integration_id=body.client_id,
            now=now,
        )
    except AuthError as exc:
        # A wrong id or secret fails the signature; an old widget page fails the expiry. A token
        # from another integration's widget (the account has two with this widget, or the keys
        # were copied from another one) is told apart: its unsigned `client_uuid` names it.
        code = "expired" if exc.code in ("expired", "not_yet_valid") else "bad_keys"
        token_uuid, issuer = _unverified(request.headers.get(DISPOSABLE_TOKEN_HEADER, ""))
        # The signature failed and the token names another id: both keys are another one's.
        # (A valid signature with another id means the typed id alone is wrong: bad_keys.)
        if exc.detail == "InvalidSignatureError" and token_uuid and token_uuid != body.client_id:
            code = "other_integration"
        # The token names the typed id but the signature fails: the secret key alone is wrong
        # (often a saved password a browser put in the field, or a key regenerated since).
        elif exc.detail == "InvalidSignatureError" and token_uuid == body.client_id:
            code = "bad_secret"
        log.warning(
            "private_connect_token_refused",
            cause=exc.code,
            token_present=bool(request.headers.get(DISPOSABLE_TOKEN_HEADER)),
            issuer_domain=(issuer or "").split(".", 1)[-1] or None,
            same_integration=token_uuid == body.client_id if token_uuid else None,
            jwt_error=exc.detail,
            **token_shape(request.headers.get(DISPOSABLE_TOKEN_HEADER, ""), now),
            **(_shape(body.client_secret) if code == "bad_secret" else {}),
        )
        # The pass names this integration but is not signed with the typed key. amoCRM keeps a
        # pass for up to 30 minutes, so after the key is regenerated the widget can still carry
        # one signed with the old key. The long-lived token settles it instead: amoCRM issued it
        # for this integration (`aud`) and checks it on the account below.
        fallback = unverified_claims(request.headers.get(DISPOSABLE_TOKEN_HEADER, "")) or {}
        token_aud, token_user, token_account = (
            _token_owner(body.long_lived_token) if body.long_lived_token else (None, None, None)
        )
        if (
            code != "bad_secret"
            or token_aud != body.client_id
            or not _is_int(fallback.get("account_id"))
            or (token_account is not None and token_account != fallback.get("account_id"))
        ):
            log.warning(
                "private_connect_no_fallback",
                code=code,
                token_given=bool(body.long_lived_token),
                token_names_integration=token_aud == body.client_id if token_aud else None,
                **(
                    {"given_token_claims": token_shape(body.long_lived_token).get("token_claims")}
                    if body.long_lived_token
                    else {}
                ),
            )
            raise _fail(400, code) from None
        claims = {**fallback, "user_id": token_user or fallback.get("user_id")}
        unconfirmed = True
    host = account_host(_issuer_host(claims.get("iss")))
    raw_account, raw_user = claims.get("account_id"), claims.get("user_id")
    if host is None or not isinstance(raw_account, int) or not isinstance(raw_user, int):
        raise _fail(400, "bad_keys")
    if not _is_int(raw_account) or not _is_int(raw_user):
        raise _fail(400, "bad_keys")
    account_id, user_id = raw_account, raw_user
    _within_rate(request, account_id)  # counts toward the account's widget requests

    # 2. Tokens: the long-lived one as is, or the authorization code exchanged.
    app = OAuthApp(body.client_id, body.client_secret, settings.oauth_redirect_url)
    if body.long_lived_token:
        tokens = TokenSet(body.long_lived_token, None, token_expiry(body.long_lived_token, now))
    else:
        assert body.auth_code is not None
        try:
            tokens = await exchange_code(pool.http, app, host, body.auth_code, now)
        except OAuthRejected:
            raise _fail(400, "bad_code") from None
        except OAuthUnavailable:
            raise _fail(502, "amo_unavailable") from None

    client = pool.client_for_token(host, tokens.access_token)
    try:
        account = await client.get("/api/v4/account")
        if not isinstance(account, dict) or account.get("id") != account_id:
            raise _fail(400, "other_account")
        user = await client.get(f"/api/v4/users/{user_id}")
        rights = user.get("rights") if isinstance(user, dict) else None
        if not isinstance(rights, dict) or rights.get("is_admin") is not True:
            raise _fail(403, "admin_only")
        subdomain = str(account["subdomain"]).lower()
    except AmoError as exc:
        if exc.status in (401, 403):  # amoCRM refused the long-lived token
            raise _fail(400, "bad_token") from None
        raise _fail(502, "amo_unavailable") from None
    except (KeyError, TypeError, ValueError):
        raise _fail(502, "amo_unavailable") from None
    finally:
        await client.aclose()

    # 3. The tenant row (new, or the same account switching to its private integration).
    async with state.session_factory() as session:
        await save_install(
            session,
            account_id=account_id,
            subdomain=subdomain,
            host=host,
            tokens=tokens,
            pool=pool,
            now=now,
            private_client_id=body.client_id,
            private_client_secret=body.client_secret,
        )
        await session.commit()
    await pool.drop(account_id)
    log.info(
        "account_installed",
        account_id=account_id,
        connection="private",
        secret_confirmed=not unconfirmed,
    )
    runtime = getattr(state, "runtime", None)
    if runtime is not None:
        await runtime.setup_account(account_id)  # failures are retried by the meta loop
    return {
        "ok": True,
        "account_id": account_id,
        "subdomain": subdomain,
        "expires_at": tokens.expires_at.isoformat() if tokens.refresh_token is None else None,
        # The page still holds amoCRM's old pass: the widget reloads it to get a new one.
        "reload": unconfirmed,
    }
