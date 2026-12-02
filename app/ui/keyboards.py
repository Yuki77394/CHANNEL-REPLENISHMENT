"""Inline keyboard builders and callback data registry.

Every button uses small-caps text and the shared symbol set. Every
multi-step screen offers Back and/or Cancel so there are no dead ends.
"""
from __future__ import annotations

from typing import List, Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.ui import text as ui

# --------------------------------------------------------------------------
# Callback data registry (single source of truth)
# --------------------------------------------------------------------------

CB_MENU = "menu"
CB_LOGIN_START = "login:start"
CB_LOGIN_CANCEL = "login:cancel"
CB_LOGIN_RESEND = "login:resend"   # request the OTP again (force SMS)
CB_LOGOUT_START = "logout:start"
CB_LOGOUT_CONFIRM = "logout:yes"
CB_REPL_START = "repl:start"
CB_MODE = "repl:mode"             # + :<key>
CB_CHANNEL_KEEP = "repl:channel:keep"
CB_CHANNEL_CHANGE = "repl:channel:change"
CB_REPL_BACK = "repl:back"
CB_PAIRS_ADD = "pairs:add"
CB_PAIRS_EDIT = "pairs:edit"
CB_PAIRS_DELETE = "pairs:delete"
CB_PAIRS_DONE = "pairs:done"
CB_PAIRS_BACK = "pairs:back"        # review -> pair input (previous step)
CB_PAIRS_INPUT_BACK = "pairs:input:back"  # pair input -> channel / review
CB_PAIRS_CANCEL = "pairs:cancel"
CB_EDIT_PAGE = "pe:page"          # + :<n>
CB_EDIT_SELECT = "pe:sel"         # + :<idx>
CB_EDIT_SELECT_BACK = "pe:back"   # edit list -> review
CB_EDIT_FIELD = "pef"             # + :<idx>:<old|new>
CB_EDIT_FIELD_BACK = "pef:back"   # value prompt -> field choice
CB_EDIT_FIELD_CANCEL = "pef:cancel"
CB_DEL_PAGE = "pd:page"           # + :<n>
CB_DEL_SELECT = "pd:sel"          # + :<idx>
CB_DEL_SELECT_BACK = "pd:back"    # delete list -> review
CB_DEL_YES = "pd:yes"             # + :<idx>
CB_DEL_CANCEL = "pd:cancel"
CB_PREVIEW_CONFIRM = "prev:confirm"
CB_PREVIEW_EDIT = "prev:edit"
CB_PREVIEW_CANCEL = "prev:cancel"
CB_RUN_CANCEL = "run:cancel"
CB_RUN_CANCEL_YES = "run:cancel:yes"
CB_RUN_CANCEL_NO = "run:cancel:no"
CB_FINAL_FAILED = "final:failed"
CB_FINAL_MENU = "final:menu"


def _btn(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=label, callback_data=data)


def _kb(rows: Sequence[Sequence[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(row) for row in rows])


# --------------------------------------------------------------------------
# Keyboards
# --------------------------------------------------------------------------

def main_menu(*, connected: bool, active_job: bool = False) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    if active_job:
        rows.append([_btn(ui.BTN_STOP_ACTIVE_JOB, CB_RUN_CANCEL)])
    if not connected:
        rows.append([_btn(ui.BTN_LOGIN, CB_LOGIN_START)])
        rows.append([_btn(ui.BTN_START_REPLACEMENT, CB_REPL_START)])
        rows.append([_btn(ui.BTN_LOGOUT, CB_LOGOUT_START)])
    else:
        rows.append([_btn(ui.BTN_START_REPLACEMENT, CB_REPL_START)])
        rows.append([_btn(ui.BTN_LOGOUT, CB_LOGOUT_START)])
    return _kb(rows)


def cancel_login_kb() -> InlineKeyboardMarkup:
    return _kb([[_btn(ui.BTN_CANCEL_LOGIN, CB_LOGIN_CANCEL)]])


def otp_login_kb(*, allow_resend: bool = True) -> InlineKeyboardMarkup:
    """Step 2 keyboard: Cancel always; Resend when Telegram indicated an
    alternative delivery is available (SentCode.next_type is present) or
    when the user simply did not receive the first code."""
    rows: List[List[InlineKeyboardButton]] = []
    if allow_resend:
        rows.append([_btn(ui.BTN_RESEND_OTP, CB_LOGIN_RESEND)])
    rows.append([_btn(ui.BTN_CANCEL_LOGIN, CB_LOGIN_CANCEL)])
    return _kb(rows)


def cancel_only_kb() -> InlineKeyboardMarkup:
    return _kb([[_btn(ui.BTN_CANCEL, CB_PAIRS_CANCEL)]])


def back_only_kb() -> InlineKeyboardMarkup:
    return _kb([[_btn(ui.BTN_BACK, CB_MENU)]])


def replacement_type_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [_btn(ui.BTN_LINK_REPLACE, f"{CB_MODE}:link")],
            [_btn(ui.BTN_USERNAME_REPLACE, f"{CB_MODE}:username")],
            [_btn(ui.BTN_TEXT_REPLACE, f"{CB_MODE}:text")],
            [_btn(ui.BTN_BACK, CB_REPL_BACK)],
        ]
    )


def channel_kb(has_channel: bool) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    if has_channel:
        rows.append([_btn(ui.BTN_KEEP_CHANNEL, CB_CHANNEL_KEEP)])
        rows.append([_btn(ui.BTN_CHANGE_CHANNEL, CB_CHANNEL_CHANGE)])
    rows.append([_btn(ui.BTN_BACK, CB_REPL_BACK)])
    rows.append([_btn(ui.BTN_CANCEL, CB_PAIRS_CANCEL)])
    return _kb(rows)


