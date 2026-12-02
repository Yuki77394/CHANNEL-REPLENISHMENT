"""Pair management: bulk add, edit pair, delete pair (callback + text steps)."""
from __future__ import annotations

import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery, Message

from app.engine.parser import parse_pairs_message
from app.handlers.common import Deps, edit_or_send, safe_answer
from app.handlers.replacement import _show_review
from app.ui import keyboards as kb
from app.ui import text as ui
from app.utils.helpers import clamp
from app.workflow.states import State

logger = logging.getLogger(__name__)

router = Router(name="pairs")

_SELECT_PAGE_SIZE = 8


# ----------------------------------------------------------------------
# bulk entry (text step)
# ----------------------------------------------------------------------

async def process_pairs_message(message: Message, deps: Deps, workflow) -> None:
    raw = message.text or ""
    existing: list = workflow.get("pairs", [])

    report = parse_pairs_message(
        raw,
        existing_pairs=existing,
        max_pairs_per_message=deps.config.MAX_PAIRS_PER_MESSAGE,
        max_total_pairs=deps.config.MAX_TOTAL_PAIRS,
        max_value_length=deps.config.MAX_PAIR_VALUE_LENGTH,
    )
    workflow.set("pairs", report.pairs)

    note = ""
    if report.added_count:
        note = f"{small_added(report.added_count)}"
    await _show_review(message, deps, workflow, report=report, note=note)


def small_added(count: int) -> str:
    return ui.small_caps(f"Detected and added {count} pair(s) from this message.")


# ----------------------------------------------------------------------
# edit pair
# ----------------------------------------------------------------------

