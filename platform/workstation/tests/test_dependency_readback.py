import json
import subprocess
import sys
from pathlib import Path

import pytest

from inventory.dependency_readback import project


def test_active_does_not_mean_loaded_or_installed(tmp_path):
    row = {
        "schemaVersion": 1,
        "kind": "ordivon.workstation.executable-path-observation",
        "node": "n",
        "observedAt": "t",
        "pathSha256": "a" * 64,
        "commands": [
            {"name": "lean", "mise": {"resolution": "resolved", "executablePath": "/bin/lean"}}
        ],
        "miseScope": {"cwd": str(tmp_path)},
        "miseInventory": {
            "state": "observed",
            "installedVersions": {"lean": ["1", "2"]},
            "activeVersions": {"lean": ["2"]},
            "providerKeys": {"lean": "github:lean"},
        },
    }

    def probe(v):
        return project("mise", tmp_path, "lean", v, "sample", row)["facts"]

    assert probe("1")["installed"] == "supported"
    assert probe("1")["commandNameResolved"] == "supported"
    assert probe("1")["active"] == "refuted"
    assert probe("2")["active"] == "supported"
    assert probe("2")["loaded"] == "unsupported"
    row["miseInventory"]["activeVersions"]["lean"] = None
    assert probe("2")["active"] == "unknown"
    row["miseInventory"]["activeVersions"]["lean"] = ["3"]
    assert probe("3")["active"] == "conflict"
    row["miseScope"]["cwd"] = "another"
    with pytest.raises(ValueError):
        probe("1")


def test_no_deps_and_scoped_graph(tmp_path):
    row = {
        "version": 1,
        "workspace_root": str(tmp_path),
        "packages": [{"name": "n", "id": "m", "version": "v"}],
        "workspace_members": ["m"],
        "resolve": None,
    }

    def read():
        return project("cargo", tmp_path, "n", "v", "sample", row)["facts"]

    assert read()["workspaceMember"] == "supported"
    assert read()["graphObserved"] == "unsupported"
    row["resolve"] = {"nodes": [{"id": "m"}]}
    assert read()["graphObserved"] == "supported"
    assert read()["closureComplete"] == "unsupported"
    row["version"] = True
    with pytest.raises(ValueError):
        read()


def test_list_is_not_local_materialization(tmp_path):
    rows = [{"path": str(tmp_path), "dependencies": {"@a/b": {"version": "1", "path": "/wrong"}}}]

    def probe(name="@a/b"):
        return project("pnpm", tmp_path, name, "1", "sample", rows)

    missing = probe()
    assert missing["facts"]["packageListed"] == "supported"
    assert missing["facts"]["manifestMatches"] == "refuted"
    path = tmp_path / "node_modules/@a/b/package.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"name": "@a/b", "version": "1"}))
    present = probe()
    assert present["facts"]["manifestMatches"] == "supported"
    assert present["binding"]["sample"] != missing["binding"]["sample"]
    assert present["facts"]["consumerPassed"] == "unsupported"
    path.write_text('{"name":"@a/b","version":"2","version":"1"}')
    with pytest.raises(ValueError):
        probe()
    with pytest.raises(ValueError):
        probe("../escape")


def test_lock_dist_info_and_sync_are_distinct(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]")
    (tmp_path / "uv.lock").write_text('version=1\n[[package]]\nname="test-lib"\nversion="1"')
    env = tmp_path / "env"

    def probe():
        return project("uv", tmp_path, "test-lib", "1", "sample", environment=env)["facts"]

    assert probe()["lockEntry"] == "supported"
    assert probe()["envSynchronized"] == "refuted"
    assert not env.exists()
    path = env / "Lib/site-packages/test_lib-1.dist-info/METADATA"
    path.parent.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text("home = /test")
    path.write_text("Name: test-lib\nVersion: 1\n")
    assert probe()["distributionMatches"] == "supported"
    assert probe()["envSynchronized"] == "unknown"
    assert probe()["lockCurrent"] == "unsupported"
    path.write_text("Name: test-lib\nVersion: 2\n")
    assert probe()["distributionMatches"] == "refuted"


