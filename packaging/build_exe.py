"""SSD Studio Windows 실행 파일을 빌드한다.

    uv run --group build python packaging/build_exe.py [옵션]

옵션: --skip-frontend(frontend/dist 재사용), --no-zip

1. 프론트엔드: agent-loom·SSD Studio의 `node_modules`가 없거나 `package-lock.json`보다 오래됐으면
   `npm ci`, 그다음 `npm run build`
2. PyInstaller(`packaging/ssd-studio.spec`) → `dist/SSDStudio/ssd-studio.exe` (+ `_internal/`)
3. 확인: Claude·Codex CLI가 없는지 확인하고, 콘솔 실행 파일의 `--version`으로 시작 모듈을 검사한다
   (나중에 import하는 모듈과 빌드 PC에만 있는 시스템 DLL은 확인하지 못한다)
4. `dist/SSDStudio/BUILD-INFO.txt`: 버전, 빌드 시각, 두 저장소의 커밋, Python SDK 버전
5. 자동 업데이트용 `SSDStudio-<버전>-<커밋>-win-x64.zip`과 수동 설치용
   `SSDStudio-<버전>-win-x64.zip`을 `dist/`에 만든다.

Claude Code와 Codex는 실행 PC에 설치된 CLI를 사용한다.
"""

from __future__ import annotations

import argparse
import datetime
import platform
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_LOOM = ROOT.parent / "agent-loom"
SPEC = ROOT / "packaging" / "ssd-studio.spec"
DIST = ROOT / "dist"
APP_NAME = "SSDStudio"
EXE_NAME = "ssd-studio.exe"
CONSOLE_EXE_NAME = "ssd-studio-console.exe"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SSD Studio Windows 실행 파일 빌드")
    parser.add_argument(
        "--skip-frontend", action="store_true", help="frontend/dist를 다시 빌드하지 않는다"
    )
    parser.add_argument("--no-zip", action="store_true", help="zip 파일을 만들지 않는다")
    args = parser.parse_args(argv)

    if sys.platform != "win32" or platform.machine().lower() != "amd64" or sys.maxsize <= 2**32:
        raise SystemExit("Windows x64와 64비트 Python으로 빌드한다.")
    if not (AGENT_LOOM / "frontend").is_dir():
        raise SystemExit(f"agent-loom 저장소가 없다: {AGENT_LOOM}")

    from importlib.metadata import version

    from ssd_studio import __version__

    commit = _commit(ROOT)  # git이 없으면 오래 걸리는 빌드 전에 실패한다
    loom_commit = _commit(AGENT_LOOM)
    if not args.skip_frontend:
        npm = shutil.which("npm")
        if npm is None:
            raise SystemExit("npm을 찾을 수 없다(Node.js 22.12 이상 필요).")
        _npm_ci_if_stale(npm, AGENT_LOOM / "frontend")
        _npm_ci_if_stale(npm, ROOT / "frontend")
        _run([npm, "--prefix", str(ROOT / "frontend"), "run", "build"])

    import PyInstaller.__main__

    _step("PyInstaller")
    PyInstaller.__main__.run(
        [
            "--noconfirm",
            "--clean",
            "--distpath",
            str(DIST),
            "--workpath",
            str(ROOT / "build" / "pyinstaller"),
            str(SPEC),
        ]
    )
    app_dir = DIST / APP_NAME
    exe = app_dir / EXE_NAME
    for path in app_dir.rglob("*.exe"):
        if path.name.lower() in {"claude.exe", "codex.exe"}:
            raise SystemExit(f"배포 파일에 Provider CLI가 들어 있다: {path}")
    _check_webview_files(app_dir / "_internal")
    _check_version(app_dir / CONSOLE_EXE_NAME, __version__)
    _write_build_info(
        app_dir / "BUILD-INFO.txt",
        [
            f"SSD Studio {__version__}",
            f"빌드: {datetime.datetime.now().astimezone().isoformat(timespec='seconds')}",
            f"ssd-studio 커밋: {commit}",
            f"agent-loom 커밋: {loom_commit}",
            f"Codex Python SDK: {version('openai-codex')}",
            f"Claude Agent SDK: {version('claude-agent-sdk')}",
            f"pywebview: {version('pywebview')}",
            f"MySQL: PyMySQL {version('pymysql')}",
            f"Oracle Thin: python-oracledb {version('oracledb')}",
            f"SQLGlot: {version('sqlglot')}",
            "내장 창: .NET Framework 4.6.2 이상 및 WebView2 Evergreen Runtime 필요",
            "Codex·Claude CLI: 실행 PC에 설치된 CLI 사용",
        ],
    )

    if not args.no_zip:
        _write_archives(app_dir, __version__, commit)
    print(f"실행 파일: {exe}")
    return 0


