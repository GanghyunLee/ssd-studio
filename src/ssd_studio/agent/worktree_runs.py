"""Correlate a local checkout with the run that created it, without retaining transcripts."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from agent_core import RunHandle
from starlette.types import Message, Send

from ssd_studio.errors import StudioError
from ssd_studio.models import Workspace
from ssd_studio.services import StudioServices


@dataclass(frozen=True)
class Checkout:
    root: Path
    branch: str | None
    ref: str | None = None
    cwd: Path | None = field(default=None, compare=False)


_PROOF_TIMEOUT = 20

SHELL_TOOLS = {
    "codex_shell",
    "bash",
    "powershell",
    "exec_command",
    "host_exec_command",
    "terminal_run",
}


def checkout_command(
    name: str, args: dict[str, object], workspace: Path, *, dev: bool = False
) -> Checkout | None:
    """Recognize standalone literal commands. Never interpret shell expansions."""
    if args.get("run_in_background") or args.get("background"):
        return None
    command = args.get("command") or args.get("cmd")
    cwd = args.get("cwd") or args.get("workdir") or "."
    if (
        not isinstance(command, str)
        or not isinstance(cwd, str)
        or len(command) > 8192
        or "worktree" not in command
        or "\0" in cwd
    ):
        return None
    command = command.strip()
    if any(c in command for c in "\0\r\n;&|`$%"):
        return None
    launcher = re.fullmatch(
        r"""(?:"(?:[^"]*[\\/])?(?:powershell|pwsh|bash|sh)(?:\.exe)?"|"""
        r"""(?:[^\s"']*[\\/])?(?:powershell|pwsh|bash|sh)(?:\.exe)?)"""
        r"""\s+(?:-\w+\s+)*(?:-Command|-lc|-c)\s+(["'])(.*)\1""",
        command,
        re.I,
    )
    if launcher:
        command = launcher[2]
    # Adjacent quoted and bare fragments form a single shell word. Reject
    # these and unmatched quotes instead of guessing at the resulting path.
    words: list[str] = []
    end = 0
    for match in re.finditer(r"""'[^']*'|"[^"]*"|[^\s"']+""", command):
        if (end or match.start()) and not command[end : match.start()].isspace():
            return None
        words.append(match[0])
        end = match.end()
    if command[end:].strip():
        return None
    tokens = (word[1:-1] if word[0] in "\"'" else word for word in words)
    if next(tokens, "").lower() not in ("git", "git.exe"):
        return None
    # Shared shells can change directory, and their launch cwd is not their current cwd.
    base = None if name == "terminal_run" else workspace / cwd
    if name in ("exec_command", "host_exec_command") and args.get("cwd"):
        try:
            path = Path(cwd).expanduser()
            base = workspace / path if dev else path.absolute()
        except (RuntimeError, OSError, ValueError):
            return None
    arg = next(tokens, "")
    while arg in ("-C", "-c"):
        value = next(tokens, "")
        if arg == "-C":
            if value.startswith("~") or any(char in value for char in "*?[]{}"):
                return None
            if base is not None:
                base /= value
            elif Path(value).is_absolute():
                base = Path(value)
        arg = next(tokens, "")
    if arg != "worktree" or next(tokens, "") != "add":
        return None
    branch = None
    detached = False
    for arg in tokens:
        if arg in ("-b", "-B"):
            branch = next(tokens, None)
        elif arg in ("-d", "--detach"):
            detached = True
        elif arg == "--reason":
            next(tokens, None)
        elif arg == "--":
            arg = next(tokens, "")
            break
        elif not arg.startswith("-"):
            break
        elif arg not in ("-d", "-f", "-q", "--detach", "--force", "--quiet", "--lock", "--track"):
            return None
    else:
        return None
    if not arg or (base is None and not Path(arg).is_absolute()):
        return None
    root = Path(os.path.normpath((base or Path()) / arg))
    # A replay may first observe success after another checkout. Pin the state
    # requested by Git, including implicit basename branches and detached HEAD.
    if detached:
        return Checkout(root, None, next(tokens, None), base)
    if branch is None:
        ref = next(tokens, None)
        if ref is None:
            branch = root.name
        elif ref == "HEAD" or re.fullmatch(r"[0-9a-fA-F]{7,64}", ref):
            return Checkout(root, None, ref, base)
        else:
            return Checkout(root, ref.removeprefix("refs/heads/"), ref, base)
    return Checkout(root, branch)


@dataclass
class CheckoutCall:
    checkout: Checkout | None
    hosted: bool
    verified: bool
    lookup: asyncio.Task[Workspace | None] | None = None


@dataclass
class WorktreeRun:
    id: str
    session: str
    before: frozenset[str] | None = None
    last_seq: int = 0
    calls: dict[str, CheckoutCall] = field(default_factory=dict)
    created_call_id: str | None = None
    ambiguous: bool = False
    completed: bool = False
    target: Workspace | None = None
    continued: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def invalidate_target(self) -> None:
        self.ambiguous = True
        self.target = None


