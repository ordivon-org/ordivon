"""Dependency evolution is checked against the declared owner contract."""
from pathlib import Path
from unittest.mock import patch
import shutil

import pytest

from scripts import check_dependencies

ROOT = Path(__file__).resolve().parents[1]


def test_dependency_gate_allows_declared_evolution(tmp_path):
    # Keep the production manifest untouched. Exercise the gate with an
    # already-locked library added to the base dependency declaration.
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    for name in (
        "config/agent-automation-temporal-requirements.txt",
        "src/ordivon_harness/version.py",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    manifest = tmp_path / "pyproject.toml"
    source = manifest.read_text()
    manifest.write_text(source.replace('  "httpx==0.28.1",', '  "packaging>=26",\n  "httpx==0.28.1",', 1))
    # The lock freshness/resolution gate is uv lock --check; this test
    # isolates the additional owner dependency policy from the resolver.
    with patch.object(check_dependencies, "ROOT", tmp_path):
        assert check_dependencies.main() == 0
        manifest.write_text(source.replace('  "httpx==0.28.1",', '  "ordivon_host>=1",\n  "httpx==0.28.1",', 1))
        with pytest.raises(SystemExit):
            check_dependencies.main()


def test_wheel_dependency_metadata_tracks_manifest(tmp_path):
    from email.message import EmailMessage
    import tomllib
    from zipfile import ZipFile
    from scripts import check_wheel

    source = (ROOT / "pyproject.toml").read_text()
    # Additional base package and equivalent PEP 508 specifier ordering are
    # valid as long as the wheel exactly represents the current manifest.
    source = source.replace('  "httpx==0.28.1",', '  "packaging>=26",\n  "httpx==0.28.1",', 1)
    (tmp_path / "pyproject.toml").write_text(source)
    project = tomllib.loads(source)["project"]
    wheel = tmp_path / "candidate.whl"

    def make_wheel(extra_requirement):
        metadata = EmailMessage()
        metadata["Name"] = project["name"]
        metadata["Version"] = project["version"]
        metadata["Requires-Python"] = project["requires-python"]
        metadata["Provides-Extra"] = "mcp"
        for req in project["dependencies"]:
            metadata["Requires-Dist"] = req
        metadata["Requires-Dist"] = project["optional-dependencies"]["mcp"][0] + '; extra == "mcp"'
        if extra_requirement:
            metadata["Requires-Dist"] = extra_requirement
        with ZipFile(wheel, "w") as archive:
            for member in check_wheel.REQUIRED_MEMBERS:
                archive.writestr(member, "")
            archive.writestr("ordivon_harness-0.6.0.dist-info/METADATA", metadata.as_bytes())
            archive.writestr("ordivon_harness-0.6.0.dist-info/entry_points.txt",
                             "ordivon-harness = ordivon_harness.cli:entrypoint")

    with patch.object(check_wheel, "ROOT", tmp_path):
        make_wheel(None)
        assert check_wheel.validate_archive(wheel) == project["version"]
        make_wheel("undeclared-package==1")
        with pytest.raises(SystemExit):
            check_wheel.validate_archive(wheel)
