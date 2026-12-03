"""All bot-facing text, rendered in Unicode SMALL-CAPS typography.

Rules enforced by this module (project UI spec):
- Every user-facing string is small-caps; nothing mixes random fonts.
- User-entered data (URLs, usernames, channel IDs, phone numbers, pair
  values, Telegram error details) is rendered verbatim and never restyled.
- No emojis anywhere; only clean typography symbols (‹ › + − × ✓ • | ─ → ≡).

Strings are written in normal text and converted once at import time so the
source stays readable and the mapping stays consistent.
"""
from __future__ import annotations

from typing import Iterable, List, Sequence

from app.engine.parser import Pair, ParseIssue
from app.utils.helpers import clamp, progress_bar

# --------------------------------------------------------------------------
# Small-caps conversion
# --------------------------------------------------------------------------

_SMALL_CAPS_MAP = str.maketrans(
    {
        "A": "ᴀ", "B": "ʙ", "C": "ᴄ", "D": "ᴅ", "E": "ᴇ", "F": "ꜰ", "G": "ɢ",
        "H": "ʜ", "I": "ɪ", "J": "ᴊ", "K": "ᴋ", "L": "ʟ", "M": "ᴍ", "N": "ɴ",
        "O": "ᴏ", "P": "ᴘ", "Q": "q",  # no small-cap Q exists in Unicode; kept plain like x
        "R": "ʀ", "S": "ꜱ", "T": "ᴛ", "U": "ᴜ", "V": "ᴠ", "W": "ᴡ",
        "X": "x",  # no small-cap X exists in Unicode (matches the spec's ᴛᴇxᴛ)
        "Y": "ʏ", "Z": "ᴢ",
        "a": "ᴀ", "b": "ʙ", "c": "ᴄ", "d": "ᴅ", "e": "ᴇ", "f": "ꜰ", "g": "ɢ",
        "h": "ʜ", "i": "ɪ", "j": "ᴊ", "k": "ᴋ", "l": "ʟ", "m": "ᴍ", "n": "ɴ",
        "o": "ᴏ", "p": "ᴘ", "q": "q", "r": "ʀ", "s": "ꜱ", "t": "ᴛ", "u": "ᴜ",
        "v": "ᴠ", "w": "ᴡ", "x": "x", "y": "ʏ", "z": "ᴢ",
    }
)


def small_caps(text: str) -> str:
    """Convert UI text to Unicode small caps. User data must NOT pass
    through this function (user data policy: preserve values exactly)."""
    return (text or "").translate(_SMALL_CAPS_MAP)


# --------------------------------------------------------------------------
# Layout primitives
# --------------------------------------------------------------------------

SEP = "─" * 22
SEP_THIN = "─" * 12

TITLE = small_caps("SWAGGY REPLACE BOT")


def _line(*parts: str) -> str:
    # Keep explicit empty strings as blank spacer lines; drop only None.
    return "\n".join("" if p is None else p for p in parts)


# --------------------------------------------------------------------------
# Button labels
# --------------------------------------------------------------------------

BTN_LOGIN = small_caps("LOGIN ACCOUNT")
BTN_START_REPLACEMENT = small_caps("START REPLACEMENT")
BTN_LOGOUT = small_caps("LOGOUT ACCOUNT")
BTN_LINK_REPLACE = small_caps("LINK REPLACE")
BTN_USERNAME_REPLACE = small_caps("USERNAME REPLACE")
BTN_TEXT_REPLACE = small_caps("NORMAL TEXT REPLACE")
BTN_ADD_MORE_PAIRS = "＋ " + small_caps("ADD MORE PAIRS")
BTN_EDIT_PAIR = small_caps("EDIT PAIR")
BTN_DELETE_PAIR = small_caps("DELETE PAIR")
BTN_DONE = "✓ " + small_caps("DONE")
BTN_BACK = "‹ " + small_caps("BACK")
BTN_CANCEL = "× " + small_caps("CANCEL")
BTN_CONFIRM_LOGOUT = "✓ " + small_caps("CONFIRM LOGOUT")
BTN_CONFIRM_REPLACE = "✓ " + small_caps("CONFIRM REPLACE")
BTN_EDIT_PAIRS = small_caps("EDIT PAIRS")
BTN_VIEW_FAILED = small_caps("VIEW FAILED POSTS")
BTN_BACK_TO_MENU = small_caps("BACK TO MAIN MENU")
BTN_CONFIRM_CANCEL = "✓ " + small_caps("CONFIRM CANCEL")
BTN_KEEP_CHANNEL = "✓ " + small_caps("KEEP CHANNEL")
BTN_CHANGE_CHANNEL = "× " + small_caps("CHANGE CHANNEL")
BTN_EDIT_OLD = small_caps("EDIT OLD VALUE")
BTN_EDIT_NEW = small_caps("EDIT NEW VALUE")
BTN_CONFIRM_DELETE = "✓ " + small_caps("CONFIRM DELETE")
BTN_CANCEL_LOGIN = "× " + small_caps("CANCEL LOGIN")
BTN_STOP_ACTIVE_JOB = "× " + small_caps("STOP ACTIVE JOB")
BTN_CONTINUE = "‹ " + small_caps("CONTINUE")
BTN_RESEND_OTP = "↻ " + small_caps("RESEND")

