from __future__ import annotations

import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

import yaml
from jinja2 import Environment, StrictUndefined, meta

ROOT = Path(__file__).resolve().parents[1]
WORKSTATION = ROOT / "workstation"
sys.path.insert(0, str(WORKSTATION))
SPEC = importlib.util.spec_from_file_location("playwright_cli_binding", WORKSTATION / "playwright_cli_binding.py")
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_profile_only_binds_upstream_cli_and_browser(tmp_path: Path) -> None:
    cli = tmp_path / "playwright-cli.js"; cli.write_bytes(b"cli")
    node = tmp_path / "node"; node.write_bytes(b"node"); node.chmod(0o755)
    browser = tmp_path / "chrome"; browser.write_bytes(b"chrome"); browser.chmod(0o755)
    cli_digest = MODULE.core.sha256_file(cli).removeprefix("sha256:")
    catalog = {"managed_equipment": {MODULE.CLI_EQUIPMENT_ID: {"executable": str(cli), "execution_target": "local_linux", "sha256": cli_digest}}}
    browser_binding = {
        "state": "AVAILABLE",
        "equipmentId": "browser:playwright-chromium",
        "executable": str(browser),
        "executableDigest": MODULE.core.sha256_file(browser),
        "bindingDigest": "sha256:" + "1" * 64,
        "environment": {"PLAYWRIGHT_BROWSERS_PATH": str(tmp_path)},
    }
    result = MODULE.resolve_profile(catalog, browser_binding=browser_binding, node_path=node)
    assert result["state"] == "AVAILABLE"
    assert result["commandPrefix"] == [str(node.resolve()), str(cli.resolve())]
    assert result["config"]["browser"]["launchOptions"]["executablePath"] == str(browser)
    assert result["config"]["browser"]["launchOptions"]["chromiumSandbox"] is False
    assert "browser_action_authorized" in result["nonClaims"]
    assert "domain_success" in result["nonClaims"]


def test_materialize_writes_only_upstream_config(tmp_path: Path) -> None:
    output = tmp_path / "profile.json"
    profile = {"schemaVersion": 1, "kind": "x", "config": {"browser": {"browserName": "chromium"}}}
    result = MODULE.materialize_config(profile, output.resolve())
    assert json.loads(output.read_text()) == profile["config"]
    assert oct(output.stat().st_mode & 0o777) == "0o600"
    assert result["materializedConfig"]["path"] == str(output.resolve())


def test_default_node_uses_workstation_mise_exact_pin() -> None:
    import subprocess

    selected = MODULE.select_workstation_node()
    expected = tomllib.loads((ROOT / "mise.toml").read_text())["tools"]["node"]

    assert selected.is_absolute() and selected.is_file()
    assert selected != Path("/usr/bin/node")
    assert subprocess.check_output([str(selected), "--version"], text=True).strip() == f"v{expected}"


def test_missing_workstation_mise_node_does_not_fallback(monkeypatch) -> None:
    import subprocess

    import pytest

    monkeypatch.setattr(
        MODULE.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, "", "not installed"),
    )
    with pytest.raises(RuntimeError, match="mise.*node"):
        MODULE.select_workstation_node()


def test_installed_binding_uses_bundled_mise_owner_not_source_checkout(monkeypatch, tmp_path: Path) -> None:
    from types import SimpleNamespace

    (tmp_path / "mise.toml").write_bytes((ROOT / "mise.toml").read_bytes())
    monkeypatch.setattr(MODULE, "__file__", str(tmp_path / "playwright_cli_binding.py"))
    node = tmp_path / "node"
    node.write_bytes(b"node")
    node.chmod(0o755)
    observed = []
    expected_version = tomllib.loads((tmp_path / "mise.toml").read_text())["tools"]["node"]

    def fake_run(argv, **kwargs):
        observed.append((argv, kwargs))
        output = f"v{expected_version}\n" if argv[-1] == "--version" else str(node) + "\n"
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    monkeypatch.setattr(MODULE.subprocess, "run", fake_run)
    hosted_mise = str(tmp_path / "hosted-mise")
    with patch("shutil.which", return_value=hosted_mise):
        selected = MODULE.select_workstation_node()

    assert selected == node.resolve()
    args, invocation = observed[0]
    assert invocation["cwd"] == tmp_path
    assert args == [hosted_mise, "which", "node"]
    assert invocation["env"]["MISE_AUTO_INSTALL"] == "false"
    assert invocation["env"]["MISE_OFFLINE"] == "1"


