"""A light per-account limit on widget requests (same as duplicate control, security test
2026-12-17).

Each account may make `WIDGET_REQUESTS_PER_MINUTE` signed widget requests per clock minute,
across all of its users; more are answered 429 until the next minute. The limit is far above
what people in the widget do (a page load is a handful of requests), so only a script hammering
the service meets it, and one account can't slow the service down for the others. Counts live in
memory: a restart starts them again.
"""

from datetime import datetime

WIDGET_REQUESTS_PER_MINUTE = 1200


class AccountRate:
    def __init__(self, per_minute: int = WIDGET_REQUESTS_PER_MINUTE) -> None:
        self.per_minute = per_minute
        self._counts: dict[int, tuple[int, int]] = {}  # account id -> (minute, requests in it)

    def allow(self, account_id: int, now: datetime) -> int | None:
        """None when the request may go on, else the seconds until the next minute."""
        minute = int(now.timestamp() // 60)
        seen, count = self._counts.get(account_id, (minute, 0))
        count = count + 1 if seen == minute else 1
        self._counts[account_id] = (minute, count)
        if count <= self.per_minute:
            return None
        return max(1, 60 - int(now.timestamp()) % 60)
