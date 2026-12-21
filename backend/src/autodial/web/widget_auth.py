"""Widget authentication with amoCRM's disposable token (F6 auth).

The amoCRM widget calls `/widget/api/*` with amoCRM's authorized AJAX: the request carries a
disposable JWT signed with the secret key of the integration that carries the widget: the public
one, or the account's private integration (its secret is stored with the account). A token of an
integration this service does not know yet is 401 `not_connected`, which tells the widget to
show the private connection form. Every call is verified here (signature,
expiry, integration, then an installed account with the token's account id and an amoCRM issuer;
a renamed subdomain is followed, see `autodial.rename`); any failure is
401. The account of the token is the only account the call can see. The admin flag comes from amoCRM
(`/api/v4/users/{id}` `rights.is_admin`), cached in memory for 5 minutes per user. Deny by default.

The token and its claims are never logged: only a failure reason code.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any
from urllib.parse import urlsplit

import jwt
import structlog
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select

from autodial.accounts import ClientPool
from autodial.amo.errors import AmoError, NotFound
from autodial.amo.meta import Meta, load_meta
from autodial.amo.oauth import account_host
from autodial.clock import Clock, SystemClock
from autodial.config import Settings, widget_keys
from autodial.models import Account
from autodial.rename import SubdomainTaken, follow_rename
from autodial.web.ratelimit import AccountRate

log = structlog.get_logger(__name__)

DISPOSABLE_TOKEN_HEADER = "X-Auth-Token"
LEEWAY_S = 30
ADMIN_CACHE_TTL = timedelta(minutes=5)
REQUIRED_CLAIMS = ("exp", "account_id", "client_uuid", "iss", "user_id")
ISSUER_DOMAINS = ("amocrm.ru", "amocrm.com", "kommo.com")


class AuthError(Exception):
    """The disposable token is not valid for this account. `code` is safe to log."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        # Which JWT check failed (an exception class name such as InvalidSignatureError): safe
        # to log, tells a wrong secret from a token shape the decoder did not accept.
        self.detail = detail


@dataclass(frozen=True)
class WidgetUser:
    account_id: int
    user_id: int
    is_admin: bool


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _issuer_host(iss: object) -> str | None:
    if not isinstance(iss, str):
        return None
    try:
        return urlsplit(iss).hostname
    except ValueError:
        return None


def decode_disposable_token(
    token: str, *, secret: str, integration_id: str, now: datetime
) -> dict[str, Any]:
    """The token's claims once the signature, required claims, expiry and integration hold,
    else `AuthError`. Needs no account meta: runs before anything is read from amoCRM.

    HMAC (HS256/384/512) only; `exp` and (when present) `nbf` are checked against `now`
    with a 30 s leeway.
    """
    if not token or not secret:
        raise AuthError("missing_token" if not token else "no_secret")
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            secret,
            # amoCRM signs with HS256; the other HMAC sizes are as safe and cost nothing.
            algorithms=["HS256", "HS384", "HS512"],
            options={
                "require": list(REQUIRED_CLAIMS),
                # Checked below against the injected `now`; `aud` is not part of the contract.
                "verify_exp": False,
                "verify_nbf": False,
                "verify_iat": False,
                "verify_aud": False,
                # A number in `sub` or `jti` must not refuse a correctly signed token: neither
                # is used here (PyJWT 2.10+ refuses non-string ones by default).
                "verify_sub": False,
                "verify_jti": False,
            },
        )
    except jwt.PyJWTError as exc:
        raise AuthError("bad_token", type(exc).__name__) from None
    ts = now.timestamp()
    exp = claims["exp"]
    if not _is_number(exp) or ts > exp + LEEWAY_S:
        raise AuthError("expired")
    nbf = claims.get("nbf")
    if nbf is not None and (not _is_number(nbf) or ts < nbf - LEEWAY_S):
        raise AuthError("not_yet_valid")
    if claims["client_uuid"] != integration_id:
        raise AuthError("other_integration")
    return claims


def check_account_claims(claims: dict[str, Any], *, account_id: int) -> tuple[int, str]:
    """(user id, amoCRM host) of decoded claims issued for this account, else `AuthError`.

    The account is the numeric id; the issuer only has to be an amoCRM host. Its subdomain is
    not compared with the stored one: an account can be renamed, and the signed token is how
    the new name is learned (`autodial.rename`).
    """
    if not _is_int(claims["account_id"]) or claims["account_id"] != account_id:
        raise AuthError("other_account")
    host = account_host(_issuer_host(claims["iss"]))
    if host is None or host.split(".", 1)[1] not in ISSUER_DOMAINS:
        raise AuthError("bad_issuer")
    user_id = claims["user_id"]
    if not _is_int(user_id) or user_id <= 0:
        raise AuthError("bad_user")
    return int(user_id), host