# --------------------------------------------------------------------------
# Mode labels
# --------------------------------------------------------------------------

MODE_LABELS = {
    "link": BTN_LINK_REPLACE,
    "username": BTN_USERNAME_REPLACE,
    "text": BTN_TEXT_REPLACE,
}

MODE_EXAMPLES = {
    "link": (
        "OLD: https://oldsite1.com/register?code=111\n"
        "NEW: https://newsite1.com/register?code=222\n"
        "\n"
        "OLD: https://oldsite2.com/register?code=333\n"
        "NEW: https://newsite2.com/register?code=444"
    ),
    "username": (
        "OLD: @OLDNAME1\n"
        "NEW: @NEWNAME1\n"
        "\n"
        "OLD: @OLDNAME2\n"
        "NEW: @NEWNAME2"
    ),
    "text": (
        "OLD: OLD PROMO CODE\n"
        "NEW: NEW PROMO CODE\n"
        "\n"
        "OLD: OLD WEBSITE NAME\n"
        "NEW: NEW WEBSITE NAME"
    ),
}

MODE_NOUNS = {
    "link": small_caps("links"),
    "username": small_caps("usernames"),
    "text": small_caps("text values"),
}


def mode_label(mode: str) -> str:
    return MODE_LABELS.get(mode, mode)


# --------------------------------------------------------------------------
# Issue rendering (parser / validation)
# --------------------------------------------------------------------------

_ISSUE_TEXT = {
    "missing_new": small_caps("missing NEW value"),
    "orphan_new": small_caps("NEW value without an OLD value"),
    "empty_old": small_caps("OLD value is empty"),
    "empty_new": small_caps("NEW value is empty"),
    "value_too_long": small_caps("value exceeds the maximum length"),
    "unexpected_line": small_caps("unrecognized line (expected OLD: or NEW:)"),
    "duplicate_old": small_caps("duplicate OLD value (case-insensitive)"),
    "pair_limit": small_caps("total pair limit reached"),
    "message_pair_limit": small_caps("too many pairs in one message"),
    "identical_values": small_caps("OLD and NEW values are identical"),
    "overlapping_olds": small_caps("OLD value overlaps another OLD value; the longest match is applied"),
}

_LABEL_ERROR = small_caps("ERROR")
_LABEL_WARNING = small_caps("WARNING")


def render_issues(issues: Sequence[ParseIssue], kind: str) -> List[str]:
    prefix = _LABEL_ERROR if kind == "error" else _LABEL_WARNING
    lines: List[str] = []
    for issue in issues:
        base = _ISSUE_TEXT.get(issue.code, small_caps(issue.code))
        detail = f" ({issue.detail})" if issue.detail else ""
        if issue.ref is not None:
            detail += f" [{small_caps('pair')} {issue.ref + 1}]"
        lines.append(f"• {prefix}: {base}{detail}")
    return lines


# --------------------------------------------------------------------------
# Pair rendering (values are user data: always verbatim)
# --------------------------------------------------------------------------

def render_pair_block(index: int, pair: Pair, value_width: int = 120) -> str:
    return _line(
        f"{small_caps('Pair')} {index + 1}:",
        f"{small_caps('OLD')}: {clamp(pair.old, value_width)}",
        f"{small_caps('NEW')}: {clamp(pair.new, value_width)}",
    )


def render_pairs_block(pairs: Sequence[Pair], limit: int) -> str:
    lines: List[str] = []
    shown = pairs[:limit]
    for index, pair in enumerate(shown):
        lines.append(render_pair_block(index, pair))
    if len(pairs) > limit:
        lines.append(f"+ {small_caps('more pairs not shown')}: {len(pairs) - limit}")
    return "\n\n".join(lines)


# --------------------------------------------------------------------------
# Screens
# --------------------------------------------------------------------------

def welcome(*, connected: bool, masked_phone: str = "", active_job: bool = False) -> str:
    status = small_caps("CONNECTED") if connected else small_caps("NOT CONNECTED")
    status_line = f"{small_caps('Account Status')}: {status}"
    if connected and masked_phone:
        status_line += f" ({masked_phone})"
    body = _line(
        TITLE,
        SEP,
        small_caps("Welcome to SWAGGY REPLACE BOT."),
        "",
        small_caps(
            "Manage and replace links, usernames and normal text "
            "in your Telegram channel posts."
        ),
        "",
        status_line,
    )
    if active_job:
        body += "\n" + small_caps("An operation is currently running.")
    return body


def login_phone_prompt() -> str:
    return _line(
        f"{small_caps('LOGIN ACCOUNT')} — {small_caps('step 1/3')}",
        SEP,
        small_caps("Enter your Telegram phone number in international format."),
        "",
        "+919876543210",
        "",
        small_caps("A login code will be sent to your Telegram app."),
    )