def _npm_ci_if_stale(npm: str, project: Path) -> None:
    """`node_modules`가 없거나 마지막 설치 뒤 `package-lock.json`이 바뀌었으면 `npm ci`."""
    installed = project / "node_modules" / ".package-lock.json"  # npm이 설치할 때 쓰는 기록
    lock = project / "package-lock.json"
    if lock.is_file() and installed.is_file() and installed.stat().st_mtime >= lock.stat().st_mtime:
        return
    _run([npm, "--prefix", str(project), "ci"])


def _commit(repo: Path) -> str:
    """짧은 커밋 해시. 커밋하지 않은 변경(추가하지 않은 새 파일 포함)이 있으면 `-dirty`를 붙인다."""
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return f"{head}-dirty" if status else head


def _write_build_info(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(path.read_text(encoding="utf-8"), end="", flush=True)


def _check_version(exe: Path, expected: str) -> None:
    _step(f"확인: {exe.name} --version")
    completed = subprocess.run(
        [str(exe), "--version"], capture_output=True, text=True, timeout=120, check=False
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0 or output != expected:
        raise SystemExit(
            f"실행 파일 확인 실패(종료 코드 {completed.returncode}, "
            f"출력 {output!r}, 기대 {expected!r})"
        )


def _check_webview_files(bundle: Path) -> None:
    # The PyInstaller webview and clr hooks collect these SDK and interop files.
    _step("확인: WebView2 SDK 및 Python.NET")
    for entry in (
        "webview/lib/Microsoft.Web.WebView2.Core.dll",
        "webview/lib/Microsoft.Web.WebView2.WinForms.dll",
        "webview/lib/runtimes/win-x64/native/WebView2Loader.dll",
        "pythonnet/runtime/Python.Runtime.dll",
    ):
        if not (bundle / entry).is_file():
            raise SystemExit(f"WebView2 실행에 필요한 번들 파일이 없다: {entry}")


def _write_archives(source: Path, version: str, commit: str) -> None:
    # 기존 업데이트 클라이언트는 커밋이 있는 파일명과 고정된 SSDStudio/ 경로를 요구한다.
    versioned = f"{APP_NAME}-{version}"
    files = sorted(path for path in source.rglob("*") if path.is_file())
    for label, name, root in (
        ("자동 업데이트", f"{versioned}-{commit}", APP_NAME),
        ("수동 설치", versioned, versioned),
    ):
        archive = source.parent / f"{name}-win-x64.zip"
        _step(f"{label} 압축: {archive.name}")
        archive.unlink(missing_ok=True)
        started = time.monotonic()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for path in files:
                zf.write(path, (Path(root) / path.relative_to(source)).as_posix())
        print(f"{len(files)}개 파일, {time.monotonic() - started:.0f}초", flush=True)
        print(f"\n배포 파일: {archive} ({archive.stat().st_size / 2**20:.0f} MiB)")


def _run(command: list[str]) -> None:
    _step(" ".join(command))
    subprocess.run(command, check=True)


def _step(message: str) -> None:
    print(f"\n== {message}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