def verify_disposable_token(
    token: str, *, secret: str, integration_id: str, account_id: int, now: datetime
) -> int:
    """Return the token's user id, or raise `AuthError` (both steps above)."""
    claims = decode_disposable_token(token, secret=secret, integration_id=integration_id, now=now)
    return check_account_claims(claims, account_id=account_id)[0]


class AdminCache:
    """`is_admin` per (account, user), for `ADMIN_CACHE_TTL`. Only successful reads are stored."""

    def __init__(self) -> None:
        self._entries: dict[tuple[int, int], tuple[bool, datetime]] = {}

    def get(self, account_id: int, user_id: int, now: datetime) -> bool | None:
        entry = self._entries.get((account_id, user_id))
        if entry is None or now - entry[1] >= ADMIN_CACHE_TTL:
            return None
        return entry[0]

    def put(self, account_id: int, user_id: int, is_admin: bool, now: datetime) -> None:
        self._entries[(account_id, user_id)] = (is_admin, now)


def _deny(code: str) -> HTTPException:
    log.warning("widget_auth_denied", reason=code)
    # Only "not_connected" is told to the widget (it then offers the private connection form).
    detail = "not_connected" if code == "not_connected" else "unauthorized"
    return HTTPException(status_code=401, detail=detail)


def unverified_claims(token: str) -> dict[str, Any] | None:
    """The claims of a token before its signature is checked: only to find which stored secret
    to check it with. Nothing read here is trusted until `decode_disposable_token` passes."""
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return None
    return claims if isinstance(claims, dict) else None


async def private_key(state: Any, token: str) -> tuple[str, str] | None:
    """(secret, integration id) of the private integration the token names, when the account it
    names is connected through exactly that integration."""
    claims = unverified_claims(token)
    sessions = getattr(state, "session_factory", None)
    clients: ClientPool | None = getattr(state, "clients", None)
    if claims is None or sessions is None or clients is None:
        return None
    account_id, client_uuid = claims.get("account_id"), claims.get("client_uuid")
    if not _is_int(account_id) or not isinstance(client_uuid, str) or not client_uuid:
        return None
    try:
        async with sessions() as session:
            row = await session.scalar(
                select(Account).where(
                    Account.id == account_id,
                    Account.connection == "private",
                    Account.private_client_id == client_uuid,
                )
            )
    except Exception as exc:
        log.warning("widget_private_key_unavailable", error=type(exc).__name__)
        return None
    secret = clients.cipher.decrypt(row.private_client_secret) if row is not None else None
    return (secret, client_uuid) if secret else None


def app_clock(state: Any) -> Clock:
    clock: Clock | None = getattr(state, "clock", None)
    return clock or SystemClock()


async def account_meta(state: Any, account_id: int) -> Meta | None:
    """The stored meta of an installed account, or None."""
    sessions = getattr(state, "session_factory", None)
    if sessions is None:
        return None
    try:
        async with sessions() as session:
            return await load_meta(session, account_id)
    except Exception as exc:
        log.warning("widget_meta_unavailable", error=type(exc).__name__)
        return None


async def _read_is_admin(state: Any, account_id: int, user_id: int) -> bool:
    """Cached `rights.is_admin`. An unknown user (404/204) is 401; any other failure is False
    for this request only."""
    cache: AdminCache = state.widget_admin_cache
    now = app_clock(state).now()
    cached = cache.get(account_id, user_id, now)
    if cached is not None:
        return cached
    clients: ClientPool | None = getattr(state, "clients", None)
    if clients is None:
        log.warning("widget_admin_read_failed", error="no_client")
        return False
    try:
        client = await clients.get(account_id)
        body = await client.get(f"/api/v4/users/{user_id}")
        if body is None:
            raise _deny("unknown_user")
        rights = body.get("rights") if isinstance(body, dict) else None
        if not isinstance(rights, dict):
            raise ValueError("user without rights")
    except NotFound:
        raise _deny("unknown_user") from None
    except (AmoError, ValueError) as exc:
        log.warning("widget_admin_read_failed", error=type(exc).__name__)
        return False
    is_admin = rights.get("is_admin") is True
    cache.put(account_id, user_id, is_admin, now)
    return is_admin


