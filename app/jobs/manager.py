"""Background job manager: runs scan/replace tasks per user with isolation.

Guarantees:
- One active job per user (duplicate submissions are rejected).
- A global semaphore caps concurrent jobs to protect the dyno.
- Every user's task touches only that user's own client, workflow and job
  record; no global mutable user state.
- Jobs left running by a restart are clearly marked (see
  Repositories.mark_interrupted_on_startup).
- Cancellation is cooperative and always safe: already-updated posts are
  never reverted and the job record keeps accurate partial counters.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from telethon import errors as te_errors

from app.config import Config
from app.database import repositories as repo
from app.database.repositories import Repositories
from app.engine import replacement as engine
from app.engine.entities import apply_replacements
from app.engine.parser import Pair
from app.engine.replacement import (
    EditOutcome,
    FloodWaitLimitExceeded,
    JobCancelled,
    ScanCounters,
)
from app.jobs.reporter import ProgressReporter, safe_edit_message, safe_send_message
from app.monitoring.activity import ActivityLogger
from app.sessions.manager import (
    LoginRequiredError,
    SessionInvalidError,
    SessionManager,
)
from app.ui import keyboards as kb
from app.ui import text as ui
from app.utils.helpers import clamp
from app.workflow.states import State, WorkflowManager

logger = logging.getLogger(__name__)


class ActiveJobError(Exception):
    pass


class JobCooldownError(Exception):
    def __init__(self, seconds: int) -> None:
        self.seconds = seconds


class JobDataLostError(Exception):
    pass


class JobManager:
    def __init__(
        self,
        config: Config,
        repos: Repositories,
        sessions: SessionManager,
        workflows: WorkflowManager,
        bot: Any,
        activity: Optional[ActivityLogger] = None,
    ) -> None:
        self._config = config
        self._repos = repos
        self._sessions = sessions
        self._workflows = workflows
        self._bot = bot
        # Activity logger (LOGGER_ID group). When none is provided it
        # degrades to a disabled logger: every call stays a safe no-op.
        self._activity = activity if activity is not None else ActivityLogger(bot, None)
        self._tasks: Dict[str, asyncio.Task] = {}
        self._cancel_events: Dict[str, asyncio.Event] = {}
        self._matched: Dict[str, List[int]] = {}
        self._semaphore = asyncio.Semaphore(max(1, config.GLOBAL_JOB_LIMIT))
        # Once shutdown has begun, no new jobs may be scheduled: a task
        # created after the event loop is tearing down would leak and could
        # never be awaited. Checked in start_scan_job / start_replace_job.
        self._shutting_down = False

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    async def get_active_job(self, user_id: int) -> Optional[Dict[str, Any]]:
        return await self._repos.get_active_job(user_id)

    def _channel_label(self, job: Dict[str, Any]) -> str:
        channel_id = str(job.get("channel_id", ""))
        title = str(job.get("channel_title", "") or "")
        return f"{channel_id} · {clamp(title, 40)}" if title else channel_id

    def _pairs(self, job: Dict[str, Any]) -> List[Pair]:
        return [Pair.from_dict(p) for p in job.get("pairs", [])]

    def _scan_render(self, job: Dict[str, Any], counters: ScanCounters, reporter: ProgressReporter):
        text = ui.scanning_status(
            self._channel_label(job),
            counters.scanned,
            counters.matched,
            counters.unsupported,
            note=reporter.note or "",
        )
        return text, kb.running_kb()

    def _replace_render(self, job: Dict[str, Any], counters: engine.ReplaceCounters, reporter: ProgressReporter):
        total = max(0, int(job.get("counters", {}).get("matched", 0)) or 0)
        status = reporter.status or "Processing posts..."
        text = ui.replacement_progress(
            self._channel_label(job),
            total,
            counters.processed,
            counters.updated,
            counters.skipped,
            counters.failed,
            note=reporter.note or "",
            matched=total,
            status=status,
        )
        return text, kb.running_kb()

    async def _persist_counters(self, job_id: str, job: Dict[str, Any],
                                scan: Dict[str, int], replace: Dict[str, int]) -> None:
        await self._repos.update_job(job_id, {"counters": {**(job.get("counters", {})), **{
            "scanned": scan.get("scanned", job.get("counters", {}).get("scanned", 0)),
            "matched": scan.get("matched", job.get("counters", {}).get("matched", 0)),
            "unsupported": scan.get("unsupported", job.get("counters", {}).get("unsupported", 0)),
            "processed": replace.get("processed", 0),
            "updated": replace.get("updated", 0),
            "skipped": replace.get("skipped", 0),
            "failed": replace.get("failed", 0),
            "emoji_messages": replace.get("emoji_messages", 0),
            "emoji_preserved_messages": replace.get("emoji_preserved_messages", 0),
            "emoji_entities_preserved": replace.get("emoji_entities_preserved", 0),
            "emoji_protection_skips": replace.get("emoji_protection_skips", 0),
            "emoji_verify_failures": replace.get("emoji_verify_failures", 0),
            "emoji_verify_unverified": replace.get("emoji_verify_unverified", 0),
            "formatting_unsafe_messages": replace.get("formatting_unsafe_messages", 0),
        }}})

    def _emoji_report(self, counters: engine.ReplaceCounters) -> str:
        """PREMIUM EMOJI PROTECTION section, rendered only when relevant."""
        if not (
            counters.emoji_messages
            or counters.emoji_protection_skips
            or counters.formatting_unsafe_messages
        ):
            return ""
        return ui.premium_emoji_protection_report(
            messages_with_emojis=counters.emoji_messages,
            emojis_preserved=counters.emoji_entities_preserved,
            unsafe_skipped=counters.emoji_protection_skips,
            replacements_completed=counters.updated,
            preserved_messages=counters.emoji_preserved_messages,
            entity_failures=(
                counters.emoji_verify_failures + counters.formatting_unsafe_messages
            ),
            unverified=counters.emoji_verify_unverified,
        )

    # ------------------------------------------------------------------
    # startup recovery
    # ------------------------------------------------------------------

    async def recover_interrupted(self) -> None:
        total = await self._repos.mark_interrupted_on_startup()
        logger.info("Job recovery check complete (%d marked).", total)

    # ------------------------------------------------------------------
    # starting jobs
    # ------------------------------------------------------------------

    async def _precheck(self, user_id: int) -> None:
        active = await self._repos.get_active_job(user_id)
        if active is not None:
            raise ActiveJobError()
        latest = await self._repos.get_latest_completed_job(user_id)
        if latest is not None:
            started = latest.get("created_at")
            if started is not None:
                from app.utils.helpers import utcnow, to_utc_aware

                # ``started`` comes from MongoDB. The motor client is configured
                # ``tz_aware=True`` so it is aware, but legacy documents written
                # before that change (or by external tools) come back naive and
                # would crash on subtraction against the aware ``utcnow()`` with
                # "can't subtract offset-naive and offset-aware datetimes".
                # ``to_utc_aware`` stamps naive UTC timestamps with tzinfo without
                # shifting the wall-clock value, so the cooldown math stays exact.
                started = to_utc_aware(started)
                elapsed = (utcnow() - started).total_seconds()
                if elapsed < self._config.JOB_START_COOLDOWN_SECONDS:
                    raise JobCooldownError(
                        int(self._config.JOB_START_COOLDOWN_SECONDS - elapsed)
                    )

    async def start_scan_job(
        self,
        user_id: int,
        chat_id: int,
        *,
        mode: str,
        channel_id: str,
        channel_title: str,
        pairs: List[Pair],
    ) -> str:
        if self._shutting_down:
            raise ActiveJobError()
        await self._precheck(user_id)
        payload = [pair.to_dict() for pair in pairs]
        initial_text = ui.scanning_status(f"{channel_id}", 0, 0, 0)
        progress_message_id = await safe_send_message(
            self._bot, chat_id, initial_text, kb.running_kb()
        )
        job_id = await self._repos.create_job({
            "user_id": user_id,
            "mode": mode,
            "channel_id": channel_id,
            "channel_title": channel_title,
            "pairs": payload,
            "chat_id": chat_id,
            "progress_message_id": progress_message_id,
            "status": repo.JOB_SCANNING,
        })
        self._cancel_events[job_id] = asyncio.Event()
        task = asyncio.create_task(self._run_scan(user_id, job_id), name=f"scan-{job_id}")
        self._tasks[job_id] = task
        logger.info("Job %s (scan) started for user %s.", job_id, user_id)
        await self._activity.task_started(
            user_id, str(channel_id), str(mode), len(payload), operation="scan"
        )
        return job_id

    async def start_replace_job(self, user_id: int, job_id: str) -> None:
        if self._shutting_down:
            raise ActiveJobError()
        job = await self._repos.get_job(job_id)
        if job is None or job.get("user_id") != user_id:
            raise JobDataLostError()
        if job.get("status") != repo.JOB_AWAITING:
            raise ActiveJobError()
        matched = self._matched.get(job_id)
        if not matched:
            raise JobDataLostError()
        await self._repos.set_job_status(job_id, repo.JOB_RUNNING)
        self._cancel_events.setdefault(job_id, asyncio.Event())
        task = asyncio.create_task(self._run_replace(user_id, job_id), name=f"repl-{job_id}")
        self._tasks[job_id] = task
        logger.info("Job %s (replace) started for user %s.", job_id, user_id)
        await self._activity.task_started(
            user_id,
            str(job.get("channel_id", "")),
            str(job.get("mode", "")),
            len(job.get("pairs", [])),
            operation="replace",
        )

    # ------------------------------------------------------------------
    # cancellation
    # ------------------------------------------------------------------

    def request_cancel(self, job_id: str) -> None:
        event = self._cancel_events.get(job_id)
        if event is not None:
            event.set()
            logger.info("Cancellation requested for job %s.", job_id)

    async def cancel_awaiting(self, user_id: int) -> None:
        job = await self._repos.get_active_job(user_id)
        if job is not None and job.get("status") == repo.JOB_AWAITING:
            await self._repos.set_job_status(job["job_id"], repo.JOB_CANCELLED, "cancelled before confirmation")
            self._matched.pop(job["job_id"], None)
            self._cleanup(job["job_id"])

    # ------------------------------------------------------------------
    # task bodies
    # ------------------------------------------------------------------

    def _cleanup(self, job_id: str) -> None:
        self._tasks.pop(job_id, None)
        self._cancel_events.pop(job_id, None)

    async def _run_scan(self, user_id: int, job_id: str) -> None:
        job = await self._repos.get_job(job_id)
        if job is None:
            return
        counters = ScanCounters()
        reporter: Optional[ProgressReporter] = None
        try:
            async with self._semaphore:
                client = await self._sessions.get_client(user_id)
                entity = await engine.resolve_channel_entity(
                    client, str(job["channel_id"]), self._config.MAX_DIALOG_SCAN
                )
                await self._repos.update_job(job_id, {
                    "channel_title": engine.channel_title(entity) or job.get("channel_title", ""),
                })
                job = await self._repos.get_job(job_id) or job

                cancel_event = self._cancel_events.get(job_id, asyncio.Event())
                reporter = ProgressReporter(
                    self._bot,
                    job["chat_id"],
                    job.get("progress_message_id"),
                    min_interval=self._config.PROGRESS_MIN_INTERVAL,
                )
                scan_counters = ScanCounters()
                reporter.render = lambda: self._scan_render(job, scan_counters, reporter)

                async def on_progress(current: ScanCounters) -> None:
                    scan_counters.scanned = current.scanned
                    scan_counters.matched = current.matched
                    scan_counters.unsupported = current.unsupported
                    await reporter.update()

                async def on_scan_flood(seconds: int) -> None:
                    await reporter.flood_wait(seconds, ui.floodwait_note(seconds))
                    reporter.clear_note()

                outcome = await engine.scan_channel(
                    client,
                    entity,
                    self._pairs(job),
                    on_progress=on_progress,
                    progress_every=self._config.SCAN_PROGRESS_EVERY,
                    cancel_event=cancel_event,
                    wait_time=self._config.SCAN_WAIT_TIME,
                    max_messages=self._config.MAX_SCAN_MESSAGES,
                    on_flood_wait=on_scan_flood,
                )
                counters = outcome.counters

                await self._persist_counters(job_id, job, {
                    "scanned": counters.scanned,
                    "matched": counters.matched,
                    "unsupported": counters.unsupported,
                }, {})

                if not outcome.matched_ids:
                    await self._repos.set_job_status(job_id, repo.JOB_CANCELLED, "no matches")
                    text = ui.scan_no_matches(self._channel_label(job), counters.scanned)
                    await safe_edit_message(
                        self._bot, job["chat_id"], job.get("progress_message_id"),
                        text, kb.no_matches_kb(),
                    )
                    self._workflows.set_state(user_id, State.IDLE)
                    await self._activity.task_finished(
                        user_id,
                        str(job.get("channel_id", "")),
                        str(job.get("mode", "")),
                        "completed",
                        skipped=counters.scanned,
                        pairs_count=len(job.get("pairs", [])),
                    )
                    return

                self._matched[job_id] = outcome.matched_ids
                await self._repos.set_job_status(job_id, repo.JOB_AWAITING)

                await self._render_preview(user_id, job_id, job, entity, outcome.matched_ids)
        except JobCancelled:
            await self._repos.set_job_status(job_id, repo.JOB_CANCELLED, "cancelled by user during scan")
            await self._finish_cancelled(job_id, job)
            self._workflows.set_state(user_id, State.IDLE)
        except (LoginRequiredError, SessionInvalidError):
            await self._repos.set_job_status(job_id, repo.JOB_FAILED, "session invalid")
            await self._render_session_error(job)
            self._workflows.set_state(user_id, State.IDLE)
            await self._activity.task_failed(
                user_id, str(job.get("channel_id", "")), "session invalid"
            )
        except FloodWaitLimitExceeded:
            await self._repos.set_job_status(job_id, repo.JOB_FAILED, "repeated rate limit")
            await self._render_flood_abort(job)
            self._workflows.set_state(user_id, State.IDLE)
            await self._activity.task_failed(
                user_id, str(job.get("channel_id", "")), "repeated rate limit"
            )
        except ValueError as exc:
            await self._repos.set_job_status(job_id, repo.JOB_FAILED, f"channel not found: {exc}")
            text = ui.channel_access_denied("not_found")
            await safe_edit_message(self._bot, job["chat_id"], job.get("progress_message_id"),
                                    text, kb.final_kb(False))
            self._workflows.set_state(user_id, State.IDLE)
            await self._activity.task_failed(
                user_id, str(job.get("channel_id", "")), "channel not found"
            )
        except te_errors.ChannelPrivateError:
            await self._repos.set_job_status(job_id, repo.JOB_FAILED, "channel inaccessible")
            text = ui.channel_access_denied("denied")
            await safe_edit_message(self._bot, job["chat_id"], job.get("progress_message_id"),
                                    text, kb.final_kb(False))
            self._workflows.set_state(user_id, State.IDLE)
            await self._activity.task_failed(
                user_id, str(job.get("channel_id", "")), "channel inaccessible"
            )
        except Exception as exc:
            logger.exception("Scan job %s crashed.", job_id)
            await self._repos.set_job_status(job_id, repo.JOB_FAILED, "unexpected error")
            text = ui.final_report(
                "failed",
                self._channel_label(job),
                total_scanned=counters.scanned,
                matching_posts=counters.matched,
                updated=0,
                failed=0,
                total_pairs=len(job.get("pairs", [])),
                reason_summary=ui.reason_text("rpc_error", "scan aborted"),
            )
            await safe_edit_message(self._bot, job["chat_id"], job.get("progress_message_id"),
                                    text, kb.final_kb(False))
            self._workflows.set_state(user_id, State.IDLE)
            await self._activity.error(
                "scan job crashed", exc, user_id=user_id
            )
        finally:
            self._cleanup(job_id)

    async def _render_preview(
        self, user_id: int, job_id: str, job: Dict[str, Any], entity: Any, matched_ids: List[int]
    ) -> None:
        """Fetch a few sample posts and render the confirmation preview."""
        client = await self._sessions.get_client(user_id)
        pairs = self._pairs(job)
        samples: List[str] = []
        sample_ids = matched_ids[: self._config.PREVIEW_SAMPLES]
        if sample_ids:
            messages = await client.get_messages(entity, ids=sample_ids)
            for message in messages:
                if message is None:
                    continue
                body = getattr(message, "message", None) or ""
                olds = [pair.old for pair in pairs]
                if body and engine.find_spans(body, olds):
                    # The preview must be honest about premium emoji
                    # protection: unsafe matches are shown as skipped.
                    result = apply_replacements(
                        body,
                        list(getattr(message, "entities", None) or []),
                        pairs,
                        protect_custom_emoji=self._config.PROTECT_CUSTOM_EMOJI,
                    )
                    if result.changed and result.new_text != body:
                        samples.append(ui.sample_post(message.id, body, result.new_text))
                    elif result.spans_skipped_protection:
                        samples.append(
                            ui.sample_protected_post(message.id, result.spans_skipped_protection)
                        )
                    else:
                        samples.append(ui.sample_button_only(message.id))
                else:
                    samples.append(ui.sample_button_only(message.id))
        text = ui.preview(
            job["mode"],
            self._channel_label(job),
            pairs,
            len(matched_ids),
            samples,
        )
        await safe_edit_message(
            self._bot, job["chat_id"], job.get("progress_message_id"), text, kb.preview_kb()
        )
        self._workflows.set_state(user_id, State.PREVIEW, job_id=job_id)

    async def _run_replace(self, user_id: int, job_id: str) -> None:
        job = await self._repos.get_job(job_id)
        if job is None:
            return
        replace_counters = engine.ReplaceCounters()
        try:
            async with self._semaphore:
                client = await self._sessions.get_client(user_id)
                entity = await engine.resolve_channel_entity(
                    client, str(job["channel_id"]), self._config.MAX_DIALOG_SCAN
                )
                matched = self._matched.get(job_id, [])
                cancel_event = self._cancel_events.get(job_id, asyncio.Event())
                reporter = ProgressReporter(
                    self._bot,
                    job["chat_id"],
                    job.get("progress_message_id"),
                    min_interval=self._config.PROGRESS_MIN_INTERVAL,
                )
                reporter.render = lambda: self._replace_render(job, replace_counters, reporter)
                reporter.set_status("Processing posts...")
                # Send an immediate first update so the user sees the live
                # progress message the instant the job starts, before the
                # first edit completes (the engine throttles later edits).
                await reporter.update(force=True)

                last_persist = 0.0
                failed_logged = 0

                async def on_result(outcome: EditOutcome, message_id: int) -> None:
                    nonlocal last_persist, failed_logged
                    if outcome.kind == "failed" and failed_logged < self._config.FAILED_LOG_CAP:
                        failed_logged += 1
                        await self._repos.add_failed_message(
                            job_id,
                            {"message_id": message_id, "code": outcome.code,
                             "detail": outcome.detail},
                            self._config.FAILED_LOG_CAP,
                        )
                    now = asyncio.get_event_loop().time()
                    if now - last_persist > 10.0:
                        last_persist = now
                        await self._persist_counters(job_id, job, {}, {
                            "processed": replace_counters.processed,
                            "updated": replace_counters.updated,
                            "skipped": replace_counters.skipped,
                            "failed": replace_counters.failed,
                            "emoji_messages": replace_counters.emoji_messages,
                            "emoji_preserved_messages": replace_counters.emoji_preserved_messages,
                            "emoji_entities_preserved": replace_counters.emoji_entities_preserved,
                            "emoji_protection_skips": replace_counters.emoji_protection_skips,
                            "emoji_verify_failures": replace_counters.emoji_verify_failures,
                            "emoji_verify_unverified": replace_counters.emoji_verify_unverified,
                            "formatting_unsafe_messages": replace_counters.formatting_unsafe_messages,
                        })

                async def on_progress(live: engine.ReplaceCounters) -> None:
                    # The engine maintains its own internal counters; mirror
                    # them into the manager's replace_counters so the render
                    # closure (bound to replace_counters) shows LIVE numbers.
                    # Without this, the progress message rendered zeros until
                    # the engine returned final_counters at the end - the
                    # reported "progress never updates, only final results"
                    # bug. We copy field-by-field (no rebinding) so the render
                    # closure and the persist closure keep the same object.
                    replace_counters.processed = live.processed
                    replace_counters.updated = live.updated
                    replace_counters.skipped = live.skipped
                    replace_counters.failed = live.failed
                    replace_counters.emoji_messages = live.emoji_messages
                    replace_counters.emoji_preserved_messages = live.emoji_preserved_messages
                    replace_counters.emoji_entities_preserved = live.emoji_entities_preserved
                    replace_counters.emoji_protection_skips = live.emoji_protection_skips
                    replace_counters.emoji_verify_failures = live.emoji_verify_failures
                    replace_counters.emoji_verify_unverified = live.emoji_verify_unverified
                    replace_counters.formatting_unsafe_messages = live.formatting_unsafe_messages
                    if reporter.status is None:
                        reporter.set_status("Processing posts...")
                    await reporter.update()

                async def on_flood(seconds: int) -> None:
                    await reporter.flood_wait(seconds, ui.floodwait_note(seconds))
                    reporter.clear_note()
                    reporter.set_status("Processing posts...")

                final_counters = await engine.replace_posts(
                    client,
                    entity,
                    self._pairs(job),
                    matched,
                    on_result=on_result,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                    edit_batch_size=self._config.EDIT_BATCH_SIZE,
                    edit_delay=self._config.EDIT_DELAY_SECONDS,
                    retries=self._config.EDIT_RETRIES,
                    backoff_base=self._config.RETRY_BACKOFF_BASE,
                    max_consecutive_floods=self._config.MAX_CONSECUTIVE_FLOODWAITS,
                    on_flood_wait=on_flood,
                    protect_custom_emoji=self._config.PROTECT_CUSTOM_EMOJI,
                )
                # The last on_progress already mirrored the final numbers into
                # the closure's replace_counters, but copy once more so the
                # render closure and _finish_* always see the authoritative
                # final values even if the engine returned a fresh object.
                replace_counters.processed = final_counters.processed
                replace_counters.updated = final_counters.updated
                replace_counters.skipped = final_counters.skipped
                replace_counters.failed = final_counters.failed
                replace_counters.emoji_messages = final_counters.emoji_messages
                replace_counters.emoji_preserved_messages = final_counters.emoji_preserved_messages
                replace_counters.emoji_entities_preserved = final_counters.emoji_entities_preserved
                replace_counters.emoji_protection_skips = final_counters.emoji_protection_skips
                replace_counters.emoji_verify_failures = final_counters.emoji_verify_failures
                replace_counters.emoji_verify_unverified = final_counters.emoji_verify_unverified
                replace_counters.formatting_unsafe_messages = final_counters.formatting_unsafe_messages

                # Final live update (force=True) so the last counters are shown
                # BEFORE the completion summary replaces the message. If this
                # edit fails, _finish_completed still sends the final report
                # below, so the results are never lost.
                reporter.set_status(None)
                await reporter.update(force=True)
                await self._persist_counters(job_id, job, {}, {
                    "processed": final_counters.processed,
                    "updated": final_counters.updated,
                    "skipped": final_counters.skipped,
                    "failed": final_counters.failed,
                    "emoji_messages": final_counters.emoji_messages,
                    "emoji_preserved_messages": final_counters.emoji_preserved_messages,
                    "emoji_entities_preserved": final_counters.emoji_entities_preserved,
                    "emoji_protection_skips": final_counters.emoji_protection_skips,
                    "emoji_verify_failures": final_counters.emoji_verify_failures,
                    "emoji_verify_unverified": final_counters.emoji_verify_unverified,
                    "formatting_unsafe_messages": final_counters.formatting_unsafe_messages,
                })
                await self._finish_completed(user_id, job_id, job, final_counters)
        except JobCancelled:
            await self._repos.set_job_status(job_id, repo.JOB_CANCELLED, "cancelled by user")
            await self._finish_cancelled(job_id, job, replace_counters)
            self._workflows.set_state(user_id, State.FINAL)
        except (LoginRequiredError, SessionInvalidError):
            await self._repos.set_job_status(job_id, repo.JOB_FAILED, "session invalid")
            await self._render_session_error(job)
            self._workflows.set_state(user_id, State.IDLE)
            await self._activity.task_failed(
                user_id, str(job.get("channel_id", "")), "session invalid"
            )
        except FloodWaitLimitExceeded:
            await self._repos.set_job_status(job_id, repo.JOB_FAILED, "repeated rate limit")
            await self._render_flood_abort(job, replace_counters)
            self._workflows.set_state(user_id, State.FINAL)
            await self._activity.task_failed(
                user_id, str(job.get("channel_id", "")), "repeated rate limit"
            )
        except JobDataLostError:
            await self._repos.set_job_status(job_id, repo.JOB_FAILED, "scan data lost")
            await self._render_data_lost(job)
            self._workflows.set_state(user_id, State.IDLE)
            await self._activity.task_failed(
                user_id, str(job.get("channel_id", "")), "scan data lost"
            )
        except Exception as exc:
            logger.exception("Replace job %s crashed.", job_id)
            await self._repos.set_job_status(job_id, repo.JOB_FAILED, "unexpected error")
            await self._render_crash(job, replace_counters)
            self._workflows.set_state(user_id, State.FINAL)
            await self._activity.error(
                "replace job crashed", exc, user_id=user_id
            )
        finally:
            self._matched.pop(job_id, None)
            self._cleanup(job_id)

    # ------------------------------------------------------------------
    # completion rendering
    # ------------------------------------------------------------------

    async def _finish_completed(
        self, user_id: int, job_id: str, job: Dict[str, Any],
        counters: engine.ReplaceCounters,
    ) -> None:
        await self._repos.set_job_status(job_id, repo.JOB_COMPLETED)
        await self._record_history(user_id, job, counters, repo.JOB_COMPLETED)
        scan = job.get("counters", {})
        failed = job.get("failed_messages", []) or []
        text = ui.final_report(
            "completed",
            self._channel_label(job),
            total_scanned=scan.get("scanned", 0),
            matching_posts=scan.get("matched", 0),
            updated=counters.updated,
            failed=counters.failed,
            total_pairs=len(job.get("pairs", [])),
            reason_summary=self._reason_summary(job),
            emoji_report=self._emoji_report(counters),
        )
        await safe_edit_message(
            self._bot, job["chat_id"], job.get("progress_message_id"),
            text, kb.final_kb(bool(failed)),
        )
        self._workflows.set_state(user_id, State.FINAL, job_id=job_id)
        # Activity log: operation type, channel, success/failure/skip counts
        # and the premium emoji protection outcome.
        await self._activity.task_finished(
            user_id,
            str(job.get("channel_id", "")),
            str(job.get("mode", "")),
            "completed",
            updated=counters.updated,
            skipped=counters.skipped,
            failed=counters.failed,
            pairs_count=len(job.get("pairs", [])),
            emoji_kept=counters.emoji_entities_preserved,
            emoji_skips=counters.emoji_protection_skips,
            emoji_verify_failures=(
                counters.emoji_verify_failures + counters.formatting_unsafe_messages
            ),
        )
        if counters.emoji_protection_skips or counters.formatting_unsafe_messages:
            await self._activity.protection_skips(
                user_id,
                str(job.get("channel_id", "")),
                counters.emoji_protection_skips,
                counters.formatting_unsafe_messages,
            )

    async def _finish_cancelled(
        self, job_id: str, job: Dict[str, Any],
        counters: Optional[engine.ReplaceCounters] = None,
    ) -> None:
        await self._record_history(job.get("user_id"), job, counters, repo.JOB_CANCELLED)
        scan = job.get("counters", {})
        c = counters or engine.ReplaceCounters()
        failed = job.get("failed_messages", []) or []
        text = ui.final_report(
            "cancelled",
            self._channel_label(job),
            total_scanned=scan.get("scanned", 0),
            matching_posts=scan.get("matched", 0),
            updated=c.updated,
            failed=c.failed,
            total_pairs=len(job.get("pairs", [])),
            emoji_report=self._emoji_report(c),
        )
        await safe_edit_message(
            self._bot, job["chat_id"], job.get("progress_message_id"),
            text, kb.final_kb(bool(failed)),
        )
        await self._activity.task_finished(
            int(job.get("user_id") or 0),
            str(job.get("channel_id", "")),
            str(job.get("mode", "")),
            "cancelled",
            updated=c.updated,
            skipped=c.skipped,
            failed=c.failed,
            pairs_count=len(job.get("pairs", [])),
            emoji_kept=c.emoji_entities_preserved,
            emoji_skips=c.emoji_protection_skips,
            emoji_verify_failures=(
                c.emoji_verify_failures + c.formatting_unsafe_messages
            ),
        )

    def _reason_summary(self, job: Dict[str, Any]) -> str:
        entries = job.get("failed_messages", []) or []
        if not entries:
            return ""
        counts: Dict[str, int] = {}
        for entry in entries:
            counts[entry.get("code", "rpc_error")] = counts.get(entry.get("code", "rpc_error"), 0) + 1
        parts = [f"{ui.reason_text(code)} x{n}" for code, n in sorted(counts.items())]
        return "; ".join(parts)

    async def _record_history(
        self, user_id: int, job: Dict[str, Any],
        counters: Optional[engine.ReplaceCounters], status: str,
    ) -> None:
        if user_id is None:
            return
        c = counters or engine.ReplaceCounters()
        scan = job.get("counters", {})
        from app.utils.helpers import utcnow

        await self._repos.add_history({
            "user_id": user_id,
            "job_id": job.get("job_id"),
            "mode": job.get("mode"),
            "channel_id": job.get("channel_id"),
            "channel_title": job.get("channel_title", ""),
            "pairs_count": len(job.get("pairs", [])),
            "scanned": scan.get("scanned", 0),
            "matched": scan.get("matched", 0),
            "updated": c.updated,
            "skipped": c.skipped,
            "failed": c.failed,
            "emoji_messages": c.emoji_messages,
            "emoji_preserved": c.emoji_entities_preserved,
            "emoji_protection_skips": c.emoji_protection_skips,
            "status": status,
            "completed_at": utcnow(),
        })

    async def _render_session_error(self, job: Dict[str, Any]) -> None:
        text = ui.session_expired()
        await safe_edit_message(
            self._bot, job["chat_id"], job.get("progress_message_id"),
            text, kb.main_menu(connected=False),
        )

    async def _render_flood_abort(
        self, job: Dict[str, Any], counters: Optional[engine.ReplaceCounters] = None,
    ) -> None:
        c = counters or engine.ReplaceCounters()
        scan = job.get("counters", {})
        text = ui.final_report(
            "failed",
            self._channel_label(job),
            total_scanned=scan.get("scanned", 0),
            matching_posts=scan.get("matched", 0),
            updated=c.updated,
            failed=c.failed,
            total_pairs=len(job.get("pairs", [])),
            reason_summary=ui.reason_text("floodwait"),
            emoji_report=self._emoji_report(c),
        )
        await safe_edit_message(
            self._bot, job["chat_id"], job.get("progress_message_id"),
            text, kb.final_kb(False),
        )

    async def _render_data_lost(self, job: Dict[str, Any]) -> None:
        text = ui.job_data_lost()
        await safe_edit_message(
            self._bot, job["chat_id"], job.get("progress_message_id"),
            text, kb.final_kb(False),
        )

    async def _render_crash(
        self, job: Dict[str, Any], counters: Optional[engine.ReplaceCounters] = None,
    ) -> None:
        c = counters or engine.ReplaceCounters()
        scan = job.get("counters", {})
        text = ui.final_report(
            "failed",
            self._channel_label(job),
            total_scanned=scan.get("scanned", 0),
            matching_posts=scan.get("matched", 0),
            updated=c.updated,
            failed=c.failed,
            total_pairs=len(job.get("pairs", [])),
            reason_summary=ui.reason_text("rpc_error", "unexpected error"),
            emoji_report=self._emoji_report(c),
        )
        await safe_edit_message(
            self._bot, job["chat_id"], job.get("progress_message_id"),
            text, kb.final_kb(False),
        )

    # ------------------------------------------------------------------
    # failed posts view
    # ------------------------------------------------------------------

    async def render_failed_posts(self, user_id: int, chat_id: int, message_id: Optional[int]) -> None:
        job = await self._repos.get_active_job(user_id)
        if job is None:
            job = await self._repos.get_latest_completed_job(user_id)
        entries = (job or {}).get("failed_messages", []) or []
        limit = self._config.FAILED_VIEW_LIMIT
        lines = [
            ui.failed_post_line(entry.get("message_id", 0),
                                ui.reason_text(entry.get("code", "rpc_error"),
                                               entry.get("detail", "")))
            for entry in entries[:limit]
        ]
        text = ui.failed_posts(lines, max(0, len(entries) - limit))
        await safe_edit_message(self._bot, chat_id, message_id, text, kb.final_kb(False))

    # ------------------------------------------------------------------
    # shutdown
    # ------------------------------------------------------------------

    async def shutdown(self) -> None:
        """Graceful, idempotent shutdown: stop tasks; DB records are marked
        on next boot.

        Sets the shutdown flag FIRST so no new job can be scheduled while
        existing tasks are being cancelled. Each task's exception is
        retrieved so asyncio never warns about an unretrieved task
        exception. Calling shutdown() twice is safe: the second call finds
        an empty task map and returns immediately.
        """
        self._shutting_down = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await asyncio.wait_for(task, timeout=5)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                # Retrieve the exception so asyncio does not log an
                # "unretrieved task exception" warning during teardown.
                try:
                    task.exception()
                except (asyncio.CancelledError, asyncio.InvalidStateError):
                    pass
        self._tasks.clear()
        self._cancel_events.clear()
        logger.info("Job manager shut down.")
