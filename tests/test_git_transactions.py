"""Git reference acknowledgement and cancellation without a real repository."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from ssd_studio.services import projects


@pytest.mark.parametrize("reply", [b"", b"commit: ok\n", b"commit: unexpected\n"])
async def test_cancel_while_waiting_for_ref_acknowledgement(
    reply: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    receipt = projects.GitRefReceipt("reset")
    sent = asyncio.Event()
    process = Mock(returncode=None, wait=AsyncMock(return_value=1))
    process.stdout = asyncio.StreamReader()
    process.stdout.feed_data(b"start: ok\nprepare: ok\n")
    process.stderr = asyncio.StreamReader()
    process.stderr.feed_eof()
    process.stdin.drain = AsyncMock()
    process.stdin.write.side_effect = lambda data: sent.set() if data == b"commit\n" else None
    tree = Mock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr(projects, "ProcessTree", Mock(return_value=tree))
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
    assert receipt.submitted
    assert receipt.committed == (reply == b"commit: ok\n")
    tree.kill.assert_called_once()
    tree.close.assert_called_once()
    process.wait.assert_awaited_once()