def wheel_fixture(root, *, payload=b"one", pure=True, extra=None):
    from zipfile import ZipFile, ZipInfo

    info = "test_lib-1.dist-info/"
    members = {
        "test_lib/__init__.py": payload,
        info + "METADATA": b"Name: test-lib\nVersion: 1\n",
        info + "WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: "
        + (b"true" if pure else b"false")
        + b"\n",
        info + "entry_points.txt": b"[console_scripts]\nexample=test_lib:run\n",
        info + "RECORD": b"regenerated",
    }
    (root / "pyproject.toml").write_text("[project]")
    (root / "uv.lock").write_text('version=1\n[[package]]\nname="test-lib"\nversion="1"')
    wheel = root / "test_lib-1-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        for name, data in (members | (extra or {})).items():
            # Preserve raw member names even when the writer runs on Windows.
            entry = ZipInfo()
            entry.filename = name
            archive.writestr(entry, data)
    return wheel, members


def test_uv_version_is_not_installed_wheel_content(tmp_path):
    env = tmp_path / "env"
    wheel, members = wheel_fixture(tmp_path)

    def probe():
        return project("uv", tmp_path, "test-lib", "1", "capture", environment=env, wheel=wheel)

    def matches():
        return probe()["facts"]["wheelRootMatches"]

    assert matches() == "unknown"
    assert not env.exists()
    site = env / "Lib/site-packages"
    site.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text("home=.")
    for name, data in members.items():
        path = site / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
    (site / "test_lib-1.dist-info/RECORD").write_text("generated by installer")
    ready = probe()
    assert ready["facts"]["wheelRootMatches"] == "supported"
    assert ready["facts"]["consumerPassed"] == "unsupported"
    assert ready["facts"]["envSynchronized"] == "unknown"
    assert ready["values"]["wheel"]["memberCount"] == 4
    payload = site / "test_lib/__init__.py"
    payload.write_bytes(b"two")
    changed = probe()
    assert changed["facts"]["distributionMatches"] == "supported"
    assert changed["facts"]["wheelRootMatches"] == "refuted"
    assert changed["values"]["wheel"]["changed"] == ["test_lib/__init__.py"]
    assert changed["binding"]["sample"] != ready["binding"]["sample"]
    payload.write_bytes(b"three")
    assert probe()["binding"]["sample"] != changed["binding"]["sample"]
    payload.unlink()
    assert matches() == "refuted"
    assert probe()["values"]["wheel"]["missing"] == ["test_lib/__init__.py"]
    payload.write_bytes(b"two")
    wheel_fixture(tmp_path, payload=b"two")
    assert matches() == "supported"
    assert probe()["binding"]["source"] != ready["binding"]["source"]
    (site / "test_lib-1.dist-info/entry_points.txt").write_bytes(b"other")
    assert matches() == "refuted"
    other = site / "test_lib-2.dist-info/METADATA"
    other.parent.mkdir()
    other.write_bytes(b"Name: test-lib\nVersion: 2\n")
    assert matches() == "conflict"
    wheel_fixture(tmp_path, pure=False)
    assert matches() == "unsupported"
    wheel_fixture(tmp_path, extra={"test_lib-1.data/scripts/generated": b"script"})
    assert matches() == "unsupported"


@pytest.mark.parametrize(
    "path",
    ["../other", "/absolute", "C:/host", "test_lib\\outside", "./ambiguous", "test_lib//part"],
)
def test_uv_wheel_ambiguous_paths_rejected(tmp_path, path):
    wheel, _ = wheel_fixture(tmp_path, extra={path: b"other"})
    with pytest.raises(ValueError):
        project("uv", tmp_path, "test-lib", "1", "t", environment=tmp_path / "env", wheel=wheel)


