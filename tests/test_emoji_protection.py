"""Premium emoji protection regression tests.

Every emoji case uses REAL telethon MessageEntityCustomEmoji objects with
realistic 64-bit document IDs and native emoji text (the text a custom
emoji decorates is its normal-emoji counterpart). Flow-level tests run the
actual engine.replace_posts loop against a fake Telethon client that also
simulates the post-edit read-back.

Verified per case: original document IDs unchanged, emoji text unchanged,
offsets/lengths point at the correct resulting text (UTF-16), unrelated
formatting survives, unsafe replacements are skipped without touching the
message.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest
from telethon.tl.types import (
    MessageEntityBold,
    MessageEntityCustomEmoji,
    MessageEntityItalic,
    MessageEntityTextUrl,
    MessageEntityUnknown,
)

from app.engine import replacement as engine
from app.engine.emoji_protection import (
    collect_emoji_spans,
    emoji_document_id,
    expected_emoji_payload,
    is_custom_emoji,
    partition_replacements,
    replacement_touches_emoji,
)
from app.engine.entities import (
    EntityPreservationError,
    apply_replacements,
    py_index_from_utf16,
    utf16_offsets,
)
from app.engine.parser import Pair

# Realistic Telegram sticker document IDs (64-bit).
DOC_1 = 5321604861718382947
DOC_2 = 4983261347364728311
DOC_3 = 6000000000000000001

# Native emoji text under premium custom emojis (astral, 2 UTF-16 units).
GRIN = "\U0001F600"
ROCKET = "\U0001F680"
THUMB = "\U0001F44D"


def emoji_entity(text: str, start_py: int, doc_id: int, width: int = 1):
    """MessageEntityCustomEmoji covering `width` chars from start_py."""
    u16 = utf16_offsets(text)
    return MessageEntityCustomEmoji(
        offset=u16[start_py],
        length=u16[start_py + width] - u16[start_py],
        document_id=doc_id,
    )


def slice_by_u16(text: str, offset: int, length: int) -> str:
    """Decode a UTF-16 offset/length pair into the actual text."""
    u16 = utf16_offsets(text)
    start = py_index_from_utf16(u16, offset, len(text))
    end = py_index_from_utf16(u16, offset + length, len(text))
    return text[start:end]


def emoji_fingerprints(text: str, entities) -> List:
    return [
        (doc_id, decorated)
        for doc_id, decorated in expected_emoji_payload(text, entities, utf16_offsets(text))
    ]


def run(coro):
    """Run a scenario on a fresh event loop and always close it."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ----------------------------------------------------------------------
# unit tests for the protection module
# ----------------------------------------------------------------------


def test_detection_with_real_telethon_types():
    assert is_custom_emoji(MessageEntityCustomEmoji(offset=0, length=2, document_id=DOC_1))
    assert not is_custom_emoji(MessageEntityBold(offset=0, length=1))
    assert not is_custom_emoji(None)


def test_document_id_is_returned_verbatim():
    entity = MessageEntityCustomEmoji(offset=0, length=2, document_id=DOC_1)
    assert emoji_document_id(entity) == DOC_1
    assert emoji_document_id(MessageEntityBold(offset=0, length=1)) is None


def test_touch_policy_adjacency_is_allowed():
    # emoji occupies [2, 3) python indexes
    emoji = (2, 3, None)
    assert not replacement_touches_emoji((0, 2, 0), emoji)   # entirely before
    assert not replacement_touches_emoji((3, 9, 0), emoji)   # entirely after
    assert replacement_touches_emoji((1, 4, 0), emoji)       # covers emoji
    assert replacement_touches_emoji((2, 3, 0), emoji)       # exactly the emoji
    assert replacement_touches_emoji((0, 5, 0), emoji)       # surrounds emoji
    assert not replacement_touches_emoji((0, 99, 0), (200, 210, None))


def test_partition_handles_each_match_independently():
    spans = [(0, 2, 0), (4, 6, 0), (8, 9, 1)]
    emoji_spans = [(5, 7, "E"), (8, 9, "E2")]
    safe, skipped = partition_replacements(spans, emoji_spans)
    assert safe == [(0, 2, 0)]
    assert skipped == [(4, 6, 0), (8, 9, 1)]