def login_otp_prompt(masked_phone: str) -> str:
    return _line(
        f"{small_caps('LOGIN ACCOUNT')} — {small_caps('step 2/3')}",
        SEP,
        small_caps("Enter the login code you received from Telegram."),
        f"{small_caps('Account')}: {masked_phone or '-'}",
        "",
        small_caps("The code is never stored or logged."),
    )


# Delivery-method-aware Step 2 text. Telegram decides WHERE the login code
# is delivered (app chat 777000, SMS, phone call, Fragment, email...); the
# old prompt always said "received from Telegram" which led users to wait
# in the 777000 service chat even when Telegram had routed the code to SMS
# or a call. These variants tell the user exactly where to look, based on
# the SentCode.type returned by Telegram's API.
_DELIVERY_HINTS = {
    "app": "Open the Telegram app. The code is in the chat with the official "
           "Telegram service account (chat 777000).",
    "sms": "Telegram is sending the code as an SMS text message to this phone "
           "number. Check your SMS inbox.",
    "call": "Telegram will call this phone number and read the code aloud. "
            "Answer the call.",
    "flash_call": "Telegram will place a missed call to this phone number. "
                  "The last digits of the calling number are the code.",
    "missed_call": "Telegram will place a missed call; the code is derived "
                  "from the calling number prefix. Check your missed calls.",
    "fragment": "Telegram routed the code to Fragment. Open the URL Telegram "
                "provided to view it.",
    "email": "Telegram sent the code to your recovery email. Check that "
             "inbox (the masked pattern shown by Telegram indicates which).",
    "email_setup": "Telegram requires you to set up a recovery email before "
                   "this login can continue. Do that in the Telegram app first.",
    "firebase_sms": "Telegram is sending the code by SMS verified through "
                    "Firebase. Check your SMS inbox.",
    "sms_phrase": "Telegram is sending an SMS containing a phrase. Enter the "
                  "code shown in the SMS.",
    "sms_word": "Telegram is sending an SMS containing a word. Enter the code "
                "shown in the SMS.",
}


def login_otp_prompt_with_delivery(masked_phone: str, delivery: str,
                                   code_length: int | None = None) -> str:
    """Step 2 prompt that reflects the ACTUAL delivery method Telegram chose.

    ``delivery`` is the lowercase token from login_diag.classify_delivery
    (app/sms/call/flash_call/missed_call/fragment/email/...). When the token
    is unknown we fall back to a neutral, honest message instead of claiming
    the code is in the app chat. ``code_length`` (optional) is shown so the
    user knows how many digits to expect.
    """
    hint = _DELIVERY_HINTS.get(delivery)
    if hint is None:
        hint = ("Telegram accepted the code request. Check the Telegram app, "
                "your SMS inbox and missed calls for the login code.")
    length_line = ""
    if code_length is not None and code_length:
        length_line = f"{small_caps('Code length')}: {code_length}"
    parts = [
        f"{small_caps('LOGIN ACCOUNT')} — {small_caps('step 2/3')}",
        SEP,
        small_caps("Telegram accepted the login code request."),
        f"{small_caps('Account')}: {masked_phone or '-'}",
        small_caps(hint),
    ]
    if length_line:
        parts.append(length_line)
    parts += [
        "",
        small_caps("The code is never stored or logged."),
        small_caps("If no code arrives, use RESEND to request it again."),
    ]
    return _line(*parts)


def login_delivery_unknown(masked_phone: str) -> str:
    """Shown when Telegram returned a SentCode but with an unrecognized
    delivery type: be honest that we cannot promise where it landed."""
    return _line(
        f"{small_caps('LOGIN ACCOUNT')} — {small_caps('step 2/3')}",
        SEP,
        small_caps("Telegram accepted the login code request."),
        f"{small_caps('Account')}: {masked_phone or '-'}",
        "",
        small_caps("The exact delivery method was not recognized."),
        small_caps("Check the Telegram app, your SMS inbox and missed calls."),
        "",
        small_caps("The code is never stored or logged."),
    )


def login_otp_request_failed(stage_label: str) -> str:
    """Shown when send_code_request itself failed: the user is NOT moved to
    Step 2 (no fake 'code sent' success)."""
    return _line(
        f"{small_caps('LOGIN ACCOUNT')} — {small_caps('step 1/3')}",
        SEP,
        small_caps("Telegram did not accept the login code request."),
        small_caps(stage_label),
        "",
        small_caps("No code was sent. Please try again."),
        small_caps("If it repeats, check the phone number and try later."),
    )


def login_credentials_invalid() -> str:
    """Shown when API_ID/API_HASH are rejected by Telegram (AuthKey errors
    / invalid app). Distinct from a normal failure so the operator can tell
    the credentials are the problem, not the user's account."""
    return _line(
        f"{small_caps('LOGIN ACCOUNT')} — {small_caps('step 1/3')}",
        SEP,
        small_caps("Telegram rejected the application credentials."),
        "",
        small_caps("The API_ID / API_HASH configured for this bot are not "
                   "valid for this account."),
        small_caps("Contact the bot operator; this cannot be fixed from chat."),
    )


