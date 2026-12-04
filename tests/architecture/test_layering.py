"""P5 architecture guard: single write entry point, executable.

Spec 15.2-11 / P5 review: "CLI、HTTP API、MCP 只能调用这些服务，不应
直接操作 Repository 或 SQLite 写入接口" must be an architectural
constraint, not a convention. This test makes it one: the interface
layer may not even import the storage layer.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "cme"
INTERFACES = SRC / "interfaces"


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
            if node.level == 0:
                modules.extend(
                    f"{node.module}.{alias.name}"
                    for alias in node.names
                    if alias.name != "*"
                )
    return modules


def test_interface_layer_exists() -> None:
    files = sorted(p for p in INTERFACES.glob("*.py"))
    assert files, "src/cme/interfaces must exist (P5 interface layer)"


@pytest.mark.parametrize(
    "file",
    sorted(INTERFACES.glob("*.py")),
    ids=lambda p: p.name,
)
def test_interfaces_never_import_storage(file: Path) -> None:
    """No interface module may import repositories / SQLite directly."""
    for module in _imported_modules(file):
        assert not module.startswith("cme.storage"), (
            f"{file.name} imports storage layer module {module!r}: "
            "interfaces must go through the service layer only"
        )
        assert module != "sqlite3", (
            f"{file.name} imports sqlite3 directly: "
            "interfaces must go through the service layer only"
        )
        assert module.split(".")[0] != "repo", file.name


@pytest.mark.parametrize(
    "file",
    sorted(INTERFACES.glob("*.py")),
    ids=lambda p: p.name,
)
def test_interfaces_never_import_sqlite_driver(file: Path) -> None:
    for module in _imported_modules(file):
        assert "sqlite" not in module, f"{file.name} -> {module}"


def test_common_module_is_protocol_free() -> None:
    """The shared plumbing must stay independent of any interface
    protocol library, so HTTP and MCP adapters do not require typer
    (and vice versa)."""
    protocol_roots = {"typer", "click", "fastapi", "uvicorn", "mcp", "httpx", "starlette"}
    for module in _imported_modules(INTERFACES / "common.py"):
        assert module.split(".")[0] not in protocol_roots, (
            f"common.py must not depend on interface protocols ({module})"
        )


def test_engine_imports_are_unchanged_domain() -> None:
    """The engine facade stays the only assembly point that may touch
    storage; interface modules reach services through it (or through
    cme.core.*), never cme.storage."""
    allowed = {"cme"}
    for module in _imported_modules(INTERFACES / "cli.py"):
        if module.startswith("cme."):
            top = module.split(".")[1]
            assert top in {"core", "engine", "interfaces"}, module
            assert module != "cme"
        else:
            # uvicorn: transport for the optional `serve` subcommand
            # (deployment concern, not a storage/data dependency)
            assert module.split(".")[0] in allowed | {
                "typer", "json", "datetime", "pathlib", "typing", "pydantic",
                "__future__", "uvicorn",
            }, module
