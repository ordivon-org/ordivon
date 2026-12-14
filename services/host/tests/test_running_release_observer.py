from __future__ import annotations

import asyncio
import importlib
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"


@pytest.fixture
def observer(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(PACKAGING))
    module = importlib.import_module("observe_running_release")
    monkeypatch.setattr(module, "PREFIX", tmp_path)
    release = tmp_path / "releases" / ("a" * 40)
    release.mkdir(parents=True)
    launcher = release / ".venv/bin/ordivon-host-v2-mcp"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    (release / "mcp-surface.json").write_text(
        '{"packageVersion":"0.10.2","contractDigest":"digest","tools":["host.status"]}'
    )
    monkeypatch.setattr(module, "host_trees", lambda repo, *commits: dict.fromkeys(commits, "tree"))
    monkeypatch.setattr(module, "snapshot", lambda: {"release": "a" * 40, "generation": 1})
    monkeypatch.setattr(module, "local_contract", AsyncMock(return_value={
        "version": "0.10.2", "digest": "digest", "toolCount": 1, "schema": 17,
    }))
    monkeypatch.setattr(module, "protected_denial", lambda: True)
    return module


def test_current_and_drift_are_distinct(observer, monkeypatch, tmp_path):
    assert asyncio.run(observer.observe(tmp_path, "b" * 40))["status"] == "SOURCE_CURRENT"
    monkeypatch.setattr(observer, "host_trees", lambda repo, *commits: {c: c for c in commits})
    assert asyncio.run(observer.observe(tmp_path, "b" * 40))["status"] == "SOURCE_DRIFT"


@pytest.mark.parametrize("fault", ["generation", "missing", "denial", "contract"])
def test_unobservable_or_changed_generation_is_not_current(observer, monkeypatch, tmp_path, fault):
    if fault == "generation":
        states = iter([{"release": "a" * 40, "generation": 1},
                       {"release": "a" * 40, "generation": 2}])
        monkeypatch.setattr(observer, "snapshot", lambda: next(states))
    elif fault == "missing":
        def missing():
            raise OSError("process vanished")
        monkeypatch.setattr(observer, "snapshot", missing)
    elif fault == "denial":
        monkeypatch.setattr(observer, "protected_denial", lambda: False)
    else:
        monkeypatch.setattr(observer, "local_contract", AsyncMock(return_value={
            "version": "0.10.2", "digest": "different", "toolCount": 1, "schema": 17,
        }))
    assert asyncio.run(observer.observe(tmp_path, "b" * 40))["status"] == "UNKNOWN"


@pytest.mark.parametrize(("pointer", "writer", "reader", "denied", "expected"), [
    ("b", "b", "b", True, "PREPARE_OR_ACTIVATE"),
    ("a", "b", "b", True, "RESTART_READER"),
    ("a", "b", "a", False, "OBSERVE_ONLY"),
    ("a", "b", "a", True, "RESTART_WRITER"),
    ("a", "a", "a", True, "NOOP"),
    ("a", "a", "b", True, "OBSERVE_ONLY"),
    ("b", "a", "b", True, "OBSERVE_ONLY"),
    ("a", "c", "a", True, "OBSERVE_ONLY"),
])
def test_partial_release_next_effect(observer, monkeypatch, tmp_path, pointer, writer, reader, denied, expected):
    physical = {
        "release": pointer * 40,
        "generations": [{"release": writer * 40}, {"release": reader * 40}],
    }
    monkeypatch.setattr(observer, "physical_snapshot", lambda: physical)
    monkeypatch.setattr(observer, "protected_denial", lambda: denied)
    monkeypatch.setattr(observer, "observe", AsyncMock(return_value={"status": "SOURCE_CURRENT"}))
    result = asyncio.run(observer.next_effect(tmp_path, "a" * 40, "b" * 40))
    assert result["nextEffect"] == expected
    assert result.get("authorization", "NOT_EVALUATED") == "NOT_EVALUATED"


def test_partial_release_generation_change_prevents_effect(observer, monkeypatch, tmp_path):
    first = {"release": "a" * 40, "generations": [{"release": "b" * 40}, {"release": "a" * 40}]}
    second = {**first, "bootId": "new"}
    states = iter((first, second))
    monkeypatch.setattr(observer, "physical_snapshot", lambda: next(states))
    result = asyncio.run(observer.next_effect(tmp_path, "a" * 40, "b" * 40))
    assert result["status"] == "UNKNOWN"
    assert result["nextEffect"] == "OBSERVE_ONLY"


def test_resume_refuses_wrong_artifact_and_noop_is_effect_free(observer, monkeypatch, tmp_path):
    (tmp_path / ".release-install.lock").touch()
    monkeypatch.setattr(observer, "next_effect", AsyncMock(return_value={
        "status": "OBSERVED", "nextEffect": "NOOP", "physical": {},
    }))
    artifact = {"release": "a" * 40, "recordedFileDigest": "record"}
    monkeypatch.setattr(observer, "installed_record_observation", lambda uv: artifact)
    monkeypatch.setattr(observer, "verify_source", lambda *args: None)
    def no_command(*args):
        raise AssertionError("unexpected native effect")
    monkeypatch.setattr(observer, "command", no_command)
    args = (tmp_path, "a" * 40, "b" * 40, "tree")
    wrong = asyncio.run(observer.resume_activated(*args, "wrong", tmp_path))
    assert wrong["status"] == "UNKNOWN"
    correct = asyncio.run(observer.resume_activated(
        *args, observer.artifact_observation_digest(artifact), tmp_path,
    ))
    assert correct["execution"] == "NOOP"