def login_password_prompt() -> str:
    return _line(
        f"{small_caps('LOGIN ACCOUNT')} — {small_caps('step 3/3')}",
        SEP,
        small_caps("Enter your Telegram two-step verification password."),
        "",
        small_caps("Your password is never stored, logged or saved anywhere."),
    )


def login_in_progress() -> str:
    return _line(
        small_caps("A login is already in progress."),
        small_caps("Continue by entering the requested information."),
    )


def login_already_connected(masked_phone: str) -> str:
    return _line(
        small_caps("Your Telegram account is already connected."),
        f"{small_caps('Account Status')}: {small_caps('CONNECTED')} ({masked_phone})",
        small_caps("Use Logout Account before connecting a different account."),
    )


def account_connected(masked_phone: str) -> str:
    return _line(
        small_caps("ACCOUNT CONNECTED SUCCESSFULLY"),
        SEP,
        f"{small_caps('Account Status')}: {small_caps('CONNECTED')} ({masked_phone})",
    )


def logout_confirm(masked_phone: str) -> str:
    return _line(
        small_caps("LOGOUT ACCOUNT"),
        SEP,
        small_caps("Are you sure you want to disconnect your Telegram account?"),
        f"{small_caps('Connected account')}: {masked_phone or '-'}",
    )


def account_disconnected() -> str:
    return _line(
        small_caps("YOUR TELEGRAM ACCOUNT HAS BEEN DISCONNECTED."),
        SEP,
        small_caps("The session was revoked and removed from storage."),
    )


def select_replacement_type() -> str:
    return _line(
        small_caps("SELECT REPLACEMENT TYPE"),
        SEP,
        small_caps("Choose what you want to replace in the channel posts."),
    )


def channel_prompt(mode: str) -> str:
    return _line(
        f"{mode_label(mode)} — {small_caps('channel')}",
        SEP,
        small_caps("Please enter the Channel ID you want to manage."),
        "",
        "-100123456789",
        "",
        small_caps("Your connected account must have permission to edit posts in this channel."),
        small_caps("Accepted: channel ID (-100...), group ID (-...) or @username."),
    )


def channel_verified(mode: str, channel_id: str, channel_title: str) -> str:
    return _line(
        f"{mode_label(mode)} — {small_caps('channel verified')}",
        SEP,
        f"{small_caps('Channel ID')}: {channel_id}",
        f"{small_caps('Title')}: {clamp(channel_title, 60)}",
        "",
        small_caps("Access and edit permissions confirmed."),
    )


def channel_access_denied(reason: str) -> str:
    reasons = {
        "not_found": small_caps(
            "Channel not found in your account. Make sure you joined the channel and the ID is correct."
        ),
        "not_admin": small_caps(
            "Your connected account is not an admin of this channel."
        ),
        "no_edit_right": small_caps(
            "Your admin rights in this channel do not include editing posts."
        ),
        "unsupported_peer": small_caps(
            "This peer type cannot be managed. Provide a channel, supergroup or group ID."
        ),
        "denied": small_caps(
            "Your connected account cannot access this channel."
        ),
    }
    body = reasons.get(reason, reasons["denied"])
    return _line(
        small_caps("CHANNEL ACCESS PROBLEM"),
        SEP,
        body,
        "",
        small_caps("Nothing was changed. Send another Channel ID to try again."),
    )


def pairs_input_instructions(mode: str, max_per_message: int, max_total: int) -> str:
    example = MODE_EXAMPLES.get(mode, MODE_EXAMPLES["text"])
    noun = MODE_NOUNS.get(mode, small_caps("values"))
    return _line(
        f"{mode_label(mode)} — {small_caps('replacement pairs')}",
        SEP,
        small_caps(f"You can add multiple old and new {noun} in one message."),
        small_caps(f"Paste your replacement pairs using this format (up to {max_per_message} pairs per message, {max_total} total):"),
        "",
        example,
        "",
        small_caps("Values are used exactly as you enter them."),
    )


def pairs_review(
    mode: str,
    pairs: Sequence[Pair],
    errors: Sequence[ParseIssue],
    warnings: Sequence[ParseIssue],
    *,
    display_limit: int = 15,
    note: str = "",
) -> str:
    lines: List[str] = [
        small_caps("REPLACEMENT PAIRS"),
        SEP,
        render_pairs_block(pairs, display_limit),
        "",
        f"{small_caps('Total Pairs')}: {len(pairs)}",
    ]
    error_lines = render_issues(errors, "error")
    warning_lines = render_issues(warnings, "warning")
    if error_lines or warning_lines:
        lines.append(SEP_THIN)
        lines.extend(error_lines)
        lines.extend(warning_lines)
    if note:
        lines.append("")
        lines.append(small_caps(note))
    return "\n".join(lines)


def pair_edit_select(pairs: Sequence[Pair], page: int, pages: int, display_limit: int = 8) -> str:
    start = page * display_limit
    chunk = pairs[start : start + display_limit]
    lines = [
        small_caps("EDIT PAIR"),
        SEP,
        small_caps("Select the pair you want to update."),
    ]
    for offset, pair in enumerate(chunk):
        index = start + offset
        lines.append(
            f"[{index + 1}] {small_caps('OLD')}: {clamp(pair.old, 34)} → {small_caps('NEW')}: {clamp(pair.new, 34)}"
        )
    lines.append(f"{small_caps('Page')}: {page + 1}/{pages}")
    return "\n".join(lines)