def test_collect_emoji_spans_clamps_malformed_entities():
    text = "ab " + GRIN
    entities = [
        MessageEntityCustomEmoji(offset=3, length=2, document_id=DOC_1),  # fine
        MessageEntityCustomEmoji(offset=999, length=5, document_id=DOC_2),  # out of bounds
        MessageEntityCustomEmoji(offset=0, length=0, document_id=DOC_3),  # zero length
        MessageEntityBold(offset=0, length=1),  # not an emoji
    ]
    spans = collect_emoji_spans(text, entities, utf16_offsets(text))
    assert len(spans) == 2  # zero-length and non-emoji ignored
    assert spans[0][0] == 3 and spans[0][1] == 4
    assert spans[1][1] <= len(text)


def test_expected_payload_fingerprints_doc_id_and_text():
    text = GRIN + " x"
    entities = [emoji_entity(text, 0, DOC_1)]
    assert emoji_fingerprints(text, entities) == [(DOC_1, GRIN)]


# ----------------------------------------------------------------------
# the 16 required replacement cases
# ----------------------------------------------------------------------


def test_case_1_replacement_before_premium_emoji_allowed():
    text = "visit old.com " + GRIN
    entities = [emoji_entity(text, 14, DOC_1)]
    result = apply_replacements(text, entities, [Pair("old.com", "new.website")])
    assert result.new_text == "visit new.website " + GRIN
    assert result.spans_replaced == 1
    assert result.spans_skipped_protection == 0
    ent = result.new_entities[0]
    assert isinstance(ent, MessageEntityCustomEmoji)
    assert ent.document_id == DOC_1
    assert slice_by_u16(result.new_text, ent.offset, ent.length) == GRIN
    assert emoji_fingerprints(result.new_text, result.new_entities) == \
        emoji_fingerprints(text, entities)


def test_case_2_replacement_after_premium_emoji_allowed():
    text = GRIN + " join old.com today"
    entities = [emoji_entity(text, 0, DOC_1)]
    result = apply_replacements(text, entities, [Pair("old.com", "new.com")])
    assert result.new_text == GRIN + " join new.com today"
    ent = result.new_entities[0]
    assert ent.document_id == DOC_1
    # The emoji sits before the replacement: its UTF-16 offset is unchanged.
    assert ent.offset == 0
    assert ent.length == 2
    assert slice_by_u16(result.new_text, ent.offset, ent.length) == GRIN


def test_case_3_replacement_partially_overlapping_emoji_is_skipped():
    # One emoji entity covering TWO astral chars; the match only covers the
    # first one: it ends inside the emoji range -> unsafe -> skipped.
    text = "a " + GRIN + ROCKET + " b"
    entities = [emoji_entity(text, 2, DOC_1, width=2)]
    result = apply_replacements(text, entities, [Pair(GRIN, THUMB)])
    assert result.new_text == text                       # nothing changed
    assert result.changed is False
    assert result.spans_replaced == 0
    assert result.spans_skipped_protection == 1
    assert result.custom_emoji_total == 1
    assert result.custom_emoji_preserved == 1
    ent = result.new_entities[0]
    assert ent.document_id == DOC_1
    assert slice_by_u16(result.new_text, ent.offset, ent.length) == GRIN + ROCKET


def test_case_4_replacement_completely_covering_emoji_is_skipped():
    text = "sale " + GRIN + " today"
    entities = [emoji_entity(text, 5, DOC_1)]
    result = apply_replacements(text, entities, [Pair("sale " + GRIN + " today", "sold out")])
    assert result.new_text == text                       # message untouched
    assert result.changed is False
    assert result.spans_skipped_protection == 1
    ent = result.new_entities[0]
    assert ent.document_id == DOC_1
    assert slice_by_u16(result.new_text, ent.offset, ent.length) == GRIN