@router.callback_query(F.data == kb.CB_PAIRS_EDIT)
async def cb_pairs_edit(callback: CallbackQuery, deps: Deps, workflow) -> None:
    pairs = workflow.get("pairs", [])
    if not pairs:
        await safe_answer(callback, ui.no_valid_pairs(), alert=True)
        return
    deps.workflows.set_state(callback.from_user.id, State.PAIR_EDIT_SELECT, edit_page=0)
    await safe_answer(callback)
    pages = max(1, (len(pairs) + _SELECT_PAGE_SIZE - 1) // _SELECT_PAGE_SIZE)
    text = ui.pair_edit_select(pairs, 0, pages, _SELECT_PAGE_SIZE)
    markup = kb.select_list_kb(
        prefix="pe", page=0, pages=pages, count=len(pairs),
        display_limit=_SELECT_PAGE_SIZE, page_cb=kb.CB_EDIT_PAGE, select_cb=kb.CB_EDIT_SELECT,
    )
    await edit_or_send(callback, deps, callback.message.chat.id, text, markup)


@router.callback_query(F.data.startswith(kb.CB_EDIT_PAGE + ":"))
async def cb_edit_page(callback: CallbackQuery, deps: Deps, workflow) -> None:
    try:
        page = int(callback.data.split(":")[1])
    except (IndexError, ValueError):
        await safe_answer(callback, ui.callback_expired())
        return
    pairs = workflow.get("pairs", [])
    pages = max(1, (len(pairs) + _SELECT_PAGE_SIZE - 1) // _SELECT_PAGE_SIZE)
    if page < 0 or page >= pages or not pairs:
        await safe_answer(callback, ui.callback_expired())
        return
    deps.workflows.set_state(callback.from_user.id, State.PAIR_EDIT_SELECT, edit_page=page)
    await safe_answer(callback)
    text = ui.pair_edit_select(pairs, page, pages, _SELECT_PAGE_SIZE)
    markup = kb.select_list_kb(
        prefix="pe", page=page, pages=pages, count=len(pairs),
        display_limit=_SELECT_PAGE_SIZE, page_cb=kb.CB_EDIT_PAGE, select_cb=kb.CB_EDIT_SELECT,
    )
    await edit_or_send(callback, deps, callback.message.chat.id, text, markup)


@router.callback_query(F.data.startswith(kb.CB_EDIT_SELECT + ":"))
async def cb_edit_select(callback: CallbackQuery, deps: Deps, workflow) -> None:
    try:
        index = int(callback.data.split(":")[1])
    except (IndexError, ValueError):
        await safe_answer(callback, ui.callback_expired())
        return
    pairs = workflow.get("pairs", [])
    if index < 0 or index >= len(pairs):
        await safe_answer(callback, ui.callback_expired(), alert=True)
        return
    deps.workflows.set_state(callback.from_user.id, State.PAIR_EDIT_FIELD,
                             edit_idx=index)
    await safe_answer(callback)
    text = ui.pair_edit_field_prompt(index, pairs[index])
    await edit_or_send(callback, deps, callback.message.chat.id,
                       text, kb.pair_edit_field_kb(index))


# NOTE: the exact-match value-prompt Back/Cancel handlers MUST be registered
# BEFORE the generic startswith("pef:") handler below. Aiogram dispatches to
# the FIRST handler whose filter matches, and "pef:back" / "pef:cancel" also
# satisfy startswith("pef:") - registering the generic handler first made
# both buttons on the value prompt unreachable (they answered
# "callback expired" and did nothing).
@router.callback_query(F.data == kb.CB_EDIT_FIELD_BACK)
async def cb_edit_field_back(callback: CallbackQuery, deps: Deps, workflow) -> None:
    """Back from the value prompt: the field choice of the SAME pair, with
    every entered pair untouched."""
    index = int(workflow.get("edit_idx", -1))
    pairs = workflow.get("pairs", [])
    if index < 0 or index >= len(pairs):
        await safe_answer(callback)
        await _show_review(callback, deps, workflow)
        return
    deps.workflows.set_state(callback.from_user.id, State.PAIR_EDIT_FIELD,
                             edit_idx=index)
    await safe_answer(callback)
    text = ui.pair_edit_field_prompt(index, pairs[index])
    await edit_or_send(callback, deps, callback.message.chat.id,
                       text, kb.pair_edit_field_kb(index))


@router.callback_query(F.data == kb.CB_EDIT_FIELD_CANCEL)
async def cb_edit_field_cancel(callback: CallbackQuery, deps: Deps, workflow) -> None:
    await safe_answer(callback)
    await _show_review(callback, deps, workflow)


@router.callback_query(F.data.startswith(kb.CB_EDIT_FIELD + ":"))
async def cb_edit_field(callback: CallbackQuery, deps: Deps, workflow) -> None:
    parts = callback.data.split(":")
    if len(parts) != 3 or parts[2] not in ("old", "new"):
        await safe_answer(callback, ui.callback_expired())
        return
    try:
        index = int(parts[1])
    except ValueError:
        await safe_answer(callback, ui.callback_expired())
        return
    pairs = workflow.get("pairs", [])
    if index < 0 or index >= len(pairs):
        await safe_answer(callback, ui.callback_expired(), alert=True)
        return
    deps.workflows.set_state(callback.from_user.id, State.PAIR_EDIT_VALUE,
                             edit_idx=index, edit_field=parts[2])
    await safe_answer(callback)
    current = pairs[index].old if parts[2] == "old" else pairs[index].new
    text = ui.pair_edit_value_prompt(index, parts[2], current)
    await edit_or_send(callback, deps, callback.message.chat.id,
                       text, kb.pair_edit_value_kb())


@router.callback_query(F.data == kb.CB_EDIT_SELECT_BACK)
async def cb_edit_select_back(callback: CallbackQuery, deps: Deps, workflow) -> None:
    """Back from the edit-selection list: the review screen (the step the
    user came from), keeping every pair."""
    await safe_answer(callback)
    await _show_review(callback, deps, workflow)


async def process_edit_value(message: Message, deps: Deps, workflow) -> None:
    index = int(workflow.get("edit_idx", -1))
    field = str(workflow.get("edit_field", "old"))
    pairs: list = workflow.get("pairs", [])
    value = (message.text or "").strip()

    if index < 0 or index >= len(pairs) or not value:
        await message.answer(ui.invalid_pair_value(), reply_markup=kb.pair_edit_value_kb())
        return
    if len(value) > deps.config.MAX_PAIR_VALUE_LENGTH:
        await message.answer(ui.invalid_pair_value(), reply_markup=kb.pair_edit_value_kb())
        return

    if field == "old":
        duplicate = next(
            (i for i, pair in enumerate(pairs) if i != index and pair.key == value.casefold()),
            None,
        )
        if duplicate is not None:
            await message.answer(ui.duplicate_old_value(duplicate),
                                 reply_markup=kb.pair_edit_value_kb())
            return
        pairs[index].old = value
    else:
        pairs[index].new = value
    workflow.set("pairs", pairs)

    await _show_review(message, deps, workflow,
                       note=ui.small_caps(f"Pair {index + 1} updated."))


# ----------------------------------------------------------------------
# delete pair
# ----------------------------------------------------------------------

@router.callback_query(F.data == kb.CB_PAIRS_DELETE)
async def cb_pairs_delete(callback: CallbackQuery, deps: Deps, workflow) -> None:
    pairs = workflow.get("pairs", [])
    if not pairs:
        await safe_answer(callback, ui.no_valid_pairs(), alert=True)
        return
    deps.workflows.set_state(callback.from_user.id, State.PAIR_DELETE_SELECT, delete_page=0)
    await safe_answer(callback)
    pages = max(1, (len(pairs) + _SELECT_PAGE_SIZE - 1) // _SELECT_PAGE_SIZE)
    text = ui.pair_delete_select(pairs, 0, pages, _SELECT_PAGE_SIZE)
    markup = kb.select_list_kb(
        prefix="pd", page=0, pages=pages, count=len(pairs),
        display_limit=_SELECT_PAGE_SIZE, page_cb=kb.CB_DEL_PAGE, select_cb=kb.CB_DEL_SELECT,
    )
    await edit_or_send(callback, deps, callback.message.chat.id, text, markup)


@router.callback_query(F.data.startswith(kb.CB_DEL_PAGE + ":"))
async def cb_del_page(callback: CallbackQuery, deps: Deps, workflow) -> None:
    try:
        page = int(callback.data.split(":")[1])
    except (IndexError, ValueError):
        await safe_answer(callback, ui.callback_expired())
        return
    pairs = workflow.get("pairs", [])
    pages = max(1, (len(pairs) + _SELECT_PAGE_SIZE - 1) // _SELECT_PAGE_SIZE)
    if page < 0 or page >= pages or not pairs:
        await safe_answer(callback, ui.callback_expired())
        return
    deps.workflows.set_state(callback.from_user.id, State.PAIR_DELETE_SELECT, delete_page=page)
    await safe_answer(callback)
    text = ui.pair_delete_select(pairs, page, pages, _SELECT_PAGE_SIZE)
    markup = kb.select_list_kb(
        prefix="pd", page=page, pages=pages, count=len(pairs),
        display_limit=_SELECT_PAGE_SIZE, page_cb=kb.CB_DEL_PAGE, select_cb=kb.CB_DEL_SELECT,
    )
    await edit_or_send(callback, deps, callback.message.chat.id, text, markup)


@router.callback_query(F.data.startswith(kb.CB_DEL_SELECT + ":"))
async def cb_del_select(callback: CallbackQuery, deps: Deps, workflow) -> None:
    try:
        index = int(callback.data.split(":")[1])
    except (IndexError, ValueError):
        await safe_answer(callback, ui.callback_expired())
        return
    pairs = workflow.get("pairs", [])
    if index < 0 or index >= len(pairs):
        await safe_answer(callback, ui.callback_expired(), alert=True)
        return
    await safe_answer(callback)
    text = ui.pair_delete_confirm(index, pairs[index])
    await edit_or_send(callback, deps, callback.message.chat.id,
                       text, kb.pair_delete_confirm_kb(index))


@router.callback_query(F.data.startswith(kb.CB_DEL_YES + ":"))
async def cb_del_yes(callback: CallbackQuery, deps: Deps, workflow) -> None:
    try:
        index = int(callback.data.split(":")[1])
    except (IndexError, ValueError):
        await safe_answer(callback, ui.callback_expired())
        return
    pairs: list = workflow.get("pairs", [])
    if index < 0 or index >= len(pairs):
        await safe_answer(callback, ui.callback_expired(), alert=True)
        return
    removed = pairs.pop(index)
    workflow.set("pairs", pairs)
    await safe_answer(callback)
    await _show_review(callback, deps, workflow,
                       note=ui.small_caps(f"Pair deleted ({clamp(removed.old, 40)})."))


@router.callback_query(F.data == kb.CB_DEL_CANCEL)
async def cb_del_cancel(callback: CallbackQuery, deps: Deps, workflow) -> None:
    await safe_answer(callback)
    await _show_review(callback, deps, workflow)


@router.callback_query(F.data == kb.CB_DEL_SELECT_BACK)
async def cb_del_select_back(callback: CallbackQuery, deps: Deps, workflow) -> None:
    """Back from the delete-selection list: the review screen, keeping all
    pairs (nothing was deleted yet)."""
    await safe_answer(callback)
    await _show_review(callback, deps, workflow)
