"""Replacement workflow: mode selection, channel verification, scan launch,
preview confirmation, progress and final report callbacks."""
from __future__ import annotations

import logging

from aiogram import Router, F
from aiogram.types import CallbackQuery, Message
from telethon import errors as te_errors

from app.engine import replacement as engine
from app.engine.parser import ParseReport
from app.engine.validation import validate_pairs
from app.database import repositories as repo
from app.handlers.common import Deps, edit_or_send, safe_answer, send_main_menu
from app.ui import keyboards as kb
from app.ui import text as ui
from app.utils.helpers import is_valid_channel_input
from app.workflow.states import State

logger = logging.getLogger(__name__)

router = Router(name="replacement")


# ----------------------------------------------------------------------
# entry point and mode selection
# ----------------------------------------------------------------------

@router.callback_query(F.data == kb.CB_REPL_START)
async def cb_repl_start(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    if not await deps.sessions.is_connected(user_id):
        await safe_answer(callback)
        await edit_or_send(callback, deps, callback.message.chat.id,
                           ui.not_connected(), kb.main_menu(connected=False))
        return
    if await deps.jobs.get_active_job(user_id) is not None:
        await safe_answer(callback)
        await edit_or_send(callback, deps, callback.message.chat.id,
                           ui.job_already_active(), kb.running_kb())
        return
    await safe_answer(callback)
    deps.workflows.set_state(user_id, State.REPL_MODE)
    await edit_or_send(callback, deps, callback.message.chat.id,
                       ui.select_replacement_type(), kb.replacement_type_kb())


@router.callback_query(F.data.startswith(kb.CB_MODE))
async def cb_mode(callback: CallbackQuery, deps: Deps, workflow) -> None:
    parts = callback.data.split(":")
    if len(parts) != 3 or parts[2] not in ui.MODE_LABELS:
        await safe_answer(callback, ui.callback_expired())
        return
    mode = parts[2]
    user_id = callback.from_user.id
    await safe_answer(callback)
    deps.workflows.set_state(user_id, State.REPL_CHANNEL, mode=mode)
    has_channel = workflow.get("channel") is not None
    if has_channel:
        channel = workflow.get("channel")
        text = ui.channel_verified(mode, str(channel["marked_id"]), channel["title"])
    else:
        text = ui.channel_prompt(mode)
    await edit_or_send(callback, deps, callback.message.chat.id, text, kb.channel_kb(has_channel))


@router.callback_query(F.data == kb.CB_REPL_BACK)
async def cb_repl_back(callback: CallbackQuery, deps: Deps, workflow) -> None:
    """Context-aware Back for the replacement flow.

    - Channel screen -> mode selection (pairs/channel/mode are kept).
    - Pair-input screen (stale keyboards from older messages) -> the same
      behaviour as the dedicated pair-input Back.
    - Mode screen (top of the flow) -> main menu WITHOUT resetting the
      workflow: only an explicit Cancel clears entered data.
    """
    user_id = callback.from_user.id
    state = workflow.state

    if state == State.REPL_CHANNEL:
        await safe_answer(callback)
        deps.workflows.set_state(user_id, State.REPL_MODE,
                                 mode=str(workflow.get("mode", "link")))
        await edit_or_send(callback, deps, callback.message.chat.id,
                           ui.select_replacement_type(), kb.replacement_type_kb())
        return

    if state == State.PAIRS_INPUT:
        await _pairs_input_back(callback, deps, workflow)
        return

    # Mode screen or any other screen carrying this legacy Back button.
    await safe_answer(callback)
    await send_main_menu(deps, callback.message.chat.id, user_id,
                         event=callback, reset=False)


@router.callback_query(F.data == kb.CB_CHANNEL_KEEP)
async def cb_channel_keep(callback: CallbackQuery, deps: Deps, workflow) -> None:
    channel = workflow.get("channel")
    if channel is None:
        await safe_answer(callback, ui.callback_expired())
        return
    await safe_answer(callback)
    await _show_pairs_input(callback, deps, workflow)


@router.callback_query(F.data == kb.CB_CHANNEL_CHANGE)
async def cb_channel_change(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    workflow.set("channel", None)
    await safe_answer(callback)
    deps.workflows.set_state(user_id, State.REPL_CHANNEL)
    await edit_or_send(callback, deps, callback.message.chat.id,
                       ui.channel_prompt(str(workflow.get("mode", "link"))), kb.channel_kb(False))


# ----------------------------------------------------------------------
# channel id verification (uses the connected USER account, never the bot)
# ----------------------------------------------------------------------

async def process_channel(message: Message, deps: Deps, workflow) -> None:
    user_id = message.from_user.id
    raw = (message.text or "").strip()
    mode = str(workflow.get("mode", "link"))

    if not is_valid_channel_input(raw):
        await message.answer(ui.invalid_channel_id(), reply_markup=kb.channel_kb(False))
        return

    status = await message.answer(ui.channel_prompt(mode))
    try:
        await status.delete()
    except Exception:
        pass

    try:
        client = await deps.sessions.get_client(user_id)
    except Exception:
        deps.workflows.reset(user_id, State.IDLE)
        await message.answer(ui.session_expired(), reply_markup=kb.main_menu(connected=False))
        return

    try:
        entity = await engine.resolve_channel_entity(client, raw, deps.config.MAX_DIALOG_SCAN)
    except ValueError:
        await message.answer(ui.channel_access_denied("not_found"), reply_markup=kb.channel_kb(False))
        return
    except te_errors.ChannelPrivateError:
        await message.answer(ui.channel_access_denied("denied"), reply_markup=kb.channel_kb(False))
        return
    except Exception:
        logger.exception("Channel resolution failed for user %s.", user_id)
        await message.answer(ui.channel_access_denied("denied"), reply_markup=kb.channel_kb(False))
        return

    allowed, reason = await engine.verify_edit_permission(client, entity)
    if not allowed:
        await message.answer(ui.channel_access_denied(reason), reply_markup=kb.channel_kb(False))
        return

    workflow.set("channel", {
        "marked_id": engine.channel_display_id(entity),
        "title": engine.channel_title(entity),
    })
    await _show_pairs_input(message, deps, workflow)


async def _show_pairs_input(event, deps: Deps, workflow, *, origin: str = "channel") -> None:
    """Show the pair-entry screen.

    origin records the step the user came from ("channel" for the normal
    flow, "review" when they tapped Add More Pairs) so the Back button can
    return to the actual previous step without losing data.
    """
    user_id = event.from_user.id
    mode = str(workflow.get("mode", "link"))
    deps.workflows.set_state(user_id, State.PAIRS_INPUT)
    workflow.set("pairs_origin", origin)
    text = ui.pairs_input_instructions(
        mode, deps.config.MAX_PAIRS_PER_MESSAGE, deps.config.MAX_TOTAL_PAIRS
    )
    chat_id = event.chat.id if isinstance(event, Message) else event.message.chat.id
    await edit_or_send(event, deps, chat_id, text, kb.pairs_input_kb())


# ----------------------------------------------------------------------
# pairs review + scan launch
# ----------------------------------------------------------------------

def _review_text(deps: Deps, workflow, report: ParseReport | None = None, note: str = "") -> str:
    mode = str(workflow.get("mode", "link"))
    pairs = workflow.get("pairs", [])
    errors = report.errors if report else workflow.get("last_errors", [])
    warnings = report.warnings if report else workflow.get("last_warnings", [])
    return ui.pairs_review(
        mode, pairs, errors, warnings,
        display_limit=deps.config.MAX_PAIRS_REVIEW_DISPLAY, note=note,
    )


def _remember_issues(workflow, report: ParseReport | None = None) -> None:
    if report is not None:
        workflow.set("last_errors", report.errors)
        workflow.set("last_warnings", report.warnings)
    else:
        workflow.set("last_errors", [])
        workflow.set("last_warnings", [])


async def _show_review(event, deps: Deps, workflow, report: ParseReport | None = None,
                       note: str = "") -> None:
    deps.workflows.set_state(event.from_user.id, State.PAIR_REVIEW)
    pairs = workflow.get("pairs", [])
    _remember_issues(workflow, report)
    text = _review_text(deps, workflow, report, note)
    await edit_or_send(event, deps, _chat_id(event), text, kb.pairs_actions_kb(bool(pairs)))


def _chat_id(event) -> int:
    if isinstance(event, Message):
        return event.chat.id
    return event.message.chat.id


@router.callback_query(F.data == kb.CB_PAIRS_BACK)
async def cb_pairs_back(callback: CallbackQuery, deps: Deps, workflow) -> None:
    """Back from the review screen: the pair-input step (the actual previous
    step). Pairs, channel and mode all stay in the workflow; from there Back
    continues to the channel screen."""
    await safe_answer(callback)
    await _show_pairs_input(callback, deps, workflow, origin="channel")


async def _pairs_input_back(callback: CallbackQuery, deps: Deps, workflow) -> None:
    """Back from the pair-input screen: return to where the user came from.

    - Arrived via Add More Pairs (origin=review) and pairs exist -> review.
    - Otherwise -> the channel screen with the verified channel preserved.
    """
    user_id = callback.from_user.id
    pairs = workflow.get("pairs", [])
    if str(workflow.get("pairs_origin", "channel")) == "review" and pairs:
        await safe_answer(callback)
        await _show_review(callback, deps, workflow)
        return

    channel = workflow.get("channel")
    mode = str(workflow.get("mode", "link"))
    await safe_answer(callback)
    if channel is not None:
        deps.workflows.set_state(user_id, State.REPL_CHANNEL, mode=mode)
        text = ui.channel_verified(mode, str(channel["marked_id"]), channel["title"])
        await edit_or_send(callback, deps, callback.message.chat.id,
                           text, kb.channel_kb(True))
        return

    # Defensive: no channel in the workflow (should not happen) - fall back
    # to mode selection without discarding anything.
    deps.workflows.set_state(user_id, State.REPL_MODE, mode=mode)
    await edit_or_send(callback, deps, callback.message.chat.id,
                       ui.select_replacement_type(), kb.replacement_type_kb())


@router.callback_query(F.data == kb.CB_PAIRS_INPUT_BACK)
async def cb_pairs_input_back(callback: CallbackQuery, deps: Deps, workflow) -> None:
    await _pairs_input_back(callback, deps, workflow)


@router.callback_query(F.data == kb.CB_PAIRS_CANCEL)
async def cb_pairs_cancel(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    active = await deps.jobs.get_active_job(user_id)
    if active is not None and active.get("status") in ("scanning", "running"):
        # An operation is running: cancelling needs explicit confirmation.
        await safe_answer(callback)
        text = ui.cancel_running_confirm(
            active.get("counters", {}).get("processed", 0),
            active.get("counters", {}).get("updated", 0),
            str(active.get("channel_id", "")),
        )
        await edit_or_send(callback, deps, callback.message.chat.id, text, kb.cancel_running_kb())
        return
    if active is not None:
        await deps.jobs.cancel_awaiting(user_id)
    deps.workflows.reset(user_id, State.IDLE)
    await safe_answer(callback)
    await send_main_menu(deps, callback.message.chat.id, user_id, event=callback)


@router.callback_query(F.data == kb.CB_PAIRS_ADD)
async def cb_pairs_add(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    mode = str(workflow.get("mode", "link"))
    deps.workflows.set_state(user_id, State.PAIRS_INPUT, mode=mode)
    await safe_answer(callback)
    text = ui.pairs_input_instructions(
        mode, deps.config.MAX_PAIRS_PER_MESSAGE, deps.config.MAX_TOTAL_PAIRS
    )
    workflow.set("pairs_origin", "review")  # Back must return to the review
    await edit_or_send(callback, deps, callback.message.chat.id, text, kb.pairs_input_kb())


@router.callback_query(F.data == kb.CB_PAIRS_DONE)
async def cb_pairs_done(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    pairs = workflow.get("pairs", [])
    channel = workflow.get("channel")
    mode = str(workflow.get("mode", "link"))

    if not pairs or channel is None:
        await safe_answer(callback, ui.no_valid_pairs(), alert=True)
        return

    errors, warnings = validate_pairs(pairs, max_value_length=deps.config.MAX_PAIR_VALUE_LENGTH)
    if errors:
        await safe_answer(callback)
        workflow.set("last_errors", errors)
        workflow.set("last_warnings", warnings)
        text = ui.pairs_review(mode, pairs, errors, warnings,
                               display_limit=deps.config.MAX_PAIRS_REVIEW_DISPLAY)
        await edit_or_send(callback, deps, callback.message.chat.id, text,
                           kb.pairs_actions_kb(True))
        return

    await safe_answer(callback)
    workflow.set("last_errors", [])
    workflow.set("last_warnings", warnings)
    scan_kwargs = dict(
        mode=mode,
        channel_id=str(channel["marked_id"]),
        channel_title=str(channel.get("title", "")),
        pairs=pairs,
    )
    try:
        job_id = await deps.jobs.start_scan_job(
            user_id, callback.message.chat.id, **scan_kwargs
        )
        deps.workflows.set_state(user_id, State.PREVIEW, job_id=job_id)
        workflow.set("pairs", pairs)
    except Exception as exc:
        from app.jobs.manager import ActiveJobError, JobCooldownError

        if isinstance(exc, ActiveJobError):
            active = await deps.jobs.get_active_job(user_id)
            if active is not None and active.get("status") == repo.JOB_AWAITING:
                # A stale awaiting preview (user went back to edit pairs but
                # pressed Done again): it holds no edits, so it is safe to
                # drop it and start the fresh scan immediately.
                await deps.jobs.cancel_awaiting(user_id)
                try:
                    job_id = await deps.jobs.start_scan_job(
                        user_id, callback.message.chat.id, **scan_kwargs
                    )
                    deps.workflows.set_state(user_id, State.PREVIEW, job_id=job_id)
                    workflow.set("pairs", pairs)
                    return
                except Exception:
                    logger.exception("start_scan_job retry failed.")
            text = ui.job_already_active()
        elif isinstance(exc, JobCooldownError):
            text = ui.job_cooldown(exc.seconds)
        else:
            logger.exception("start_scan_job failed.")
            text = ui.generic_error()
        # Stay on the review screen with every entered pair preserved;
        # never bounce the user to a resetting main menu here.
        await edit_or_send(callback, deps, callback.message.chat.id, text,
                           kb.pairs_actions_kb(bool(pairs)))


# ----------------------------------------------------------------------
# preview / running / final callbacks
# ----------------------------------------------------------------------

@router.callback_query(F.data == kb.CB_PREVIEW_CONFIRM)
async def cb_preview_confirm(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    job = await deps.jobs.get_active_job(user_id)
    if job is None or job.get("status") != "awaiting_confirmation":
        await safe_answer(callback, ui.callback_expired(), alert=True)
        return
    await safe_answer(callback)
    try:
        await deps.jobs.start_replace_job(user_id, job["job_id"])
    except Exception:
        logger.exception("start_replace_job failed.")
        await edit_or_send(callback, deps, callback.message.chat.id,
                           ui.job_data_lost(), kb.back_only_kb())


@router.callback_query(F.data == kb.CB_PREVIEW_EDIT)
async def cb_preview_edit(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    pairs = workflow.get("pairs", [])
    if not pairs:
        await safe_answer(callback, ui.callback_expired(), alert=True)
        return
    # Going back to the pairs review releases the scan results: the awaiting
    # job must be cancelled, otherwise it would keep blocking every new scan
    # (an awaiting job holds no edits, so cancelling loses nothing).
    await deps.jobs.cancel_awaiting(user_id)
    await safe_answer(callback)
    await _show_review(callback, deps, workflow)


@router.callback_query(F.data == kb.CB_PREVIEW_CANCEL)
async def cb_preview_cancel(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    await deps.jobs.cancel_awaiting(user_id)
    deps.workflows.reset(user_id, State.IDLE)
    await safe_answer(callback)
    await send_main_menu(deps, callback.message.chat.id, user_id, event=callback)


@router.callback_query(F.data == kb.CB_RUN_CANCEL)
async def cb_run_cancel(callback: CallbackQuery, deps: Deps, workflow) -> None:
    job = await deps.jobs.get_active_job(callback.from_user.id)
    if job is None:
        await safe_answer(callback, ui.nothing_to_cancel())
        return
    await safe_answer(callback)
    counters = job.get("counters", {})
    text = ui.cancel_running_confirm(
        counters.get("processed", 0), counters.get("updated", 0),
        str(job.get("channel_id", "")),
    )
    await edit_or_send(callback, deps, callback.message.chat.id, text, kb.cancel_running_kb())


@router.callback_query(F.data == kb.CB_RUN_CANCEL_YES)
async def cb_run_cancel_yes(callback: CallbackQuery, deps: Deps, workflow) -> None:
    user_id = callback.from_user.id
    job = await deps.jobs.get_active_job(user_id)
    if job is None:
        await safe_answer(callback, ui.nothing_to_cancel())
        return
    await safe_answer(callback)
    if job.get("status") == repo.JOB_AWAITING:
        # An awaiting (preview) job has no running task to signal; cancel it
        # directly so it can never block the user's next scan.
        await deps.jobs.cancel_awaiting(user_id)
        deps.workflows.reset(user_id, State.IDLE)
        await edit_or_send(callback, deps, callback.message.chat.id,
                           ui.workflow_cancelled(), None)
        return
    deps.jobs.request_cancel(job["job_id"])
    deps.workflows.reset(user_id, State.IDLE)
    await edit_or_send(callback, deps, callback.message.chat.id, ui.cancel_requested(), None)


@router.callback_query(F.data == kb.CB_RUN_CANCEL_NO)
async def cb_run_cancel_no(callback: CallbackQuery, deps: Deps, workflow) -> None:
    await safe_answer(callback)
    await edit_or_send(callback, deps, callback.message.chat.id, ui.cancel_declined(), None)


@router.callback_query(F.data == kb.CB_FINAL_MENU)
async def cb_final_menu(callback: CallbackQuery, deps: Deps, workflow) -> None:
    await safe_answer(callback)
    await send_main_menu(deps, callback.message.chat.id, callback.from_user.id, event=callback)


@router.callback_query(F.data == kb.CB_FINAL_FAILED)
async def cb_final_failed(callback: CallbackQuery, deps: Deps, workflow) -> None:
    await safe_answer(callback)
    await deps.jobs.render_failed_posts(
        callback.from_user.id, callback.message.chat.id,
        callback.message.message_id if callback.message else None,
    )