def test_case_5_multiple_premium_emojis_protected_independently():
    text = "old.com " + GRIN + " mid " + ROCKET + " old.com"
    entities = [
        emoji_entity(text, 8, DOC_1),    # "old.com " = 8 chars -> GRIN at py 8
        emoji_entity(text, 14, DOC_2),   # 9 + " mid " (5) -> ROCKET at py 14
    ]
    result = apply_replacements(text, entities, [Pair("old.com", "new.com")])
    assert result.new_text == "new.com " + GRIN + " mid " + ROCKET + " new.com"
    assert result.spans_replaced == 2
    assert result.spans_skipped_protection == 0
    assert result.custom_emoji_total == 2
    assert result.custom_emoji_preserved == 2
    first, second = result.new_entities
    assert first.document_id == DOC_1 and second.document_id == DOC_2
    assert slice_by_u16(result.new_text, first.offset, first.length) == GRIN
    assert slice_by_u16(result.new_text, second.offset, second.length) == ROCKET


def test_case_6_multiple_pairs_one_safe_one_unsafe():
    text = "old.com and " + GRIN + " end"
    entities = [emoji_entity(text, 12, DOC_1)]
    pairs = [Pair("old.com", "new.com"), Pair(GRIN, THUMB)]
    result = apply_replacements(text, entities, pairs)
    # The safe URL pair applies; the pair whose OLD equals the emoji text
    # would destroy the custom emoji and is skipped.
    assert result.new_text == "new.com and " + GRIN + " end"
    assert result.spans_replaced == 1
    assert result.spans_skipped_protection == 1
    ent = result.new_entities[0]
    assert ent.document_id == DOC_1
    assert slice_by_u16(result.new_text, ent.offset, ent.length) == GRIN


def test_case_7_multiple_matches_in_one_message():
    text = "old.com x old.com y " + GRIN      # 20 chars before the emoji
    entities = [emoji_entity(text, 20, DOC_1)]
    result = apply_replacements(text, entities, [Pair("old.com", "n.io")])
    assert result.new_text == "n.io x n.io y " + GRIN
    assert result.spans_replaced == 2
    ent = result.new_entities[0]
    assert ent.document_id == DOC_1
    assert slice_by_u16(result.new_text, ent.offset, ent.length) == GRIN
    # the emoji now starts at py 14 in the new text (UTF-16 offset 14)
    assert ent.offset == utf16_offsets(result.new_text)[14]


def test_case_8_unicode_characters_before_the_emoji():
    # Accented BMP chars (1 unit each) AND an astral char (2 units) before
    # the emoji: the entity offset must be measured in UTF-16 units.
    text = "héllo wörld " + ROCKET + GRIN + " old.com"
    entities = [emoji_entity(text, 13, DOC_1)]
    result = apply_replacements(text, entities, [Pair("old.com", "new.com")])
    assert result.new_text == "héllo wörld " + ROCKET + GRIN + " new.com"
    ent = result.new_entities[0]
    # "héllo wörld " is 12 units, rocket adds 2 => offset 14
    assert ent.offset == 14
    assert ent.length == 2
    assert slice_by_u16(result.new_text, ent.offset, ent.length) == GRIN
    assert ent.document_id == DOC_1


def test_case_9_emoji_followed_immediately_by_normal_text():
    # Adjacency is NOT overlap: the match starts exactly where the emoji
    # ends, so the replacement must be allowed.
    text = GRIN + "old.com"
    entities = [emoji_entity(text, 0, DOC_1)]
    result = apply_replacements(text, entities, [Pair("old.com", "new.com")])
    assert result.new_text == GRIN + "new.com"
    assert result.spans_replaced == 1
    assert result.spans_skipped_protection == 0
    ent = result.new_entities[0]
    assert ent.document_id == DOC_1
    assert ent.offset == 0 and ent.length == 2


