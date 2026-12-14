"""Dependency evolution is checked against the declared owner contract."""
from pathlib import Path
from unittest.mock import patch
import shutil
import tomllib

import pytest

from scripts import check_dependencies

ROOT = Path(__file__).resolve().parents[1]


def _add_base_dependency(source: str, requirement: str) -> str:
    # Exercise the manifest contract rather than a particular transport pin.
    before = tomllib.loads(source)["project"]["dependencies"]
    assert requirement not in before
    result = source.replace('dependencies = [\n', f'dependencies = [\n  "{requirement}",\n', 1)
    assert tomllib.loads(result)["project"]["dependencies"] == [requirement, *before]
    return result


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
    manifest.write_text(_add_base_dependency(source, "packaging>=26"))
    # The lock freshness/resolution gate is uv lock --check; this test
    # isolates the additional owner dependency policy from the resolver.
    with patch.object(check_dependencies, "ROOT", tmp_path):
        assert check_dependencies.main() == 0
        manifest.write_text(_add_base_dependency(source, "ordivon_host>=1"))
        with pytest.raises(SystemExit):
            check_dependencies.main()


def test_wheel_dependency_metadata_tracks_manifest(tmp_path):
    from email.message import EmailMessage
    from zipfile import ZipFile
    from scripts import check_wheel

    source = (ROOT / "pyproject.toml").read_text()
    # Additional base package and equivalent PEP 508 specifier ordering are
    # valid as long as the wheel exactly represents the current manifest.
    source = _add_base_dependency(source, "packaging>=26")
    (tmp_path / "pyproject.toml").write_text(source)
    project = tomllib.loads(source)["project"]
    wheel = tmp_path / "candidate.whl"

    def make_wheel(extra_requirement, *, omit_optional=None):
        metadata = EmailMessage()
        metadata["Name"] = project["name"]
        metadata["Version"] = project["version"]
        metadata["Requires-Python"] = project["requires-python"]
        for req in project["dependencies"]:
            metadata["Requires-Dist"] = req
        for extra, requirements in project["optional-dependencies"].items():
            metadata["Provides-Extra"] = extra
            for req in requirements:
                if req != omit_optional:
                    metadata["Requires-Dist"] = req + f'; extra == "{extra}"'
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
        for requirements in project["optional-dependencies"].values():
            for req in requirements:
                make_wheel(None, omit_optional=req)
                with pytest.raises(SystemExit):
                    check_wheel.validate_archive(wheel)
        make_wheel("undeclared-package==1")
        with pytest.raises(SystemExit):
            check_wheel.validate_archive(wheel)