def test_mise_owner_node_version_mismatch_fails_closed(monkeypatch, tmp_path: Path) -> None:
    from types import SimpleNamespace

    import pytest

    node = tmp_path / "node"
    node.write_bytes(b"node")
    node.chmod(0o755)

    def fake_run(argv, **kwargs):
        value = "v0.0.0\n" if argv[-1] == "--version" else str(node) + "\n"
        return SimpleNamespace(returncode=0, stdout=value, stderr="")

    monkeypatch.setattr(MODULE.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="mise.*node"):
        MODULE.select_workstation_node()


def test_playwright_carrier_declarations_and_install_gate_agree() -> None:
    project = ROOT / "workstation/playwright-cli"
    manifest = json.loads((project / "package.json").read_text())
    lock = yaml.safe_load((project / "pnpm-lock.yaml").read_text())
    manager = tomllib.loads((ROOT / "mise.toml").read_text())["tools"]["pnpm"]
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", manager)
    assert "packageManager" not in manifest
    package = "@playwright/cli"
    assert set(manifest["dependencies"]) == {package}
    version = manifest["dependencies"][package]
    assert lock["importers"]["."]["dependencies"][package] == {
        "specifier": version, "version": version,
    }
    package_key = f"{package}@{version}"
    assert package_key in lock["packages"]
    dependencies = lock["snapshots"][package_key]["dependencies"]
    core = dependencies["playwright-core"]
    playwright = dependencies["playwright"]
    assert f"playwright-core@{core}" in lock["packages"]
    assert lock["snapshots"][f"playwright@{playwright}"]["dependencies"]["playwright-core"] == core
    assert not any(key.startswith("pnpm@") for key in lock["packages"])

    catalog = MODULE.core.read_catalog(ROOT / "workstation/software.toml")
    row = catalog["managed_equipment"][MODULE.CLI_EQUIPMENT_ID]
    carrier = f"/opt/ordivon/external/playwright-cli/{version}"
    executable = f"{carrier}/node_modules/@playwright/cli/playwright-cli.js"
    assert row["executable"] == executable
    assert re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
    assert row["execution_target"] == "local_linux"

    play, = yaml.safe_load((ROOT / "ansible/workstation-tool-bindings.yml").read_text())
    tasks = play["tasks"]
    copies = [(i, t["ansible.builtin.copy"]) for i, t in enumerate(tasks) if "ansible.builtin.copy" in t]
    install, = [
        (i, t) for i, t in enumerate(tasks)
        if "pnpm" in t.get("ansible.builtin.command", {}).get("argv", [])
    ]
    install_index, install_task = install
    assert install_task["ansible.builtin.command"]["argv"] == [
        "/usr/bin/mise", "-C", "{{ playbook_dir }}/..", "exec", "--",
        "pnpm", "--dir", carrier, "install", "--frozen-lockfile", "--ignore-scripts",
    ]
    assert install_task["environment"]["MISE_AUTO_INSTALL"] == "false"
    for filename in ("package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml"):
        index, args = next(
            (i, args) for i, args in copies
            if args.get("src") == f"../workstation/playwright-cli/{filename}"
        )
        assert index < install_index and args["dest"] == f"{carrier}/{filename}"
    observed_index, observed = next(
        (i, task) for i, task in enumerate(tasks)
        if task.get("ansible.builtin.stat", {}).get("path") == executable
    )
    assert observed["ansible.builtin.stat"]["checksum_algorithm"] == "sha256"
    variable = observed["register"]
    env = Environment(undefined=StrictUndefined)
    gates = [
        (i, task["ansible.builtin.assert"]["that"])
        for i, task in enumerate(tasks)
        if "ansible.builtin.assert" in task
        and any(variable in meta.find_undeclared_variables(env.parse("{{ " + expr + " }}"))
                for expr in task["ansible.builtin.assert"]["that"])
    ]
    gate_index, conditions = gates[0]
    assert len(gates) == 1
    catalog_index, _ = next(
        (i, args) for i, args in copies if args.get("src") == "../workstation/software.toml"
    )
    assert install_index < observed_index < gate_index < catalog_index
    assert all("when" not in tasks[i] for i in (install_index, observed_index, gate_index, catalog_index))
    pin, = [args for _, args in copies if args.get("src") == "../mise.toml"]
    assert pin["dest"] == "/usr/local/libexec/ordivon/workstation-v2/mise.toml"

    predicates = [env.compile_expression(expr, undefined_to_none=False) for expr in conditions]
    expected = row["sha256"]
    wrong = "0" * 64 if expected != "0" * 64 else "1" * 64
    for exists in (False, True):
        for checksum in (expected, wrong):
            accepted = all(bool(fn(**{variable: {"stat": {"exists": exists, "checksum": checksum}}}))
                           for fn in predicates)
            assert accepted == (exists and checksum == expected)
