import ast
from pathlib import Path

import pytest


def _legacy_imports(root: Path) -> list[str]:
    paths = sorted(root.rglob("*.py"))
    assert paths, f"No Python source files found in {root}"
    violations = []
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = [node.module or ""]
            else:
                continue
            if any(module.split(".", 1)[0] == "ordivon_host" for module in modules):
                violations.append(f"{path.relative_to(root)}:{node.lineno}")
    return violations


def test_v2_source_does_not_import_v1() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "ordivon_host_v2"
    assert not _legacy_imports(root)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("# import ordivon_host\n", []),
        ('"from ordivon_host import x"\n', []),
        ("import ordivon_host_v2\n", []),
        ("from ordivon_host_v2 import x\n", []),
        ("from .ordivon_host import x\n", []),
        ("import ordivon_host\n", ["sample.py:1"]),
        ("from ordivon_host import x\n", ["sample.py:1"]),
        ("import os, ordivon_host.submodule as old\n", ["sample.py:1"]),
        ("from ordivon_host.submodule import x\n", ["sample.py:1"]),
    ],
)
def test_legacy_imports_static_package_boundary(
    tmp_path: Path, source: str, expected: list[str]
) -> None:
    (tmp_path / "sample.py").write_text(source, encoding="utf-8")
    assert _legacy_imports(tmp_path) == expected


def test_legacy_imports_requires_nonempty_source_tree(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="No Python source files"):
        _legacy_imports(tmp_path)
