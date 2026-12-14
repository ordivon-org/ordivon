from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("workstation_tool_binding", ROOT / "workstation" / "tool_binding.py")
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_professional_binding_is_exact_and_nonsemantic(tmp_path: Path) -> None:
    executable = tmp_path / "tool"
    executable.write_bytes(b"exact-tool-bytes")
    executable.chmod(0o755)
    catalog = {"professional_software": {"demo": {"display_name":"Demo","category":"test","platform":"linux","provider":"filesystem","launchers":[{"name":"demo","path":str(executable)}]}}}
    result = MODULE.resolve_professional(catalog, "demo")
    assert result["kind"] == "ordivon.workstation.v2.tool-binding"
    assert result["observedExecutable"] == str(executable.resolve())
    assert result["executableDigest"] == MODULE.sha256_file(executable)
    assert result["executionTarget"] == "local_linux"
    assert result["versionEvidence"]["standing"] == "UNKNOWN"
    assert "runtime_execution_admitted" in result["nonClaims"]
    assert "domain_success" in result["nonClaims"]


def test_current_blender_binding_resolves_declared_launcher(tmp_path, monkeypatch):
    catalog = MODULE.read_catalog(ROOT / "workstation" / "software.toml")
    blender = catalog["professional_software"]["blender"]
    assert blender["platform"] == "windows"
    configured, = blender["launchers"]
    assert configured["name"] == "blender"
    parts = PureWindowsPath(configured["path"]).parts
    assert parts[0].upper() == "%LOCALAPPDATA%" and parts[-1].lower() == "blender.exe"
    assert all(part not in {".", ".."} and not Path(part).is_absolute() for part in parts[1:])
    fixture = tmp_path / "user" / "AppData" / "Local" / Path(*parts[1:])
    fixture.parent.mkdir(parents=True)
    fixture.write_bytes(b"synthetic blender binding")
    monkeypatch.setattr(MODULE, "_windows_file_version", lambda _: {"standing": "UNKNOWN"})
    observed = MODULE.resolve_professional(catalog, "blender", users_root=tmp_path)
    assert (observed["configuredExecutable"], observed["observedExecutable"], observed["executionTarget"]) == (
        configured["path"], str(fixture.resolve()), "windows_native",
    )
    assert observed["executableDigest"] == "sha256:" + hashlib.sha256(fixture.read_bytes()).hexdigest()


def test_linux_version_provider_failure_does_not_erase_exact_binding(tmp_path: Path, monkeypatch) -> None:
    executable = tmp_path / "tool"
    executable.write_bytes(b"exact-tool-bytes")
    executable.chmod(0o755)
    catalog = {
        "professional_software": {
            "demo": {
                "display_name": "Demo",
                "category": "test",
                "platform": "linux",
                "provider": "pacman",
                "package": "demo-package",
                "launchers": [{"name": "demo", "path": str(executable)}],
            }
        }
    }

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("synthetic pacman unavailable")

    monkeypatch.setattr(MODULE.subprocess, "run", unavailable)
    result = MODULE.resolve_professional(catalog, "demo")

    assert result["state"] == "AVAILABLE"
    assert result["executableDigest"] == MODULE.sha256_file(executable)
    assert result["versionEvidence"]["standing"] == "UNKNOWN"
    assert result["versionEvidence"]["source"] == "pacman-local-db"


def test_linux_version_provider_timeout_does_not_erase_exact_binding(tmp_path: Path, monkeypatch) -> None:
    executable = tmp_path / "tool"
    executable.write_bytes(b"exact-tool-bytes")
    executable.chmod(0o755)
    catalog = {
        "professional_software": {
            "demo": {
                "display_name": "Demo",
                "category": "test",
                "platform": "linux",
                "provider": "pacman",
                "package": "demo-package",
                "launchers": [{"name": "demo", "path": str(executable)}],
            }
        }
    }

    def timeout(*args, **kwargs):
        raise MODULE.subprocess.TimeoutExpired(cmd=["/usr/bin/pacman"], timeout=10)

    monkeypatch.setattr(MODULE.subprocess, "run", timeout)
    result = MODULE.resolve_professional(catalog, "demo")

    assert result["state"] == "AVAILABLE"
    assert result["versionEvidence"]["standing"] == "UNKNOWN"
    assert result["versionEvidence"]["source"] == "pacman-local-db"


def test_windows_version_provider_timeout_is_unknown_evidence(tmp_path: Path, monkeypatch) -> None:
    powershell = tmp_path / "powershell.exe"
    powershell.write_bytes(b"synthetic")
    monkeypatch.setattr(MODULE, "WINDOWS_POWERSHELL", powershell)
    monkeypatch.setattr(MODULE, "_mounted_to_windows", lambda path: r"C:\\synthetic\\tool.exe")

    def timeout(*args, **kwargs):
        raise MODULE.subprocess.TimeoutExpired(cmd=["powershell.exe"], timeout=15)

    monkeypatch.setattr(MODULE.subprocess, "run", timeout)
    evidence = MODULE._windows_file_version(tmp_path / "tool.exe")

    assert evidence["standing"] == "UNKNOWN"
    assert evidence["source"] == "windows-file-version"
