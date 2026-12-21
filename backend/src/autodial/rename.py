"""An amoCRM account can change its subdomain (acme.amocrm.ru -> newname.amocrm.ru).

The account is keyed by amoCRM's numeric account id everywhere, so nothing is lost, but the API
host and the subdomain we keep (API calls, token refresh, the payment link) must follow the new
name. They are learned from sources that already prove the account: the issuer of a signed widget
token, the subdomain amoCRM puts in a webhook that came with the account's key, and the account
meta read from amoCRM.
"""

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autodial.amo.oauth import account_host
from autodial.models import Account

log = structlog.get_logger(__name__)


def host_for_subdomain(stored_host: str, subdomain: str) -> str | None:
    """`stored_host` with its subdomain replaced (the domain zone stays), or None if not valid."""
    zone = stored_host.split(".", 1)[1] if "." in stored_host else "amocrm.ru"
    return account_host(f"{subdomain.strip().lower()}.{zone}")


class SubdomainTaken(Exception):
    """Another installed account still holds the new subdomain: nothing is changed."""


async def follow_rename(session: AsyncSession, account_id: int, host: str | None) -> bool:
    """Store `host` (and its subdomain) for an installed account when it changed.

    True when the row was updated; the caller commits. An invalid host changes nothing. A
    subdomain another installed account holds raises `SubdomainTaken` (deny by default: a name
    is reused only after its old owner renamed, which that owner's own calls will tell).
    """
    host = account_host(host)
    if host is None:
        return False
    account = await session.get(Account, account_id)
    if account is None or not account.active:
        return False
    subdomain = host.split(".", 1)[0]
    if account.subdomain == subdomain:
        # Same name (maybe seen through another amoCRM domain): the stored host stays.
        return False
    taken = await session.scalar(
        select(Account.id).where(
            Account.subdomain == subdomain, Account.active.is_(True), Account.id != account_id
        )
    )
    if taken is not None:
        log.warning("rename_subdomain_taken", account_id=account_id, other_account_id=taken)
        raise SubdomainTaken(subdomain)
    account.host = host
    account.subdomain = subdomain
    # The payment service hears the new name (it keys the tenant by the account id too).
    account.tenant_registered_at = None
    if account.token_status == "reconnect" and account.refresh_token:
        # The refresh may have failed only because it went to the old host: try the new one.
        account.token_status = "ok"
        account.refresh_failed_at = None
    # Ids only: a subdomain is the client's name.
    log.info("account_renamed", account_id=account_id)
    return True


async def follow_subdomain(session: AsyncSession, account_id: int, subdomain: str | None) -> bool:
    """`follow_rename` for a bare subdomain (an amoCRM webhook's `account[subdomain]`): the
    domain zone of the stored host stays."""
    if not subdomain:
        return False
    account = await session.get(Account, account_id)
    if account is None:
        return False
    return await follow_rename(session, account_id, host_for_subdomain(account.host, subdomain))
