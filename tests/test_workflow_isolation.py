"""Multi-user workflow isolation and ownership checks."""
from __future__ import annotations

import asyncio

from app.workflow.states import State, WorkflowManager


def test_users_get_separate_workflows():
    manager = WorkflowManager()
    a = manager.get(111)
    b = manager.get(222)
    assert a is not b
    assert a.user_id == 111 and b.user_id == 222


def test_state_and_data_do_not_mix():
    manager = WorkflowManager()
    manager.set_state(111, State.LOGIN_OTP, phone="+111", phone_code_hash="hash-A")
    manager.set_state(222, State.REPL_CHANNEL, mode="link")

    a = manager.get(111)
    b = manager.get(222)
    assert a.state == State.LOGIN_OTP and b.state == State.REPL_CHANNEL
    assert a.get("phone") == "+111"
    assert b.get("phone") is None
    assert b.get("mode") == "link"
    assert a.get("mode") is None


def test_owner_check_blocks_foreign_access():
    manager = WorkflowManager()
    workflow = manager.get(111)
    assert manager.check_owner(workflow, 111)
    assert not manager.check_owner(workflow, 222)


def test_reset_clears_data_only_for_that_user():
    manager = WorkflowManager()
    manager.set_state(111, State.PAIR_REVIEW, pairs=[1, 2, 3])
    manager.set_state(222, State.PAIR_REVIEW, pairs=[9])
    manager.reset(111)
    assert manager.get(111).state == State.IDLE
    assert manager.get(111).get("pairs") is None
    assert manager.get(222).get("pairs") == [9]


def test_per_user_locks_are_independent():
    manager = WorkflowManager()
    lock_a = manager.lock(111)
    lock_b = manager.lock(222)
    assert lock_a is not lock_b
    assert manager.lock(111) is lock_a  # stable identity

    async def scenario() -> bool:
        locked_while_held = False

        async def hold():
            async with lock_a:
                await asyncio.sleep(0.02)

        async def try_other():
            nonlocal locked_while_held
            async with lock_b:  # must NOT be blocked by lock_a
                locked_while_held = True

        await asyncio.gather(hold(), try_other())
        return locked_while_held

    loop = asyncio.new_event_loop()
    try:
        assert loop.run_until_complete(scenario())
    finally:
        loop.close()
