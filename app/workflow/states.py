"""Per-user interactive workflow state machine.

Every bot user owns exactly one Workflow object. State objects are never
shared between users, and every callback/message handler checks ownership,
which guarantees multi-user isolation (user A can never see or mutate the
workflow of user B).

This module is intentionally free of aiogram/telethon imports so the state
logic can be unit tested in isolation.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict


class State(str, Enum):
    """Interactive workflow states (replacement job phases are tracked by
    the JobManager, not here)."""

    IDLE = "idle"

    # Login flow
    LOGIN_PHONE = "login_phone"
    LOGIN_OTP = "login_otp"
    LOGIN_PASSWORD = "login_password"

    # Replacement flow
    REPL_MODE = "repl_mode"
    REPL_CHANNEL = "repl_channel"
    PAIRS_INPUT = "pairs_input"
    PAIR_REVIEW = "pair_review"
    PAIR_EDIT_SELECT = "pair_edit_select"
    PAIR_EDIT_FIELD = "pair_edit_field"
    PAIR_EDIT_VALUE = "pair_edit_value"
    PAIR_DELETE_SELECT = "pair_delete_select"

    # Job-linked states
    PREVIEW = "preview"
    FINAL = "final"


@dataclass
class Workflow:
    """State container for one bot user."""

    user_id: int
    owner: int = 0
    state: State = State.IDLE
    data: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.owner:
            self.owner = self.user_id

    def belongs_to(self, user_id: int) -> bool:
        return self.owner == user_id

    def reset(self, state: State = State.IDLE) -> None:
        """Clear all step data and move to the given state.

        The reset only affects interactive workflow data; active replacement
        jobs continue independently and remain cancellable from their own
        progress message.
        """
        self.state = state
        self.data = {}

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


class WorkflowManager:
    """Holds one Workflow per bot user plus one lock per user.

    The per-user lock serializes updates of a single user so that button
    double-taps and overlapping messages can never interleave and corrupt
    the state machine. Different users never block each other.
    """

    def __init__(self) -> None:
        self._workflows: Dict[int, Workflow] = {}
        self._locks: Dict[int, asyncio.Lock] = {}

    def get(self, user_id: int) -> Workflow:
        workflow = self._workflows.get(user_id)
        if workflow is None:
            workflow = Workflow(user_id=user_id)
            self._workflows[user_id] = workflow
        return workflow

    def lock(self, user_id: int) -> asyncio.Lock:
        lock = self._locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[user_id] = lock
        return lock

    def set_state(self, user_id: int, state: State, **data: Any) -> Workflow:
        workflow = self.get(user_id)
        workflow.state = state
        if data:
            workflow.data.update(data)
        return workflow

    def reset(self, user_id: int, state: State = State.IDLE) -> Workflow:
        workflow = self.get(user_id)
        workflow.reset(state)
        return workflow

    def check_owner(self, workflow: Workflow, user_id: int) -> bool:
        """Database/app level ownership check: a workflow may only be driven
        by the user who owns it."""
        return bool(workflow and workflow.belongs_to(user_id))
