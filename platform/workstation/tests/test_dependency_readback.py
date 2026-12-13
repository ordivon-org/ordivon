import json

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
