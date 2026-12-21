# -*- mode: python ; coding: utf-8 -*-
# SSD Studio Windows 실행 파일(PyInstaller onedir). `packaging/build_exe.py`가 실행한다.
#
# 결과: dist\SSDStudio\ssd-studio.exe + dist\SSDStudio\_internal\ (폴더째 배포한다).

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata, get_package_paths

ROOT = Path(SPECPATH).parent  # SPECPATH, Analysis, PYZ, EXE, COLLECT는 PyInstaller가 정의한다
FRONTEND_DIST = ROOT / "frontend" / "dist"

if not (FRONTEND_DIST / "index.html").is_file():
    raise SystemExit(
        "frontend/dist/index.html이 없다. `npm --prefix frontend run build`를 먼저 실행한다."
    )

datas = [(str(FRONTEND_DIST), "frontend/dist")]
# ssd_studio.agent.prompt가 importlib.resources로 읽는 프롬프트(*.md).
datas += collect_data_files("ssd_studio")
for source in ("vm_host.py", "vm_linux.py", "vm_win_storage.py", "vm_windows.py"):
    datas.append((str(ROOT / "src/ssd_studio/services" / source), "ssd_studio/services"))
datas += copy_metadata("openai-codex")

binaries = collect_dynamic_libs("wasmtime")
# pywinpty: 확장 모듈이 링크하는 DLL 외에 실행 중에 띄우는 OpenConsole.exe·winpty-agent.exe도 넣는다.
_, winpty_dir = get_package_paths("winpty")
for path in sorted(Path(winpty_dir).iterdir()):
    if path.suffix.lower() in (".dll", ".exe"):
        binaries.append((str(path), "winpty"))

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
    excludes=["tkinter", "pytest", "IPython", "codex_cli_bin"],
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
    # 콘솔 모드의 표준 스트림, Ctrl+C, 그리고 내장 창의 진단 출력을 유지한다.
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
