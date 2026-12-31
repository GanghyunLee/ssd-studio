"""Execute a Workspace fixture against an import-free WebAssembly parser."""

from __future__ import annotations

import asyncio
from hashlib import sha256
from pathlib import PurePath
from threading import Event
from typing import ClassVar

import wasmtime
from agent_core import Tool, ToolContext, ToolError, ToolOutput
from agent_core.delegation import VerificationCheck, VerificationEvidence, VerificationStatus
from agent_workspace import WorkspaceRoot
from pydantic import BaseModel, ConfigDict, Field, ValidationError

_MAX_MANIFEST_BYTES = 128 * 1024
_MAX_MODULE_BYTES = 256 * 1024
_MEMORY_BYTES = 2 * 1024 * 1024
_CASE_FUEL = 1_000_000

QA_PROMPT = (
    "You are the {studio} QA agent. Perform the assigned read-only investigation in this "
    "Workspace. Return concise findings, concrete changes when requested and relevant paths. "
    "Without fixture tools, only read files. For executable checks when available, use "
    "qa_run_fixture on the supplied fixture manifest and report the observed differences. "
    "If executable verification was requested but a fixture is missing, explain what is needed. "
    "Never claim a test ran based on inspection alone."
)


class FixtureInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manifest: str = Field(min_length=1, max_length=512, description="Workspace-relative JSON path.")


class _Case(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1, max_length=100)
    input_hex: str = Field(max_length=8192, pattern=r"^(?:[0-9a-fA-F]{2})*$")
    expected: int = Field(ge=-(2**31), lt=2**31)


class _Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    module: str = Field(min_length=1, max_length=512)
    cases: list[_Case] = Field(min_length=1, max_length=12)


class RunFixtureTool(Tool[FixtureInput]):
    name = "qa_run_fixture"
    description = (
        "Run offline parser fixtures. Pass a workspace-relative JSON manifest with module "
        "(workspace-relative .wasm file) and cases (name, input_hex, signed i32 expected). "
        "The import-free module exports memory, alloc(size) and parse(pointer, size)."
    )
    input_model = FixtureInput
    read_only = True
    retain_result = True
    capabilities: ClassVar[frozenset[str]] = frozenset({"studio.qa.fixture"})

    def __init__(self, root: WorkspaceRoot) -> None:
        self._root = root

    async def run(self, args: FixtureInput, ctx: ToolContext) -> ToolOutput:
        stop = Event()
        worker = asyncio.create_task(
            asyncio.to_thread(_run_fixture, self._root, args.manifest, stop)
        )
        try:
            evidence = await asyncio.shield(worker)
        except asyncio.CancelledError:
            stop.set()
            # The Run deadline can also fire while parent cancellation is being handled.
            while not worker.done():
                try:
                    await asyncio.wait({worker})
                except asyncio.CancelledError:
                    continue
            if not worker.cancelled():
                worker.exception()
            raise
        return ToolOutput(
            content=evidence.model_dump_json(exclude_none=True),
            is_error=evidence.status == "unverifiable",
            verification=evidence,
        )


def _read_file(root: WorkspaceRoot, path: str, suffix: str, limit: int) -> bytes:
    relative = PurePath(path)
    if relative.anchor or relative.suffix.lower() != suffix or ":" in path:
        raise ToolError(f"Use a Workspace-relative {suffix} file.")
    resolved = root.resolve(path)
    if not resolved.is_file():
        raise ToolError(f"Fixture file is missing: {path}")
    with resolved.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ToolError(f"Fixture file exceeds {limit} bytes: {path}")
    return data


def _run_fixture(root: WorkspaceRoot, path: str, stop: Event) -> VerificationEvidence:
    reproduce = {"tool": RunFixtureTool.name, "manifest": path}
    checks: list[VerificationCheck] = []
    detail = None
    status: VerificationStatus = "unverifiable"
    try:
        raw_manifest = _read_file(root, path, ".json", _MAX_MANIFEST_BYTES)
        manifest = _Manifest.model_validate_json(raw_manifest)
        raw_module = _read_file(root, manifest.module, ".wasm", _MAX_MODULE_BYTES)
        reproduce.update(
            module=manifest.module,
            manifest_sha256=sha256(raw_manifest).hexdigest(),
            module_sha256=sha256(raw_module).hexdigest(),
        )
        config = wasmtime.Config()
        config.consume_fuel = True
        config.wasm_threads = False
        config.parallel_compilation = False
        with wasmtime.Engine(config) as engine, wasmtime.Module(engine, raw_module) as module:
            if module.imports:
                raise ToolError("Fixture modules must have no imports.")
            for case in manifest.cases:
                if stop.is_set():
                    break
                checks.append(_check_case(engine, module, case))
        if any(check.detail is None and check.actual != check.expected for check in checks):
            status = "failed"
        elif len(checks) == len(manifest.cases) and all(check.detail is None for check in checks):
            status = "passed"
    except ValidationError:
        detail = "Invalid fixture manifest."
    except ToolError as exc:
        detail = str(exc)
    except OSError:
        detail = "The fixture files could not be read."
    except wasmtime.WasmtimeError:
        detail = "The fixture module could not be compiled."
    return VerificationEvidence(
        test=path, status=status, checks=checks, reproduce=reproduce, detail=detail
    )


def _check_case(engine: wasmtime.Engine, module: wasmtime.Module, case: _Case) -> VerificationCheck:
    data = bytes.fromhex(case.input_hex)
    try:
        with wasmtime.Store(engine) as store:
            store.set_limits(
                memory_size=_MEMORY_BYTES, table_elements=1024, instances=1, tables=1, memories=1
            )
            store.set_fuel(_CASE_FUEL)
            exports = wasmtime.Instance(store, module, []).exports(store)
            memory, alloc, parse = exports.get("memory"), exports.get("alloc"), exports.get("parse")
            i32 = wasmtime.ValType.i32()
            if (
                not isinstance(memory, wasmtime.Memory)
                or not isinstance(alloc, wasmtime.Func)
                or not isinstance(parse, wasmtime.Func)
                or alloc.type(store).params != [i32]
                or alloc.type(store).results != [i32]
                or parse.type(store).params != [i32, i32]
                or parse.type(store).results != [i32]
            ):
                raise ToolError("The module does not export the fixture parser ABI.")
            pointer = alloc(store, len(data))
            if not isinstance(pointer, int) or not 0 <= pointer <= memory.data_len(store) - len(
                data
            ):
                raise ToolError("The fixture allocator returned an invalid pointer.")
            if data:
                memory.write(store, data, pointer)
            actual = parse(store, pointer, len(data))
            assert isinstance(actual, int)
            return VerificationCheck(name=case.name, expected=case.expected, actual=actual)
    except wasmtime.Trap as exc:
        trap = exc.trap_code
        detail = f"WebAssembly trap ({trap.name if trap is not None else 'unknown'})."
    except wasmtime.WasmtimeError:
        detail = "The fixture module could not be instantiated or called within the limits."
    except ToolError as exc:
        detail = str(exc)
    return VerificationCheck(name=case.name, expected=case.expected, detail=detail)
