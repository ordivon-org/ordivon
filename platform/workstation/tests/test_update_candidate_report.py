from __future__ import annotations

import importlib.util
import json
from itertools import product
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools/update_candidate_report.py"
spec = importlib.util.spec_from_file_location("update_candidate_report", MODULE_PATH)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture(autouse=True)
def isolate_offline_overrides(monkeypatch):
    monkeypatch.delenv("MISE_OFFLINE", raising=False)
    monkeypatch.delenv("UV_OFFLINE", raising=False)


def test_native_read_only_command_set_and_explicit_unknowns():
    calls = []

    def probe(command, *, cwd, timeout):
        calls.append(command)
        if command[0] == "checkupdates":
            return {"returncode": 0, "stdout": "curl 8.1 -> 8.2\n"}
        if command[0] == "mise":
            return {
                "returncode": 0,
                "stdout": '{"node": {"requested":"26", "current":"26.1", "latest":"26.2"}}',
            }
        return {"returncode": 0, "stdout": ""}

    result = module.collect("/tmp", probe=probe, mise_scopes=["."])
    assert calls == [
        ["checkupdates", "--nocolor"],
        ["mise", "outdated", "--bump", "--json", "--local"],
        ["mise", "ls", "--current", "--global", "--json", "github:taiki-e/cargo-hack"],
        ["uv", "tool", "dir"],
        ["podman", "auto-update", "--dry-run", "--format", "json"],
    ]
    assert result["checks"]["arch"]["items"][0]["package"] == "curl"
    assert result["checks"]["mise"]["items"][0]["latest"] == "26.2"
    assert result["checks"]["podman"]["state"] == "no_eligible_containers"
    assert result["effects"]["containersRestarted"] == 0


def test_checkupdates_empty_and_failure_have_different_meanings():
    assert module.normalize_arch({"returncode": 2, "stdout": ""})["state"] == "current"
    assert module.normalize_arch({"returncode": 1, "stdout": ""})["state"] == "unknown"
    assert module.normalize_mise({"returncode": 1, "stdout": ""})["state"] == "unknown"
    assert module.normalize_podman({"returncode": 1, "stdout": ""})["state"] == "unknown"
    assert module.normalize_mise({"returncode": 0, "stdout": "INVALID"})["state"] == "unknown"
    assert module.normalize_podman({"returncode": 0, "stdout": "{}"})["state"] == "unknown"


def test_run_probe_does_not_try_to_fix_missing_tools(monkeypatch):
    monkeypatch.setattr(module.shutil, "which", lambda _: None)
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should never execute")),
    )
    assert module.run_probe(["unknown"], cwd="/tmp", timeout=1)["state"] == "missing"


def test_atomic_output_is_private_and_contains_no_automatic_effects(tmp_path):
    report = {
        "schemaVersion": 1,
        "checks": {"arch": {"state": "current", "items": []}},
        "effects": {"packagesUpgraded": 0, "containersRestarted": 0},
    }
    path = tmp_path / "evidence/current.json"
    module.store(report, path)
    assert json.loads(path.read_text()) == report
    assert path.stat().st_mode & 0o777 == 0o600
    assert not list(path.parent.glob(".update-candidates-*"))


def test_multiple_scopes_never_claim_current_when_one_fails(tmp_path):
    (tmp_path / "game").mkdir()
    (tmp_path / "media").mkdir()

    def probe(command, *, cwd, timeout):
        if cwd.endswith("media"):
            return {"state": "unknown", "items": [], "reason": "probe_timeout"}
        return {
            "returncode": 0,
            "stdout": '{"node": {"requested":"26", "current":"26.1", "latest":"27.0", "bump":"27"}}',
        }

    result = module.check_mise_scopes(
        str(tmp_path),
        ["game", "media"],
        probe=probe,
    )
    assert result["state"] == "partial"
    assert result["scopesChecked"] == result["scopesTotal"] == 2
    assert result["items"][0]["scope"] == "game"
    assert result["items"][0]["bump"] == "27"
    assert result["scopes"][1]["reason"] == "probe_timeout"


def test_untracked_or_invalid_scopes_are_visible_as_unknown(tmp_path):
    result = module.check_mise_scopes(str(tmp_path), ["missing"], probe=lambda **kw: None)
    assert result["state"] == "unknown"
    assert result["scopes"][0]["reason"] == "invalid_scope"


