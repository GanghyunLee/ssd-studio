# -*- mode: python ; coding: utf-8 -*-
# SSD Studio Windows 실행 파일(PyInstaller onedir). `packaging/build_exe.py`가 실행한다.
#
# 결과: dist\SSDStudio\ (GUI·콘솔 실행 파일과 공용 _internal\).

import tomllib
from pathlib import Path

from PyInstaller.utils.win32 import versioninfo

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
datas += collect_data_files("agent_core", includes=["PI-NOTICE.txt"])
for source in ("vm_host.py", "vm_linux.py", "vm_win11.py", "vm_win_storage.py", "vm_windows.py", "nvme_linux.py"):
    datas.append((str(ROOT / "src/ssd_studio/services" / source), "ssd_studio/services"))
datas += copy_metadata("openai-codex")

db_imports = [
    "pymysql",
    # python-oracledb loads these from its compiled extensions. The driver also imports
    # its thick_impl extension at import time, but Studio never initializes Oracle Client.
    "oracledb",
    "oracledb.arrow_impl",
    "oracledb.thin_impl",
    "certifi",
    "cryptography.hazmat.primitives.ciphers.aead",
    "cryptography.hazmat.primitives.ciphers.algorithms",
    "cryptography.hazmat.primitives.ciphers.modes",
    "cryptography.hazmat.primitives.kdf.pbkdf2",
    # SQLGlot loads its dialects by name on first use.
    "sqlglot.dialects.mysql",
    "sqlglot.dialects.oracle",
]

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
    # AsyncSSH가 Windows SSPI를 초기화할 때 pywin32가 동적으로 불러온다.
    hiddenimports=["win32timezone", *db_imports],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "IPython", "codex_cli_bin"],
    noarchive=False,
    optimize=0,
)
if not any(name == "win32timezone" for name, *_ in a.pure):
    raise SystemExit("Windows SSH 인증에 필요한 win32timezone 모듈이 번들에 없습니다.")
if not any(Path(name).name.startswith("thin_impl.") for name, *_ in a.binaries):
    raise SystemExit("Oracle Thin 연결에 필요한 thin_impl 모듈이 번들에 없습니다.")
bundled_modules = {name for name, *_ in a.pure}
for required in ("pymysql", "oracledb", "sqlglot.dialects.mysql", "sqlglot.dialects.oracle"):
    if required not in bundled_modules:
        raise SystemExit(f"DB Studio에 필요한 {required} 모듈이 번들에 없습니다.")

pyz = PYZ(a.pure)

version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
version_parts = (*map(int, version.split(".")), 0)


def windows_version(name):
    fields = {
        "FileDescription": "SSD Studio" if name == "ssd-studio" else "SSD Studio Console",
        "FileVersion": version,
        "OriginalFilename": name + ".exe",
        "ProductName": "SSD Studio",
        "ProductVersion": version,
    }
    strings = [versioninfo.StringStruct(key, value) for key, value in fields.items()]
    return versioninfo.VSVersionInfo(
        ffi=versioninfo.FixedFileInfo(filevers=version_parts, prodvers=version_parts),
        kids=[
            versioninfo.StringFileInfo([versioninfo.StringTable("040904B0", strings)]),
            versioninfo.VarFileInfo([versioninfo.VarStruct("Translation", [1033, 1200])]),
        ],
    )


executables = [
    EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name=name,
        icon=str(ROOT / "packaging" / "ssd-studio.ico"),
        console=console,
        version=windows_version(name),
        upx=False,
    )
    for name, console in (("ssd-studio", False), ("ssd-studio-console", True))
]
coll = COLLECT(
    *executables,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SSDStudio",
)
