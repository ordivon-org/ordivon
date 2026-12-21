"""Read-only Workstation entry tests, independent of any package installation."""
from __future__ import annotations

import hashlib
import json
import platform
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "inventory" / "maintenance_readback.py"
CLASSES = {
    "system", "hardware", "toolchains", "configuration",
    "services", "storage", "compute", "network",
}


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-B", str(ENTRY), *args],
        cwd=ROOT, capture_output=True, text=True, timeout=40, check=False,
    )


def load() -> dict:
    return runpy.run_path(str(ENTRY))


def assert_bound(result: dict) -> None:
    assert result["kind"] == "ordivon.interface-readback"
    binding = result["binding"]
    sample = binding.pop("sample")
    assert sample == "sha256:" + hashlib.sha256(json.dumps(
        result, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    assert result["effects"] == ["read"]
    assert result["facts"]["consumerPassed"] == "unsupported"


def test_default_discovery_is_local_descriptors_not_native_execution() -> None:
    module = load()
    discover = module["discover"]
    with patch.dict(discover.__globals__, {"capture": lambda *args: pytest.fail("native call")}):
        result = discover()
    assert result["kind"] == "ordivon.workstation.maintenance-discovery"
    assert result["effects"] == ["read"]
    assert result["invocation"]["requiredEnv"]["MISE_AUTO_INSTALL"] == "false"
    assert {row["category"] for row in result["categories"]} == CLASSES
    assert all(row["standing"] == "not_observed" for row in result["categories"])
    assert all(step["argv"] and step["effects"]
               for row in result["categories"] for step in row["nativeNext"])
    run = cli()
    assert run.returncode == 0, run.stderr
    assert len(json.loads(run.stdout)["categories"]) == len(CLASSES)


def test_target_validation_and_missing_target_do_not_run_services() -> None:
    run = cli("--observe", "services")
    assert run.returncode == 0, run.stderr
    receipt = json.loads(run.stdout)
    assert receipt["values"]["state"] == "TARGET_REQUIRED"
    assert receipt["facts"]["nativeObservation"] == "unknown"
    assert_bound(receipt)
    invalid = cli("--observe", "services", "--target", "kernel; echo unsafe")
    assert invalid.returncode == 2
    assert not invalid.stdout


def test_a_zero_exit_without_a_payload_is_never_observed() -> None:
    module = load()
    observe = module["observe"]
    with patch.dict(observe.__globals__, {"capture": lambda *args: (0, "")}):
        result = observe("system", None)
    if sys.platform.startswith("linux") or sys.platform == "win32":
        assert result["values"]["state"] == "UNKNOWN"
        assert result["facts"]["nativeObservation"] == "unknown"
        replay = result["values"]["localDiagnosticReplay"]
        assert replay["argv"] == result["values"]["nativeArgv"]
        assert replay["identity"] == "same_local_caller" and not replay["nativeStderrIncluded"]
        assert replay["env"]["MISE_AUTO_INSTALL"] == "false"


def test_nonexistent_service_differs_from_loaded_oneshot() -> None:
    parse = load()["linux_service"]
    missing = parse("LoadState=not-found\nActiveState=inactive\nMainPID=0\n")
    oneshot = parse("LoadState=loaded\nActiveState=inactive\nMainPID=0\nResult=success\n")
    assert not missing["present"]
    assert oneshot["present"] and oneshot["result"] == "success"
    assert missing["mainPid"] == oneshot["mainPid"] == 0


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="native Linux only")
def test_linux_system_receipt_uses_the_native_current_kernel() -> None:
    run = cli("--observe", "system")
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["values"]["state"] == "OBSERVED"
    assert result["values"]["native"]["kernelRelease"] == platform.release()
    assert_bound(result)


def test_same_argv_and_catalog_do_not_bind_a_changed_normalizer(tmp_path: Path) -> None:
    source = ENTRY.read_text(encoding="utf-8")
    mutation = source.replace('{"kernelRelease": release}', '{"kernelRelease": release.lower()}')
    assert mutation != source
    alternative = tmp_path / ENTRY.name
    alternative.write_text(mutation, encoding="utf-8")
    (tmp_path / "sources.json").write_bytes(ENTRY.with_name("sources.json").read_bytes())

    def receipt(module: dict) -> dict:
        function = module["observe"]
        with patch.dict(function.__globals__, {
            "capture": lambda argv: (0, "Upper-Kernel\n"),
            "native_os": lambda: "linux", "scope": lambda: "wsl",
        }):
            return function("system", None)

    initial = receipt(load())
    changed = receipt(runpy.run_path(str(alternative)))
    assert initial["values"]["nativeArgv"] == changed["values"]["nativeArgv"]
    assert initial["values"]["claimBoundary"] == changed["values"]["claimBoundary"]
    assert initial["values"]["native"] != changed["values"]["native"]
    assert initial["binding"]["context"] == changed["binding"]["context"]
    assert initial["binding"]["source"] != changed["binding"]["source"]


def test_discovery_distinguishes_owner_checkout_from_monorepo(tmp_path: Path) -> None:
    monorepo = load()["discover"]()["invocation"]
    assert monorepo["argv"][-1] == "maintenance:readback"
    assert Path(monorepo["cwd"]) == ROOT
    assert monorepo["monorepo"]["argv"][-1] == "//platform/workstation:maintenance:readback"
    assert Path(monorepo["monorepo"]["cwd"]) == ROOT.parents[1]

    stage = tmp_path / "standalone"
    inventory = stage / "inventory"
    inventory.mkdir(parents=True)
    alternative = inventory / ENTRY.name
    alternative.write_bytes(ENTRY.read_bytes())
    (inventory / "sources.json").write_bytes(ENTRY.with_name("sources.json").read_bytes())
    isolated = runpy.run_path(str(alternative))["discover"]()["invocation"]
    assert isolated["argv"][-1] == "maintenance:readback"
    assert Path(isolated["cwd"]) == stage
    assert isolated["monorepo"]["cwd"] is None
    assert not isolated["monorepo"]["availableInThisCheckout"]