def pairs_input_kb() -> InlineKeyboardMarkup:
    """Pair-entry screen: Back goes to the actual previous step (review when
    the user came from the review screen, the channel screen otherwise) and
    never to the main menu, so entered pairs are always preserved."""
    return _kb(
        [
            [_btn(ui.BTN_BACK, CB_PAIRS_INPUT_BACK)],
            [_btn(ui.BTN_CANCEL, CB_PAIRS_CANCEL)],
        ]
    )


def pairs_actions_kb(has_pairs: bool) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = [
        [_btn(ui.BTN_ADD_MORE_PAIRS, CB_PAIRS_ADD)],
    ]
    if has_pairs:
        rows.append([_btn(ui.BTN_EDIT_PAIR, CB_PAIRS_EDIT)])
        rows.append([_btn(ui.BTN_DELETE_PAIR, CB_PAIRS_DELETE)])
    rows.append([_btn(ui.BTN_DONE, CB_PAIRS_DONE)])
    rows.append([
        _btn(ui.BTN_BACK, CB_PAIRS_BACK),
        _btn(ui.BTN_CANCEL, CB_PAIRS_CANCEL),
    ])
    return _kb(rows)


def pair_edit_field_kb(index: int) -> InlineKeyboardMarkup:
    return _kb(
        [
            [_btn(ui.BTN_EDIT_OLD, f"{CB_EDIT_FIELD}:{index}:old")],
            [_btn(ui.BTN_EDIT_NEW, f"{CB_EDIT_FIELD}:{index}:new")],
            [_btn(ui.BTN_BACK, CB_PAIRS_EDIT)],
            [_btn(ui.BTN_CANCEL, CB_PAIRS_CANCEL)],
        ]
    )


def pair_edit_value_kb() -> InlineKeyboardMarkup:
    """Value prompt: Back returns to the field choice of the same pair;
    Cancel is the explicit whole-workflow cancel."""
    return _kb(
        [
            [_btn(ui.BTN_BACK, CB_EDIT_FIELD_BACK)],
            [_btn(ui.BTN_CANCEL, CB_PAIRS_CANCEL)],
        ]
    )


def select_list_kb(
    *,
    prefix: str,
    page: int,
    pages: int,
    count: int,
    display_limit: int,
    page_cb: str,
    select_cb: str,
) -> InlineKeyboardMarkup:
    """Paginated pair selection list (edit / delete)."""
    rows: List[List[InlineKeyboardButton]] = []
    start = page * display_limit
    for offset in range(start, min(start + display_limit, count)):
        rows.append([_btn(f"{small_pair_label(offset)}", f"{select_cb}:{offset}")])
    nav: List[InlineKeyboardButton] = []
    if pages > 1:
        if page > 0:
            nav.append(_btn("‹", f"{page_cb}:{page - 1}"))
        nav.append(_btn(f"{page + 1}/{pages}", "noop:page"))
        if page < pages - 1:
            nav.append(_btn("›", f"{page_cb}:{page + 1}"))
        rows.append(nav)
    rows.append([_btn(ui.BTN_BACK, CB_EDIT_SELECT_BACK if prefix == "pe" else CB_DEL_SELECT_BACK)])
    rows.append([_btn(ui.BTN_CANCEL, CB_PAIRS_CANCEL)])
    return _kb(rows)


def small_pair_label(index: int) -> str:
    return f"{ui.small_caps('Pair')} {index + 1}"


def pair_delete_confirm_kb(index: int) -> InlineKeyboardMarkup:
    return _kb(
        [
            [_btn(ui.BTN_CONFIRM_DELETE, f"{CB_DEL_YES}:{index}")],
            [_btn(ui.BTN_BACK, CB_PAIRS_DELETE)],
            [_btn(ui.BTN_CANCEL, CB_PAIRS_CANCEL)],
        ]
    )


def preview_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [_btn(ui.BTN_CONFIRM_REPLACE, CB_PREVIEW_CONFIRM)],
            [_btn(ui.BTN_EDIT_PAIRS, CB_PREVIEW_EDIT)],
            [_btn(ui.BTN_CANCEL, CB_PREVIEW_CANCEL)],
        ]
    )


def no_matches_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [_btn(ui.BTN_ADD_MORE_PAIRS, CB_PAIRS_ADD)],
            [_btn(ui.BTN_EDIT_PAIRS, CB_PREVIEW_EDIT)],
            [_btn(ui.BTN_BACK_TO_MENU, CB_FINAL_MENU)],
        ]
    )


def running_kb() -> InlineKeyboardMarkup:
    return _kb([[_btn(ui.BTN_CANCEL, CB_RUN_CANCEL)]])


def cancel_running_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [_btn(ui.BTN_CONFIRM_CANCEL, CB_RUN_CANCEL_YES)],
            [_btn(ui.BTN_BACK, CB_RUN_CANCEL_NO)],
        ]
    )


def final_kb(has_failed: bool) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    if has_failed:
        rows.append([_btn(ui.BTN_VIEW_FAILED, CB_FINAL_FAILED)])
    rows.append([_btn(ui.BTN_BACK_TO_MENU, CB_FINAL_MENU)])
    return _kb(rows)


def logout_confirm_kb() -> InlineKeyboardMarkup:
    return _kb(
        [
            [_btn(ui.BTN_CONFIRM_LOGOUT, CB_LOGOUT_CONFIRM)],
            [_btn(ui.BTN_BACK, CB_MENU)],
        ]
    )