def test_case_10_premium_emoji_inside_formatted_text():
    text = "start " + GRIN + " see old.com now"
    entities = [
        MessageEntityBold(offset=0, length=utf16_offsets(text)[len(text)]),  # whole text
        MessageEntityItalic(offset=6, length=2),  # the emoji itself
        emoji_entity(text, 6, DOC_1),
    ]
    result = apply_replacements(text, entities, [Pair("old.com", "new.website.io")])
    assert result.new_text == "start " + GRIN + " see new.website.io now"
    by_type = {type(ent).__name__: ent for ent in result.new_entities}
    assert set(by_type) == {"MessageEntityBold", "MessageEntityItalic", "MessageEntityCustomEmoji"}
    bold = by_type["MessageEntityBold"]
    assert bold.offset == 0
    assert bold.length == utf16_offsets(result.new_text)[len(result.new_text)]
    italic = by_type["MessageEntityItalic"]
    assert slice_by_u16(result.new_text, italic.offset, italic.length) == GRIN
    emoji = by_type["MessageEntityCustomEmoji"]
    assert emoji.document_id == DOC_1
    assert slice_by_u16(result.new_text, emoji.offset, emoji.length) == GRIN


def test_case_11_hidden_text_url_alongside_premium_emoji():
    text = "click here " + GRIN
    entities = [
        MessageEntityTextUrl(offset=0, length=10, url="https://old.com/register?code=111"),
        emoji_entity(text, 11, DOC_1),
    ]
    result = apply_replacements(text, entities, [Pair("old.com", "new.com")])
    assert result.new_text == "click here " + GRIN   # visible text unchanged
    assert result.changed is True                    # hidden destination changed
    by_type = {type(ent).__name__: ent for ent in result.new_entities}
    link = by_type["MessageEntityTextUrl"]
    assert link.url == "https://new.com/register?code=111"
    assert slice_by_u16(result.new_text, link.offset, link.length) == "click here"
    emoji = by_type["MessageEntityCustomEmoji"]
    assert emoji.document_id == DOC_1
    assert slice_by_u16(result.new_text, emoji.offset, emoji.length) == GRIN


def test_case_12_multiple_replacements_with_changing_text_lengths():
    text = "a b c " + GRIN + " d e f"
    entities = [emoji_entity(text, 6, DOC_1)]
    pairs = [Pair("a", "alpha-long"), Pair("c", "z"), Pair("f", "gamma")]
    result = apply_replacements(text, entities, pairs)
    assert result.new_text == "alpha-long b z " + GRIN + " d e gamma"
    ent = result.new_entities[0]
    assert ent.document_id == DOC_1
    assert slice_by_u16(result.new_text, ent.offset, ent.length) == GRIN
    # the emoji now sits after 15 ascii chars -> UTF-16 offset 15
    assert ent.offset == 15


def test_case_13_utf16_offset_recalculation_with_astral_new_values():
    text = "go old.com " + GRIN
    entities = [
        MessageEntityBold(offset=3, length=7),   # "old.com"
        emoji_entity(text, 11, DOC_1),
    ]
    # NEW value introduces an astral char (2 UTF-16 units).
    result = apply_replacements(text, entities, [Pair("old.com", THUMB + "ok")])
    assert result.new_text == "go " + THUMB + "ok " + GRIN
    bold, emoji = result.new_entities
    assert slice_by_u16(result.new_text, bold.offset, bold.length) == THUMB + "ok"
    assert slice_by_u16(result.new_text, emoji.offset, emoji.length) == GRIN
    # UTF-16: "go " = 3, thumb = 2, "ok " = 3 -> emoji offset 8
    assert emoji.offset == 8
    assert emoji.document_id == DOC_1


def test_case_14_unsafe_overlap_does_not_block_other_safe_replacements():
    text = "old.com and x " + GRIN + " y and old.com"
    entities = [emoji_entity(text, 14, DOC_1)]
    pairs = [
        Pair("old.com", "new.com"),            # two safe matches
        Pair("x " + GRIN + " y", "gone"),      # covers the emoji: unsafe
    ]
    result = apply_replacements(text, entities, pairs)
    assert result.new_text == "new.com and x " + GRIN + " y and new.com"
    assert result.spans_replaced == 2
    assert result.spans_skipped_protection == 1
    ent = result.new_entities[0]
    assert ent.document_id == DOC_1
    assert slice_by_u16(result.new_text, ent.offset, ent.length) == GRIN


