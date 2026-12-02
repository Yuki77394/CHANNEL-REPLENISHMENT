"""UTF-16 code-unit helpers for Telegram entity offsets.

Telegram measures message entity offsets and lengths in UTF-16 code units,
while Python strings are sequences of code points. Astral characters (most
emoji, including the native text under Premium custom emojis) consume TWO
UTF-16 code units, so naive character math displaces formatting.

This leaf module has no project-internal imports: both
app.engine.entities and app.engine.emoji_protection build on it.
"""
from __future__ import annotations

from bisect import bisect_left
from typing import List, Sequence


def utf16_offsets(text: str) -> List[int]:
    """Map each Python character index to its UTF-16 code-unit offset.

    Returns len(text)+1 entries; the last entry is the total UTF-16 length.
    """
    offsets = [0] * (len(text) + 1)
    total = 0
    for index, char in enumerate(text):
        offsets[index] = total
        total += 2 if ord(char) > 0xFFFF else 1
    offsets[len(text)] = total
    return offsets


def py_index_from_utf16(offsets: Sequence[int], u16: int, max_index: int) -> int:
    """Convert a UTF-16 position to a Python character index.

    Positions falling inside a surrogate pair are clamped to the next
    character boundary (defensive against slightly malformed entities).
    """
    index = bisect_left(offsets, u16)
    if index > max_index:
        index = max_index
    return index
