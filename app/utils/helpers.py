"""Pure helper functions (no framework imports - fully unit-testable)."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Iterator, List, Sequence, Tuple

_PHONE_RE = re.compile(r"^\+?[1-9]\d{7,14}$")
_CHANNEL_ID_RE = re.compile(r"^-100\d{9,18}$")
_GROUP_ID_RE = re.compile(r"^-\d{7,18}$")
_USERNAME_RE = re.compile(r"^@[A-Za-z0-9_]{4,64}$")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_utc_aware(dt) -> datetime:
    """Coerce a datetime to UTC-aware, handling legacy naive timestamps.

    All timestamps written by this bot are UTC (see ``utcnow``). The motor
    client is configured with ``tz_aware=True`` so reads come back aware, but
    documents written before that change - or by any tool that wrote naive
    datetimes - come back naive. Mixing a naive ``started`` with an aware
    ``utcnow()`` raises ``TypeError: can't subtract offset-naive and
    offset-aware datetimes`` (the Heroku error in jobs/manager._precheck).

    This helper is the single, safe coercion point: a naive datetime is
    assumed to already be UTC (which is what we store) and stamped with
    ``timezone.utc``; an aware datetime is normalized to UTC so that
    non-UTC tz-aware values (which should never occur here, but could come
    from a future import path) still subtract correctly. ``None`` is returned
    as ``None`` so callers can use the same guard for "no timestamp stored".

    We attach tzinfo rather than ``astimezone`` for the naive case so the
    wall-clock value is preserved exactly: a legacy naive UTC of
    ``2026-01-01 00:00:00`` becomes ``2026-01-01 00:00:00+00:00``, not a
    shifted instant. The meaning of existing timestamps is therefore
    preserved, only the timezone awareness is added.
    """
    if dt is None:
        return None
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    # A datetime subclass or compatible with the same API (motor never
    # returns these, but be defensive): best-effort coercion via timestamp.
    try:
        return datetime.fromtimestamp(float(dt), tz=timezone.utc)
    except (TypeError, ValueError):
        return dt


def mask_phone(phone: str) -> str:
    """Mask a phone number for display, e.g. +919876543210 -> +91••••••3210.

    Digits are never transformed into decorative fonts (user data policy).
    """
    value = (phone or "").strip()
    if not value:
        return ""
    if not value.startswith("+"):
        value = "+" + value
    if len(value) <= 6:
        return "•" * len(value)
    return value[:3] + "•" * (len(value) - 7) + value[-4:]


def is_valid_phone(raw: str) -> bool:
    return bool(_PHONE_RE.match((raw or "").strip()))


def normalize_phone(raw: str) -> str:
    value = (raw or "").strip()
    return value if value.startswith("+") else "+" + value


def is_valid_channel_input(raw: str) -> bool:
    value = (raw or "").strip()
    return bool(
        _CHANNEL_ID_RE.match(value) or _GROUP_ID_RE.match(value) or _USERNAME_RE.match(value)
    )


def parse_callback(data: str) -> Tuple[str, List[str]]:
    """Split a callback payload into (name, args).

    Example: "pef:3:old" -> ("pef", ["3", "old"])
    """
    parts = (data or "").split(":")
    return (parts[0], parts[1:]) if parts else ("", [])


def clamp(text: str, limit: int) -> str:
    """Truncate a string for display without touching its meaning."""
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def excerpt(value: str, limit: int = 60) -> str:
    return clamp((value or "").strip(), limit)


def chunks(items: Sequence, size: int) -> Iterator[Sequence]:
    """Yield fixed-size chunks of a sequence."""
    for start in range(0, len(items), max(1, size)):
        yield items[start : start + max(1, size)]


def progress_bar(current: int, total: int, width: int = 10) -> str:
    """Render a clean monochrome progress bar: [█████─────] 50%"""
    if total <= 0:
        return "[" + "─" * width + "] 0%"
    ratio = max(0.0, min(1.0, current / total))
    filled = int(round(width * ratio))
    percent = int(round(ratio * 100))
    return "[" + "█" * filled + "─" * (width - filled) + f"] {percent}%"


def fmt_count(value: int) -> str:
    """Format a counter. Kept deliberately plain: numbers are data, not style."""
    return str(int(value))
