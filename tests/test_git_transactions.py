"""Git reference acknowledgement and cancellation without a real repository."""

import asyncio
import hashlib
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from ssd_studio.services import git_index, projects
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


async def test_git_digest_includes_bytes_beyond_capture_limit() -> None:
    data = b"record\0" * 200_000 + b"last path"
    stream = asyncio.StreamReader()
    stream.feed_data(data)
    stream.feed_eof()
    assert await projects._digest_git_output(stream) == hashlib.sha256(data).digest()


@pytest.mark.parametrize("hang", [False, True])
async def test_job_failure_waits_for_exit_across_repeated_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hang: bool
) -> None:
    process = _ref_process(monkeypatch, Mock())
    monkeypatch.setattr(projects, "ProcessTree", Mock(side_effect=OSError("job failed")))
    reaped = asyncio.Event()

    async def wait() -> int:
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
        if hang:
            await asyncio.Event().wait()
        reaped.set()
        return 1

    process.wait.side_effect = wait
    task = asyncio.create_task(projects._run_bounded_git(["git"], str(tmp_path), {}, 100, None))
    with pytest.raises(asyncio.CancelledError):
        await task
    process.kill.assert_called_once()
    if hang:
        process._transport.close.assert_called_once()
    else:
        assert reaped.is_set()


async def test_unconfirmed_writer_exit_preserves_workspace_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = _ref_process(monkeypatch, Mock())
    process.wait.side_effect = asyncio.Event().wait
    lock = tmp_path / "ssd-studio-write.lock"
    with git_index.exclusive_lock(lock):
        await projects.defer_git_cancellation(projects._wait_for_git_exit(process))
    assert lock.exists()


async def test_stderr_failure_after_submission_waits_for_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = Mock()
    process = _ref_process(monkeypatch, tree)
    receipt = projects.GitRefReceipt("test")
    sent = asyncio.Event()
    process.stdin.write.side_effect = lambda data: sent.set() if data == b"commit\n" else None
    task = asyncio.create_task(
        projects._run_bounded_git(
            ["git"],
            str(tmp_path),
            {},
            100,
            b"start\nprepare\n",
            before_ref_commit=AsyncMock(),
            ref_receipt=receipt,
        )
    )
    await asyncio.wait_for(sent.wait(), 2)
    process.stderr.set_exception(OSError("stderr closed"))
    await asyncio.sleep(0.05)
    process.stdout.feed_data(b"commit: ok\n")
    process.stdout.feed_eof()
    with pytest.raises(OSError, match="stderr closed"):
        await task
    assert receipt.outcome == "committed"
    tree.close.assert_called_once()


async def test_completed_git_closes_tree_without_waiting_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = Mock()
    process = _ref_process(monkeypatch, tree)
    process.returncode = process.wait.return_value = 0
    process.stdout.feed_eof()
    process.stderr.feed_eof()
    result = await projects._run_bounded_git(["git"], str(tmp_path), {}, 100, None)
    assert result.stdout == b"start: ok\nprepare: ok\n"
    process.wait.assert_awaited_once()
    tree.kill.assert_not_called()
    tree.close.assert_called_once()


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


@pytest.mark.parametrize("interruption", ["cancel", "stderr", "timeout"])
async def test_cancellation_before_ref_commit_stops_prepared_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interruption: str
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
        if interruption == "cancel":
            task.cancel()
        elif interruption == "stderr":
            process.stderr.set_exception(OSError("stderr closed"))
        try:
            await asyncio.sleep(0 if interruption == "cancel" else 3)
            pytest.fail("publication continued after cancellation")
        finally:
            if interruption == "timeout":
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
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
            seconds=1 if interruption == "timeout" else 10,
        )
    )
    with pytest.raises(OSError if interruption == "stderr" else asyncio.CancelledError):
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
