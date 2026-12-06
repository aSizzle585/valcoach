"""Log hygiene: API keys must never reach a log file, an exception message or a JSON row."""

from __future__ import annotations

import logging
import re

# OpenAI (sk-..., sk-proj-...), Anthropic (sk-ant-...), plus any long token after "Bearer ".
_KEY_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9._\-]{16,})")
REDACTED = "[redacted-key]"


def redact(text: str) -> str:
    return _KEY_RE.sub(REDACTED, text)


class RedactFilter(logging.Filter):
    """Scrubs key-shaped strings from a log record's message and arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        return True


def install(logger_name: str = "valcoach") -> None:
    log = logging.getLogger(logger_name)
    if not any(isinstance(f, RedactFilter) for f in log.filters):
        log.addFilter(RedactFilter())