def test_mise_scope_search_only_uses_git_tracked_files(tmp_path):
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "mise.toml").write_text('[tools]\\nnode="26"\\n')
    (tmp_path / "game").mkdir()
    (tmp_path / "game" / "mise.toml").write_text('[tools]\\npython="3.14"\\n')
    (tmp_path / "untracked").mkdir()
    (tmp_path / "untracked" / "mise.toml").write_text('[tools]\\nnode="24"\\n')
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "mise.toml", "game/mise.toml"],
        check=True,
    )
    assert module.tracked_mise_scopes(str(tmp_path)) == [".", "game"]


def test_update_report_binds_exact_source_and_rejects_drift(monkeypatch):
    snapshots = [
        {"revision": revision, "dirty": dirty}
        for revision, dirty in product(("a" * 40, "b" * 40, None), (False, True, None))
    ]
    for before, after in product(snapshots, repeat=2):
        sequence = iter((before, after))
        monkeypatch.setattr(module, "source_snapshot", lambda _: next(sequence))
        result = module.collect("/tmp", probe=lambda *a, **k: {"state": "missing"}, mise_scopes=[])
        unknown = any(value is None for row in (before, after) for value in row.values())
        stable = not unknown and before == after and before["dirty"] is False
        assert (result["sourceRevisionBefore"], result["sourceRevisionAfter"]) == (
            before["revision"], after["revision"],
        )
        assert (result["sourceStanding"], result["sourceRevision"]) == (
            "unknown" if unknown else "stable" if stable else "changed_or_dirty",
            before["revision"] if stable else None,
        )


def test_source_snapshot_checks_git_and_worktree_currentness(tmp_path):
    import subprocess

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=12,
        )

    git("init", "-q")
    target = tmp_path / "tracked.txt"
    target.write_text("first\n")
    git("add", "tracked.txt")
    git(
        "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "baseline"
    )
    clean = module.source_snapshot(str(tmp_path))
    assert len(clean["revision"]) == 40
    assert clean["dirty"] is False

    target.write_text("changed\n")
    assert module.source_snapshot(str(tmp_path))["dirty"] is True
    assert module.source_snapshot(str(tmp_path / "missing"))["revision"] is None


def test_mise_provider_failure_even_with_zero_exit_and_empty_json(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(module.shutil, "which", lambda _: "/usr/bin/mise")
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout="{}",
            stderr=(
                "mise WARN Error getting latest version for python: "
                "request for https://github.com/pyenv/pyenv.git timed out"
            ),
        ),
    )
    result = module.run_probe(
        ["mise", "outdated", "--bump", "--json", "--local"], cwd="/tmp", timeout=20
    )
    assert module.normalize_mise(result) == {
        "state": "unknown",
        "items": [],
        "reason": "mise_latest_lookup_failed",
        "issues": [{"tool": "python", "reason": "latest_lookup_failed", "observedType": "stderr"}],
    }


@pytest.mark.parametrize(
    ("payload", "diagnostics", "standing", "survivors", "failed_tools"),
    [
        (
            {key: {"latest": "2.0"} for key in ("powershell", "python", "rust", "sqlite")},
            [
                "Error getting latest version for http:cargo-nextest@0.9.152: no latest version found",
                "Could not check 1 tool for updates: http:cargo-nextest@0.9.152",
            ],
            "partial",
            ["powershell", "python", "rust", "sqlite"],
            ["http:cargo-nextest"],
        ),
        (
            {"npm:@scope/compiler": {"latest": "2.0"}, "compiler": {"latest": "3.0"}},
            ["Could not check 2 tools for updates: npm:@scope/compiler@1.0, github:upstream/other@2.0"],
            "partial",
            ["compiler"],
            ["github:upstream/other", "npm:@scope/compiler"],
        ),
        ({}, ["Error getting outdated info for uv@0.13.15: timed out"], "unknown", [], ["uv"]),
        (
            {},
            ["Error getting latest version for npm:@scope/compiler: no latest version found"],
            "unknown",
            [],
            ["npm:@scope/compiler"],
        ),
        (
            {"python": {"latest": "3.15.3"}},
            ["Error getting latest version for http:https://secret@invalid.invalid/@1.0: detail"],
            "partial",
            ["python"],
            [],
        ),
        (
            {},
            ["note: upstream said error getting latest version for python: ignored"],
            "current",
            [],
            [],
        ),
        ({}, ["Error in parallel outdated version check: failed"], "unknown", [], []),
    ],
)
def test_mise_native_diagnostics_do_not_erase_independent_evidence(
    monkeypatch, tmp_path, payload, diagnostics, standing, survivors, failed_tools
):
    from types import SimpleNamespace

    monkeypatch.setattr(module.shutil, "which", lambda _: "/usr/bin/mise")
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps(payload),
            stderr="\n".join(f"\x1b[32mmise\x1b[0m WARN  {msg}" for msg in diagnostics),
        ),
    )
    result = module.check_mise_scopes(str(tmp_path), ["."])
    assert result["state"] == standing
    assert [row["tool"] for row in result["items"]] == survivors
    assert result["scopes"][0].get("issues", []) == [
        {"tool": tool, "reason": "latest_lookup_failed", "observedType": "stderr"}
        for tool in failed_tools
    ]
    assert "secret" not in json.dumps(result)


