"""docs 3.1: services/terminal/safety는 FastAPI/Starlette와 agent_* 패키지를 import하지 않는다."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import ssd_studio

PACKAGE_ROOT = Path(ssd_studio.__file__).parent
LAYERS = ("services", "terminal", "safety")
FORBIDDEN = ("fastapi", "starlette")


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
    return names


def _layer_files() -> list[Path]:
    files = [f for layer in LAYERS for f in sorted((PACKAGE_ROOT / layer).rglob("*.py"))]
    assert files, "검사할 파일이 없다"
    return files


@pytest.mark.parametrize(
    "path", _layer_files(), ids=lambda p: p.relative_to(PACKAGE_ROOT).as_posix()
)
def test_layer_does_not_import_web_or_agent_packages(path: Path) -> None:
    for module in _imported_modules(path):
        root = module.split(".")[0]
        assert root not in FORBIDDEN, f"{path.name}가 {module}을 import한다"
        assert not root.startswith("agent_"), f"{path.name}가 {module}을 import한다"


def test_scanner_detects_forbidden_imports(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "import fastapi\nfrom starlette.requests import Request\nfrom agent_core import x\n",
        encoding="utf-8",
    )
    assert _imported_modules(sample) == ["fastapi", "starlette.requests", "agent_core"]