def test_case_15_message_without_entities_replaces_normally():
    result = apply_replacements("plain old.com text", [], [Pair("old.com", "new.com")])
    assert result.new_text == "plain new.com text"
    assert result.changed and result.spans_replaced == 1
    assert result.new_entities == []
    assert result.custom_emoji_total == 0


def test_case_16_unsupported_or_unremappable_entities_fail_safe():
    # (a) A real Telethon entity of an unusual type still round-trips.
    text = "odd old.com tail"
    unknown = MessageEntityUnknown(offset=0, length=3)
    result = apply_replacements(text, [unknown], [Pair("old.com", "new.com")])
    assert isinstance(result.new_entities[0], MessageEntityUnknown)
    assert result.new_entities[0].offset == 0
    assert result.new_entities[0].length == 3

    # (b) An entity that cannot be rebuilt must abort the whole message
    # instead of shipping corrupted formatting.
    class Unremappable:
        def __init__(self) -> None:
            self.offset = 0
            self.length = 3

        def to_dict(self) -> Dict[str, Any]:
            return {"_": "Unremappable", "offset": 0, "length": 3, "oops": object()}

    with pytest.raises(EntityPreservationError):
        apply_replacements(text, [Unremappable()], [Pair("old.com", "new.com")])


# ----------------------------------------------------------------------
# protection switch (modular ON/OFF)
# ----------------------------------------------------------------------


def test_protection_disabled_falls_back_to_legacy_behaviour():
    # OFF is only reachable via the explicit switch (config/env); with it,
    # the legacy entity behaviour (drop collapsed emoji) applies again.
    text = "pre " + GRIN + " post"
    entities = [emoji_entity(text, 4, DOC_1)]
    result = apply_replacements(
        text, entities, [Pair("pre " + GRIN + " post", "x")], protect_custom_emoji=False
    )
    assert result.new_text == "x"
    assert result.new_entities == []          # legacy: entity collapsed away
    assert result.spans_skipped_protection == 0


def test_emoji_entity_clamped_onto_match_span_is_protected():
    # A malformed emoji entity (offset/length clamped onto the whole match)
    # makes the match unsafe: the replacement is skipped and the entity is
    # preserved verbatim - never silently destroyed.
    text = "pre old.com post"
    entities = [MessageEntityCustomEmoji(offset=4, length=7, document_id=DOC_1)]
    result = apply_replacements(text, entities, [Pair("old.com", "n")])
    assert result.new_text == text
    assert result.changed is False
    assert result.spans_skipped_protection == 1
    assert result.custom_emoji_total == 1
    assert result.custom_emoji_preserved == 1
    assert result.new_entities[0].document_id == DOC_1
    assert result.new_entities[0].offset == 4
    assert result.new_entities[0].length == 7


# ----------------------------------------------------------------------
# flow-level tests through engine.replace_posts
# ----------------------------------------------------------------------


class FakeMessage:
    def __init__(self, mid, text, entities=None, markup=None):
        self.id = mid
        self.message = text
        self.entities = list(entities or [])
        self.reply_markup = markup
        self.action = None
        self.poll = None
        self.game = None


CHANNEL = "channel-peer"


class FakeClient:
    """Telethon-like client with controllable post-edit read-back.

    readback_error / drop_emoji_on_readback apply ONLY to verification
    reads (single-id fetches of already-edited posts); the batch fetch
    keeps working so the flow under test is the verification path.
    """

    def __init__(self, messages, readback: Optional[Dict[int, FakeMessage]] = None,
                 readback_error: bool = False, drop_emoji_on_readback: bool = False):
        self.messages = {m.id: m for m in messages}
        self.edits = []
        self.peers = []
        self.edited_ids = set()
        self.readback = dict(readback or {})
        self.readback_error = readback_error
        self.drop_emoji_on_readback = drop_emoji_on_readback
        self.get_calls = 0

    async def get_messages(self, entity, ids=None):
        self.get_calls += 1
        out = []
        for i in ids:
            if self.readback_error and i in self.edited_ids:
                raise OSError("read-back failed")
            if i in self.readback:
                out.append(self.readback[i])
            else:
                message = self.messages.get(i)
                if message is not None and self.drop_emoji_on_readback \
                        and i in self.edited_ids:
                    stripped = FakeMessage(message.id, message.message)
                    stripped.entities = [
                        e for e in message.entities
                        if not is_custom_emoji(e)
                    ]
                    message = stripped
                out.append(message)
        return out

    async def iter_messages(self, entity, wait_time=None, limit=None):
        for message in self.messages.values():
            yield message

    async def edit_message(self, entity, message_id, text, **kwargs):
        if not isinstance(entity, str) or entity != CHANNEL:
            # Guards the peer-shadowing regression: the CHANNEL peer must
            # be passed to every edit, never a formatting entity.
            raise AssertionError("edit_message received a non-channel peer")
        message = self.messages[message_id]
        message.message = text
        message.entities = list(kwargs.get("formatting_entities") or [])
        self.edits.append((message_id, text, kwargs.get("formatting_entities")))
        self.peers.append(entity)
        self.edited_ids.add(message_id)