def pair_edit_field_prompt(index: int, pair: Pair) -> str:
    return _line(
        f"{small_caps('EDIT PAIR')} {index + 1}",
        SEP,
        f"{small_caps('OLD')}: {clamp(pair.old, 120)}",
        f"{small_caps('NEW')}: {clamp(pair.new, 120)}",
        "",
        small_caps("Choose which value to update."),
    )


def pair_edit_value_prompt(index: int, field: str, current_value: str) -> str:
    label = small_caps("OLD") if field == "old" else small_caps("NEW")
    return _line(
        f"{small_caps('EDIT PAIR')} {index + 1} — {label}",
        SEP,
        f"{small_caps('Current value')}: {clamp(current_value, 200)}",
        "",
        small_caps("Send the new value as a single message."),
    )


def pair_delete_select(pairs: Sequence[Pair], page: int, pages: int, display_limit: int = 8) -> str:
    start = page * display_limit
    chunk = pairs[start : start + display_limit]
    lines = [
        small_caps("DELETE PAIR"),
        SEP,
        small_caps("Select the pair you want to remove."),
    ]
    for offset, pair in enumerate(chunk):
        index = start + offset
        lines.append(
            f"[{index + 1}] {small_caps('OLD')}: {clamp(pair.old, 34)} → {small_caps('NEW')}: {clamp(pair.new, 34)}"
        )
    lines.append(f"{small_caps('Page')}: {page + 1}/{pages}")
    return "\n".join(lines)


def pair_delete_confirm(index: int, pair: Pair) -> str:
    return _line(
        small_caps("DELETE PAIR"),
        SEP,
        f"{small_caps('Pair')} {index + 1}:",
        f"{small_caps('OLD')}: {clamp(pair.old, 120)}",
        f"{small_caps('NEW')}: {clamp(pair.new, 120)}",
        "",
        small_caps("This pair will be removed from the replacement list."),
    )


def scanning_status(
    channel_display: str,
    scanned: int,
    matched: int,
    unsupported: int,
    note: str = "",
) -> str:
    body = _line(
        small_caps("SCANNING CHANNEL POSTS"),
        SEP,
        f"{small_caps('Channel')}: {channel_display}",
        f"{small_caps('Posts scanned')}: {scanned}",
        f"{small_caps('Matching posts')}: {matched}",
        f"{small_caps('Unsupported')}: {unsupported}",
        "",
        small_caps("The scan only reads posts. Nothing is edited yet."),
    )
    if note:
        body += "\n" + note
    return body


def scan_no_matches(channel_display: str, scanned: int) -> str:
    return _line(
        small_caps("SCAN COMPLETED"),
        SEP,
        f"{small_caps('Channel')}: {channel_display}",
        f"{small_caps('Posts scanned')}: {scanned}",
        "",
        small_caps("NO MATCHING POSTS FOUND."),
        "",
        small_caps("Add more pairs, edit the current pairs, or try another channel."),
    )


def preview(
    mode: str,
    channel_display: str,
    pairs: Sequence[Pair],
    matching_posts: int,
    samples: Iterable[str],
    *,
    pair_display_limit: int = 5,
) -> str:
    lines: List[str] = [
        small_caps("REPLACEMENT PREVIEW"),
        SEP,
        f"{small_caps('Mode')}: {mode_label(mode)}",
        f"{small_caps('Channel')}: {channel_display}",
        f"{small_caps('Total Pairs')}: {len(pairs)}",
        f"{small_caps('Matching Posts')}: {matching_posts}",
        "",
        small_caps("Pairs to apply:"),
    ]
    for index, pair in enumerate(pairs[:pair_display_limit]):
        lines.append(f"{small_caps('OLD')}: {clamp(pair.old, 90)}")
        lines.append(f"{small_caps('NEW')}: {clamp(pair.new, 90)}")
        lines.append("")
    if len(pairs) > pair_display_limit:
        lines.append(f"+ {len(pairs) - pair_display_limit} {small_caps('more pairs')}")
        lines.append("")
    sample_list = list(samples)
    if sample_list:
        lines.append(SEP_THIN)
        lines.append(small_caps("Sample matching posts:"))
        lines.extend(sample_list)
    else:
        lines.append(small_caps("Samples are not available for this scan."))
    return "\n".join(lines)


def sample_post(message_id: int, before: str, after: str) -> str:
    return _line(
        f"{small_caps('Post')} {message_id}:",
        f"{small_caps('BEFORE')}: {clamp(before, 110)}",
        f"{small_caps('AFTER')}: {clamp(after, 110)}",
    )


def sample_button_only(message_id: int) -> str:
    return small_caps(f"Post {message_id}: a hidden button link will be updated.")


