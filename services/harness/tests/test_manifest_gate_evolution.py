"""Consumer gates follow declared dependencies, not a historical version list."""
from __future__ import annotations

from copy import deepcopy
from email.message import Message
from pathlib import Path
import tomllib

import pytest

import check_dependencies
import check_wheel


ROOT = Path(__file__).resolve().parents[1]


def manifest():
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def test_dependency_policy_allows_manifest_evolution():
    raw = manifest()
    raw["project"]["dependencies"] = [
        "referencing>=0.38", "httpx==0.29.0", "psycopg[binary]>=3.3",
        "jsonschema>=4.26,<5", "typing-extensions>=4",
    ]
    raw["dependency-groups"]["dev"] = ["ruff==0.18.0"]
    check_dependencies.validate_manifest(raw, ["mcp==2.3.0"])


def test_dependency_policy_retains_real_boundary():
    raw = manifest()
    for group in ("runtime", "test"):
        changed = deepcopy(raw)
        target = (changed["project"]["dependencies"] if group == "runtime"
                  else changed["dependency-groups"]["test"])
        target.append("Ordivon_Host>=1")
        with pytest.raises(SystemExit):
            check_dependencies.validate_manifest(changed, ["mcp==2.3.0"])
    with pytest.raises(SystemExit):
        check_dependencies.validate_manifest(raw, ["mcp==9.0.0"])
    raw["tool"]["uv"]["default-groups"].append("formal")
    with pytest.raises(SystemExit):
        check_dependencies.validate_manifest(raw, ["mcp==2.3.0"])


def test_wheel_metadata_tracks_manifest_not_version_spelling():
    project = manifest()["project"]
    project["dependencies"] = ["Example_Pkg>=1,<3", "other==2"]
    project["optional-dependencies"] = {"mcp": ["mcp==9.0.0"]}
    metadata = Message()
    for req in ("example-pkg<3,>=1", "other==2", 'mcp==9.0.0; extra == "mcp"'):
        metadata["Requires-Dist"] = req
    metadata["Provides-Extra"] = "mcp"
    check_wheel.validate_dependency_metadata(project, metadata)
    metadata.replace_header("Requires-Dist", "example-pkg>=1")
    with pytest.raises(SystemExit):
        check_wheel.validate_dependency_metadata(project, metadata)
