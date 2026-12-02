"""Entity-safe replacement tests, including UTF-16 offset handling.

Stub entities mimic Telethon raw types: .offset/.length/.to_dict() and a
constructor accepting the to_dict() kwargs. A compatibility test with REAL
Telethon entity classes runs when telethon is installed.
"""
from __future__ import annotations

from typing import Dict

from app.engine.entities import (
    apply_replacements,
    py_index_from_utf16,
    replace_in_string,
    utf16_offsets,
)
from app.engine.parser import Pair


class StubEntity:
    def __init__(self, offset: int, length: int) -> None:
        self.offset = offset
        self.length = length

    def to_dict(self) -> Dict:
        data = {"_": type(self).__name__, "offset": self.offset, "length": self.length}
        for key in getattr(self, "_extra", {}):
            data[key] = getattr(self, key)
        return data


class StubBold(StubEntity):
    pass


class StubTextUrl(StubEntity):
    def __init__(self, offset: int, length: int, url: str) -> None:
        super().__init__(offset, length)
        self.url = url
        self._extra = {"url": {}}


class StubPre(StubEntity):
    def __init__(self, offset: int, length: int, language: str = "") -> None:
        super().__init__(offset, length)
        self.language = language
        self._extra = {"language": {}}


class StubCustomEmoji(StubEntity):
    def __init__(self, offset: int, length: int, document_id: int) -> None:
        super().__init__(offset, length)
        self.document_id = document_id
        self._extra = {"document_id": {}}


def test_utf16_offsets_basic():
    assert utf16_offsets("abc") == [0, 1, 2, 3]


def test_utf16_offsets_astral():
    # 'a' (1 unit) + rocket emoji (2 units) + 'b' (1 unit) => 4 units total
    assert utf16_offsets("a\U0001F680b") == [0, 1, 3, 4]


def test_py_index_from_utf16():
    offsets = utf16_offsets("a\U0001F680b")
    assert py_index_from_utf16(offsets, 0, 3) == 0
    assert py_index_from_utf16(offsets, 1, 3) == 1
    assert py_index_from_utf16(offsets, 3, 3) == 2
    assert py_index_from_utf16(offsets, 4, 3) == 3


def test_plain_replacement_no_entities():
    result = apply_replacements("visit https://old.com/x now", [], [Pair("https://old.com/x", "https://new.com/y")])
    assert result.new_text == "visit https://new.com/y now"
    assert result.changed and result.spans_replaced == 1


def test_case_insensitive_matching():
    result = apply_replacements("Check OLDSITE.COM here", [], [Pair("oldsite.com", "newsite.com")])
    assert result.new_text == "Check newsite.com here"


def test_bold_entity_stretched_over_replacement():
    text = "bold oldsite.com tail"
    bold = StubBold(0, len(text))
    result = apply_replacements(text, [bold], [Pair("oldsite.com", "newsite.com")])
    assert result.new_text == "bold newsite.com tail"
    bold_new = result.new_entities[0]
    assert bold_new.offset == 0
    # length grew by the difference of the replaced values
    assert bold_new.length == len(result.new_text)


def test_bold_entity_before_match_untouched():
    text = "bold text and oldsite.com"
    bold = StubBold(0, 9)  # "bold text"
    result = apply_replacements(text, [bold], [Pair("oldsite.com", "nn")])
    assert result.new_text == "bold text and nn"
    assert result.new_entities[0].offset == 0
    assert result.new_entities[0].length == 9


def test_entity_fully_inside_match_is_dropped():
    text = "pre oldsite.com post"
    # strictly inside the matched span (4..15): 5..14 -> collapses to nothing
    bold = StubBold(5, 9)
    result = apply_replacements(text, [bold], [Pair("oldsite.com", "n")])
    assert result.new_text == "pre n post"
    assert result.new_entities == []


def test_entity_covering_match_inherits_replacement():
    text = "pre oldsite.com post"
    bold = StubBold(4, 11)  # exactly the matched span
    result = apply_replacements(text, [bold], [Pair("oldsite.com", "n")])
    assert result.new_text == "pre n post"
    # The bold entity survives over the replacement text.
    assert len(result.new_entities) == 1
    assert result.new_entities[0].offset == 4
    assert result.new_entities[0].length == 1


def test_astral_offsets_in_new_text():
    # Replacement introduces an astral char; offsets must be UTF-16 correct.
    text = "go old.com end"
    bold = StubBold(3, 7)  # "old.com"
    result = apply_replacements(text, [bold], [Pair("old.com", "\U0001F680ok")])
    assert result.new_text == "go \U0001F680ok end"
    ent = result.new_entities[0]
    # utf16 of "go " is 3 units; replacement is 2+1+1=4 units => offset 3, length 4
    assert ent.offset == 3
    assert ent.length == 4


def test_text_link_destination_updated():
    text = "click here now"
    link = StubTextUrl(0, 10, "https://old.com/register?code=111")
    result = apply_replacements(text, [link], [Pair("old.com", "new.com")])
    assert result.new_entities[0].url == "https://new.com/register?code=111"