def sample_protected_post(message_id: int, skipped: int) -> str:
    """Preview line for a post whose every match overlaps premium emojis."""
    return small_caps(
        f"Post {message_id}: replacement skipped by premium emoji protection "
        f"({skipped} unsafe match(es))."
    )


def replacement_progress(
    channel_display: str,
    total_posts: int,
    processed: int,
    updated: int,
    skipped: int,
    failed: int,
    note: str = "",
    *,
    matched: int = 0,
    status: str = "",
) -> str:
    """Live replacement progress message.

    Renders on the SAME Telegram message throughout the job (the
    ProgressReporter edits it in place). Numbers are the real runtime
    counters from the engine, never hardcoded:
    - Total Posts:   number of matched posts to process (matched from scan)
    - Processed:     posts handled so far (updated + skipped + failed)
    - Matched:       posts that matched during the scan (= Total Posts)
    - Successfully Updated: edits Telegram confirmed
    - Skipped / Failed: intentionally not edited / Telegram refused
    - Remaining:     total - processed
    - Progress:      integer percent of completed work (processed / total)

    The bar and the percentage are computed from processed / total so a
    post only advances the bar AFTER it is confirmed (updated/skipped/failed),
    never when the edit is merely started. The optional status line ("Processing
    posts...", "Waiting for rate limit...", etc.) keeps the user informed
    without implying completion.
    """
    total = max(0, int(total_posts))
    proc = max(0, int(processed))
    remaining = max(0, total - proc) if total else 0
    pct = _progress_percent(proc, total)
    lines: List[str] = [
        small_caps("REPLACEMENT IN PROGRESS"),
        SEP,
        f"{small_caps('Channel')}: {channel_display}",
        f"{small_caps('Total Posts')}: {total}",
        f"{small_caps('Processed')}: {proc} / {total}",
        f"{small_caps('Matched')}: {max(0, int(matched))}",
        f"{small_caps('Successfully Replaced')}: {updated}",
        f"{small_caps('Skipped')}: {skipped}",
        f"{small_caps('Failed')}: {failed}",
        f"{small_caps('Remaining')}: {remaining}",
        f"{small_caps('Progress')}: {pct}%",
        progress_bar(proc, total),
    ]
    if status:
        lines.append(small_caps(status))
    if note:
        lines.append(note)
    return "\n".join(lines)


def _progress_percent(done: int, total: int) -> int:
    """Integer percent 0-100; 0 when total is 0 (avoids div-by-zero and never
    shows 100% until everything is processed)."""
    if total <= 0:
        return 0
    p = int(round(done * 100 / total))
    if done and p >= 100 and done < total:
        return 99  # never claim 100% until truly complete
    return max(0, min(100, p))


def floodwait_note(seconds: int) -> str:
    return small_caps(f"TELEGRAM RATE LIMIT: waiting {seconds}s before continuing.")


def cancel_running_confirm(processed: int, updated: int, channel_display: str) -> str:
    return _line(
        small_caps("CANCEL OPERATION?"),
        SEP,
        f"{small_caps('Channel')}: {channel_display}",
        f"{small_caps('Processed so far')}: {processed} ({small_caps('updated')} {updated})",
        "",
        small_caps("Cancelling stops all further edits."),
        small_caps("Posts that were already updated will NOT be reverted."),
    )


def cancel_declined() -> str:
    return small_caps("The operation continues. You can cancel it again any time.")


def cancel_requested() -> str:
    return small_caps("CANCELLATION REQUESTED. Stopping after the current post...")


def final_report(
    status_key: str,
    channel_display: str,
    *,
    total_scanned: int,
    matching_posts: int,
    updated: int,
    failed: int,
    total_pairs: int,
    skipped_breakdown: str = "",
    reason_summary: str = "",
    emoji_report: str = "",
) -> str:
    headers = {
        "completed": small_caps("REPLACEMENT COMPLETED"),
        "cancelled": small_caps("REPLACEMENT CANCELLED"),
        "failed": small_caps("REPLACEMENT FAILED"),
        "interrupted": small_caps("REPLACEMENT INTERRUPTED"),
        "no_matches": small_caps("SCAN COMPLETED - NO MATCHES"),
    }
    header = headers.get(status_key, headers["completed"])
    skipped_total = max(0, total_scanned - updated - failed) if status_key != "no_matches" else 0
    lines: List[str] = [
        header,
        SEP,
        f"{small_caps('Channel ID')}: {channel_display}",
        f"{small_caps('Total Scanned')}: {total_scanned}",
        f"{small_caps('Matching Posts')}: {matching_posts}",
        f"{small_caps('Successfully Updated')}: {updated}",
        f"{small_caps('Skipped')}: {skipped_total}",
        f"{small_caps('Failed')}: {failed}",
        f"{small_caps('Total Replacement Pairs')}: {total_pairs}",
    ]
    if skipped_breakdown:
        lines.append(f"{small_caps('Skipped breakdown')}: {skipped_breakdown}")
    if emoji_report:
        lines.append("")
        lines.append(emoji_report)
    if reason_summary:
        lines.append("")
        lines.append(f"{small_caps('Reason summary')}: {reason_summary}")
    if status_key == "cancelled":
        lines.append("")
        lines.append(small_caps("Already-updated posts remain updated."))
    return "\n".join(lines)


