"""A regenerated amoCRM client secret or a new token key must not lose the stored tokens or move
the webhook keys, once STABLE_SECRET / TOKEN_ENCRYPTION_KEY are set."""

from cryptography.fernet import Fernet
from sqlalchemy import select

from autodial.accounts import ClientPool
from autodial.crypto import TokenCipher
from autodial.models import Account
from autodial.runtime import Runtime
from tests.conftest import FixedClock, install, make_settings

OLD = "old-client-secret-0123456789abcdef"
NEW = "new-client-secret-0123456789abcdef"


def test_pinned_secret_keeps_webhook_keys_after_a_regenerated_client_secret() -> None:
    before = make_settings(amo_client_secret=OLD)
    after = make_settings(amo_client_secret=NEW, stable_secret=OLD)
    assert before.amo_webhook_key(555) == after.amo_webhook_key(555)
    assert make_settings(amo_client_secret=NEW).amo_webhook_key(555) != before.amo_webhook_key(555)


def test_tokens_written_before_keep_opening_after_the_change() -> None:
    written = TokenCipher(make_settings(amo_client_secret=OLD)).encrypt("tok")
    # The secret was regenerated, the old one pinned as STABLE_SECRET: still readable.
    assert (
        TokenCipher(make_settings(amo_client_secret=NEW, stable_secret=OLD)).decrypt(written)
        == "tok"
    )
    # A token key set later: the derived key still reads what it wrote.
    key = Fernet.generate_key().decode()
    later = TokenCipher(make_settings(amo_client_secret=OLD, token_encryption_key=key))
    assert later.decrypt(written) == "tok"
    assert later.rotate(written) is not None and later.rotate(later.encrypt("x")) is None
    # Changing the token key again: the previous one listed keeps it readable.
    newer = TokenCipher(
        make_settings(
            amo_client_secret=NEW,
            stable_secret=OLD,
            token_encryption_key=Fernet.generate_key().decode(),
            token_encryption_key_previous=key,
        )
    )
    assert newer.decrypt(later.encrypt("tok2")) == "tok2"
    # No key opens it: None (and logged), never an exception.
    assert TokenCipher(make_settings(amo_client_secret=NEW)).decrypt(written) is None


async def test_start_reencrypts_with_the_current_key(pool: ClientPool, clock: FixedClock) -> None:
    await install(pool, clock)
    key = Fernet.generate_key().decode()
    settings = make_settings(token_encryption_key=key)
    runtime = Runtime(settings, pool.sessions, pool, clock)
    runtime.clients.cipher = TokenCipher(settings)
    assert await runtime.reencrypt_tokens() == 2  # access and refresh token
    assert await runtime.reencrypt_tokens() == 0
    async with pool.sessions() as session:
        row = (await session.scalars(select(Account))).one()
    only_new = Fernet(key.encode())
    assert only_new.decrypt(row.access_token.encode()) == b"token"
