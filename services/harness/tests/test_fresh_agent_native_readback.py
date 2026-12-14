from __future__ import annotations

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest


EVAL = Path(__file__).resolve().parents[1] / "evals/fresh_agent_ab/native_readback.py"


def probe(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-B", str(EVAL), *args],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def test_plan_preserves_a_foreign_platform_and_hides_tool_ids() -> None:
    proc = probe("--plan")
    assert proc.returncode == 0, proc.stderr
    record = json.loads(proc.stdout)
    assert record["modelRuns"] == 0
    assert record["planned"] == 8
    assert record["completed"] == 0
    assert {r["platform"] for r in record["rows"]} == {"linux", "windows"}
    assert {r["arm"] for r in record["rows"]} == {"prose", "erased"}
    assert {r["status"] for r in record["rows"]} == {"NOT_RUN"}
    assert {r["task"] for r in record["rows"]} == {"digest-classifier", "media-blob"}
    assert not any(
        leaked in proc.stdout for leaked in ("ordivon-studio", "verify:digest", "sha256:2f0a")
    )


@pytest.mark.parametrize("task", ["digest-classifier", "media-blob"])
def test_missing_dependency_is_not_a_pass_or_a_dropped_row(task: str) -> None:
    absent = EVAL.with_name("no-native-probe-executable")
    proc = probe("--task", task, "--mise", str(absent), "--studio", str(absent))
    assert proc.returncode == 0, proc.stderr
    record = json.loads(proc.stdout)
    assert record["planned"] == 4
    assert record["completed"] == 0
    assert {r["status"] for r in record["rows"]} == {"UNAVAILABLE", "NOT_RUN"}


def test_oracles_reject_equal_count_replacement_and_wrong_media_digest() -> None:
    api = runpy.run_path(str(EVAL))
    fail = api["ProbeFailure"]
    sha = "sha256:" + "a" * 64
    observations = [
        (None, None, "UNKNOWN"),
        (None, "", "UNKNOWN"),
        ("", None, "UNKNOWN"),
        ("", "", "VERIFIED"),
        ("", "x", "FALSIFIED"),
    ]
    value = {
        "kind": "ordivon.interface-readback",
        "schemaVersion": 1,
        "effects": ["read"],
        "facts": {"digestQuotientAgreement": "supported"},
        "binding": {
            "context": "linux:x86_64:cpython:3.15.1",
            "owner": "data",
            "operation": "digest-source-refinement",
            "sample": sha,
            "source": sha,
        },
        "values": {
            "cases": [dict(declared=d, observed=o, lean=v, python=v) for d, o, v in observations],
            "expectedCount": 5,
            "matchedCount": 5,
        },
    }
    assert api["data_oracle"](value, "linux")["physicalBytesVerified"] is False
    with pytest.raises(fail):
        api["data_oracle"](value, "windows")
    value["values"]["cases"][0] = value["values"]["cases"][1]
    with pytest.raises(fail):
        api["data_oracle"](value, "linux")

    raw = bytes.fromhex("89504e470d0a1a0a") + b"fixture"
    identity = {
        "digest": api["digest"](raw),
        "sizeBytes": len(raw),
        "mediaType": "image/png",
    }
    assert api["media_oracle"](identity, raw) == identity
    with pytest.raises(fail):
        api["media_oracle"]({**identity, "digest": sha}, raw)


def test_discovery_does_not_repair_missing_structured_binding() -> None:
    api = runpy.run_path(str(EVAL))
    task = {"name": api["REVIEWED_DATA_TASK"], "aliases": [api["DATA_ALIAS"]]}
    assert api["data_route"]([task]) == api["REVIEWED_DATA_TASK"]
    with pytest.raises(api["ProbeFailure"]):
        api["data_route"]([task, task])
    with pytest.raises(api["ProbeFailure"]):
        api["data_route"]([{**task, "name": "another-owner"}])
    help_text = "    hash    hash one immutable media Blob"
    assert api["media_route"](help_text, "prose") == "hash"
    with pytest.raises(api["ProbeFailure"]) as error:
        api["media_route"](help_text, "erased")
    assert error.value.reason == "TYPED_MEDIA_READ_CONTRACT_NOT_EXPOSED"
