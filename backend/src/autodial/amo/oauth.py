"""amoCRM OAuth 2.0: the code exchange on install and the token refresh.

Both POST JSON to `https://<account host>/oauth2/access_token`. The host comes from the
`referer` amoCRM puts on the redirect (or the issuer of a widget token); it is checked against
amoCRM's domains first, because the request carries the integration's secret key.

The integration is the public one (`public_app`) or an account's own private integration
(`OAuthApp` built from the keys stored for that account).
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx

from autodial.config import Settings

# acme.amocrm.ru, acme.amocrm.com, acme.kommo.com
_HOST = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}\.(amocrm\.ru|amocrm\.com|kommo\.com)$")
TIMEOUT_S = 20.0


class OAuthRejected(Exception):
    """amoCRM refused the code or refresh token (4xx): the account must install again."""


class OAuthUnavailable(Exception):
    """amoCRM could not be reached or answered 5xx: try again later."""


@dataclass(frozen=True)
class OAuthApp:
    """An amoCRM integration: its id, secret key and registered redirect URI."""

    client_id: str
    client_secret: str
    redirect_uri: str


def public_app(settings: Settings) -> OAuthApp | None:
    if settings.amo_client_id is None or settings.amo_client_secret is None:
        return None
    return OAuthApp(
        settings.amo_client_id,
        settings.amo_client_secret.get_secret_value(),
        settings.oauth_redirect_url,
    )


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str | None
    expires_at: datetime


def account_host(referer: str | None) -> str | None:
    """The amoCRM host of a `referer` value (`acme.amocrm.ru` or a URL), or None."""
    if not referer:
        return None
    value = referer.strip().lower()
    for prefix in ("https://", "http://"):
        if value.startswith(prefix):
            value = value[len(prefix) :]
    value = value.split("/", 1)[0]
    return value if _HOST.fullmatch(value) else None


async def _token_request(
    http: httpx.AsyncClient, host: str, body: dict[str, Any], now: datetime
) -> TokenSet:
    if account_host(host) != host:
        raise OAuthRejected("not an amoCRM host")
    try:
        response = await http.post(
            f"https://{host}/oauth2/access_token", json=body, timeout=TIMEOUT_S
        )
    except httpx.HTTPError as exc:
        raise OAuthUnavailable(type(exc).__name__) from exc
    if response.status_code >= 500:
        raise OAuthUnavailable(f"HTTP {response.status_code}")
    if response.status_code != 200:
        raise OAuthRejected(f"HTTP {response.status_code}")
    try:
        data = response.json()
        access = str(data["access_token"])
        expires_in = int(data.get("expires_in") or 86400)
    except (ValueError, KeyError, TypeError) as exc:
        raise OAuthUnavailable("bad token response") from exc
    refresh = data.get("refresh_token")
    return TokenSet(
        access_token=access,
        refresh_token=str(refresh) if refresh else None,
        expires_at=now + timedelta(seconds=expires_in),
    )


async def exchange_code(
    http: httpx.AsyncClient, app: OAuthApp, host: str, code: str, now: datetime
) -> TokenSet:
    return await _token_request(
        http,
        host,
        {
            "client_id": app.client_id,
            "client_secret": app.client_secret,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": app.redirect_uri,
        },
        now,
    )


async def refresh_tokens(
    http: httpx.AsyncClient, app: OAuthApp, host: str, refresh_token: str, now: datetime
) -> TokenSet:
    return await _token_request(
        http,
        host,
        {
            "client_id": app.client_id,
            "client_secret": app.client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "redirect_uri": app.redirect_uri,
        },
        now,
    )
