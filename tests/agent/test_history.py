"""Delegated transcripts after the parent switches provider."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from agent_core import Principal, Session, SQLiteSessionStore, UserMessage
from agent_core.delegation import DelegationLink

from ssd_studio.agent.history import WorkspaceHistory, transcript_parent


@pytest.mark.parametrize("delete_parent", [False, True])
async def test_switched_delegation_uses_one_parent_store(
    tmp_path: Path, delete_parent: bool
) -> None:
    async def open_store(path: Path) -> SQLiteSessionStore:
        return SQLiteSessionStore(path, include_delegated_in_history=False)

    history = WorkspaceHistory(tmp_path, open_store)
    original = await history.for_provider("first.sqlite3")
    current = await history.for_provider("second.sqlite3")
    principal = Principal(user_id="owner")
    parent = await original.create(principal)
    parent.messages.append(UserMessage(content="delegate"))
    await current.checkpoint_turn(parent, "run", parent.messages[0].id)
    with (
        closing(sqlite3.connect(tmp_path / "first.sqlite3")) as first,
        closing(sqlite3.connect(tmp_path / "second.sqlite3")) as second,
    ):
        assert first.execute("SELECT id, children FROM session_turn_checkpoints").fetchall() == [
            (parent.id, "[]")
        ]
        assert second.execute("SELECT id FROM session_turn_checkpoints").fetchall() == []
    children = [Session.new(principal), Session.new(principal)]
    for child in children:
        child.delegation = DelegationLink(
            parent_session_id=parent.id,
            parent_run_id="run",
            parent_call_id="call",
            child_run_id=child.id,
        )
        child.messages.append(UserMessage(content="work"))
    await current.stage_delegated_session(children[0])
    await current.checkpoint_turn(parent, "run", parent.messages[0].id)
    with (
        closing(sqlite3.connect(tmp_path / "first.sqlite3")) as first,
        closing(sqlite3.connect(tmp_path / "second.sqlite3")) as second,
    ):
        assert second.execute("SELECT id FROM session_turn_checkpoints").fetchall() == []
        [(session_id, staged)] = first.execute(
            "SELECT id, children FROM session_turn_checkpoints"
        ).fetchall()
        assert session_id == parent.id
        assert json.loads(staged)[0]["delegation_origin"] == "second.sqlite3"
    if delete_parent:
        # Parent deletion timed out before the second child completed.
        await current.delete(parent.id)
    await current.stage_delegated_session(children[1])
    await current.checkpoint_turn(parent, "run", parent.messages[0].id)
    for child in children:
        assert await current.get(child.id) is not None
        assert await original.get(child.id) is None
        assert await SQLiteSessionStore(tmp_path / "first.sqlite3").get(child.id) is None
    if not delete_parent:
        await current.save_with_delegated_sessions(parent, "run")
    current.clear_delegated_sessions("run")
    with closing(sqlite3.connect(tmp_path / "first.sqlite3")) as first:
        assert first.execute("SELECT id FROM session_turn_checkpoints").fetchall() == []
        assert first.execute("SELECT id FROM session_parent_deletions").fetchall() == (
            [(parent.id,)] if delete_parent else []
        )
    if delete_parent:
        for child in children:
            assert await current.get(child.id) is None
        return

    restarted = WorkspaceHistory(tmp_path, open_store)
    original = await restarted.for_provider("first.sqlite3")
    current = await restarted.for_provider("second.sqlite3")
    saved_parent = await current.get(parent.id)
    assert saved_parent is not None and saved_parent.messages == parent.messages
    for child in children:
        saved = await current.get(child.id)
        assert saved is not None and saved.messages == child.messages
        assert await original.get(child.id) is None
        token = transcript_parent.set(parent.id)
        try:
            assert await original.get(child.id) == saved
        finally:
            transcript_parent.reset(token)
