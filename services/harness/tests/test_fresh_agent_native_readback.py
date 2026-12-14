from __future__ import annotations

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest


EVAL = Path(__file__).with_name("native_readback_baseline.py")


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
    proc = probe("--task", task, "--mise", str(absent), "--studio-python", str(absent))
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
    task = {
        "name": api["REVIEWED_DATA_TASK"],
        "aliases": [api["DATA_ALIAS"]],
        "source": str(api["ROOT"] / api["DATA_MANIFEST"]),
    }
    assert api["data_route"]([task]) == api["REVIEWED_DATA_TASK"]
    with pytest.raises(api["ProbeFailure"]):
        api["data_route"]([task, task])
    with pytest.raises(api["ProbeFailure"]):
        api["data_route"]([{**task, "name": "another-owner"}])
    with pytest.raises(api["ProbeFailure"]):
        api["data_route"]([{**task, "source": str(EVAL)}])


def test_public_media_surface_is_identical_when_prose_is_erased() -> None:
    api = runpy.run_path(str(EVAL))
    surface = EVAL.parents[3] / api["MEDIA_SURFACE"]
    raw = subprocess.check_output([sys.executable, "-I", "-B", str(surface)])
    catalog = json.loads(raw)
    erased = {
        **catalog,
        "tools": [
            {k: v for k, v in tool.items() if k != "description"} for tool in catalog["tools"]
        ],
    }
    first = api["media_route"](catalog, "prose")
    second = api["media_route"](catalog, "erased")
    assert second == api["media_route"](erased)
    assert first == second
    assert first == "studio_production_context"

    conflicting = {
        **erased,
        "tools": [
            *erased["tools"],
            {
                **next(tool for tool in erased["tools"] if tool["name"] == first),
                "name": "unreviewed_writes",
            },
        ],
    }
    with pytest.raises(api["ProbeFailure"]):
        api["media_route"](conflicting)


def test_production_observation_requires_whole_key_and_exact_checkout(tmp_path: Path) -> None:
    api = runpy.run_path(str(EVAL))
    raw = bytes.fromhex("89504e470d0a1a0a") + b"fixture"
    identity = {"digest": api["digest"](raw), "sizeBytes": len(raw), "mediaType": "image/png"}
    selected = tmp_path / api["MEDIA"]
    row = {
        "outputId": "archive-archipelago-png",
        "outputCarrier": "render/archive-archipelago-001.png",
        "sourceSelection": "declared-local-output-carrier",
        "expectedBlobDigest": identity["digest"],
        "relation": "MATCHES_DECLARED_DIGEST",
        "selectedPath": str(selected),
        "observedBlob": identity,
    }
    result = {
        "kind": "ordivon.studio.production-context",
        "schemaVersion": 1,
        "production": {"id": "archive-archipelago-001"},
        "outputByteIdentity": {"publicationAuthorization": "not-evaluated", "observations": [row]},
    }
    assert api["media_observation"](result, selected) == identity
    for override in (
        {"outputId": "another-output"},
        {"outputCarrier": "render/stale.png"},
        {"selectedPath": str(tmp_path / "old-checkout" / api["MEDIA"])},
        {"expectedBlobDigest": "sha256:" + "a" * 64},
        {"relation": "MISMATCHES_DECLARED_DIGEST"},
    ):
        result["outputByteIdentity"]["observations"] = [{**row, **override}]
        with pytest.raises(api["ProbeFailure"]):
            api["media_observation"](result, selected)
    result["outputByteIdentity"]["observations"] = [row, row]
    with pytest.raises(api["ProbeFailure"]):
        api["media_observation"](result, selected)


@pytest.mark.parametrize("arm", ["prose", "erased"])
def test_native_producers_share_closed_discovery_without_shell_bodies(arm: str) -> None:
    api = runpy.run_path(str(EVAL))
    observed = []
    record = {
        "name": "native-reader",
        "description": "real help",
        "inputSchema": {"type": "object"},
        "aliases": ["readback"],
        "run": ["not a discovery authority"],
        "execution": {"authorityGranted": True},
    }

    def inspect(candidate: dict) -> bool:
        observed.append(candidate)
        return candidate["aliases"] == ["readback"]

    selected = api["advertised_read_route"](
        [record], arm=arm, matches=inspect, reviewed_name="native-reader", failure_reason="missing"
    )
    assert selected == "native-reader"
    assert (observed[0].get("description") == "real help") is (arm == "prose")
    assert set(observed[0]) == {"name", "inputSchema", "aliases"} | (
        {"description"} if arm == "prose" else set()
    )
    with pytest.raises(api["ProbeFailure"]):
        api["advertised_read_route"](
            [{**record, "name": "other-capability"}],
            arm=arm,
            matches=inspect,
            reviewed_name="native-reader",
            failure_reason="missing",
        )