def test_mise_unrelated_self_update_notice_is_not_backend_failure(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(module.shutil, "which", lambda _: "/usr/bin/mise")
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout="{}",
            stderr="mise WARN mise version 2026.10.14 available",
        ),
    )
    result = module.run_probe(["mise", "outdated", "--json"], cwd="/tmp", timeout=5)
    assert module.normalize_mise(result)["state"] == "current"


def test_arch_accepts_only_native_completion_and_complete_row_grammar():
    cases = [
        (0, "", "unknown"),
        (0, " \n", "unknown"),
        (2, "curl 8.22 -> 8.23\n", "unknown"),
        (0, "curl 8.22 -> 8.23\npartial row\n", "unknown"),
        (0, "prefix curl 8.22 -> 8.23\n", "unknown"),
        (0, "curl 8.22 -> 8.23\n", "updates_available"),
        (2, "", "current"),
        (1, "", "unknown"),
    ]
    for code, output, state in cases:
        assert module.normalize_arch({"returncode": code, "stdout": output})["state"] == state, (code, output)


def test_mise_mixed_evidence_is_preserved_through_scope_aggregation(tmp_path):
    def probe(command, *, cwd, timeout):
        return {
            "returncode": 0,
            "stdout": json.dumps({"node": {"latest": "26.2"}, "python": {}}),
        }

    result = module.check_mise_scopes(str(tmp_path), ["."], probe=probe)
    assert result["state"] == "partial"
    assert result["items"][0]["tool"] == "node"
    assert result["items"][0]["latest"] == "26.2"
    assert result["scopes"][0]["issues"] == [
        {"tool": "python", "reason": "missing_latest", "observedType": "NoneType"}
    ]


def test_mise_evidence_composition_preserves_independent_rows():
    variants = (
        ({"latest": "2.0"}, None, ""),
        ({"current": "26.1", "latest": "26.2"}, None, ""),
        ({"latest": "26.2"}, None, ""),
        ({}, "missing_latest", "NoneType"),
        ({"latest": None}, "null_latest", "NoneType"),
        ({"latest": False}, "invalid_latest_type", "bool"),
        ({"latest": 2}, "invalid_latest_type", "int"),
        ({"latest": 26}, "invalid_latest_type", "int"),
        ({"latest": " "}, "blank_latest", "str"),
        ({"latest": "  "}, "blank_latest", "str"),
        ([], "invalid_entry", "list"),
    )
    for count in range(3):
        for entries in product(variants, repeat=count):
            for names in (("a", "b")[:count], ("b", "a")[:count]):
                pairs = list(zip(names, entries, strict=True))
                payload = {name: info for name, (info, _, _) in pairs}
                items = [
                    {"tool": name, "current": info.get("current", ""), "latest": info["latest"],
                     "requested": "", "bump": ""}
                    for name, (info, reason, _) in pairs if reason is None
                ]
                issues = [
                    {"tool": name, "reason": reason, "observedType": observed_type}
                    for name, (_, reason, observed_type) in pairs if reason is not None
                ]
                state = (("partial" if items else "unknown") if issues
                         else ("updates_available" if items else "current"))
                expected = {"state": state, "items": items}
                if issues:
                    expected.update(reason="mise_incomplete_version_evidence", issues=issues)
                assert module.normalize_mise({"returncode": 0, "stdout": json.dumps(payload)}) == expected


