"""Entity-safe text replacement for Telegram messages.

Telegram message entities (bold, italic, links, custom emoji, ...) use
offsets and lengths measured in UTF-16 code units, not Python character
indices. Astral characters (many emoji) consume TWO UTF-16 code units, so
naive character math corrupts formatting.

Strategy
--------
1. Find all non-overlapping match spans of the OLD values in the original
   text (deterministic: longest match wins at the same position, then pair
   order).
2. Premium emoji protection (default ON): any match that partially overlaps
   or completely covers a MessageEntityCustomEmoji range is skipped before
   the text is rebuilt (see app.engine.emoji_protection). Each match is
   decided independently, so one unsafe match never cancels safe ones.
3. Build the new text in a single pass over the ORIGINAL text only. This
   makes replacement cascades impossible: a NEW value is never re-processed
   by another pair.
4. Build an index mapping from old character positions to new character
   positions, then remap every entity through:
       old py index -> new py index -> new UTF-16 offset/length.
   Entities fully collapsed inside a replaced span are dropped; entities
   spanning a replacement are stretched/shrunk around it, preserving
   formatting as accurately as Telegram allows. Custom emoji entities are
   audited after the rebuild: document_id and decorated text must survive
   unchanged or the whole message is abandoned (fail safe).
5. Hidden hyperlink destinations (MessageEntityTextUrl.url) are updated with
   the same pair set so invisible links point to the NEW target.

This module never imports telethon: it works with any entity-like object
that exposes .offset, .length and .to_dict() (all Telethon raw entity types
qualify), which keeps the core logic unit testable.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, List, Optional, Sequence, Tuple

from app.engine.emoji_protection import (
    EmojiSpan,
    collect_emoji_spans,
    emoji_document_id,
    is_custom_emoji,
    partition_replacements,
)
from app.engine.parser import Pair
from app.engine.utf16 import (  # noqa: F401 (re-exported below)
    py_index_from_utf16 as _py_index_from_utf16,
    utf16_offsets as _utf16_offsets,
)

__all__ = [
    "EntityPreservationError",
    "ReplaceResult",
    "utf16_offsets",
    "py_index_from_utf16",
    "find_spans",
    "replace_in_string",
    "apply_replacements",
]


class EntityPreservationError(Exception):
    """Raised when an entity cannot be rebuilt safely.

    The caller skips that specific message instead of silently stripping
    its formatting (spec requirement).
    """


@dataclass
class ReplaceResult:
    new_text: str
    new_entities: List[Any] = field(default_factory=list)
    spans_replaced: int = 0
    changed: bool = False
    # Premium emoji protection statistics (protection ON by default).
    spans_skipped_protection: int = 0
    custom_emoji_total: int = 0
    custom_emoji_preserved: int = 0


def utf16_offsets(text: str) -> List[int]:
    """Map each Python character index to its UTF-16 code-unit offset.

    Returns len(text)+1 entries; the last entry is the total UTF-16 length.

    Implementation lives in app.engine.utf16 (shared with the premium
    emoji protection layer); re-exported here for backwards compatibility.
    """
    return _utf16_offsets(text)


def py_index_from_utf16(offsets: Sequence[int], u16: int, max_index: int) -> int:
    """Convert a UTF-16 position to a Python character index.

    Positions falling inside a surrogate pair are clamped to the next
    character boundary (defensive against slightly malformed entities).
    """
    return _py_index_from_utf16(offsets, u16, max_index)


def find_spans(text: str, olds: Sequence[str]) -> List[Tuple[int, int, int]]:
    """Find all match spans of the OLD values in text.

    Returns non-overlapping spans as (start, end, pair_index). Matching is
    case-insensitive. Overlap resolution is deterministic: at the same start
    position the LONGEST match wins; otherwise earlier pair order wins; and
    the first match claims its region.
    """
    spans: List[Tuple[int, int, int]] = []
    for pair_index, old in enumerate(olds):
        if not old:
            continue
        try:
            pattern = re.compile(re.escape(old), re.IGNORECASE)
        except re.error:  # pragma: no cover - re.escape prevents this
            continue
        for match in pattern.finditer(text):
            if match.end() > match.start():
                spans.append((match.start(), match.end(), pair_index))

    spans.sort(key=lambda span: (span[0], -(span[1] - span[0]), span[2]))

    result: List[Tuple[int, int, int]] = []
    last_end = -1
    for start, end, pair_index in spans:
        if start >= last_end:
            result.append((start, end, pair_index))
            last_end = end
    return result


def _build_mapping(
    text: str, spans: Sequence[Tuple[int, int, int]], pairs: Sequence[Pair]
) -> Tuple[str, List[int]]:
    """Build the replaced text and an old->new Python index mapping.

    Mapping semantics:
    - characters outside replaced spans map 1:1 (shifted);
    - the start of a replaced span maps to the start of its replacement;
    - the end (and everything strictly inside) of a replaced span maps to
      the end of its replacement.
    """
    parts: List[str] = []
    mapping = [0] * (len(text) + 1)
    old_index = 0
    new_index = 0

    for start, end, pair_index in spans:
        parts.append(text[old_index:start])
        new_index += start - old_index
        for k in range(old_index, start + 1):
            mapping[k] = new_index + (k - start)

        replacement = pairs[pair_index].new
        parts.append(replacement)
        new_index += len(replacement)
        for k in range(start + 1, end + 1):
            mapping[k] = new_index

        old_index = end

    parts.append(text[old_index:])
    for k in range(old_index, len(text) + 1):
        mapping[k] = new_index + (k - old_index)

    return "".join(parts), mapping


def replace_in_string(value: str, pairs: Sequence[Pair]) -> Tuple[str, bool]:
    """Apply all pairs to a plain string (URLs, button labels, button URLs).

    Single pass over the original string: no cascades, case-insensitive.
    """
    spans = find_spans(value or "", [pair.old for pair in pairs])
    if not spans:
        return value or "", False
    parts: List[str] = []
    last = 0
    for start, end, pair_index in spans:
        parts.append(value[last:start])
        parts.append(pairs[pair_index].new)
        last = end
    parts.append(value[last:])
    return "".join(parts), True


def _rebuild_entity(entity: Any, offset: int, length: int, extra: dict) -> Any:
    """Reconstruct the same entity type with adjusted offset/length.

    Telethon raw entities round-trip through to_dict()/constructor kwargs.
    """
    params = dict(extra)
    params["offset"] = offset
    params["length"] = length
    try:
        return type(entity)(**params)
    except TypeError:
        try:
            return type(entity)(offset=offset, length=length)
        except Exception as exc:
            raise EntityPreservationError(
                f"cannot rebuild entity {type(entity).__name__}"
            ) from exc


def apply_replacements(
    text: str,
    entities: Optional[Sequence[Any]],
    pairs: Sequence[Pair],
    *,
    protect_custom_emoji: bool = True,
) -> ReplaceResult:
    """Replace all matched OLD values in text while preserving entities.

    Premium custom emoji protection (default ON): every replacement match
    that partially overlaps or completely covers a MessageEntityCustomEmoji
    range is skipped BEFORE any text is rebuilt. Each match is decided
    independently, so safe matches still apply and the emoji entities keep
    their exact document_id, text and (repositioned) range.

    Raises EntityPreservationError when an entity cannot be rebuilt safely;
    the caller must skip that message instead of degrading its formatting.
    """
    text = text or ""
    spans = find_spans(text, [pair.old for pair in pairs])
    old_u16 = utf16_offsets(text)
    text_len = len(text)

    # Even with no visible-text match, hidden text_link destinations may
    # still need updating, so entity processing always runs.
    emoji_spans: List[EmojiSpan] = []
    if protect_custom_emoji:
        emoji_spans = collect_emoji_spans(text, entities, old_u16)
    safe_spans, skipped_spans = partition_replacements(spans, emoji_spans)

    new_text, mapping = _build_mapping(text, safe_spans, pairs)
    new_u16 = utf16_offsets(new_text)

    new_entities: List[Any] = []
    url_updated = False
    emoji_total = 0
    emoji_preserved = 0
    for entity in entities or []:
        try:
            offset = int(getattr(entity, "offset", 0) or 0)
            length = int(getattr(entity, "length", 0) or 0)
            if length <= 0:
                continue

            # Clamp inputs to the real UTF-16 length of the original text.
            offset = max(0, min(offset, old_u16[text_len]))
            end_u16 = max(offset, min(offset + length, old_u16[text_len]))

            start_py = py_index_from_utf16(old_u16, offset, text_len)
            end_py = py_index_from_utf16(old_u16, end_u16, text_len)
            if end_py < start_py:
                end_py = start_py

            new_start = mapping[start_py]
            new_end = mapping[end_py]
            if new_end < new_start:
                new_end = new_start
            original_slice = text[start_py:end_py]

            new_offset = new_u16[new_start]
            new_length = new_u16[new_end] - new_u16[new_start]
            if new_length <= 0:
                # Entity was fully inside a replaced span: the text it
                # decorated no longer exists, so the entity is dropped.
                # With protection ON a custom emoji can never reach this
                # branch (overlapping matches are skipped first); if a
                # malformed message still leads here, fail safe instead of
                # silently destroying a premium emoji.
                if is_custom_emoji(entity) and protect_custom_emoji:
                    raise EntityPreservationError(
                        "custom emoji entity would be destroyed by replacement"
                    )
                continue

            extra: dict = {}
            try:
                raw = entity.to_dict() or {}
                for key, value in raw.items():
                    if key in ("_", "offset", "length"):
                        continue
                    extra[key] = value
            except Exception as exc:
                raise EntityPreservationError(
                    f"cannot serialize entity {type(entity).__name__}"
                ) from exc

            # Keep hidden hyperlink destinations in sync with the pairs.
            # MessageEntityTextUrl is the only entity type carrying .url.
            if getattr(entity, "url", None):
                new_url, url_changed = replace_in_string(entity.url, pairs)
                if url_changed:
                    extra["url"] = new_url
                    url_updated = True

            rebuilt = _rebuild_entity(entity, new_offset, new_length, extra)

            # Premium emoji preservation audit: the document_id and the
            # decorated text must survive byte-for-byte. Overlapping matches
            # were already skipped, so this can only fail on malformed
            # input; in that case the whole message is abandoned rather
            # than shipping a corrupted emoji.
            if is_custom_emoji(entity):
                emoji_total += 1
                doc_id = emoji_document_id(entity)
                if (
                    emoji_document_id(rebuilt) == doc_id
                    and new_text[new_start:new_end] == original_slice
                ):
                    emoji_preserved += 1
                else:
                    raise EntityPreservationError(
                        "custom emoji entity cannot be preserved safely"
                    )

            new_entities.append(rebuilt)
        except EntityPreservationError:
            raise
        except Exception as exc:
            raise EntityPreservationError(
                f"entity {type(entity).__name__} cannot be preserved safely"
            ) from exc

    # Telegram expects entities ordered by offset.
    new_entities.sort(
        key=lambda ent: (getattr(ent, "offset", 0), -getattr(ent, "length", 0))
    )
    return ReplaceResult(
        new_text=new_text,
        new_entities=new_entities,
        spans_replaced=len(safe_spans),
        changed=bool(safe_spans) or url_updated,
        spans_skipped_protection=len(skipped_spans),
        custom_emoji_total=emoji_total,
        custom_emoji_preserved=emoji_preserved,
    )
