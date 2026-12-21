"""structlog JSON logs; known secrets are masked in every event."""

import logging
import re
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

_HOOK_KEY = re.compile(r"(/hooks/amocrm/\d+/)[^/?\s\"]+")
# amoCRM's redirect brings the authorization code in the query: never written to the log.
_QUERY_SECRET = re.compile(
    r"([?&](?:code|access_token|refresh_token|client_secret|token)=)[^&\s\"]*"
)


def _hide(value: str) -> str:
    return _QUERY_SECRET.sub(r"\1***", _HOOK_KEY.sub(r"\1***", value))


def _masker(secrets: list[str]) -> Any:
    needles = [s for s in secrets if s and len(s) >= 6]

    def mask(_: Any, __: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
        for key, value in list(event.items()):
            if isinstance(value, str):
                for needle in needles:
                    value = value.replace(needle, "***")
                event[key] = value
        return event

    return mask


class _HideHookKey(logging.Filter):
    """uvicorn's access line names the request path; the amoCRM webhook path carries the
    account's secret key (`/hooks/amocrm/<account>/<key>`), so the key is replaced by `***`."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_hide(a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.msg, str):
            record.msg = _hide(record.msg)
        return True


def configure_logging(level: str = "INFO", secrets: list[str] | None = None) -> None:
    logging.basicConfig(stream=sys.stdout, level=level, format="%(message)s", force=True)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _masker(secrets or []),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
    # uvicorn sets up its access logger before this runs; the filter sits on the logger itself.
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _HideHookKey) for f in access.filters):
        access.addFilter(_HideHookKey())