def test_uv_wheel_identity_and_cli(tmp_path):
    env = tmp_path / "env"
    wheel, _ = wheel_fixture(tmp_path)
    with pytest.raises(ValueError):
        project("uv", tmp_path, "test-lib", "2", "t", environment=env, wheel=wheel)
    with pytest.raises(ValueError):
        project("cargo", tmp_path, "test-lib", "1", "t", receipt={}, wheel=wheel)
    cli = Path(__file__).resolve().parents[1] / "inventory/dependency_readback.py"
    cmd = [
        sys.executable,
        "-I",
        "-B",
        str(cli),
        "uv",
        "test-lib",
        "1",
        "--environment",
        str(env),
        "--root",
        str(tmp_path),
        "--capture",
        "t",
        "--wheel",
        str(wheel),
    ]
    expected = project("uv", tmp_path, "test-lib", "1", "t", environment=env, wheel=wheel)
    assert json.loads(subprocess.check_output(cmd)) == expected
    wheel.write_bytes(b"invalid")
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode == 2
    assert json.loads(result.stdout) == {"error": "INVALID_INVENTORY_READBACK"}


def test_uv_metadata_evidence_product(tmp_path):
    """Exhaust the single-site fixture over absent, damaged and conflicting records."""
    from itertools import product

    wheel, members = wheel_fixture(tmp_path)
    env = tmp_path / "env"
    site = env / "Lib/site-packages"
    site.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text("home=.")
    subject = "test_lib-1.dist-info/METADATA"
    paths = [site / subject, site / "test_lib-2.dist-info/METADATA"]
    for name, data in members.items():
        path = site / name
        path.parent.mkdir(exist_ok=True)
        if path != paths[0]:
            path.write_bytes(data)
    states = {
        "missing": None,
        "incomplete": b"Name: test-lib\n",
        "defective": members[subject] + b"bad\nVersion: 2\n",
        "one": members[subject],
        "two": b"Name: test-lib\nVersion: 2\n",
        "duplicate": members[subject] + b"Version: 2\n",
        "other": b"Name: other\nVersion: 1\n",
    }
    samples = set()
    for pair in product(states, repeat=2):
        for key, path in zip(pair, paths, strict=True):
            path.parent.mkdir(exist_ok=True)
            if states[key] is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(states[key])
        row = project("uv", tmp_path, "test-lib", "1", "s", environment=env, wheel=wheel)
        facts = row["facts"]
        # At most one decisive installed version, and no contradictory or incomplete record.
        present = [x for x in pair if x != "missing"]
        versions = [x for x in pair if x in {"one", "two"}]
        expected = "unknown"
        if set(pair) & {"duplicate", "other"} or len(versions) > 1:
            expected = "conflict"
        elif len(versions) == 1 and not set(pair) & {"incomplete", "defective"}:
            expected = "supported" if "one" in versions else "refuted"
        assert facts["distributionMatches"] == expected, pair
        assert facts["metadataPresent"] == ("supported" if present else "refuted")
        # A stale empty dist-info directory cannot hide missing wheel bytes.
        assert facts["wheelRootMatches"] == (
            "refuted" if expected == "supported" and pair[0] == "missing" else expected
        )
        assert facts["lockEntry"] == "supported" and facts["envSynchronized"] == "unknown"
        assert facts["consumerPassed"] == "unsupported"
        samples.add(row["binding"]["sample"])
    assert len(samples) == len(states) ** 2


