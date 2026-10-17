#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CURRENT = ROOT / "CURRENT.json"


def package_digest(root: Path) -> str:
    h = hashlib.sha256()
    files = [
        path
        for path in root.rglob("*")
        if path.is_file()
        and "__pycache__" not in path.parts
        and path.suffix != ".pyc"
    ]
    for path in sorted(files):
        rel = path.relative_to(root).as_posix().encode()
        h.update(rel + b"\0" + hashlib.sha256(path.read_bytes()).digest() + b"\n")
    return "sha256:" + h.hexdigest()


def resolve(
    runtime_available: bool,
    current_valid: bool,
    prior_state_available: bool,
    research_status: str = "NORMAL",
) -> dict[str, str]:
    return {
        "protocolStatus": "VERIFIED"
        if runtime_available and current_valid
        else "FALLBACK",
        "stateStatus": "VERIFIED" if prior_state_available else "UNAVAILABLE",
        "stateMode": "STATEFUL" if prior_state_available else "SNAPSHOT",
        "researchStatus": research_status,
    }


def verify_current() -> dict[str, str]:
    doc = json.loads(CURRENT.read_text(encoding="utf-8"))
    assert doc["kind"] == "ordivon.daily-world-model-brief-current"
    assert doc["status"] == "ACTIVE"
    assert doc["packageSourceOwnerActorRef"].startswith("agent:")
    assert "@rev" in doc["packageSourceWorkRef"]
    assert doc["selectionBasisRef"].startswith("git:")
    assert "@rev" in doc["historicalDecisionContextRef"]
    assert doc["priorStatePolicy"] == "SNAPSHOT_UNLESS_VERIFIED_PRIOR_STATE_OWNER"
    assert (
        doc["persistencePolicy"]
        == "OPTIONAL_ONLY_WITH_VERIFIED_CURRENT_EXTERNAL_NEWS_OWNER"
    )

    package = ROOT / doc["packageRoot"]
    entrypoint = ROOT / doc["entrypoint"]
    assert package.is_dir(), f"missing current package: {package}"
    assert entrypoint.is_file(), f"missing current entrypoint: {entrypoint}"

    actual = package_digest(package)
    assert actual == doc["packageDigest"], f"package digest mismatch: {actual}"
    return {
        "standing": "PASS_DAILY_BRIEF_CURRENT_RESOLUTION",
        "currentVersion": doc["currentVersion"],
        "entrypoint": doc["entrypoint"],
        "packageDigest": actual,
        "packageSourceOwnerActorRef": doc["packageSourceOwnerActorRef"],
        "selectionBasisRef": doc["selectionBasisRef"],
        "priorStatePolicy": doc["priorStatePolicy"],
        "persistencePolicy": doc["persistencePolicy"],
    }


def self_test() -> dict[str, object]:
    cases = {
        "runtime_current_prior": resolve(True, True, True),
        "runtime_current_no_prior": resolve(True, True, False),
        "runtime_missing_current": resolve(True, False, False),
        "runtime_unavailable": resolve(False, False, False),
    }
    assert cases["runtime_current_prior"]["stateMode"] == "STATEFUL"
    assert cases["runtime_current_no_prior"]["stateMode"] == "SNAPSHOT"
    assert cases["runtime_missing_current"]["protocolStatus"] == "FALLBACK"
    assert cases["runtime_missing_current"]["stateMode"] == "SNAPSHOT"
    assert cases["runtime_unavailable"]["protocolStatus"] == "FALLBACK"
    assert cases["runtime_unavailable"]["stateMode"] == "SNAPSHOT"
    return {"standing": "PASS_DAILY_BRIEF_BOOTSTRAP_CASES", "cases": cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    result = {"current": verify_current()}
    if args.self_test:
        result["bootstrap"] = self_test()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
