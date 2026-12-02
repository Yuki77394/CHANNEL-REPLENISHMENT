"""Channel access verification uses the connected user's permissions,
and match detection includes button texts, entity URLs and buttons."""
from __future__ import annotations

import asyncio

from app.engine import replacement as engine
from app.engine.parser import Pair


def run(coro):
    """Run a scenario on a fresh event loop and always close it."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# --- test doubles (duck-type names match the real Telethon TL types) -----

class FakeAdminRights:
    def __init__(self, edit_messages):
        self.edit_messages = edit_messages


class ChannelParticipantCreator:  # noqa: N801 - name is the duck-type key
    admin_rights = None


class ChannelParticipantAdmin:  # noqa: N801 - name is the duck-type key
    def __init__(self, edit_messages):
        self.admin_rights = FakeAdminRights(edit_messages)


class Channel:
    def __init__(self, creator=False):
        self.id = 123456
        self.title = "Test Channel"
        self.creator = creator
        self.broadcast = True


class Chat:
    def __init__(self, creator=True):
        self.id = 999
        self.title = "Group"
        self.creator = creator


class FakeGetParticipantResult:
    def __init__(self, participant):
        self.participant = participant


class FakeClient:
    """Captures the GetParticipant request to emulate the user's rights."""

    def __init__(self, participant):
        self._participant = participant
        self.checked_with = None

    async def __call__(self, request):
        self.checked_with = request
        return FakeGetParticipantResult(self._participant)


# --- permission verification ---------------------------------------------

def test_channel_creator_can_edit():
    client = FakeClient(ChannelParticipantCreator())
    allowed, reason = run(engine.verify_edit_permission(client, Channel(creator=True)))
    assert allowed and reason == ""


def test_channel_admin_with_edit_right():
    client = FakeClient(ChannelParticipantAdmin(edit_messages=True))
    allowed, reason = run(engine.verify_edit_permission(client, Channel()))
    assert allowed


def test_channel_admin_without_edit_right():
    client = FakeClient(ChannelParticipantAdmin(edit_messages=False))
    allowed, reason = run(engine.verify_edit_permission(client, Channel()))
    assert not allowed and reason == "no_edit_right"


def test_plain_participant_denied():
    class Plain:
        admin_rights = None

    client = FakeClient(Plain())
    allowed, reason = run(engine.verify_edit_permission(client, Channel()))
    assert not allowed and reason == "not_admin"


def test_group_creator_allowed():
    client = FakeClient(ChannelParticipantCreator())
    allowed, reason = run(engine.verify_edit_permission(client, Chat(creator=True)))
    assert allowed


def test_unsupported_peer_denied():
    client = FakeClient(ChannelParticipantCreator())
    allowed, reason = run(engine.verify_edit_permission(client, object()))
    assert not allowed and reason == "unsupported_peer"


# --- matching scope -------------------------------------------------------

def _message(text="", markup=None, entities=None):
    message = type("M", (), {})()
    message.message = text
    message.reply_markup = markup
    message.entities = entities or []
    message.action = None
    message.poll = None
    message.game = None
    return message


def test_match_includes_button_url_and_text():
    from telethon.tl.types import KeyboardButtonRow, ReplyInlineMarkup

    class Btn:
        def __init__(self, text, url=None):
            self.text = text
            self.url = url

    markup = ReplyInlineMarkup(rows=[KeyboardButtonRow(buttons=[Btn("Join", "https://old.com/x")])])
    message = _message("plain body without old value", markup=markup)
    assert engine.has_any_match(message, ["old.com"])
    assert not engine.has_any_match(message, ["nothing-else.com"])


def test_match_includes_hidden_entity_url():
    from telethon.tl.types import MessageEntityTextUrl

    entities = [MessageEntityTextUrl(offset=0, length=4, url="https://old.com/hidden")]
    message = _message("clean visible text", entities=entities)
    assert engine.has_any_match(message, ["old.com"])


# --- markup updates -------------------------------------------------------

def test_button_url_updated_by_markup_builder():
    from telethon.tl.types import KeyboardButtonRow, KeyboardButtonUrl, ReplyInlineMarkup

    markup = ReplyInlineMarkup(rows=[KeyboardButtonRow(buttons=[
        KeyboardButtonUrl(text="Visit old.com", url="https://old.com/register?code=1")
    ])])
    new_markup, changed = engine.build_updated_markup(markup, [Pair("old.com", "new.com")])
    assert changed
    button = new_markup.rows[0].buttons[0]
    assert button.text == "Visit new.com"
    assert button.url == "https://new.com/register?code=1"


def test_markup_untouched_when_no_match():
    from telethon.tl.types import KeyboardButtonRow, KeyboardButtonUrl, ReplyInlineMarkup

    markup = ReplyInlineMarkup(rows=[KeyboardButtonRow(buttons=[
        KeyboardButtonUrl(text="Visit", url="https://example.com")
    ])])
    new_markup, changed = engine.build_updated_markup(markup, [Pair("old.com", "new.com")])
    assert not changed and new_markup is None


def test_callback_button_label_updated_data_kept():
    from telethon.tl.types import KeyboardButtonCallback, KeyboardButtonRow, ReplyInlineMarkup

    markup = ReplyInlineMarkup(rows=[KeyboardButtonRow(buttons=[
        KeyboardButtonCallback(text="old.com button", data=b"abc")
    ])])
    new_markup, changed = engine.build_updated_markup(markup, [Pair("old.com", "new.com")])
    assert changed  # label updated, callback data preserved
    button = new_markup.rows[0].buttons[0]
    assert button.text == "new.com button"
    assert button.data == b"abc"