def test_standalone_discovery_requires_installed_and_registry_witnesses():
    import json
    from pathlib import Path

    ok = lambda s: {"returncode": 0, "stdout": s}
    selected = [{"version": "0.6.48", "requested_version": "latest", "active": True, "installed": True}]
    for a, b, expected in [(selected, {}, "current"), ([], {}, "missing"),
                            (selected, None, "unknown"),
                            (selected, {"github:taiki-e/cargo-hack": {"current": "0.6.48", "latest": "0.6.49"}}, "updates_available")]:
        def probe(cmd, **kwargs):
            if cmd[1] == "ls":
                return ok(json.dumps(a))
            assert "outdated" in cmd and "--global" in cmd
            return ok(json.dumps(b)) if b is not None else {**ok("{}"), "latest_lookup_failed": True}
        assert module.check_global_cargo_hack("/tmp", probe)["state"] == expected

    for latest, expected in [("1.0.12", "current"), ("1.0.13", "updates_available"),
                             ("wrong-package", "unknown"), (None, "unknown")]:
        def probe(cmd, **kwargs):
            if cmd[1:3] == ["tool", "dir"]:
                return ok("/fixture/tools\n")
            assert cmd[cmd.index("--python") + 1] == str(Path("/fixture/tools/browser-use/bin/python"))
            if "show" in cmd:
                return ok("Name: browser-use\nVersion: 1.0.12\n")
            assert cmd[1:3] == ["pip", "compile"] and "--no-deps" in cmd
            assert kwargs["input_text"] == "browser-use>=1.0.12\n"
            if latest is None:
                return {"returncode": 1, "stdout": ""}
            name = "foreign" if latest == "wrong-package" else "browser-use"
            return ok(f'[[packages]]\nname="{name}"\nversion="{latest}"\n')
        result = module.check_uv_browser_use("/tmp", probe)
        assert result["state"] == expected
        if expected == "updates_available":
            assert result["items"][0]["current"] == "1.0.12" and result["items"][0]["latest"] == "1.0.13"


def test_collect_includes_two_standalone_checks_without_changing_effects():
    report = module.collect("/tmp", probe=lambda *a, **k: {"state": "missing"}, mise_scopes=[])
    assert {"globalCargoHack", "uvBrowserUse"} <= report["checks"].keys()
    assert report["effects"] == {"packagesUpgraded": 0, "containersRestarted": 0, "deploymentChanged": False}


def test_operator_forced_uv_offline_cannot_certify_latest_from_an_old_cache(monkeypatch):
    monkeypatch.setenv("UV_OFFLINE", "1")
    def no_lookup(*args, **kwargs):
        raise AssertionError("a disabled remote registry is not a latest-version witness")
    assert module.check_uv_browser_use("/tmp", no_lookup)["reason"] == "offline_lookup_disabled"


def test_explicit_mise_offline_gate_is_shared_and_never_certifies_cache(tmp_path, monkeypatch):
    scopes = [".", "data", "web"]
    for scope in scopes[1:]:
        (tmp_path / scope).mkdir()
    monkeypatch.setenv("UV_OFFLINE", "1")
    for value, setting, reason in [
        (" Yes ", {"returncode": 0, "stdout": "true\n"}, "offline_lookup_disabled"),
        ("1", {"returncode": 0, "stdout": "true\n"}, "offline_lookup_disabled"),
        ("invalid", {"returncode": 1, "stdout": ""}, "mise_offline_setting_unavailable"),
        ("0", {"returncode": 0, "stdout": "?"}, "mise_offline_setting_unavailable"),
        ("true", {"state": "unknown", "reason": "probe_timeout", "items": []}, "probe_timeout"),
    ]:
        monkeypatch.setenv("MISE_OFFLINE", value)
        calls = []

        def native(command, *, cwd, timeout):
            if command[0] != "mise":
                return {"state": "missing", "items": []}
            calls.append(command)
            assert command == ["mise", "settings", "get", "offline"]
            return setting

        checks = module.collect(str(tmp_path), probe=native, mise_scopes=scopes)["checks"]
        assert len(calls) == 1
        assert checks["globalCargoHack"]["reason"] == reason
        report = checks["mise"]
        assert report["state"] == "unknown" and report["items"] == []
        assert report["scopesChecked"] == 0
        assert report["scopesTotal"] == report["scopesUncovered"] == len(scopes)
        assert report["scopes"] == [
            {"scope": s, "state": "unknown", "items": [], "reason": reason} for s in scopes
        ]


def test_mise_default_empty_and_false_keep_native_scope_lookup(tmp_path, monkeypatch):
    for value in (None, "", "0", " No "):
        if value is None:
            monkeypatch.delenv("MISE_OFFLINE", raising=False)
        else:
            monkeypatch.setenv("MISE_OFFLINE", value)
        calls = []

        def native(command, *, cwd, timeout):
            calls.append(command)
            return {"returncode": 0, "stdout": "false\n" if command[1] == "settings" else "{}"}

        result = module.check_mise_scopes(str(tmp_path), ["."], native)
        preflight = [["mise", "settings", "get", "offline"]] if value else []
        assert calls == preflight + [["mise", "outdated", "--bump", "--json", "--local"]]
        assert result["scopesChecked"] == 1 and result["scopesUncovered"] == 0
        assert result["state"] == "current"