async def _follow_rename(state: Any, account_id: int, host: str) -> None:
    """Store the host of a signed token when the account was renamed in amoCRM. A subdomain
    another installed account holds is 401; a storage failure never fails the call (the next
    call, or the meta refresh, tries again)."""
    sessions = getattr(state, "session_factory", None)
    if sessions is None:
        return
    try:
        async with sessions() as session:
            if await follow_rename(session, account_id, host):
                await session.commit()
    except SubdomainTaken:
        raise _deny("other_subdomain") from None
    except Exception as exc:
        log.warning("widget_rename_failed", error=type(exc).__name__)


async def current_user(request: Request) -> WidgetUser:
    """The verified amoCRM user of this call; 401 on any failure."""
    state = request.app.state
    token = request.headers.get(DISPOSABLE_TOKEN_HEADER)
    if not token:
        raise _deny("missing_token")
    settings: Settings = state.settings
    # The signature first: a bad token never makes the service read the meta (M4). The token may
    # come from the main integration or from a separate widget integration (`widget_keys`).
    claims: dict[str, Any] | None = None
    failure: AuthError | None = None
    keys = widget_keys(settings)
    public_ids = {integration_id for _, integration_id in keys}
    named = unverified_claims(token) or {}
    private: tuple[str, str] | None = None
    if named.get("client_uuid") not in public_ids:
        private = await private_key(state, token)
        if private is None:
            raise _deny("not_connected" if named.get("client_uuid") else "bad_token")
        keys = [private]
    for secret, integration_id in keys:
        try:
            claims = decode_disposable_token(
                token, secret=secret, integration_id=integration_id, now=app_clock(state).now()
            )
            break
        except AuthError as exc:
            failure = failure or exc
    if claims is None:
        if (
            private is not None
            and failure is not None
            and failure.detail == "InvalidSignatureError"
        ):
            # The saved secret key does not sign this pass: a pass amoCRM made before the key
            # was regenerated, or a key saved from another integration. The widget offers the
            # keys form again (and says why), never a bare error.
            log.warning(
                "widget_private_signature_failed",
                account_id=named.get("account_id"),
                **token_shape(token, app_clock(state).now()),
            )
            raise _deny("not_connected") from None
        raise _deny(failure.code if failure else "bad_signature") from None
    account_id = claims["account_id"]
    if not _is_int(account_id) or account_id <= 0:
        raise _deny("bad_account")
    # Counted right after the signature, before any lookup: a replayed token over the limit
    # costs no database or amoCRM work.
    _within_rate(request, account_id)
    meta = await account_meta(state, account_id)
    if meta is None:
        raise _deny("not_installed")
    try:
        user_id, host = check_account_claims(claims, account_id=meta.account_id)
    except AuthError as exc:
        raise _deny(exc.code) from None
    await _follow_rename(state, account_id, host)
    return WidgetUser(account_id, user_id, await _read_is_admin(state, account_id, user_id))


def _within_rate(request: Request, account_id: int) -> None:
    """429 once this account went over its widget requests for this minute (`ratelimit`)."""
    app_state = request.app.state
    rate: AccountRate | None = getattr(app_state, "widget_rate", None)
    if rate is None:
        rate = app_state.widget_rate = AccountRate()
    wait = rate.allow(account_id, app_clock(app_state).now())
    if wait is not None:
        log.warning("widget_rate_limited", account_id=account_id)
        raise HTTPException(
            status_code=429, detail="too_many_requests", headers={"Retry-After": str(wait)}
        )


async def require_admin(user: Annotated[WidgetUser, Depends(current_user)]) -> WidgetUser:
    """An amoCRM admin; 403 for other verified users."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="admin only")
    return user


CurrentUser = Annotated[WidgetUser, Depends(current_user)]
AdminUser = Annotated[WidgetUser, Depends(require_admin)]


def token_shape(token: str, now: datetime | None = None) -> dict[str, Any]:
    """What a refused widget token looks like, never its values: the header's algorithm and each
    claim's name with its type. Safe to log; tells a token shape we do not accept from a wrong
    key."""
    try:
        header = jwt.get_unverified_header(token)
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return {"token_readable": False}
    shape: dict[str, Any] = {
        "token_alg": str(header.get("alg"))[:16],
        "token_claims": ",".join(f"{k}:{type(v).__name__}" for k, v in sorted(claims.items()))[
            :400
        ],
    }
    # How old the pass is: amoCRM keeps one for up to 30 minutes, so a pass made before the
    # secret key was regenerated is still signed with the old key (numbers only, no values).
    iat, exp = claims.get("iat"), claims.get("exp")
    if now is not None and isinstance(iat, int | float) and _is_number(iat):
        shape["token_age_s"] = int(now.timestamp() - iat)
    if now is not None and isinstance(exp, int | float) and _is_number(exp):
        shape["token_left_s"] = int(exp - now.timestamp())
    return shape