def _outcomes(client, pairs, ids, **kwargs):
    captured = []

    async def on_result(outcome, mid):
        captured.append((outcome, mid))

    counters = run(engine.replace_posts(
        client, CHANNEL, pairs, ids,
        on_result=on_result,
        cancel_event=asyncio.Event(),
        edit_delay=0.0,
        **kwargs,
    ))
    return counters, captured


def test_flow_unsafe_match_skipped_safe_match_applied():
    msg_safe = FakeMessage(1, "old.com " + GRIN, [emoji_entity("old.com " + GRIN, 8, DOC_1)])
    # This post matched during the scan: its custom emoji decorates exactly
    # the OLD text, so the replacement would destroy it -> skipped.
    msg_unsafe = FakeMessage(2, "x old.com", [
        MessageEntityCustomEmoji(offset=2, length=7, document_id=DOC_2),
    ])
    client = FakeClient([msg_safe, msg_unsafe])
    counters, captured = _outcomes(client, [Pair("old.com", "new.com")], [1, 2])

    assert counters.updated == 1
    assert counters.skipped == 1
    assert counters.emoji_messages == 2
    assert counters.emoji_protection_skips == 1
    assert counters.emoji_preserved_messages == 1
    assert counters.emoji_entities_preserved == 1
    kinds = {(o.kind, o.code) for o, _ in captured}
    assert ("updated", "") in kinds
    assert ("skipped", "emoji_protected") in kinds
    # The unsafe message is completely untouched: emoji and text intact.
    assert msg_unsafe.message == "x old.com"
    assert msg_unsafe.entities[0].document_id == DOC_2
    assert client.peers == [CHANNEL]          # channel peer used for the edit
    assert msg_safe.message == "new.com " + GRIN
    assert msg_safe.entities[0].document_id == DOC_1


def test_flow_all_matches_unsafe_leaves_post_completely_untouched():
    msg = FakeMessage(1, "top " + GRIN + " post", [emoji_entity("top " + GRIN + " post", 4, DOC_1)])
    client = FakeClient([msg])
    counters, captured = _outcomes(client, [Pair("top " + GRIN + " post", "x")], [1])

    assert counters.updated == 0
    assert counters.skipped == 1
    assert counters.emoji_protection_skips == 1
    assert client.edits == []                 # no edit at all
    assert msg.message == "top " + GRIN + " post"
    assert msg.entities[0].document_id == DOC_1
    assert msg.entities[0].offset == utf16_offsets(msg.message)[4]
    assert captured[0][0].detail == "1 unsafe match(es)"


def test_flow_readback_confirms_preservation():
    text = "old.com " + GRIN
    msg = FakeMessage(1, text, [emoji_entity(text, 8, DOC_1)])
    client = FakeClient([msg])
    counters, captured = _outcomes(client, [Pair("old.com", "n.io")], [1])

    outcome = captured[0][0]
    assert outcome.kind == "updated"
    assert outcome.emoji_verify == "confirmed"
    assert outcome.emoji_confirmed == 1
    assert counters.emoji_entities_preserved == 1
    assert counters.emoji_preserved_messages == 1
    assert counters.emoji_verify_failures == 0
    # One batch fetch + one verification read-back.
    assert client.get_calls == 2
    assert emoji_fingerprints(msg.message, msg.entities) == [(DOC_1, GRIN)]


