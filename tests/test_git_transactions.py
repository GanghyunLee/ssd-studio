"""Git reference acknowledgement and cancellation without a real repository."""

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from ssd_studio.services import projects
from tests.conftest import GitRunner


def _ref_process(monkeypatch: pytest.MonkeyPatch, tree: Mock) -> Mock:
    process = Mock(returncode=None, wait=AsyncMock(return_value=1))
    process.stdout = asyncio.StreamReader()
    process.stdout.feed_data(b"start: ok\nprepare: ok\n")
    process.stderr = asyncio.StreamReader()

    process.stdin.drain = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr(projects, "ProcessTree", Mock(return_value=tree))
    return process


@pytest.mark.parametrize("reply", [b"", b"commit: ok\n", b"commit: unexpected\n"])
async def test_cancel_while_waiting_for_ref_acknowledgement(
    reply: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = projects.GitRefReceipt("reset")
    sent = asyncio.Event()
    reaped = asyncio.Event()

    async def wait() -> int:
        # A second cancellation must not release the caller before the process exits.
        task.cancel()
        await asyncio.sleep(0)
        reaped.set()
        return 1

    tree = Mock()
    process = _ref_process(monkeypatch, tree)
    process.stderr.feed_eof()
    process.wait.side_effect = wait
    process.stdin.write.side_effect = lambda data: sent.set() if data == b"commit\n" else None
    task = asyncio.create_task(
        projects._run_bounded_git(
            ["git", "update-ref", "--stdin"],
            str(tmp_path),
            {},
            100,
            b"start\nprepare\n",
            before_ref_commit=AsyncMock(),
            ref_receipt=receipt,
        )
    )
    await asyncio.wait_for(sent.wait(), 2)
    task.cancel()
    await asyncio.sleep(0)  # Let cancellation enter the acknowledgement grace period.
    process.stdout.feed_data(reply)
    process.stdout.feed_eof()
    with pytest.raises(
        projects.GitError if reply == b"commit: unexpected\n" else asyncio.CancelledError
    ):
        await task
    assert reaped.is_set()
    assert receipt.submitted
    assert receipt.committed == (reply == b"commit: ok\n")
    tree.kill.assert_called_once()
    tree.close.assert_called_once()
    process.wait.assert_awaited_once()


async def test_cancellation_before_ref_commit_stops_prepared_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = projects.GitRefReceipt("reset")
    tree = Mock()
    process = _ref_process(monkeypatch, tree)
    process.stdout.feed_eof()
    stopped = asyncio.Event()
    closed = asyncio.Event()
    process.stdin.close.side_effect = closed.set

    async def exit_on_close() -> int:
        await closed.wait()
        process.stderr.feed_eof()
        process.returncode = 1
        return 1

    process.wait.side_effect = exit_on_close

    async def cancel_before_commit() -> None:
        task.cancel()
        try:
            await asyncio.sleep(0)
            pytest.fail("publication continued after cancellation")
        finally:
            # stderr is still open. Its cancellation must not hide a running checkout.
            # Nested process shutdown can outlast the parent Git exit grace period.
            await asyncio.sleep(2.1)
            stopped.set()

    task = asyncio.create_task(
        projects._run_bounded_git(
            ["git", "update-ref", "--stdin"],
            str(tmp_path),
            {},
            100,
            b"start\nprepare\n",
            before_ref_commit=cancel_before_commit,
            ref_receipt=receipt,
        )
    )
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()
    assert receipt.outcome == "aborted"
    process.stdin.write.assert_called_with(b"abort\n")
    tree.kill.assert_not_called()
    tree.close.assert_called_once()


async def test_cancel_prepared_transaction_releases_git_locks(
    repo: Path, git: str, run_git: GitRunner
) -> None:
    head = run_git(repo, "rev-parse", "HEAD").strip()
    prepared = asyncio.Event()
    stopped = asyncio.Event()

    async def checkout() -> None:
        prepared.set()
        try:
            await asyncio.Event().wait()
        finally:
            # Nested process shutdown can outlast the parent Git exit grace period.
            await asyncio.sleep(2.1)
            stopped.set()

    task = asyncio.create_task(
        projects._run_bounded_git(
            [git, "update-ref", "--stdin"],
            str(repo),
            {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")},
            100,
            f"start\nverify HEAD {head}\nprepare\n".encode(),
            before_ref_commit=checkout,
            ref_receipt=projects.GitRefReceipt("test"),
        )
    )
    try:
        await asyncio.wait_for(prepared.wait(), 10)
        assert (repo / ".git/HEAD.lock").exists()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stopped.is_set()
    assert not list((repo / ".git").rglob("*.lock"))
