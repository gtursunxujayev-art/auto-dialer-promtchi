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

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import structlog
from fastapi import APIRouter, HTTPException, Request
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
)

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/widget/api/private")

# A long-lived token without a readable expiry is checked again after this long.
UNKNOWN_EXPIRY = timedelta(days=365)


class ConnectIn(BaseModel):
    client_id: str = Field(min_length=8, max_length=64)
    client_secret: str = Field(min_length=8, max_length=256)
    long_lived_token: str | None = Field(default=None, max_length=4096)
    auth_code: str | None = Field(default=None, max_length=4096)

    @field_validator("client_id", "client_secret", "long_lived_token", "auth_code")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


def _fail(status: int, code: str) -> HTTPException:
    log.warning("private_connect_refused", reason=code)
    return HTTPException(status_code=status, detail=code)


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
        if exc.code == "bad_token" and token_uuid and token_uuid != body.client_id:
            code = "other_integration"
        log.warning(
            "private_connect_token_refused",
            cause=exc.code,
            token_present=bool(request.headers.get(DISPOSABLE_TOKEN_HEADER)),
            issuer_domain=(issuer or "").split(".", 1)[-1] or None,
            same_integration=token_uuid == body.client_id if token_uuid else None,
        )
        raise _fail(400, code) from None
    host = account_host(_issuer_host(claims["iss"]))
    account_id, user_id = claims["account_id"], claims["user_id"]
    if host is None or not _is_int(account_id) or not _is_int(user_id):
        raise _fail(400, "bad_keys")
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
    log.info("account_installed", account_id=account_id, connection="private")
    runtime = getattr(state, "runtime", None)
    if runtime is not None:
        await runtime.setup_account(account_id)  # failures are retried by the meta loop
    return {
        "ok": True,
        "account_id": account_id,
        "subdomain": subdomain,
        "expires_at": tokens.expires_at.isoformat() if tokens.refresh_token is None else None,
    }
