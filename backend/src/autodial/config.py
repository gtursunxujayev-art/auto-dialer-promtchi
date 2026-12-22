import hashlib
import hmac
from functools import lru_cache

from pydantic import Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

OAUTH_CALLBACK_PATH = "/oauth/amocrm/callback"
UNINSTALL_PATH = "/oauth/amocrm/uninstall"

# Hosts such as Railway hand out `postgresql://...` (or `postgres://...`) with no driver named;
# SQLAlchemy would then load a driver this service does not ship, so asyncpg is put in.
_PLAIN_POSTGRES_SCHEMES = ("postgresql://", "postgres://")


def async_database_url(url: str) -> str:
    for scheme in _PLAIN_POSTGRES_SCHEMES:
        if url.startswith(scheme):
            return "postgresql+asyncpg://" + url[len(scheme) :]
    return url


class Settings(BaseSettings):
    """One deployment serves every amoCRM account, connected in one of two ways:

    - public: the amoМаркет integration (AMO_CLIENT_ID / AMO_CLIENT_SECRET, OAuth install);
    - private: an integration the client made in their own account. Its keys are typed into the
      widget and stored per account in the database (encrypted), never in the environment.

    Without the public keys the service runs private connections only; TOKEN_ENCRYPTION_KEY is
    then required.
    """

    model_config = SettingsConfigDict(
        env_file=(".env", ".env.local"), extra="ignore", env_ignore_empty=True
    )

    # The public integration (amoМаркет): its id and secret key. Optional: private only without.
    amo_client_id: str | None = None
    amo_client_secret: SecretStr | None = None
    # The integration that carries the widget archive, when it is not the one above.
    amo_widget_integration_id: str | None = None
    amo_widget_secret_key: SecretStr | None = None
    # Encrypts the stored OAuth tokens and private keys. Without it a key is derived from
    # AMO_CLIENT_SECRET; one of the two must be set.
    token_encryption_key: SecretStr | None = None
    # Older token keys (comma-separated Fernet keys) still accepted for reading: a key can be
    # changed without losing the stored tokens; they are re-encrypted with the current one.
    token_encryption_key_previous: SecretStr | None = None
    # Pins the values derived from a secret (the amoCRM webhook keys, a derived token key), so
    # regenerating AMO_CLIENT_SECRET in amoМаркет does not change them. Set it to the client
    # secret the service was started with (its current value); then a new secret is only
    # AMO_CLIENT_SECRET.
    stable_secret: SecretStr | None = None
    database_url: str
    public_base_url: HttpUrl
    amo_requests_per_second: float = Field(default=6.0, gt=0, le=7)  # amoCRM: 7/s per account

    # Promtchi payments. No secret: billing is off and calling always works.
    payment_base_url: HttpUrl = HttpUrl("https://payment.promtchi.uz")
    payment_widget_slug: str = "auto-dial"
    payment_webhook_secret: SecretStr | None = None
    billing_trial_days: int = Field(default=7, ge=0, le=365)
    catalog_url: HttpUrl = HttpUrl("https://widget.promtchi.uz")
    # Test numbers that may be called outside the calling hours, for trying the widget in the
    # evening: "<amoCRM account id>:<number>,..." (e.g. "30409501:998934866366"). Only a lead whose
    # contact has no other number is let through; every other lead keeps the hours.
    after_hours_test_phones: str = ""

    @property
    def test_phones(self) -> dict[int, frozenset[str]]:
        """Account id -> last 9 digits of its test numbers (see `after_hours_test_phones`)."""
        found: dict[int, set[str]] = {}
        for item in self.after_hours_test_phones.split(","):
            account, _, phone = item.strip().partition(":")
            digits = "".join(ch for ch in phone if ch.isdigit())[-9:]
            if account.strip().isdigit() and len(digits) == 9:
                found.setdefault(int(account), set()).add(digits)
        return {account: frozenset(phones) for account, phones in found.items()}

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, value: str) -> str:
        return async_database_url(value)

    @field_validator("amo_client_id")
    @classmethod
    def _blank_id(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    @model_validator(mode="after")
    def _keys(self) -> "Settings":
        if (self.amo_client_id is None) != (self.amo_client_secret is None):
            raise ValueError("set both AMO_CLIENT_ID and AMO_CLIENT_SECRET, or neither")
        if self.amo_client_secret is None and self.token_encryption_key is None:
            raise ValueError("without AMO_CLIENT_SECRET, TOKEN_ENCRYPTION_KEY is required")
        return self

    @property
    def public_enabled(self) -> bool:
        """The amoМаркет integration is configured (its install and uninstall work)."""
        return self.amo_client_id is not None and self.amo_client_secret is not None

    @property
    def server_secret(self) -> str:
        """Keys derived values that must stay stable: STABLE_SECRET when set, else the public
        secret (as before private connections existed), else the token encryption key."""
        value = self.stable_secret or self.amo_client_secret or self.token_encryption_key
        assert value is not None  # checked in `_keys`
        return value.get_secret_value()

    def _base(self) -> str:
        return str(self.public_base_url).rstrip("/")

    @property
    def oauth_redirect_url(self) -> str:
        """The redirect URI registered in the integration; amoCRM must get it byte for byte."""
        return f"{self._base()}{OAUTH_CALLBACK_PATH}"

    def amo_webhook_key(self, account_id: int) -> str:
        """The secret path segment of an account's amoCRM webhook.

        amoCRM does not sign its webhooks, so only a caller that knows this key can queue leads
        for the account. Derived from the integration's secret: no storage, stable across restarts.
        """
        secret = self.server_secret.encode()
        message = f"autodial-amocrm-webhook:{account_id}".encode()
        return hmac.new(secret, message, hashlib.sha256).hexdigest()[:40]

    def amo_webhook_url(self, account_id: int) -> str:
        return f"{self._base()}/hooks/amocrm/{account_id}/{self.amo_webhook_key(account_id)}"

    @property
    def billing_enabled(self) -> bool:
        return self.payment_webhook_secret is not None

    def secrets(self) -> list[str]:
        values = [
            v
            for v in (
                self.amo_client_secret,
                self.amo_widget_secret_key,
                self.payment_webhook_secret,
                self.token_encryption_key,
                self.token_encryption_key_previous,
                self.stable_secret,
            )
            if v
        ]
        out = [v.get_secret_value() for v in values]
        for listed in (self.token_encryption_key, self.token_encryption_key_previous):
            if listed is not None:  # each key of a comma-separated list on its own too
                out += [k.strip() for k in listed.get_secret_value().split(",") if k.strip()]
        return out


def widget_keys(settings: Settings) -> list[tuple[str, str]]:
    """(secret, integration id) pairs of the public integration a widget token may be signed
    with. Tokens of private integrations are checked against the account's stored keys."""
    keys: list[tuple[str, str]] = []
    if settings.amo_client_id and settings.amo_client_secret is not None:
        keys.append((settings.amo_client_secret.get_secret_value(), settings.amo_client_id))
    if settings.amo_widget_integration_id and settings.amo_widget_secret_key is not None:
        keys.append(
            (settings.amo_widget_secret_key.get_secret_value(), settings.amo_widget_integration_id)
        )
    return keys


@lru_cache
def get_settings() -> Settings:
    return Settings()
