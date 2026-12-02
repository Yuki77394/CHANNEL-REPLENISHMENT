"""Bulk OLD/NEW pair parser.

Users paste any number of replacement pairs in ONE message using the format:

    OLD: https://oldsite1.com/register?code=111
    NEW: https://newsite1.com/register?code=222

    OLD: https://oldsite2.com/register?code=333
    NEW: https://newsite2.com/register?code=444

The parser is intentionally strict but forgiving about blank lines and
separator-only lines. Every problem is reported as a structured issue so the
UI can explain exactly what went wrong, and valid pairs are never lost when
other lines are malformed.

This module is dependency-free and fully unit testable.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from app.utils.helpers import excerpt as _excerpt

# "OLD:" / "NEW:" (case-insensitive, optional space before the colon,
# ASCII or fullwidth colon are both accepted).
_OLD_NEW_RE = re.compile(r"^\s*(old|new)\s*[:：]\s*(.*)$", re.IGNORECASE)

# Lines made purely of spaces / common separators are ignored silently.
_SEPARATOR_RE = re.compile(r"^[\s\-=─—–—_*,•|.~#]+$")


@dataclass
class Pair:
    """One replacement pair. User-entered values are stored verbatim
    (only surrounding whitespace is stripped, which is paste noise)."""

    old: str
    new: str

    @property
    def key(self) -> str:
        """Canonical identity used for duplicate detection and matching."""
        return self.old.casefold()

    def to_dict(self) -> Dict[str, str]:
        return {"old": self.old, "new": self.new}

    @staticmethod
    def from_dict(data: Dict[str, str]) -> "Pair":
        return Pair(old=str(data.get("old", "")), new=str(data.get("new", "")))


@dataclass
class ParseIssue:
    """A structured parse/validation problem."""

    code: str            # machine-readable reason, rendered by app.ui.text
    detail: str = ""     # verbatim excerpt / context (user data, never restyled)
    ref: Optional[int] = None  # index of the conflicting existing pair, if any


@dataclass
class ParseReport:
    """Result of parsing one bulk-entry message."""

    pairs: List[Pair] = field(default_factory=list)   # merged list (existing + new)
    added_count: int = 0                              # how many pairs were added by this message
    errors: List[ParseIssue] = field(default_factory=list)
    warnings: List[ParseIssue] = field(default_factory=list)


def _find_duplicate(pairs: Sequence[Pair], key: str) -> Optional[int]:
    for index, pair in enumerate(pairs):
        if pair.key == key:
            return index
    return None


def parse_pairs_message(
    text: str,
    *,
    existing_pairs: Optional[List[Pair]] = None,
    max_pairs_per_message: int = 50,
    max_total_pairs: int = 100,
    max_value_length: int = 512,
) -> ParseReport:
    """Parse a bulk-entry message into replacement pairs.

    Behaviour guarantees:
    - All valid pairs in the message are detected, regardless of count.
    - Invalid pairs never silently disappear: they produce ParseIssues.
    - Duplicate OLD values are rejected (case-insensitive) and reported,
      referencing the conflicting pair.
    - User-entered values are preserved exactly (no case or URL changes).
    """
    existing_pairs = list(existing_pairs or [])
    pairs = list(existing_pairs)
    errors: List[ParseIssue] = []
    warnings: List[ParseIssue] = []
    added = 0
    completed = 0          # syntactically complete pairs found in this message
    per_message_added = 0
    current_old: Optional[str] = None

    for line_no, raw_line in enumerate((text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line or _SEPARATOR_RE.match(line):
            continue

        match = _OLD_NEW_RE.match(line)
        if not match:
            errors.append(ParseIssue("unexpected_line", detail=_excerpt(line)))
            continue

        kind = match.group(1).lower()
        value = (match.group(2) or "").strip()

        if kind == "old":
            if current_old is not None:
                # A second OLD arrived before NEW completed the previous pair.
                errors.append(ParseIssue("missing_new", detail=_excerpt(current_old)))
            if not value:
                errors.append(ParseIssue("empty_old", detail=f"line {line_no}"))
                current_old = None
                continue
            if len(value) > max_value_length:
                errors.append(ParseIssue("value_too_long", detail=_excerpt(value)))
                current_old = None
                continue
            current_old = value

        else:  # kind == "new"
            if current_old is None:
                errors.append(ParseIssue("orphan_new", detail=_excerpt(line)))
                continue
            if not value:
                errors.append(ParseIssue("empty_new", detail=_excerpt(current_old)))
                current_old = None
                continue
            if len(value) > max_value_length:
                errors.append(ParseIssue("value_too_long", detail=_excerpt(value)))
                current_old = None
                continue

            completed += 1
            pair = Pair(old=current_old, new=value)
            current_old = None

            if pair.key == pair.new.casefold():
                warnings.append(ParseIssue("identical_values", detail=_excerpt(pair.old)))

            if per_message_added >= max_pairs_per_message:
                errors.append(ParseIssue("message_pair_limit", detail=str(max_pairs_per_message)))
                continue

            if len(pairs) >= max_total_pairs:
                errors.append(ParseIssue("pair_limit", detail=str(max_total_pairs)))
                continue

            dup_index = _find_duplicate(pairs, pair.key)
            if dup_index is not None:
                errors.append(
                    ParseIssue(
                        "duplicate_old",
                        detail=_excerpt(pair.old),
                        ref=dup_index,
                    )
                )
                continue

            pairs.append(pair)
            added += 1
            per_message_added += 1

    if current_old is not None:
        errors.append(ParseIssue("missing_new", detail=_excerpt(current_old)))

    return ParseReport(
        pairs=pairs,
        added_count=added,
        errors=errors,
        warnings=warnings,
    )