class WorktreeRuns:
    def __init__(
        self, workspace: Workspace, services: StudioServices, *, dev: bool = False
    ) -> None:
        self.workspace = workspace
        self.services = services
        self.dev = dev
        self._runs: OrderedDict[str, WorktreeRun] = OrderedDict()
        self._proofs: set[asyncio.Task[Workspace | None]] = set()
        self._requests: OrderedDict[tuple[str, str], frozenset[str]] = OrderedDict()

    def remember(self, session: str, request_id: str, before: frozenset[str]) -> None:
        self._requests.setdefault((session, request_id), before)
        if len(self._requests) > 128:
            self._requests.popitem(last=False)

    def resume(self, session: str, run_id: str, request_id: str | None) -> None:
        # The connection may have dropped before the first SSE frame.
        self.start(session, run_id, self._requests.get((session, request_id or "")))

    def get(self, session: str, run: str) -> WorktreeRun | None:
        item = self._runs.get(run)
        return item if item and item.session == session and item.target else None

    def completed_checkouts(self) -> tuple[WorktreeRun, ...]:
        return tuple(item for item in self._runs.values() if item.completed and item.target)

    def restore_checkouts(self, completed: tuple[WorktreeRun, ...]) -> None:
        self._runs.update((item.id, item) for item in completed)

    async def snapshot(self) -> frozenset[str] | None:
        with suppress(StudioError, OSError):
            entries = await self.services.projects.workspaces(self.workspace.project_id)
            return frozenset(entry.id for entry in entries if not entry.prunable)
        return None

    def start(self, session: str, run_id: str, before: frozenset[str] | None = None) -> None:
        if run_id in self._runs:
            return
        for old in list(self._runs.values()):
            if old.session == session:
                del self._runs[old.id]
        self._runs[run_id] = WorktreeRun(run_id, session, before)
        if len(self._runs) > 128:
            self._runs.popitem(last=False)

    def _local(self, name: str, args: dict[str, object]) -> bool | None:
        """Unknown host IDs may veto a move, but cannot identify a destination."""
        if name == "terminal_run":
            terminal_id = args.get("terminal_id")
            if not isinstance(terminal_id, str) or not terminal_id:
                return None
            terminal = self.services.terminals.get(terminal_id)
            return (
                terminal.workspace_id in (None, self.workspace.id)
                and terminal.vm_id is None
                and (not self.dev or terminal.artifact_id is None)
                and terminal.environment.location == "local"
            )
        if name in ("exec_command", "host_exec_command"):
            environment_id = args.get("environment_id")
            if not isinstance(environment_id, str) or not environment_id:
                return None
            return self.services.environments.get(environment_id).location == "local"
        return True

    async def recover(self, handle: RunHandle) -> None:
        """A finished reconnect reloads history without reopening the events stream."""
        self.start(handle.session_id, handle.run_id)
        item = self._runs[handle.run_id]
        if item.completed:
            return
        async for event in handle.events():
            if event.type in ("tool_call_started", "tool_call_completed", "run_completed"):
                await self._frame(event.model_dump_json().encode(), False)

    async def _lookup(self, checkout: Checkout, *, replay: bool = False) -> Workspace | None:
        # Proof runs before SSE forwarding. Fail closed if Git or a filesystem probe stalls.
        proof = asyncio.create_task(self._lookup_target(checkout, replay))
        self._proofs.add(proof)

        def release(done: asyncio.Task[Workspace | None]) -> None:
            self._proofs.discard(done)
            if not done.cancelled():
                done.exception()  # Also consume failures after the forwarding deadline.

        proof.add_done_callback(release)
        try:
            done, _ = await asyncio.wait({proof}, timeout=_PROOF_TIMEOUT)
            if done:
                with suppress(StudioError, OSError):
                    return proof.result()
            return None
        finally:
            if not proof.done():
                proof.cancel()

    async def _lookup_target(self, checkout: Checkout, replay: bool) -> Workspace | None:
        target = await self.services.projects.worktree_by_root(
            self.workspace.project_id, checkout.root
        )
        # Even an object ID can be a positional branch name. Without live evidence
        # only follow an unambiguous branch creation on replay.
        if replay and (checkout.ref is not None or checkout.branch is None):
            return None
        if not target or target.branch is not None or not checkout.ref:
            return target if target and target.branch == checkout.branch else None
        if target.head and checkout.cwd is not None:
            git = self.services.projects.run_review_git
            cwd = checkout.cwd
            if checkout.branch is not None:
                ref = await git(
                    cwd,
                    "rev-parse",
                    "--symbolic-full-name",
                    "--verify",
                    "--end-of-options",
                    checkout.ref,
                )
                if not ref.startswith(b"refs/tags/"):
                    return None
            commit = await git(
                cwd,
                "rev-parse",
                "--verify",
                "--end-of-options",
                f"{checkout.ref}^{{commit}}",
            )
            if commit.strip() != target.head.encode():
                return None
            return target
        return None

    def observe(
        self,
        send: Send,
        *,
        starting: bool,
        before: frozenset[str] | None = None,
        replay_through: int | None = None,
        run_id: str | None = None,
    ) -> Send:
        async def forward(message: Message) -> None:
            nonlocal run_id
            # agent-server emits one complete SSE frame per body message.
            frame = message.get("body", b"")
            header, _, payload = frame.partition(b"\ndata: ")
            if payload:
                # An unfamiliar frame must not interrupt the user's stream.
                with suppress(ValueError, TypeError, KeyError, RuntimeError, StudioError, OSError):
                    sequence = re.match(rb"id: (\d+)\n", header)
                    seq = int(sequence[1]) if sequence else 0
                    if b"event: run_started" in header:
                        run_id = json.loads(payload)["run_id"]
                    item = self._runs.get(run_id) if run_id else None
                    # Count all events, including text deltas. Overlapping replay is normal.
                    if item and not item.completed:
                        if seq > item.last_seq + 1:
                            item.invalidate_target()
                        item.last_seq = max(item.last_seq, seq)
                    if b"event: run_" in header or b"event: tool_call_" in header:
                        live = starting or (replay_through is not None and seq > replay_through)
                        await self._frame(payload, live, before)
                    if not item and run_id and seq and (created := self._runs.get(run_id)):
                        created.last_seq = seq
            await send(message)

        return forward

    async def _frame(
        self, payload: bytes, starting: bool, before: frozenset[str] | None = None
    ) -> None:
        event = json.loads(payload)
        kind = event["type"]
        run_id = event["run_id"]
        if kind == "run_started":
            if starting:
                self.start(event["session_id"], run_id, before)
            return
        item = self._runs.get(run_id)
        if not item or item.completed:
            return
        if kind == "run_completed":
            item.completed = True
        elif kind in ("run_failed", "run_cancelled"):
            del self._runs[run_id]
        elif kind == "tool_call_started" and not item.ambiguous:
            if event["call_id"] in item.calls:
                return
            name = event["tool_name"].lower().removeprefix("mcp__host__")
            if name not in SHELL_TOOLS:
                return
            # Call-start events precede validation, even during completed-run replay.
            try:
                args = json.loads(event["arguments"])
            except (ValueError, TypeError, RecursionError):
                return
            if not isinstance(args, dict):
                return
            checkout = checkout_command(name, args, Path(self.workspace.path), dev=self.dev)
            if not checkout:
                # An unsupported command (including a shared shell's relative
                # path) can rule out a unique destination, never select one.
                command = args.get("command") or args.get("cmd")
                if not isinstance(command, str):
                    return
                # Quoted subcommands can still indicate a second successful add.
                literal = command.replace('"', "").replace("'", "")
                if not (
                    re.search(r"\bgit\b", literal, re.I)
                    and re.search(r"\bworktree\s+add\b", literal, re.I)
                ):
                    return
            try:
                local = self._local(name, args)
                if local is False:
                    return
                verified = local is True
            except (StudioError, KeyError, TypeError):
                verified = False
            hosted = name in ("terminal_run", "exec_command", "host_exec_command")
            if verified or hosted:
                item.calls[event["call_id"]] = CheckoutCall(checkout, hosted, verified)
        elif kind == "tool_call_completed" and not item.ambiguous:
            call = item.calls.get(event["call_id"])
            if event["is_error"] or not call:
                return
            checkout = call.checkout
            status = event["content"].split("\n", 2)[:2]
            if call.hosted:
                if (
                    len(status) != 2
                    or not re.fullmatch(r"Target: .+ \[local\](?:, cwd=.*)?", status[0])
                    or not re.fullmatch(r"Exit code: 0(?: \(\d+ ms\))?", status[1])
                ):
                    return
            elif re.match(r"Exit code: (?!0\b)|Timed out after |Interrupted:", status[0]):
                return
            # Only a replay of the same call is a duplicate. Even identical path
            # arguments can refer to different locations in separate shells.
            if checkout is None or (
                item.created_call_id is not None and item.created_call_id != event["call_id"]
            ):
                item.invalidate_target()
                return
            item.created_call_id = event["call_id"]
            if not call.verified:
                return
            if call.lookup is None:
                # Replay alone cannot tell which commit an implicit detach started at.
                if not starting and checkout.branch is None and checkout.ref is None:
                    return
                call.lookup = asyncio.create_task(self._lookup(checkout, replay=not starting))
            target = await asyncio.shield(call.lookup)
            if (
                target
                and not item.ambiguous
                and target.kind == "worktree"
                and target.id != self.workspace.id
                and (item.before is None or target.id not in item.before)
            ):
                item.target = target