def premium_emoji_protection_report(
    *,
    messages_with_emojis: int,
    emojis_preserved: int,
    unsafe_skipped: int,
    replacements_completed: int,
    preserved_messages: int = 0,
    entity_failures: int = 0,
    unverified: int = 0,
) -> str:
    """PREMIUM EMOJI PROTECTION section of the final report.

    Rendered only when the job actually touched premium emojis or skipped
    unsafe matches. Preservation numbers come exclusively from post-edit
    read-backs confirmed by Telegram (never claimed without confirmation).

    Scope: messages processed by the replacement phase (posts with emojis
    that were never matched are untouched and therefore not listed).
    """
    lines: List[str] = [
        small_caps("PREMIUM EMOJI PROTECTION"),
        SEP_THIN,
        f"{small_caps('Messages containing premium emojis')}: {messages_with_emojis}",
        f"{small_caps('Premium emojis preserved')}: {emojis_preserved}",
        f"{small_caps('Unsafe replacements skipped')}: {unsafe_skipped}",
        f"{small_caps('Other replacements completed')}: {replacements_completed}",
    ]
    if preserved_messages:
        lines.append(
            f"{small_caps('Messages with confirmed preserved emojis')}: {preserved_messages}"
        )
    if entity_failures:
        lines.append(
            f"{small_caps('Entity preservation failures')}: {entity_failures}"
        )
    if unverified:
        lines.append(
            f"{small_caps('Unverified (read-back unavailable)')}: {unverified}"
        )
    return "\n".join(lines)


def skipped_breakdown_text(no_match: int, unsupported: int, unavailable: int, no_change: int) -> str:
    parts = [
        f"{small_caps('no match')} {no_match}",
        f"{small_caps('unsupported')} {unsupported}",
        f"{small_caps('unavailable')} {unavailable}",
        f"{small_caps('no change')} {no_change}",
    ]
    return ", ".join(parts)


def failed_posts(entries: Sequence[str], hidden_count: int) -> str:
    lines: List[str] = [
        small_caps("FAILED POSTS"),
        SEP,
    ]
    lines.extend(entries if entries else [small_caps("No failed posts were recorded.")])
    if hidden_count > 0:
        lines.append(f"+ {small_caps('more not shown')}: {hidden_count}")
    return "\n".join(lines)


def failed_post_line(message_id: int, reason: str) -> str:
    return f"{small_caps('Post')} {message_id}: {reason}"


REASON_TEXT = {
    "no_permission": small_caps("edit permission denied"),
    "buttons_rejected": small_caps("telegram rejected the button update"),
    "formatting_unsafe": small_caps("formatting could not be preserved safely"),
    "emoji_protected": small_caps("every match overlaps a premium emoji"),
    "not_found": small_caps("post no longer available"),
    "changed_since_scan": small_caps("post changed since the scan"),
    "no_change": small_caps("nothing to change after re-check"),
    "floodwait": small_caps("rate limit persisted too long"),
    "network": small_caps("temporary network error"),
    "rpc_error": small_caps("telegram error"),
    "session": small_caps("session error"),
}


def reason_text(code: str, detail: str = "") -> str:
    base = REASON_TEXT.get(code, small_caps("error"))
    return f"{base} ({detail})" if detail else base


# --------------------------------------------------------------------------
# Error / status messages
# --------------------------------------------------------------------------

def not_connected() -> str:
    return _line(
        small_caps("PLEASE CONNECT YOUR TELEGRAM ACCOUNT FIRST."),
        SEP,
        small_caps("Tap LOGIN ACCOUNT to connect your own Telegram account."),
    )


def session_expired() -> str:
    return _line(
        small_caps("YOUR SESSION IS NO LONGER VALID."),
        SEP,
        small_caps("Please log in again to continue."),
    )


def job_already_active() -> str:
    return _line(
        small_caps("ANOTHER REPLACEMENT IS ALREADY RUNNING."),
        SEP,
        small_caps("One active operation per account is allowed."),
        small_caps("Stop it or wait for it to finish before starting a new one."),
    )


def job_cooldown(seconds: int) -> str:
    return small_caps(f"Please wait {seconds}s before starting another operation.")


def job_data_lost() -> str:
    return _line(
        small_caps("SCAN DATA IS NO LONGER AVAILABLE."),
        SEP,
        small_caps("The bot was restarted or the scan expired. Please scan again."),
    )


def rate_limited() -> str:
    return small_caps("You are sending actions too quickly. Please wait a moment.")


def invalid_phone() -> str:
    return _line(
        small_caps("INVALID PHONE NUMBER."),
        SEP,
        small_caps("Use international format, for example:"),
        "+919876543210",
    )


def invalid_otp() -> str:
    return _line(
        small_caps("INVALID LOGIN CODE."),
        SEP,
        small_caps("Check the code in your Telegram app and try again."),
    )


def expired_otp() -> str:
    return _line(
        small_caps("THE LOGIN CODE EXPIRED."),
        SEP,
        small_caps("Start the login again with LOGIN ACCOUNT."),
    )


