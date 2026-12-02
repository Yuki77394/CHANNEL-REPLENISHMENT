"""UI typography tests: small-caps mapping, exact spec strings, no emojis."""
from __future__ import annotations

import re
from pathlib import Path

from app.ui import text as ui
from app.utils.helpers import mask_phone, progress_bar

# Emoji-ish Unicode ranges. The whitelist contains the exact symbols the UI
# spec allows: ‹ › × ✓ • ─ → ≡ ＋ − and the block-element bar character.
_FORBIDDEN_PATTERN = re.compile(
    "["
    "\U0001F000-\U0001FAFF"   # symbols, pictographs, emoji
    "\U0001F1E6-\U0001F1FF"   # regional indicators (flags)
    "\u2600-\u27BF"           # misc symbols + dingbats (✓ U+2713 whitelisted)
    "\u2B00-\u2BFF"           # arrows and symbols with emoji presentations
    "\uFE00-\uFE0F"           # variation selectors
    "\u200D"                  # zero-width joiner
    "]"
)
_WHITELIST = set("\u2713")  # ✓


def _scan(value: str) -> str:
    for char in value:
        if char in _WHITELIST:
            continue
        if _FORBIDDEN_PATTERN.match(char):
            return f"forbidden symbol {char!r} (U+{ord(char):04X})"
    return ""


def test_small_caps_mapping():
    assert ui.small_caps("SWAGGY REPLACE BOT") == "ꜱᴡᴀɢɢʏ ʀᴇᴘʟᴀᴄᴇ ʙᴏᴛ"
    assert ui.small_caps("NORMAL TEXT REPLACE") == "ɴᴏʀᴍᴀʟ ᴛᴇxᴛ ʀᴇᴘʟᴀᴄᴇ"
    assert ui.small_caps("CONFIRM LOGOUT") == "ᴄᴏɴꜰɪʀᴍ ʟᴏɢᴏᴜᴛ"
    assert ui.small_caps("ADD MORE PAIRS") == "ᴀᴅᴅ ᴍᴏʀᴇ ᴘᴀɪʀꜱ"


def test_small_caps_lowercase_too():
    assert ui.small_caps("Login Account") == "ʟᴏɢɪɴ ᴀᴄᴄᴏᴜɴᴛ"


def test_spec_button_labels():
    assert ui.BTN_LOGIN == "ʟᴏɢɪɴ ᴀᴄᴄᴏᴜɴᴛ"
    assert ui.BTN_LOGOUT == "ʟᴏɢᴏᴜᴛ ᴀᴄᴄᴏᴜɴᴛ"
    assert ui.BTN_START_REPLACEMENT == "ꜱᴛᴀʀᴛ ʀᴇᴘʟᴀᴄᴇᴍᴇɴᴛ"
    assert ui.BTN_ADD_MORE_PAIRS == "＋ ᴀᴅᴅ ᴍᴏʀᴇ ᴘᴀɪʀꜱ"
    assert ui.BTN_DONE == "✓ ᴅᴏɴᴇ"
    assert ui.BTN_BACK == "‹ ʙᴀᴄᴋ"
    assert ui.BTN_CANCEL == "× ᴄᴀɴᴄᴇʟ"
    assert ui.BTN_LINK_REPLACE == "ʟɪɴᴋ ʀᴇᴘʟᴀᴄᴇ"
    assert ui.BTN_USERNAME_REPLACE == "ᴜꜱᴇʀɴᴀᴍᴇ ʀᴇᴘʟᴀᴄᴇ"
    assert ui.BTN_TEXT_REPLACE == "ɴᴏʀᴍᴀʟ ᴛᴇxᴛ ʀᴇᴘʟᴀᴄᴇ"
    assert ui.BTN_CONFIRM_LOGOUT == "✓ ᴄᴏɴꜰɪʀᴍ ʟᴏɢᴏᴜᴛ"
    assert ui.BTN_CONFIRM_REPLACE == "✓ ᴄᴏɴꜰɪʀᴍ ʀᴇᴘʟᴀᴄᴇ"
    assert ui.BTN_VIEW_FAILED == "ᴠɪᴇᴡ ꜰᴀɪʟᴇᴅ ᴘᴏꜱᴛꜱ"
    assert ui.BTN_BACK_TO_MENU == "ʙᴀᴄᴋ ᴛᴏ ᴍᴀɪɴ ᴍᴇɴᴜ"


def test_title_matches_spec():
    assert ui.TITLE == "ꜱᴡᴀɢɢʏ ʀᴇᴘʟᴀᴄᴇ ʙᴏᴛ"


def test_no_emoji_in_ui_source():
    """Scan the whole UI module source for emojis (the bot must never
    render one, so none may exist even in string literals)."""
    source = Path(ui.__file__).read_text(encoding="utf-8")
    hit = _scan(source)
    assert not hit, hit


def test_no_emoji_in_keyboard_source():
    from app.ui import keyboards  # noqa: F401  (import check requires aiogram)

    source = Path(keyboards.__file__).read_text(encoding="utf-8")
    hit = _scan(source)
    assert not hit, hit


def test_user_data_not_restyled():
    """User-entered URLs/IDs/phone numbers must appear verbatim in renders."""
    url = "https://OldSite.com/Register?Code=111"
    from app.engine.parser import Pair

    body = ui.pairs_review("link", [Pair(url, "https://new.com")], [], [])
    assert url in body  # original casing preserved
    channel_text = ui.channel_verified("link", "-100123456789", "My Channel")
    assert "-100123456789" in channel_text


def test_progress_bar_format():
    assert progress_bar(5, 10) == "[█████─────] 50%"
    assert progress_bar(0, 0) == "[──────────] 0%"
    assert progress_bar(10, 10) == "[██████████] 100%"
    assert progress_bar(3, 10) == "[███───────] 30%"


def test_mask_phone():
    assert mask_phone("+919876543210") == "+91••••••3210"
    assert mask_phone("919876543210") == "+91••••••3210"
    assert mask_phone("") == ""
