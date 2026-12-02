"""Premium (custom) emoji protection for entity-safe replacement.

Telegram Premium custom emojis are MessageEntityCustomEmoji entities that
reference a sticker document by document_id. The visible text under the
entity is the emoji's native counterpart: if a replacement rewrites that
text, the custom emoji is destroyed (it degrades to a plain character) and
if positions are recalculated with the wrong units it is displaced.

Guarantees implemented here
---------------------------
- Detection of MessageEntityCustomEmoji entities by type name, which is
  identical for real Telethon raw objects and lightweight test doubles
  (this module never imports Telethon, keeping the core unit-testable).
- The original document_id is never altered and never fabricated: a custom
  emoji entity can only be carried over unchanged or dropped by an explicit
  safety decision, never rewritten.
- Overlap policy, applied to each replacement match INDEPENDENTLY:
    * replacement entirely before an emoji  -> allowed;
    * replacement entirely after an emoji   -> allowed;
    * replacement not touching the emoji    -> emoji preserved;
    * partial overlap with an emoji         -> THAT match is skipped;
    * replacement completely covering the emoji -> THAT match is skipped.
  One unsafe match never cancels other safe matches in the same message
  and never causes the whole message to be dropped.
- All ranges are computed on ORIGINAL text coordinates and converted
  between UTF-16 code units (Telegram's entity unit) and Python character
  indexes through app.engine.entities.

Protection is ON by default; the ON/OFF switch lives in the replacement
entry points (protect_custom_emoji=...) so a future user-facing setting
can be wired in without touching this logic again.
"""
from __future__ import annotations

from typing import Any, List, Optional, Sequence, Tuple

from app.engine.utf16 import py_index_from_utf16

# Telethon raw entity type name for premium custom emojis.
CUSTOM_EMOJI_ENTITY = "MessageEntityCustomEmoji"

# Replacement span in Python character indexes (plus its pair index).
MatchSpan = Tuple[int, int, int]
# (start, end, entity) in Python character indexes.
EmojiSpan = Tuple[int, int, Any]


def is_custom_emoji(entity: Any) -> bool:
    """True for MessageEntityCustomEmoji (real Telethon objects and doubles)."""
    return type(entity).__name__ == CUSTOM_EMOJI_ENTITY


def emoji_document_id(entity: Any) -> Optional[int]:
    """The custom emoji's sticker document_id, or None for other entities.

    The value is returned verbatim; it is never normalized or fabricated.
    """
    if not is_custom_emoji(entity):
        return None
    raw = getattr(entity, "document_id", None)
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def custom_emoji_entities(entities: Sequence[Any]) -> List[Any]:
    """All custom emoji entities of a message, in their original order."""
    return [entity for entity in (entities or []) if is_custom_emoji(entity)]


def collect_emoji_spans(
    text: str,
    entities: Sequence[Any],
    u16_offsets: Sequence[int],
) -> List[EmojiSpan]:
    """Custom emoji entity ranges as Python character indexes.

    u16_offsets is the UTF-16 offset table of `text` (see
    app.engine.entities.utf16_offsets). Malformed entities are clamped into
    the text; they can never crash the protection layer.
    """
    spans: List[EmojiSpan] = []
    text_len = len(text)
    for entity in entities or []:
        if not is_custom_emoji(entity):
            continue
        try:
            offset = int(getattr(entity, "offset", 0) or 0)
            length = int(getattr(entity, "length", 0) or 0)
        except (TypeError, ValueError):
            continue
        if length <= 0:
            continue
        offset = max(0, min(offset, u16_offsets[text_len]))
        end_u16 = max(offset, min(offset + length, u16_offsets[text_len]))
        start_py = py_index_from_utf16(u16_offsets, offset, text_len)
        end_py = py_index_from_utf16(u16_offsets, end_u16, text_len)
        if end_py < start_py:
            end_py = start_py
        spans.append((start_py, end_py, entity))
    return spans


def replacement_touches_emoji(match: MatchSpan, emoji: EmojiSpan) -> bool:
    """True when a replacement range intersects a custom emoji range.

    Adjacency is allowed: a match ending exactly where the emoji starts
    (or starting exactly where it ends) does not touch the emoji.
    """
    start, end = match[0], match[1]
    emoji_start, emoji_end = emoji[0], emoji[1]
    if end <= emoji_start:
        return False  # replacement entirely before the emoji
    if start >= emoji_end:
        return False  # replacement entirely after the emoji
    return True       # partial overlap or complete cover: unsafe


def partition_replacements(
    spans: Sequence[MatchSpan],
    emoji_spans: Sequence[EmojiSpan],
) -> Tuple[List[MatchSpan], List[MatchSpan]]:
    """Split replacement matches into (safe, skipped_by_protection).

    Every match is handled independently: a match overlapping ANY custom
    emoji (partially or completely) is skipped; all other matches stay
    safe regardless of what happens to their neighbours.
    """
    safe: List[MatchSpan] = []
    skipped: List[MatchSpan] = []
    for span in spans:
        if any(replacement_touches_emoji(span, emoji) for emoji in emoji_spans):
            skipped.append(span)
        else:
            safe.append(span)
    return safe, skipped


def expected_emoji_payload(text: str, entities: Sequence[Any], u16_offsets: Sequence[int]) -> List[Tuple[int, str]]:
    """(document_id, decorated text) fingerprint of every custom emoji.

    Used to verify AFTER an edit that each premium emoji survived with its
    original document_id AND its original underlying text. The decorated
    text is converted to Python indexes on the message's own text.
    """
    payload: List[Tuple[int, str]] = []
    text_len = len(text)
    for entity in custom_emoji_entities(entities):
        try:
            offset = int(getattr(entity, "offset", 0) or 0)
            length = int(getattr(entity, "length", 0) or 0)
        except (TypeError, ValueError):
            continue
        offset = max(0, min(offset, u16_offsets[text_len]))
        end_u16 = max(offset, min(offset + length, u16_offsets[text_len]))
        start_py = py_index_from_utf16(u16_offsets, offset, text_len)
        end_py = py_index_from_utf16(u16_offsets, end_u16, text_len)
        doc_id = emoji_document_id(entity)
        payload.append((doc_id if doc_id is not None else -1, text[start_py:end_py]))
    return sorted(payload)