def invalid_password() -> str:
    return _line(
        small_caps("INCORRECT TWO-STEP VERIFICATION PASSWORD."),
        SEP,
        small_caps("Try again, or reset it in Telegram and login afterwards."),
    )


def phone_not_found() -> str:
    return _line(
        small_caps("NO TELEGRAM ACCOUNT WAS FOUND FOR THIS NUMBER."),
        SEP,
        small_caps("Check the number or create the account first in the Telegram app."),
    )


def login_floodwait(seconds: int) -> str:
    return _line(
        small_caps("TELEGRAM LOGIN RATE LIMIT."),
        SEP,
        small_caps(f"Telegram asks to wait {seconds}s before trying again."),
    )


def login_state_expired() -> str:
    return _line(
        small_caps("YOUR LOGIN SESSION EXPIRED."),
        SEP,
        small_caps("The login was not completed in time. Please start again with LOGIN ACCOUNT."),
    )


def login_canceled() -> str:
    return small_caps("LOGIN CANCELLED.")


def callback_expired() -> str:
    return small_caps("This button is no longer active. Use /start to open the main menu.")


def invalid_channel_id() -> str:
    return _line(
        small_caps("INVALID CHANNEL ID FORMAT."),
        SEP,
        small_caps("Send a channel ID like -100123456789, a group ID like -1234567890, or an @username."),
    )


def invalid_pair_value() -> str:
    return _line(
        small_caps("INVALID VALUE."),
        SEP,
        small_caps("The value must be a single non-empty line within the length limit."),
    )


def duplicate_old_value(existing_index: int) -> str:
    return small_caps(
        f"This OLD value already exists as pair {existing_index + 1}. Edit or delete that pair instead."
    )


def nothing_to_cancel() -> str:
    return small_caps("Nothing to cancel right now.")


def workflow_cancelled() -> str:
    return small_caps("CURRENT WORKFLOW CANCELLED.")


def generic_error() -> str:
    return _line(
        small_caps("AN UNEXPECTED ERROR OCCURRED."),
        SEP,
        small_caps("The operation was stopped safely. Your account data is untouched."),
        small_caps("Please try again. If it repeats, wait a few minutes."),
    )


def no_valid_pairs() -> str:
    return small_caps("Add at least one valid pair before continuing.")


def text_only_hint() -> str:
    return small_caps("Please send text only in this step.")


def unknown_command() -> str:
    return _line(
        small_caps("UNKNOWN COMMAND."),
        SEP,
        small_caps("Use /start for the main menu or /cancel to stop the current step."),
    )


def unexpected_message_hint(step_name: str) -> str:
    return _line(
        small_caps("WAITING FOR: ") + step_name,
        SEP,
        small_caps("Send the requested information, or use the buttons below."),
    )


def help_text() -> str:
    return _line(
        TITLE,
        SEP,
        small_caps("HOW IT WORKS"),
        "1. " + small_caps("LOGIN ACCOUNT — connect your own Telegram account (phone, code, 2FA)."),
        "2. " + small_caps("START REPLACEMENT — choose link, username or normal text replace."),
        "3. " + small_caps("Enter the channel ID and paste multiple OLD/NEW pairs in one message."),
        "4. " + small_caps("Review pairs, confirm, and the bot scans then edits matching posts."),
        "",
        small_caps("NOTES"),
        "• " + small_caps("Each user has a separate encrypted session; accounts never mix."),
        "• " + small_caps("Your account needs permission to edit posts in the target channel."),
        "• " + small_caps("Original formatting, hidden links and buttons are preserved and updated."),
        "• " + small_caps("Telegram rate limits are respected; long waits are shown to you."),
        "",
        "/cancel — " + small_caps("stop the current step."),
    )


# --------------------------------------------------------------------------
# Owner-restricted surface (/stats) — gated by the OWNER_ID Config Var
# --------------------------------------------------------------------------

def owner_denied() -> str:
    return _line(
        small_caps("OWNER ACCESS DENIED."),
        SEP,
        small_caps("This command is restricted to the configured bot owner."),
    )


def owner_not_configured() -> str:
    return _line(
        small_caps("OWNER RESTRICTED."),
        SEP,
        small_caps("No owner is configured. Set the OWNER_ID Config Var to enable this command."),
    )


def owner_stats(stats: dict) -> str:
    """Owner-only activity overview. Every value is a plain counter (data)."""
    return _line(
        TITLE,
        SEP,
        small_caps("OWNER STATS"),
        "",
        small_caps("users: ") + str(stats.get("users", 0)),
        small_caps("connected accounts: ") + str(stats.get("users_connected", 0)),
        "",
        small_caps("jobs total: ") + str(stats.get("jobs_total", 0)),
        small_caps("jobs completed: ") + str(stats.get("jobs_completed", 0)),
        small_caps("jobs failed or interrupted: ") + str(stats.get("jobs_failed", 0)),
        small_caps("jobs active right now: ") + str(stats.get("jobs_active", 0)),
        "",
        small_caps("premium emoji protection: ") + stats.get("protection", "-"),
    )
