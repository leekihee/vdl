"""사람이 쓰는 크기/시간 표기를 숫자로 바꾼다."""

from __future__ import annotations

import re

from .errors import ConfigError

_RATE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmg]?)(?:b|b/s|bps)?$", re.IGNORECASE)
_RATE_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}
_CLOCK_RE = re.compile(r"^(?:(\d+):)?(\d+):(\d{2})$")
_SPAN_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?$", re.IGNORECASE)


def parse_rate(raw: str) -> float:
    """'2M', '500K', '1.5M' 을 초당 바이트로 바꾼다."""
    match = _RATE_RE.match(raw.strip())
    if not match:
        raise ConfigError(
            f"속도를 해석할 수 없습니다: {raw!r}", hint="2M, 500K 처럼 쓰세요 (초당)."
        )
    return float(match[1]) * _RATE_UNITS[match[2].lower()]


def parse_span(raw: str) -> float:
    """'30m', '1h20m', '90', '01:30:00' 을 초로 바꾼다."""
    text = raw.strip()
    clock = _CLOCK_RE.match(text)
    span = _SPAN_RE.match(text) if text else None
    if clock:
        hours, minutes, seconds = clock.groups()
    elif span:
        hours, minutes, seconds = span.groups()
    else:
        raise ConfigError(
            f"시간을 해석할 수 없습니다: {raw!r}",
            hint="30m, 1h20m, 90(초), 01:30:00 처럼 쓰세요.",
        )
    total = int(hours or 0) * 3600 + int(minutes or 0) * 60 + int(seconds or 0)
    if total <= 0:
        raise ConfigError("시간은 0보다 커야 합니다.")
    return float(total)
