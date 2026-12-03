"""Channel scanning and post replacement engine (Telethon based).

Core guarantees:
- The scan phase NEVER edits anything; it only reads and counts.
- Edits use the connected user's own Telethon session and only happen after
  explicit user confirmation.
- Original messages are edited in place: no forwarding, no delete+repost.
- Formatting is preserved by editing with recalculated entities
  (formatting_entities), never by re-parsing text.
- Telegram UTF-16 entity offsets are handled via app.engine.entities.
- FloodWait waits are respected automatically; temporary network failures
  use bounded exponential backoff; permanent permission errors are not
  retried.
- A post counts as updated only after Telegram confirms the edit.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from telethon import errors as te_errors
from telethon import utils as te_utils
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.types import (
    Channel as _TL_CHANNEL,
    ChannelParticipantAdmin,
    ChannelParticipantCreator,
    Chat as _TL_CHAT,
    KeyboardButtonRow,
    KeyboardButtonUrl,
    ReplyInlineMarkup,
)

from app.engine.emoji_protection import (
    custom_emoji_entities,
    expected_emoji_payload,
)
from app.engine.entities import (
    EntityPreservationError,
    apply_replacements,
    find_spans,
    replace_in_string,
    utf16_offsets,
)
from app.engine.parser import Pair
from app.utils.helpers import chunks

logger = logging.getLogger(__name__)

# RPC errors that indicate a permanent permission/context problem; they are
# reported as failed posts instead of being retried forever.
_PERMANENT_RPC_NAMES = {
    "ChatAdminRequiredError",
    "ChatWriteForbiddenError",
    "UserBannedInChannelError",
    "ChannelPrivateError",
    "MessageDeleteForbiddenError",
}

_TRANSIENT_RPC_NAMES = {
    "RpcCallFailError",
    "ServerError",
    "TimeoutError",
    "TimedOutError",
    "InternalServerError",
}


class JobCancelled(Exception):
    """Raised when the user cancels a running job."""


class FloodWaitLimitExceeded(Exception):
    """Raised when Telegram keeps rate-limiting beyond the configured cap."""


@dataclass
class ScanCounters:
    scanned: int = 0
    matched: int = 0
    unsupported: int = 0


@dataclass
class ScanOutcome:
    matched_ids: List[int]
    counters: ScanCounters


@dataclass
class ReplaceCounters:
    processed: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    # Premium emoji protection (protection is ON by default).
    emoji_messages: int = 0              # processed posts carrying custom emojis
    emoji_preserved_messages: int = 0    # posts whose edit was read back and confirmed
    emoji_entities_preserved: int = 0    # individual custom emojis confirmed intact
    emoji_protection_skips: int = 0      # individual matches skipped as unsafe
    emoji_verify_failures: int = 0       # read-back found damaged/missing emojis
    emoji_verify_unverified: int = 0     # read-back impossible (network)
    formatting_unsafe_messages: int = 0  # posts skipped: entity could not be rebuilt


@dataclass
class FailedEntry:
    message_id: int
    code: str
    detail: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {"message_id": self.message_id, "code": self.code, "detail": self.detail}


@dataclass
class EditOutcome:
    kind: str            # "updated" | "skipped" | "failed"
    code: str = ""
    detail: str = ""
    emoji_present: int = 0        # 1 when the post carried custom emoji entities
    emoji_confirmed: int = 0      # custom emoji entities confirmed by the read-back
    protection_skips: int = 0     # matches skipped due to premium emoji protection
    emoji_verify: str = ""        # "" | "confirmed" | "failed" | "unverified"


class FloodWaitTracker:
    """Sleeps for Telegram-provided FloodWait durations.

    The wait is always respected (never bypassed); the counter only bounds
    how many consecutive floods one unit of work may hit before the caller
    gives that unit up and moves on (or aborts, for full-batch failures).
    """

    def __init__(self, max_consecutive: int, on_wait: Callable[[int], Awaitable[None]]) -> None:
        self._max = max(1, max_consecutive)
        self._on_wait = on_wait
        self.consecutive = 0

    async def wait(self, seconds: int) -> None:
        self.consecutive += 1
        if self.consecutive > self._max:
            raise FloodWaitLimitExceeded()
        await self._on_wait(seconds)
        await asyncio.sleep(max(1, seconds) + 1)

    def reset(self) -> None:
        self.consecutive = 0


# ----------------------------------------------------------------------
# channel resolution and permission verification
# ----------------------------------------------------------------------

async def resolve_channel_entity(client: Any, raw_input: str, max_dialog_scan: int = 2000):
    """Resolve the channel/group entity using the USER's own account.

    Accepts -100... channel ids, -... group ids and @usernames. Falls back to
    a dialog scan when the peer is not cached (raises ValueError otherwise).
    """
    raw = str(raw_input).strip()
    if raw.startswith("@"):
        return await client.get_entity(raw)

    rid = int(raw)
    try:
        return await client.get_entity(rid)
    except ValueError:
        pass

    # Not cached: scan dialogs for a matching marked id.
    async for dialog in client.iter_dialogs(limit=max_dialog_scan):
        if dialog.id == rid:
            return dialog.entity
    raise ValueError(f"entity {rid} not found")


def _is_channel(entity: Any) -> bool:
    """True for real Telethon Channel objects and compatible test doubles."""
    return isinstance(entity, _TL_CHANNEL) or type(entity).__name__ == "Channel"


def _is_small_group(entity: Any) -> bool:
    return isinstance(entity, _TL_CHAT) or type(entity).__name__ == "Chat"


async def verify_edit_permission(client: Any, entity: Any) -> Tuple[bool, str]:
    """Verify that the connected USER may edit posts in this peer.

    This check deliberately uses the Telethon (user) session, never the bot
    account: the bot's permissions are irrelevant here.
    """
    if isinstance(entity, ReplyInlineMarkup):  # defensive: wrong object
        return False, "unsupported_peer"

    try:
        if _is_channel(entity):
            try:
                result = await client(GetParticipantRequest(entity, "me"))
            except te_errors.UserNotParticipantError:
                return False, "not_admin"
            participant = result.participant
            if isinstance(participant, ChannelParticipantCreator) or (
                type(participant).__name__ == "ChannelParticipantCreator"
            ):
                return True, ""
            if isinstance(participant, ChannelParticipantAdmin) or (
                type(participant).__name__ == "ChannelParticipantAdmin"
            ):
                rights = getattr(participant, "admin_rights", None)
                if rights is not None and getattr(rights, "edit_messages", False):
                    return True, ""
                return False, "no_edit_right"
            return False, "not_admin"

        if _is_small_group(entity):
            if getattr(entity, "creator", False):
                return True, ""
            rights = getattr(entity, "admin_rights", None)
            if rights is not None and getattr(rights, "edit_messages", False):
                return True, ""
            return False, "not_admin"

        return False, "unsupported_peer"
    except te_errors.ChatAdminRequiredError:
        return False, "denied"
    except ValueError:
        return False, "denied"


def channel_display_id(entity: Any) -> str:
    try:
        return str(te_utils.get_peer_id(entity))
    except Exception:
        return str(getattr(entity, "id", "?"))


def channel_title(entity: Any) -> str:
    return str(getattr(entity, "title", "") or "")


# ----------------------------------------------------------------------
# message matching helpers
# ----------------------------------------------------------------------

def _button_strings(markup: Any) -> List[str]:
    """Collect all button texts and button URLs of a post (raw markup)."""
    values: List[str] = []
    if not isinstance(markup, ReplyInlineMarkup):
        return values
    for row in markup.rows:
        for button in row.buttons:
            label = getattr(button, "text", None)
            url = getattr(button, "url", None)
            if label:
                values.append(label)
            if url:
                values.append(url)
    return values


def post_match_text(message: Any) -> str:
    """All replaceable text of a post: caption/body + button texts/urls."""
    parts: List[str] = []
    body = getattr(message, "message", None)
    if body:
        parts.append(body)
    # Hidden text_link destinations are part of the post content too: a
    # post whose visible text is clean but whose embedded link points at
    # an OLD value must be matched (and later have that link updated).
    for entity in getattr(message, "entities", None) or []:
        url = getattr(entity, "url", None)
        if url:
            parts.append(url)
    parts.extend(_button_strings(getattr(message, "reply_markup", None)))
    return "\n".join(parts)


def is_supported_for_edit(message: Any) -> bool:
    """Posts that can never be text-edited are excluded from matching."""
    if getattr(message, "action", None) is not None:
        return False  # service message
    if getattr(message, "poll", None) is not None:
        return False  # poll text is not editable through this path
    if getattr(message, "game", None) is not None:
        return False
    return True


def has_any_match(message: Any, olds: Sequence[str]) -> bool:
    text = post_match_text(message)
    if not text:
        return False
    # Fast case-insensitive pre-check, then exact span detection.
    lowered = text.casefold()
    if not any(old.casefold() in lowered for old in olds):
        return False
    return bool(find_spans(text, olds))


# ----------------------------------------------------------------------
# markup update (hidden button links are user-visible links too)
# ----------------------------------------------------------------------

def build_updated_markup(markup: Any, pairs: Sequence[Pair]) -> Tuple[Optional[Any], bool]:
    """Return (new_markup_or_None, changed). Buttons of unknown types are
    kept untouched so Telegram never rejects the edit for their sake."""
    if not isinstance(markup, ReplyInlineMarkup) or not pairs:
        return None, False
    changed = False
    rows = []
    for row in markup.rows:
        buttons = []
        for button in row.buttons:
            if isinstance(button, KeyboardButtonUrl):
                new_text, text_changed = replace_in_string(button.text or "", pairs)
                new_url, url_changed = replace_in_string(button.url or "", pairs)
                if text_changed or url_changed:
                    changed = True
                    buttons.append(KeyboardButtonUrl(text=new_text, url=new_url))
                else:
                    buttons.append(button)
                continue
            # Other button types: update only the visible label, keeping the
            # original object semantics; keep original on any failure.
            label = getattr(button, "text", None)
            if label:
                new_label, label_changed = replace_in_string(label, pairs)
                if label_changed:
                    try:
                        raw = button.to_dict() or {}
                        params = {k: v for k, v in raw.items() if k != "_"}
                        params["text"] = new_label
                        buttons.append(type(button)(**params))
                        changed = True
                        continue
                    except Exception:
                        pass
            buttons.append(button)
        rows.append(KeyboardButtonRow(buttons=buttons))
    if not changed:
        return None, False
    return ReplyInlineMarkup(rows=rows), True


def _classify_error(exc: Exception) -> Tuple[str, str]:
    name = type(exc).__name__
    detail = str(exc).strip()[:140]
    if isinstance(exc, FloodWaitLimitExceeded):
        return "floodwait", "repeated rate limit"
    if name in _PERMANENT_RPC_NAMES:
        return "no_permission", detail
    if "BUTTON" in detail.upper():
        return "buttons_rejected", detail
    if name in _TRANSIENT_RPC_NAMES:
        return "network", detail
    if name == "MessageNotModifiedError":
        return "no_change", ""
    return "rpc_error", detail or name


# ----------------------------------------------------------------------
# scan phase
# ----------------------------------------------------------------------

async def scan_channel(
    client: Any,
    entity: Any,
    pairs: Sequence[Pair],
    *,
    on_progress: Callable[[ScanCounters], Awaitable[None]],
    progress_every: int,
    cancel_event: asyncio.Event,
    wait_time: float = 0.35,
    max_messages: int = 0,
    on_flood_wait: Optional[Callable[[int], Awaitable[None]]] = None,
    max_consecutive_floods: int = 10,
) -> ScanOutcome:
    """Read every accessible post and collect ids of matching ones.

    Nothing is edited here. FloodWait during iteration pauses the scan and
    resumes at the same position (the failed request is simply retried by
    the iterator).
    """
    olds = [pair.old for pair in pairs]
    counters = ScanCounters()
    matched_ids: List[int] = []
    tracker = FloodWaitTracker(
        max_consecutive_floods,
        on_flood_wait or (lambda _s: asyncio.sleep(0)),
    )
    iterator = client.iter_messages(
        entity, wait_time=wait_time, limit=(max_messages or None)
    )
    since_progress = 0

    while True:
        if cancel_event.is_set():
            raise JobCancelled()
        try:
            message = await iterator.__anext__()
        except StopAsyncIteration:
            break
        except te_errors.FloodWaitError as exc:
            await tracker.wait(exc.seconds)
            continue

        tracker.reset()
        counters.scanned += 1
        if message is not None:
            if not is_supported_for_edit(message):
                counters.unsupported += 1
            elif has_any_match(message, olds):
                counters.matched += 1
                matched_ids.append(message.id)

        since_progress += 1
        if since_progress >= max(1, progress_every):
            since_progress = 0
            await on_progress(counters)

    await on_progress(counters)
    return ScanOutcome(matched_ids=matched_ids, counters=counters)


# ----------------------------------------------------------------------
# replace phase
# ----------------------------------------------------------------------

async def _perform_edit(
    client: Any,
    entity: Any,
    message_id: int,
    new_text: Optional[str],
    new_entities: List[Any],
    new_markup: Optional[Any],
    tracker: FloodWaitTracker,
    retries: int,
    backoff_base: float,
) -> None:
    """Edit one post with bounded retries.

    FloodWait is respected (not counted against the retry budget up to the
    tracker cap); transient network errors use exponential backoff; permanent
    RPC errors surface immediately.
    """
    attempt = 0
    while True:
        try:
            if new_text is None:
                # Markup-only edit (button link change with unchanged text).
                await client.edit_message(
                    entity, message_id, None, buttons=new_markup
                )
            else:
                kwargs: Dict[str, Any] = {}
                if new_markup is not None:
                    kwargs["buttons"] = new_markup
                await client.edit_message(
                    entity,
                    message_id,
                    new_text,
                    formatting_entities=new_entities,
                    **kwargs,
                )
            tracker.reset()
            return
        except te_errors.FloodWaitError as exc:
            await tracker.wait(exc.seconds)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            if attempt >= retries:
                raise
            attempt += 1
            await asyncio.sleep(backoff_base * (2 ** (attempt - 1)))


async def replace_posts(
    client: Any,
    entity: Any,
    pairs: Sequence[Pair],
    matched_ids: Sequence[int],
    *,
    on_result: Callable[[EditOutcome, int], Awaitable[None]],
    cancel_event: asyncio.Event,
    edit_batch_size: int = 50,
    edit_delay: float = 0.55,
    retries: int = 3,
    backoff_base: float = 2.0,
    max_consecutive_floods: int = 12,
    on_flood_wait: Optional[Callable[[int], Awaitable[None]]] = None,
    protect_custom_emoji: bool = True,
    on_progress: Optional[Callable[[ReplaceCounters], Awaitable[None]]] = None,
) -> ReplaceCounters:
    """Edit every matching post in place, applying all pairs in one pass.

    Counters semantics:
    - processed: every matched post handled in this phase
    - updated:   Telegram confirmed the edit
    - skipped:   intentionally not edited (gone/changed/unsupported/no change)
    - failed:    edit attempted but Telegram refused or the network gave up

    Premium emoji protection (default ON): matches overlapping a custom
    emoji are skipped individually, and every edited post that carried
    custom emojis is read back from Telegram to confirm the emojis survived
    with their original document_ids and text.

    on_progress: optional callback invoked AFTER every post is processed,
    receiving the live internal counters (so the caller can render a
    continuously-updating progress message without waiting for the final
    return). It is called on the same event loop as on_result, after the
    counters are incremented, so the numbers always reflect confirmed work.
    """
    counters = ReplaceCounters()
    olds = [pair.old for pair in pairs]
    async_flood_notify = on_flood_wait or (lambda _s: asyncio.sleep(0))
    async_progress = on_progress or (lambda _c: asyncio.sleep(0))
    tracker = FloodWaitTracker(max_consecutive_floods, async_flood_notify)

    for batch in chunks(list(matched_ids), edit_batch_size):
        if cancel_event.is_set():
            raise JobCancelled()
        try:
            messages = await _fetch_batch(
                client, entity, list(batch), tracker, retries, backoff_base
            )
        except FloodWaitLimitExceeded:
            raise  # repeated rate limit: handled by the job manager
        except Exception as exc:
            # The whole batch could not be fetched; mark ids as failed.
            for message_id in batch:
                counters.processed += 1
                code, detail = _classify_error(exc)
                counters.failed += 1
                await on_result(EditOutcome("failed", code, detail), message_id)
            # Live progress: report the failed batch immediately so the
            # message does not look frozen during a long fetch failure.
            await async_progress(counters)
            continue

        for message_id, message in zip(batch, messages):
            if cancel_event.is_set():
                raise JobCancelled()
            counters.processed += 1
            outcome = await _process_single(
                client=client,
                entity=entity,
                message_id=message_id,
                message=message,
                pairs=pairs,
                olds=olds,
                tracker=tracker,
                retries=retries,
                backoff_base=backoff_base,
                protect_custom_emoji=protect_custom_emoji,
            )
            if outcome.kind == "updated":
                counters.updated += 1
            elif outcome.kind == "skipped":
                counters.skipped += 1
            else:
                counters.failed += 1
            _accumulate_protection_counters(counters, outcome)
            await on_result(outcome, message_id)
            # Live progress after every confirmed post: the caller throttles
            # the actual message edit (ProgressReporter.min_interval), so
            # invoking on_progress per post is cheap and keeps the counters
            # live even when the edit is skipped by the throttle.
            await async_progress(counters)
            await asyncio.sleep(max(0.0, edit_delay))

    return counters


def _accumulate_protection_counters(counters: ReplaceCounters, outcome: EditOutcome) -> None:
    """Fold one post's premium-emoji statistics into the job counters.

    Preservation is only claimed for posts whose edit Telegram accepted AND
    whose read-back confirmed the custom emoji entities (spec rule: never
    claim an emoji was preserved without confirmation).
    """
    counters.emoji_messages += 1 if outcome.emoji_present else 0
    counters.emoji_protection_skips += outcome.protection_skips
    if outcome.kind == "updated":
        if outcome.emoji_verify == "confirmed":
            counters.emoji_preserved_messages += 1
            counters.emoji_entities_preserved += outcome.emoji_confirmed
        elif outcome.emoji_verify == "failed":
            counters.emoji_verify_failures += 1
        elif outcome.emoji_verify == "unverified":
            counters.emoji_verify_unverified += 1
    elif outcome.code == "formatting_unsafe":
        counters.formatting_unsafe_messages += 1


async def _fetch_batch(
    client: Any,
    entity: Any,
    ids: List[int],
    tracker: FloodWaitTracker,
    retries: int,
    backoff_base: float,
) -> List[Optional[Any]]:
    attempt = 0
    while True:
        try:
            result = await client.get_messages(entity, ids=ids)
            tracker.reset()
            return result
        except te_errors.FloodWaitError as exc:
            await tracker.wait(exc.seconds)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            if attempt >= retries:
                raise
            attempt += 1
            await asyncio.sleep(backoff_base * (2 ** (attempt - 1)))


async def _verify_custom_emoji(
    client: Any,
    entity: Any,
    message_id: int,
    expected_payload: List[Tuple[int, str]],
    tracker: FloodWaitTracker,
    retries: int,
) -> Tuple[str, int]:
    """Read the edited post back and confirm its premium emojis survived.

    Returns (state, confirmed_count):
    - ("confirmed", n): the resulting Telegram message carries every
      expected custom emoji document_id with its original decorated text.
    - ("failed", n): the message lost or corrupted custom emoji entities.
    - ("unverified", 0): the read-back itself was impossible (network).

    FloodWait is respected during verification; a verification failure
    never re-edits or reverts the post (already-updated posts are never
    touched again), it is only reported.
    """
    attempt = 0
    while True:
        try:
            message = await client.get_messages(entity, ids=[message_id])
            break
        except te_errors.FloodWaitError as exc:
            await tracker.wait(exc.seconds)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            if attempt >= retries:
                return "unverified", 0
            attempt += 1
            await asyncio.sleep(1.5)
        except Exception:
            return "unverified", 0

    message = message[0] if message else None
    if message is None:
        return "unverified", 0
    body = getattr(message, "message", None) or ""
    entities = list(getattr(message, "entities", None) or [])
    try:
        actual_payload = expected_emoji_payload(body, entities, utf16_offsets(body))
    except Exception:
        return "unverified", 0

    if actual_payload == expected_payload:
        return "confirmed", len(expected_payload)

    expected_ids = {doc_id for doc_id, _ in expected_payload}
    confirmed = sum(1 for doc_id, _ in actual_payload if doc_id in expected_ids)
    if confirmed == len(expected_payload):
        # Same document_ids, but decorated text changed for at least one:
        # still a preservation failure for audit purposes.
        return "failed", 0
    return "failed", confirmed


async def _process_single(
    *,
    client: Any,
    entity: Any,
    message_id: int,
    message: Optional[Any],
    pairs: Sequence[Pair],
    olds: Sequence[str],
    tracker: FloodWaitTracker,
    retries: int,
    backoff_base: float,
    protect_custom_emoji: bool = True,
) -> EditOutcome:
    """Apply the full pair set to one post and edit it in place.

    Premium emoji protection: matches overlapping a custom emoji entity are
    skipped individually while every other match still applies; the emoji
    entities themselves keep their exact document_id and text. When the
    post carried custom emojis, the edited post is read back once to
    confirm preservation (best effort, FloodWait respected).
    """
    if message is None:
        return EditOutcome("skipped", "not_found")

    if not is_supported_for_edit(message):
        return EditOutcome("skipped", "changed_since_scan", "unsupported post type")

    body = getattr(message, "message", None) or ""
    entities = list(getattr(message, "entities", None) or [])
    markup = getattr(message, "reply_markup", None)
    emoji_present = 1 if custom_emoji_entities(entities) else 0

    try:
        text_has_matches = bool(body) and bool(find_spans(body, olds))
    except Exception:
        text_has_matches = False

    # Hidden text_link destinations may carry OLD values even when the
    # visible text no longer does. (Loop variable is deliberately named
    # `ent`: `entity` is the channel peer used for the edit below.)
    entity_url_matches = False
    for ent in entities:
        url = getattr(ent, "url", None)
        if url:
            try:
                if find_spans(url, olds):
                    entity_url_matches = True
                    break
            except Exception:
                pass

    if (
        not text_has_matches
        and not entity_url_matches
        and not isinstance(markup, ReplyInlineMarkup)
    ):
        # It matched during the scan but no longer contains any OLD value.
        return EditOutcome("skipped", "changed_since_scan")

    try:
        result = apply_replacements(
            body, entities, pairs, protect_custom_emoji=protect_custom_emoji
        )
    except EntityPreservationError:
        return EditOutcome("skipped", "formatting_unsafe")
    new_text: Optional[str] = result.new_text
    new_entities: List[Any] = result.new_entities

    try:
        new_markup, markup_changed = build_updated_markup(markup, pairs)
    except Exception:
        new_markup, markup_changed = None, False

    if not result.changed and not markup_changed:
        if result.spans_skipped_protection:
            # Every visible-text match overlapped a premium custom emoji:
            # the post is left completely untouched rather than destroying
            # or displacing its emojis (all-or-nothing per post: buttons and
            # hidden links stay unchanged too).
            return EditOutcome(
                "skipped",
                "emoji_protected",
                f"{result.spans_skipped_protection} unsafe match(es)",
                emoji_present=emoji_present,
                protection_skips=result.spans_skipped_protection,
            )
        # Nothing to change after the re-check (no text span, no hidden
        # link destination, no button text/url).
        return EditOutcome("skipped", "no_change")

    detail = ""
    if result.spans_skipped_protection:
        detail = (
            f"{result.spans_skipped_protection} unsafe match(es) skipped "
            "by premium emoji protection"
        )

    # Fingerprint of the premium emojis BEFORE the edit; verified against
    # the resulting Telegram message afterwards.
    expected_payload: List[Tuple[int, str]] = []
    if emoji_present and protect_custom_emoji:
        expected_payload = expected_emoji_payload(body, entities, utf16_offsets(body))

    try:
        await _perform_edit(
            client=client,
            entity=entity,
            message_id=message_id,
            new_text=new_text,
            new_entities=new_entities,
            new_markup=new_markup if markup_changed else None,
            tracker=tracker,
            retries=retries,
            backoff_base=backoff_base,
        )
        verify_state, confirmed = "", 0
        if expected_payload:
            verify_state, confirmed = await _verify_custom_emoji(
                client, entity, message_id, expected_payload, tracker, retries
            )
        return EditOutcome(
            "updated",
            "",
            detail,
            emoji_present=emoji_present,
            emoji_confirmed=confirmed,
            protection_skips=result.spans_skipped_protection,
            emoji_verify=verify_state,
        )
    except FloodWaitLimitExceeded:
        return EditOutcome(
            "failed", "floodwait", "repeated rate limit", emoji_present=emoji_present
        )
    except te_errors.MessageNotModifiedError:
        return EditOutcome("skipped", "no_change")
    except te_errors.RPCError as exc:
        code, detail2 = _classify_error(exc)
        if code == "buttons_rejected" and new_text is not None:
            # Degrade gracefully: edit the text without touching buttons.
            try:
                await client.edit_message(
                    entity, message_id, new_text, formatting_entities=new_entities
                )
                verify_state, confirmed = "", 0
                if expected_payload:
                    verify_state, confirmed = await _verify_custom_emoji(
                        client, entity, message_id, expected_payload, tracker, retries
                    )
                return EditOutcome(
                    "updated", "", "buttons kept unchanged",
                    emoji_present=emoji_present,
                    emoji_confirmed=confirmed,
                    protection_skips=result.spans_skipped_protection,
                    emoji_verify=verify_state,
                )
            except te_errors.RPCError as inner:
                code2, detail3 = _classify_error(inner)
                return EditOutcome(
                    "failed", code2, detail3, emoji_present=emoji_present
                )
            except (ConnectionError, OSError, asyncio.TimeoutError) as inner:
                return EditOutcome(
                    "failed", "network", str(inner)[:140], emoji_present=emoji_present
                )
        return EditOutcome("failed", code, detail2, emoji_present=emoji_present)
    except (ConnectionError, OSError, asyncio.TimeoutError) as exc:
        return EditOutcome(
            "failed", "network", str(exc)[:140], emoji_present=emoji_present
        )