def test_unrecorded_environment_digest_detects_extra_bytes_and_links(observer, tmp_path):
    root = tmp_path / "environment"
    root.mkdir()
    (root / "recorded").write_bytes(b"covered elsewhere")
    before = observer.unrecorded_environment(root, {"recorded"})
    extra = root / "extra"
    extra.write_bytes(b"first")
    added = observer.unrecorded_environment(root, {"recorded"})
    assert added["entryCount"] == before["entryCount"] + 1
    assert added["digest"] != before["digest"]
    extra.write_bytes(b"second")
    changed = observer.unrecorded_environment(root, {"recorded"})
    assert changed["digest"] != added["digest"]
    extra.unlink()
    assert observer.unrecorded_environment(root, {"recorded"}) == before
    (root / "link").symlink_to("recorded")
    linked = observer.unrecorded_environment(root, {"recorded"})
    assert linked["digest"] != before["digest"]
    (root / "link").unlink()
    (root / "link").symlink_to("missing")
    assert observer.unrecorded_environment(root, {"recorded"})["digest"] != linked["digest"]


def test_bound_request_cannot_advance_to_another_effect(observer, monkeypatch, tmp_path):
    (tmp_path / ".release-install.lock").touch()
    desired, previous, tree = "a" * 40, "b" * 40, "c" * 40
    artifact = {"release": desired, "recordedFileDigest": "record"}
    digest = observer.artifact_observation_digest(artifact)
    monkeypatch.setattr(observer, "host_tree", lambda *args: tree)
    monkeypatch.setattr(observer, "next_effect", AsyncMock(return_value={
        "status": "OBSERVED", "nextEffect": "RESTART_WRITER", "physical": {},
    }))
    monkeypatch.setattr(observer, "installed_record_observation", lambda uv: artifact)
    monkeypatch.setattr(observer, "verify_source", lambda *args: None)
    def no_command(*args):
        pytest.fail("unadmitted effect attempted")
    monkeypatch.setattr(observer, "command", no_command)
    reader_key = observer.effect_request_id(desired, previous, tree, digest, "RESTART_READER")
    writer_key = observer.effect_request_id(desired, previous, tree, digest, "RESTART_WRITER")
    assert reader_key != writer_key
    for effect, key in (("RESTART_READER", reader_key), ("RESTART_WRITER", reader_key),
                        ("NOOP", None)):
        result = asyncio.run(observer.resume_activated(
            tmp_path, desired, previous, tree, digest, tmp_path,
            expected_effect=effect, request_id=key,
        ))
        assert result["execution"] == "EFFECT_NOT_ADMITTED"


@pytest.mark.parametrize("mode", [0o644, 0o700])
def test_bound_effect_rejects_nonexecutable_service_launcher(observer, monkeypatch, tmp_path, mode):
    (tmp_path / ".release-install.lock").touch()
    desired, previous, tree = "a" * 40, "b" * 40, "c" * 40
    launcher = tmp_path / "releases" / desired / ".venv/bin/ordivon-host-v2-mcp"
    before = launcher.read_bytes()
    launcher.chmod(mode)
    assert launcher.read_bytes() == before
    artifact = {"release": desired, "recordedFileDigest": "record"}
    digest = observer.artifact_observation_digest(artifact)
    monkeypatch.setattr(observer, "host_tree", lambda *args: tree)
    monkeypatch.setattr(observer, "next_effect", AsyncMock(return_value={
        "status": "OBSERVED", "nextEffect": "RESTART_READER", "physical": {},
    }))
    monkeypatch.setattr(observer, "installed_record_observation", lambda uv: artifact)
    monkeypatch.setattr(observer, "verify_source", lambda *args: None)

    def no_command(*args):
        pytest.fail("native dispatch attempted despite unusable launcher")

    monkeypatch.setattr(observer, "command", no_command)
    key = observer.effect_request_id(desired, previous, tree, digest, "RESTART_READER")
    result = asyncio.run(observer.resume_activated(
        tmp_path, desired, previous, tree, digest, tmp_path,
        expected_effect="RESTART_READER", request_id=key,
    ))
    assert result["status"] == "UNKNOWN"
    assert result["nextEffect"] == "OBSERVE_ONLY"
    assert result["submittedEffect"] is None


def test_native_batch_host_tree_matches_git_and_rejects_invalid_objects(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(PACKAGING))
    module = importlib.import_module("observe_running_release")
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q", "--object-format=sha1")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    host = repo / "services/host"
    host.mkdir(parents=True)
    (host / "input").write_text("original")
    git("add", ".")
    git("commit", "-qm", "source")
    a = git("rev-parse", "HEAD")
    (repo / "unrelated").write_text("other")
    git("add", ".")
    git("commit", "-qm", "unrelated")
    b = git("rev-parse", "HEAD")
    (host / "input").write_text("changed")
    git("add", ".")
    git("commit", "-qm", "host change")
    c = git("rev-parse", "HEAD")
    git("tag", "-a", "annotated", "-m", "tag", a)
    tag = git("rev-parse", "annotated")
    blob = git("rev-parse", f"{a}:services/host/input")
    expected = {x: git("rev-parse", f"{x}:services/host") for x in (a, b, c)}
    assert expected[a] == expected[b] != expected[c]

    original = subprocess.run
    calls = []

    def count(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", count)
    assert module.host_trees(repo, a, b, a, c) == expected
    assert len(calls) == 1
    for bad in ("HEAD", "0" * 40, tag, blob):
        with pytest.raises((ValueError, subprocess.SubprocessError)):
            module.host_trees(repo, a, bad)
    git("rm", "-qr", "services")
    git("commit", "-qm", "remove host")
    missing = git("rev-parse", "HEAD")
    with pytest.raises(ValueError):
        module.host_trees(repo, a, missing)
