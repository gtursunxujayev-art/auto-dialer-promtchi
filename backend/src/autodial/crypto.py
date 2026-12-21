"""Encryption of stored OAuth tokens (Fernet: AES-128-CBC + HMAC-SHA256).

The current key encrypts; older keys still decrypt, so a key change (TOKEN_ENCRYPTION_KEY set
later, a regenerated AMO_CLIENT_SECRET with STABLE_SECRET pinned) loses no stored token: on start
the runtime re-encrypts what an older key wrote (`rotate`). A value no key opens is logged, never
silently treated as missing.
"""

import base64
import hashlib

import structlog
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from autodial.config import Settings

log = structlog.get_logger(__name__)


def _derived(secret: str) -> bytes:
    digest = hashlib.sha256(b"autodial-token-key:" + secret.encode()).digest()
    return base64.urlsafe_b64encode(digest)


class TokenCipher:
    def __init__(self, settings: Settings) -> None:
        keys: list[bytes] = []
        if settings.token_encryption_key is not None:
            keys.append(settings.token_encryption_key.get_secret_value().encode())
        keys.append(_derived(settings.server_secret))
        if settings.amo_client_secret is not None:
            # The key used before STABLE_SECRET or TOKEN_ENCRYPTION_KEY was set.
            keys.append(_derived(settings.amo_client_secret.get_secret_value()))
        if settings.token_encryption_key_previous is not None:
            raw = settings.token_encryption_key_previous.get_secret_value()
            keys.extend(k.strip().encode() for k in raw.split(",") if k.strip())
        unique = list(dict.fromkeys(keys))
        self._primary = Fernet(unique[0])
        self._fernet = MultiFernet([Fernet(k) for k in unique])

    def encrypt(self, value: str) -> str:
        return self._primary.encrypt(value.encode()).decode()

    def decrypt(self, value: str | None) -> str | None:
        """The plain value, or None when it is missing or no known key opens it (logged)."""
        if not value:
            return None
        try:
            return self._fernet.decrypt(value.encode()).decode()
        except InvalidToken:
            log.error("token_key_mismatch", hint="a stored token was written with an unknown key")
            return None

    def rotate(self, value: str | None) -> str | None:
        """`value` re-encrypted with the current key when an older key wrote it; None when it is
        already current, missing, or unreadable."""
        if not value:
            return None
        try:
            self._primary.decrypt(value.encode())
            return None
        except InvalidToken:
            pass
        try:
            return self._fernet.rotate(value.encode()).decode()
        except InvalidToken:
            return None