def test_flow_readback_detects_damaged_emoji():
    text = "old.com " + GRIN
    msg = FakeMessage(1, text, [emoji_entity(text, 8, DOC_1)])
    client = FakeClient([msg], drop_emoji_on_readback=True)
    counters, captured = _outcomes(client, [Pair("old.com", "n.io")], [1])

    outcome = captured[0][0]
    assert outcome.kind == "updated"          # Telegram accepted the edit...
    assert outcome.emoji_verify == "failed"   # ...but the emoji did not survive
    assert counters.emoji_verify_failures == 1
    assert counters.emoji_entities_preserved == 0


def test_flow_readback_unavailable_counts_as_unverified():
    text = "old.com " + GRIN
    msg = FakeMessage(1, text, [emoji_entity(text, 8, DOC_1)])
    client = FakeClient([msg], readback_error=True)
    counters, captured = _outcomes(client, [Pair("old.com", "n.io")], [1])

    outcome = captured[0][0]
    assert outcome.kind == "updated"
    assert outcome.emoji_verify == "unverified"
    assert counters.emoji_verify_unverified == 1
    assert counters.emoji_entities_preserved == 0  # never claim without proof


def test_flow_no_readback_for_posts_without_emojis():
    msg = FakeMessage(1, "plain old.com text")
    client = FakeClient([msg])
    counters, captured = _outcomes(client, [Pair("old.com", "new.com")], [1])
    assert captured[0][0].kind == "updated"
    assert captured[0][0].emoji_verify == ""
    assert counters.emoji_messages == 0
    assert client.get_calls == 1              # batch fetch only


def test_flow_multiple_emojis_all_confirmed():
    text = "old.com " + GRIN + " mid " + ROCKET + " old.com"
    msg = FakeMessage(1, text, [
        emoji_entity(text, 8, DOC_1),
        emoji_entity(text, 15, DOC_2),
    ])
    client = FakeClient([msg])
    counters, captured = _outcomes(client, [Pair("old.com", "new.com")], [1])

    outcome = captured[0][0]
    assert outcome.emoji_verify == "confirmed"
    assert outcome.emoji_confirmed == 2
    assert counters.emoji_entities_preserved == 2
    docs = {e.document_id for e in msg.entities if is_custom_emoji(e)}
    assert docs == {DOC_1, DOC_2}
    assert msg.message.count(GRIN) == 1 and msg.message.count(ROCKET) == 1


def test_flow_protection_disabled_is_honoured():
    text = "pre " + GRIN + " post"
    msg = FakeMessage(1, text, [emoji_entity(text, 4, DOC_1)])
    client = FakeClient([msg])
    counters, captured = _outcomes(
        client, [Pair("pre " + GRIN + " post", "x")], [1], protect_custom_emoji=False
    )
    assert counters.updated == 1
    assert counters.emoji_protection_skips == 0
    assert captured[0][0].emoji_verify == ""  # no verification when OFF
    assert msg.message == "x"


def test_flow_formatting_unsafe_counts_entity_failure():
    text = "bold old.com tail"

    class Unremappable:
        def __init__(self) -> None:
            self.offset = 0
            self.length = 4

        def to_dict(self) -> Dict[str, Any]:
            return {"_": "Unremappable", "offset": 0, "length": 4, "oops": object()}

    msg = FakeMessage(1, text, [Unremappable()])
    client = FakeClient([msg])
    counters, captured = _outcomes(client, [Pair("old.com", "new.com")], [1])

    assert captured[0][0].kind == "skipped"
    assert captured[0][0].code == "formatting_unsafe"
    assert counters.formatting_unsafe_messages == 1
    assert client.edits == []                 # message never corrupted


