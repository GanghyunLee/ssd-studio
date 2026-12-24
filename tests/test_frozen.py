"""PyInstaller 실행 파일 진입점(`ssd_studio.frozen`)과 묶인 앱의 프론트엔드 경로."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import agent_workspace
import pytest

from ssd_studio import __main__ as entry
from ssd_studio import frozen


@pytest.fixture
def calls(monkeypatch) -> list[str]:
    """`run()`이 부르는 agent-loom 함수, 콘솔·프로세스 조작, 서버 진입점을 가짜로 바꾼다.

    기본은 탐색기에서 실행한 경우(콘솔이 이 프로세스만의 것)다.
    """
    recorded: list[str] = []
    monkeypatch.setattr(agent_workspace, "run_search_process", lambda: recorded.append("search"))
    monkeypatch.setattr(agent_workspace, "enable_frozen_search", lambda: recorded.append("enable"))
    monkeypatch.setattr(frozen, "_owns_console", lambda: True)
    monkeypatch.setattr(frozen, "_set_console_title", lambda title: recorded.append("title"))
    monkeypatch.setattr(frozen, "_disable_quick_edit", lambda: recorded.append("quick_edit"))
    monkeypatch.setattr(frozen, "_isolate_child_processes", lambda: recorded.append("isolate"))
    monkeypatch.setattr(frozen, "_wait_for_enter", lambda: recorded.append("pause"))
    return recorded


def _exit_with(code: object):
    def main() -> int:
        raise SystemExit(code)

    return main


def test_search_process_argument_runs_search_only(monkeypatch, calls: list[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["ssd-studio.exe", agent_workspace.SEARCH_PROCESS_ARG])
    monkeypatch.setattr(entry, "main", lambda: pytest.fail("서버를 시작하면 안 된다"))
    assert frozen.run() == 0
    assert calls == ["search"]


def test_search_process_does_not_import_server_modules(tmp_path: Path) -> None:
    """실제 검색 프로세스처럼 새 인터프리터에서 실행해 서버 모듈이 import되지 않는지 본다."""
    (tmp_path / "a.txt").write_text("needle\n", encoding="utf-8")
    request = {
        "pattern": "needle",
        "ignore_case": False,
        "seconds": 10,
        "files": [[str(tmp_path / "a.txt"), "a.txt"]],
        "file_bytes": 1_000_000,
        "encodings": ["utf-8"],
        "line_chars": 4000,
        "text_chars": 500,
        "max_results": 10,
        "output_chars": 10_000,
    }
    script = (
        "import sys\n"
        "from agent_workspace import SEARCH_PROCESS_ARG\n"
        "sys.argv = ['ssd-studio.exe', SEARCH_PROCESS_ARG]\n"
        "from ssd_studio import frozen\n"
        "code = frozen.run()\n"
        "sys.stderr.write(repr((code, 'ssd_studio.__main__' in sys.modules, "
        "'uvicorn' in sys.modules)))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        input=json.dumps(request).encode(),
        capture_output=True,
        timeout=60,
        check=True,
    )
    assert json.loads(completed.stdout)["rows"] == ["a.txt:1: needle"]
    assert completed.stderr.decode().strip() == "(0, False, False)"


def test_server_start_order(monkeypatch, calls: list[str]) -> None:
    # 검색 인수가 다른 인수와 함께 오면 서버 인수다(정확히 인수 하나일 때만 검색 프로세스).
    argv = ["ssd-studio.exe", agent_workspace.SEARCH_PROCESS_ARG, "--no-browser"]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(entry, "main", lambda: calls.append("main") or 0)
    assert frozen.run() == 0
    # 격리(DLL 검색 경로 정리)는 서버 모듈을 import한 뒤, 서버를 시작하기 전에 한다.
    assert calls == ["title", "quick_edit", "enable", "isolate", "main"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows GUI 실행 파일")
def test_windowed_entry_uses_console_executable_for_search(monkeypatch, calls, tmp_path) -> None:
    executable = tmp_path / "ssd-studio.exe"
    console = tmp_path / "ssd-studio-console.exe"
    console.touch()
    commands: list[list[str]] = []
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(sys, "argv", [str(executable)])
    monkeypatch.setattr(frozen, "_owns_console", lambda: False)
    monkeypatch.setattr(agent_workspace, "enable_frozen_search", commands.append)
    monkeypatch.setattr(entry, "main", lambda: calls.append("main") or 0)
    with monkeypatch.context() as windowed:
        windowed.setattr(sys, "stderr", None)
        code = frozen.run()
    assert code == 0
    assert commands == [[str(console), agent_workspace.SEARCH_PROCESS_ARG]]
    assert calls == ["isolate", "main"]


def test_started_from_existing_console_keeps_its_title_and_does_not_wait(
    monkeypatch, calls: list[str]
) -> None:
    monkeypatch.setattr(frozen, "_owns_console", lambda: False)
    monkeypatch.setattr(sys, "argv", ["ssd-studio.exe"])
    monkeypatch.setattr(entry, "main", _exit_with("바인딩할 수 없다"))
    assert frozen.run() == 1
    assert not {"title", "quick_edit", "pause"} & set(calls)


def test_startup_failure_message_waits_before_closing(monkeypatch, capsys, calls) -> None:
    monkeypatch.setattr(sys, "argv", ["ssd-studio.exe"])
    monkeypatch.setattr(entry, "main", _exit_with("127.0.0.1:8765에 바인딩할 수 없다"))
    assert frozen.run() == 1
    assert "바인딩할 수 없다" in capsys.readouterr().err
    assert calls[-1] == "pause"


def test_integer_exit_code_is_kept_and_waits(monkeypatch, calls: list[str]) -> None:
    # uvicorn은 lifespan 시작 실패 시 SystemExit(3)으로 끝낸다.
    monkeypatch.setattr(sys, "argv", ["ssd-studio.exe"])
    monkeypatch.setattr(entry, "main", _exit_with(3))
    assert frozen.run() == 3
    assert calls[-1] == "pause"


def test_unexpected_error_prints_traceback_and_waits(monkeypatch, capsys, calls) -> None:
    monkeypatch.setattr(sys, "argv", ["ssd-studio.exe"])

    def fail() -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(entry, "main", fail)
    assert frozen.run() == 1
    assert "RuntimeError: boom" in capsys.readouterr().err
    assert calls[-1] == "pause"


def test_normal_exit_and_ctrl_c_do_not_wait(monkeypatch, calls: list[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["ssd-studio.exe", "--version"])
    monkeypatch.setattr(entry, "main", _exit_with(0))
    with pytest.raises(SystemExit) as exc:
        frozen.run()
    assert exc.value.code == 0

    def interrupted() -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(entry, "main", interrupted)
    assert frozen.run() == 0
    assert "pause" not in calls


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DLL 검색 경로")
def test_children_do_not_inherit_bundle_environment(monkeypatch, tmp_path: Path) -> None:
    bundle = tmp_path / "_internal"
    pywin32 = bundle / "pywin32_system32"
    pywin32.mkdir(parents=True)
    added: list[str] = []
    cleared: list[bool] = []
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setenv("PATH", os.pathsep.join([str(pywin32), r"C:\Windows\System32", str(bundle)]))
    # setenv로 원래 값을 기록해 두어야 테스트가 끝난 뒤 되돌린다.
    monkeypatch.setenv("PYINSTALLER_RESET_ENVIRONMENT", "0")
    monkeypatch.setattr(os, "add_dll_directory", lambda path: added.append(path) or object())
    monkeypatch.setattr(frozen, "_clear_inherited_dll_directory", lambda: cleared.append(True))
    monkeypatch.setattr(frozen, "_bundle_dll_directory", None)

    frozen._isolate_child_processes()

    assert os.environ["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert os.environ["PATH"] == r"C:\Windows\System32"
    # 이 프로세스는 번들 폴더를 계속 찾고(AddDllDirectory, 상속 안 됨), 상속되는 쪽만 지운다.
    assert added == [str(bundle)] and cleared == [True]
    assert frozen._bundle_dll_directory is not None


def test_path_filter_keeps_unrelated_entries() -> None:
    bundle = os.path.join("C:" + os.sep, "app", "_internal")
    path = os.pathsep.join(
        [
            os.path.join(bundle, "pywin32_system32"),
            os.path.join("C:" + os.sep, "app", "_internal_other"),
            "",
            bundle + os.sep,
            os.path.join("C:" + os.sep, "tools"),
        ]
    )
    expected = os.pathsep.join(
        [
            os.path.join("C:" + os.sep, "app", "_internal_other"),
            os.path.join("C:" + os.sep, "tools"),
        ]
    )
    assert frozen._without_bundle_dirs(path, bundle) == expected


def test_frozen_app_serves_bundled_frontend(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv(entry.FRONTEND_DIST_ENV, str(tmp_path / "old-dist"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert entry._frontend_dist() == tmp_path / "frontend" / "dist"


def test_source_checkout_serves_repository_frontend(monkeypatch) -> None:
    monkeypatch.delenv(entry.FRONTEND_DIST_ENV, raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    root = Path(entry.__file__).resolve().parents[2]
    assert entry._frontend_dist() == root / "frontend" / "dist"
    monkeypatch.setenv(entry.FRONTEND_DIST_ENV, str(root / "custom-dist"))
    assert entry._frontend_dist() == root / "custom-dist"