def test_text_link_destination_partial_update():
    text = "click here"
    link = StubTextUrl(0, 10, "https://api.old.com/v1")
    result = apply_replacements(text, [link], [Pair("old.com", "new.io")])
    assert result.new_entities[0].url == "https://api.new.io/v1"


def test_custom_emoji_document_id_preserved():
    text = "emoji old.com tail"
    emoji = StubCustomEmoji(6, 7, document_id=123456789)
    result = apply_replacements(text, [emoji], [Pair("old.com", "new.com")])
    ent = result.new_entities[0]
    assert ent.document_id == 123456789
    assert ent.offset == 6
    assert ent.length == 7


def test_pre_language_preserved():
    text = "code old.com x"
    pre = StubPre(5, 7, language="python")
    result = apply_replacements(text, [pre], [Pair("old.com", "new.com")])
    assert result.new_entities[0].language == "python"


def test_no_cascade_between_pairs():
    # pair1: a->b, pair2: b->c ; input "ab" must become "bc", never "cc"
    result = apply_replacements("ab", [], [Pair("a", "b"), Pair("b", "c")])
    assert result.new_text == "bc"


def test_overlapping_matches_longest_wins():
    result = apply_replacements("oldwebsite.com", [], [Pair("old", "new"), Pair("oldwebsite.com", "site.io")])
    assert result.new_text == "site.io"


def test_overlapping_matches_deterministic_pair_order():
    result = apply_replacements("abcdef", [], [Pair("abcdef", "X"), Pair("abc", "Y")])
    assert result.new_text == "X"


def test_multiple_spans_same_pair():
    result = apply_replacements("a b a b", [], [Pair("a", "Z")])
    assert result.new_text == "Z b Z b"
    assert result.spans_replaced == 2


def test_unrelated_text_untouched():
    text = "keep This! and keep that"
    result = apply_replacements(text, [], [Pair("nomatch-xyz", "nope")])
    assert result.new_text == text
    assert not result.changed


def test_entities_sorted_by_offset():
    text = "old.com here"
    first = StubBold(0, 7)          # covers the whole match
    second = StubBold(1, 2)         # strictly inside the match -> dropped
    result = apply_replacements(text, [second, first], [Pair("old.com", "new.com")])
    offsets = [ent.offset for ent in result.new_entities]
    assert offsets == sorted(offsets)
    assert len(result.new_entities) == 1


def test_entity_outside_bounds_clamped():
    text = "old.com"
    broken = StubBold(0, 99)
    result = apply_replacements(text, [broken], [Pair("old.com", "n.co")])
    ent = result.new_entities[0]
    assert ent.offset == 0
    assert ent.length == len("n.co")


def test_replace_in_string_for_urls():
    value = "https://old.com/a?u=https://old.com/b"
    new_value, changed = replace_in_string(value, [Pair("old.com", "new.com")])
    assert changed
    assert new_value == "https://new.com/a?u=https://new.com/b"


def test_no_change_when_no_match_in_string():
    value, changed = replace_in_string("nothing here", [Pair("old", "new")])
    assert not changed and value == "nothing here"


# ----------------------------------------------------------------------
# Real Telethon compatibility (skipped when telethon is absent)
# ----------------------------------------------------------------------


def test_real_telethon_entities_roundtrip():
    from telethon.tl.types import (
        MessageEntityBold,
        MessageEntityCustomEmoji,
        MessageEntityPre,
        MessageEntityTextUrl,
    )

    # "bold old.com tail": old.com occupies [5,12), tail is [13,17).
    text = "bold old.com tail"
    entities = [
        MessageEntityBold(offset=0, length=13),        # "bold old.com "
        MessageEntityTextUrl(offset=5, length=7, url="https://old.com/h"),
        MessageEntityPre(offset=13, length=4, language="python"),
        MessageEntityCustomEmoji(offset=4, length=1, document_id=42),  # the space
    ]
    # Replacement grows the text by 4 chars (7 -> 11).
    result = apply_replacements(text, entities, [Pair("old.com", "newsite.com")])
    assert result.new_text == "bold newsite.com tail"
    by_type = {type(ent).__name__: ent for ent in result.new_entities}
    # Bold [0,13) -> [0,17): stretches over the replacement.
    assert by_type["MessageEntityBold"].offset == 0
    assert by_type["MessageEntityBold"].length == 17
    # The link entity now covers the NEW domain and its destination changed.
    assert by_type["MessageEntityTextUrl"].offset == 5
    assert by_type["MessageEntityTextUrl"].length == 11
    assert by_type["MessageEntityTextUrl"].url == "https://newsite.com/h"
    # Trailing formatting survives the shift.
    assert by_type["MessageEntityPre"].offset == 17
    assert by_type["MessageEntityPre"].length == 4
    assert by_type["MessageEntityPre"].language == "python"
    assert by_type["MessageEntityCustomEmoji"].offset == 4
    assert by_type["MessageEntityCustomEmoji"].length == 1
    assert by_type["MessageEntityCustomEmoji"].document_id == 42