def test_flow_scan_never_edits_and_matches_with_emojis():
    safe = FakeMessage(1, "old.com " + GRIN, [emoji_entity("old.com " + GRIN, 8, DOC_1)])
    client = FakeClient([safe])
    outcome = run(engine.scan_channel(
        client, CHANNEL, [Pair("old.com", "new.com")],
        on_progress=lambda counters: asyncio.sleep(0),
        progress_every=1, cancel_event=asyncio.Event(),
    ))
    assert client.edits == []
    assert outcome.matched_ids == [1]


# ----------------------------------------------------------------------
# report rendering
# ----------------------------------------------------------------------


def test_premium_emoji_protection_report_rendering():
    from app.ui import text as ui

    report = ui.premium_emoji_protection_report(
        messages_with_emojis=25,
        emojis_preserved=38,
        unsafe_skipped=4,
        replacements_completed=120,
        preserved_messages=20,
        entity_failures=1,
        unverified=2,
    )
    lines = report.splitlines()
    assert "ᴘʀᴇᴍɪᴜᴍ ᴇᴍᴏᴊɪ ᴘʀᴏᴛᴇᴄᴛɪᴏɴ" in lines[0]
    assert any(line.endswith(": 25") for line in lines)
    assert any(line.endswith(": 38") for line in lines)
    assert any(line.endswith(": 4") for line in lines)
    assert any(line.endswith(": 120") for line in lines)
    assert any(": 1" in line for line in lines)     # failures
    assert any(": 2" in line for line in lines)     # unverified
    # no emojis in the UI
    assert all(ord(ch) < 0x1F000 or 0x2000 <= ord(ch) <= 0x206F for ch in report)


def test_final_report_includes_emoji_section_when_relevant():
    from app.ui import text as ui

    plain = ui.final_report(
        "completed", "-100123", total_scanned=10, matching_posts=2,
        updated=2, failed=0, total_pairs=1,
    )
    assert "ᴘʀᴇᴍɪᴜᴍ ᴇᴍᴏᴊɪ" not in plain

    sectioned = ui.final_report(
        "completed", "-100123", total_scanned=10, matching_posts=2,
        updated=2, failed=0, total_pairs=1,
        emoji_report=ui.premium_emoji_protection_report(
            messages_with_emojis=1, emojis_preserved=1, unsafe_skipped=0,
            replacements_completed=2,
        ),
    )
    assert "ᴘʀᴇᴍɪᴜᴍ ᴇᴍᴏᴊɪ ᴘʀᴏᴛᴇᴄᴛɪᴏɴ" in sectioned


def test_reason_text_for_emoji_protected():
    from app.ui import text as ui

    rendered = ui.reason_text("emoji_protected")
    assert "ᴘʀᴇᴍɪᴜᴍ ᴇᴍᴏᴊɪ" in rendered


def test_sample_protected_post_rendering():
    from app.ui import text as ui

    line = ui.sample_protected_post(42, 2)
    assert line.startswith("ᴘᴏꜱᴛ 42:")
    assert "2" in line


# ----------------------------------------------------------------------
# configuration
# ----------------------------------------------------------------------


def test_config_defaults_to_protection_on():
    from app.config import Config

    config = Config(
        BOT_TOKEN="t", API_ID=1, API_HASH="h",
        MONGO_URI="m", SESSION_ENCRYPTION_KEY="k",
    )
    assert config.PROTECT_CUSTOM_EMOJI is True


def test_config_env_switch(monkeypatch):
    from app.config import Config

    env = {
        "BOT_TOKEN": "t", "API_ID": "1", "API_HASH": "h",
        "MONGO_URI": "m", "SESSION_ENCRYPTION_KEY": "k",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("PROTECT_CUSTOM_EMOJI", raising=False)
    assert Config.from_env().PROTECT_CUSTOM_EMOJI is True

    monkeypatch.setenv("PROTECT_CUSTOM_EMOJI", "0")
    assert Config.from_env().PROTECT_CUSTOM_EMOJI is False

    monkeypatch.setenv("PROTECT_CUSTOM_EMOJI", "false")
    assert Config.from_env().PROTECT_CUSTOM_EMOJI is False

    monkeypatch.setenv("PROTECT_CUSTOM_EMOJI", "1")
    assert Config.from_env().PROTECT_CUSTOM_EMOJI is True
