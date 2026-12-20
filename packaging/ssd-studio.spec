# -*- mode: python ; coding: utf-8 -*-
# SSD Studio Windows 실행 파일(PyInstaller onedir). `packaging/build_exe.py`가 실행한다.
#
# 결과: dist\SSDStudio\ssd-studio.exe + dist\SSDStudio\_internal\ (폴더째 배포한다).
# onefile은 실행할 때마다 번들(Claude CLI 포함 수백 MB)을 임시 폴더에 풀므로 쓰지 않는다.
#
# 환경 변수
#   SSD_STUDIO_BUNDLE_CLAUDE_CLI=1  Claude Agent SDK에 포함된 Claude Code CLI(약 300MB)를 넣는다.
#                                    기본(0)은 넣지 않고 실행 PC에 설치된 CLI를 쓴다(providers.yaml의
#                                    cli_path → PATH의 claude.exe → ~\.local\bin\claude.exe).

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata, get_package_paths

ROOT = Path(SPECPATH).parent  # SPECPATH, Analysis, PYZ, EXE, COLLECT는 PyInstaller가 정의한다
FRONTEND_DIST = ROOT / "frontend" / "dist"
BUNDLE_CLAUDE_CLI = os.environ.get("SSD_STUDIO_BUNDLE_CLAUDE_CLI", "0") == "1"

if not (FRONTEND_DIST / "index.html").is_file():
    raise SystemExit(
        "frontend/dist/index.html이 없다. `npm --prefix frontend run build`를 먼저 실행한다."
    )

datas = [(str(FRONTEND_DIST), "frontend/dist")]
# ssd_studio.agent.prompt가 importlib.resources로 읽는 프롬프트(*.md).
datas += collect_data_files("ssd_studio")
datas += copy_metadata("openai-codex")
_, codex_dir = get_package_paths("codex_cli_bin")
if not (Path(codex_dir) / "bin" / "codex.exe").is_file():
    raise SystemExit("Codex SDK에 포함된 codex.exe가 없다.")
for entry in ("bin", "codex-path", "codex-resources", "codex-package.json"):
    source = Path(codex_dir) / entry
    datas.append((str(source), "codex_cli_bin/" + entry if source.is_dir() else "codex_cli_bin"))
datas += [(str(ROOT / "packaging" / "codex"), "licenses/openai-codex")]

binaries = collect_dynamic_libs("wasmtime")
# pywinpty: 확장 모듈이 링크하는 DLL 외에 실행 중에 띄우는 OpenConsole.exe·winpty-agent.exe도 넣는다.
_, winpty_dir = get_package_paths("winpty")
for path in sorted(Path(winpty_dir).iterdir()):
    if path.suffix.lower() in (".dll", ".exe"):
        binaries.append((str(path), "winpty"))

if BUNDLE_CLAUDE_CLI:
    # SDK가 `claude_agent_sdk/_bundled/claude.exe`를 찾는다(agent_claude.account.locate_cli).
    sdk_bundled = collect_data_files("claude_agent_sdk", includes=["_bundled/*"])
    if not any(Path(source).name.lower() == "claude.exe" for source, _ in sdk_bundled):
        raise SystemExit("claude_agent_sdk/_bundled/claude.exe가 없다(SDK 설치 확인).")
    datas += sdk_bundled

a = Analysis(
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[],
    binaries=binaries,
    datas=datas,
    # uvicorn이 문자열로 고르는 프로토콜 구현은 pyinstaller-hooks-contrib의 hook이 모두 넣는다.
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "IPython"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ssd-studio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # 콘솔 창에 접속 주소(토큰 포함)와 로그를 표시한다. 창을 닫으면 서버가 끝난다.
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SSDStudio",
)
