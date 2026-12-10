from __future__ import annotations

import asyncio
import importlib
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
    (release / "mcp-surface.json").write_text(
        '{"packageVersion":"0.10.2","contractDigest":"digest","tools":["host.status"]}'
    )
    monkeypatch.setattr(module, "host_tree", lambda repo, commit: "tree")
    monkeypatch.setattr(module, "snapshot", lambda: {"release": "a" * 40, "generation": 1})
    monkeypatch.setattr(module, "local_contract", AsyncMock(return_value={
        "version": "0.10.2", "digest": "digest", "toolCount": 1, "schema": 17,
    }))
    monkeypatch.setattr(module, "protected_denial", lambda: True)
    return module


def test_current_and_drift_are_distinct(observer, monkeypatch, tmp_path):
    assert asyncio.run(observer.observe(tmp_path, "b" * 40))["status"] == "SOURCE_CURRENT"
    monkeypatch.setattr(observer, "host_tree", lambda repo, commit: commit)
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