def test_uv_metadata_separates_unknown_missing_and_duplicate(tmp_path):
    env = tmp_path / "env"
    wheel, _ = wheel_fixture(tmp_path)

    def read():
        return project("uv", tmp_path, "test-lib", "1", "s", environment=env, wheel=wheel)

    assert read()["facts"]["metadataPresent"] == "unknown"
    env.mkdir()
    (env / "pyvenv.cfg").write_text("home=.")
    assert read()["facts"]["metadataPresent"] == "unknown"
    site = env / "Lib/site-packages"
    site.mkdir(parents=True)
    absent = read()
    assert absent["facts"]["metadataPresent"] == "refuted"
    assert absent["facts"]["distributionMatches"] == "unknown"
    other = site / "other-1.dist-info/METADATA"
    other.parent.mkdir()
    other.write_text("not even a header")
    assert read() == absent
    path = site / "test_lib-1.dist-info/METADATA"
    path.parent.write_text("not a directory")
    assert read()["facts"]["metadataPresent"] == "unknown"
    assert read()["facts"]["lockEntry"] == "supported"
    assert read()["values"]["metadata"]["records"][0]["issue"] == "not_directory"
    path.parent.unlink()
    path.parent.mkdir()
    assert read()["values"]["metadata"]["records"][0]["issue"] == "missing"
    path.mkdir()
    assert read()["facts"]["metadataPresent"] == "unknown"
    assert read()["values"]["metadata"]["records"][0]["issue"] == "not_regular"
    path.rmdir()
    path.write_text("Name: test-lib\nName: other\nVersion: 1\n\nprivate-body")
    result = read()
    assert result["facts"]["distributionMatches"] == "conflict"
    record = result["values"]["metadata"]["records"][0]
    assert record["path"] == "Lib/site-packages/test_lib-1.dist-info/METADATA"
    assert record["issue"] == "duplicate_name"
    assert "private-body" not in json.dumps(result)
    (env / "lib/python3.15/site-packages").mkdir(parents=True)
    ambiguous = read()
    assert ambiguous["facts"]["metadataPresent"] == "unknown"
    assert len(ambiguous["values"]["metadata"]["sites"]) == 2


def run_reader(root, manager, *inputs, data=b"", code=0):
    cli = Path(__file__).resolve().parents[1] / "inventory/dependency_readback.py"
    result = subprocess.run(
        [sys.executable, "-I", "-B", cli, manager, "n", "v", "--capture", "s", *inputs],
        cwd=root,
        input=data,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == code, result.stderr
    return json.loads(result.stdout)


def test_stdin_ignores_stale_dash_file_and_rejects_duplicate_fields(tmp_path):
    row = {
        "version": 1,
        "workspace_root": str(tmp_path.resolve()),
        "packages": [{"id": "m", "name": "n", "version": "v"}],
        "workspace_members": ["m"],
        "resolve": None,
    }
    stale = dict(row, workspace_members=[])
    (tmp_path / "-").write_text(json.dumps(stale), encoding="utf-8")
    raw = json.dumps(row).encode()
    for arg, expected in (("-", row), ("./-", stale)):
        assert run_reader(tmp_path, "cargo", "--receipt", arg, data=raw) == project(
            "cargo", tmp_path, "n", "v", "s", expected
        )
    error = {"error": "INVALID_INVENTORY_READBACK"}
    for extra in (("--capture", "s"), ("--root", ".", "--root", ".")):
        assert run_reader(tmp_path, "cargo", "--receipt", "-", *extra, data=raw, code=2) == error
    for value in (b"NaN", b"1e999", rb'"\ud800"'):
        data = b'{"ignored":' + value + b"," + raw[1:]
        (tmp_path / "bad.json").write_bytes(data)
        for name in ("-", "bad.json"):
            assert run_reader(tmp_path, "cargo", "--receipt", name, data=data, code=2) == error
    for data in (b"", b"\xff", b'{"version":2,' + raw[1:]):
        assert run_reader(tmp_path, "cargo", "--receipt", "-", data=data, code=2) == {
            "error": "INVALID_INVENTORY_READBACK"
        }


@pytest.mark.parametrize("manager", ["uv", "mise", "cargo", "pnpm"])
def test_manager_input_contract_precedes_reading_any_snapshot(tmp_path, manager):
    receipt = ("--receipt", "-")
    env = ("--environment", "missing")
    wheel = ("--wheel", "missing")
    required, wrong = (env, receipt) if manager == "uv" else (receipt, env)
    for args in ((), wrong, receipt + env, required * 2, receipt + wheel, required + wheel * 2):
        assert run_reader(tmp_path, manager, *args, code=2) == {
            "error": "INVALID_INVENTORY_READBACK",
            "reason": "invalid_manager_inputs",
            "manager": manager,
            "required": [required[0]],
            "optional": ["--wheel"] if manager == "uv" else [],
        }
