"""Qualify a focused Nextest run from native inventory and JUnit evidence.

Not a test runner. Nextest owns selection, scheduling and execution.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
import uuid
import xml.etree.ElementTree as ET


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def selected_tests(data, *, reference_model=False):
    """Qualify native selection; only the exact extended shard set may be ignored."""
    selected = set()
    ignored = set()
    # Nextest counts all listed cases, even ignored or expression-filtered
    # rows. An entire skipped binary contributes an empty testcase map.
    registered = 0
    for binary, suite in data["rust-suites"].items():
        cases = suite["testcases"]
        if not binary or suite["binary-id"] != binary:
            raise ValueError("binary identity mismatch")
        if suite["status"] != "listed" and not (suite["status"] == "skipped" and cases == {}):
            raise ValueError("invalid Nextest suite status")
        registered += len(cases)
        for name, case in cases.items():
            match = case["filter-match"]["status"]
            if match == "mismatch":
                continue
            if match != "matches" or case["kind"] != "test" or type(case["ignored"]) is not bool:
                raise ValueError("unsupported selected test metadata")
            identity = (binary, name)
            selected.add(identity)
            if case["ignored"]:
                ignored.add(identity)
    if type(data["test-count"]) is not int or registered != data["test-count"]:
        raise ValueError("Nextest test-count mismatch")
    if reference_model:
        prefix = (
            "runtime::tests::registry_reference_model_properties::"
            "request_identity_and_terminal_winner_match_reference_model_shard_"
        )
        expected = {("ordivon-runtime-core", f"{prefix}{index}") for index in range(8)}
        if selected != expected or ignored != expected:
            raise ValueError("extended reference-model requires all eight exact ignored shard identities")
    elif ignored:
        raise ValueError(f"{len(ignored)} selected ignored tests; use the explicit physical-test lane")
    return selected


def qualified_report(expected, root):
    # The pinned Nextest profile emits unversioned JUnit, no retries.
    if not expected or root.tag != "testsuites" or "version" in root.attrib:
        raise ValueError("empty selection or unsupported JUnit root")
    executed = {}
    for suite in root:
        binary = suite.get("name")
        if suite.tag != "testsuite" or not binary or binary in executed or not len(suite):
            raise ValueError("invalid or duplicate JUnit binary suite")
        check_counts(suite, len(suite))
        for case in suite:
            if case.tag != "testcase" or case.get("classname") != binary:
                raise ValueError("inconsistent JUnit test identity")
            if any(child.tag not in {"system-out", "system-err"} for child in case):
                raise ValueError("non-PASS test evidence")
        executed[binary] = sorted(case.attrib["name"] for case in suite)
    observed = Counter((binary, name) for binary, names in executed.items() for name in names)
    check_counts(root, observed.total())
    if observed != Counter(expected):
        raise ValueError("JUnit test identity or multiplicity mismatch")
    return str(uuid.UUID(root.attrib["uuid"])), executed


def check_counts(element, count):
    if int(element.attrib["tests"]) != count:
        raise ValueError("JUnit test count mismatch")
    if any(int(element.attrib[key]) != 0 for key in ("skipped", "failures", "errors")):
        raise ValueError("JUnit contains non-PASS verdicts")


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def qualify_carrier(path, expected_digest):
    actual = digest(path)
    if actual != expected_digest:
        raise ValueError("native build carrier changed")
    return actual


def native_source_basis(build_args):
    def command(*args):
        return subprocess.check_output(args, text=True).strip()

    if command("git", "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("dirty source cut")
    tools = {}
    for name in ("cargo", "rustc", "cargo-nextest"):
        path = (Path(command("rustup", "which", name)) if name != "cargo-nextest"
                else Path(shutil.which(name)))
        tools[name] = digest(path.resolve())
    return {
        "sourceTree": command("git", "rev-parse", "HEAD^{tree}"),
        "buildArgs": build_args,
        "target": command("rustc", "-vV"),
        "toolDigests": tools,
        "cargoLockSha256": digest(Path("Cargo.lock")),
        "nextestConfigSha256": digest(Path(".config/nextest.toml")),
        # Explicitly bind compiler-affecting environment settings. Target
        # location is a carrier, not a substitute for the source basis.
        "buildEnvironment": {key: hashlib.sha256(value.encode()).hexdigest()
                             for key, value in sorted(os.environ.items())
                             if (key.startswith(("CARGO_", "RUST", "CC_", "CXX_", "CFLAGS", "LDFLAGS"))
                                 or key in {"CC", "CXX", "AR", "LD", "PATH"})
                             and key != "CARGO_TARGET_DIR"},
    }


def archive_receipt(archive, basis):
    return {"basis": basis, "archiveSha256": digest(archive),
            "archiveBytes": archive.stat().st_size}


def qualify_archive_receipt(archive, receipt, basis):
    # An explicit trusted producer's manifest is required by the caller;
    # this is a compatibility check, not authentication or a universal cache.
    if receipt.get("basis") != basis:
        raise ValueError("OCI archive source or build basis mismatch")
    if receipt != archive_receipt(archive, basis):
        raise ValueError("OCI archive bytes or receipt mismatch")


def main():
    try:
        if len(sys.argv) >= 2 and sys.argv[1] == "--source-basis":
            print(json.dumps(native_source_basis(sys.argv[2:]), sort_keys=True))
            return
        if len(sys.argv) >= 4 and sys.argv[1] in {"--archive-receipt", "--qualify-archive-receipt"}:
            action, archive, receipt_path, *build_args = sys.argv[1:]
            archive, receipt_path = Path(archive), Path(receipt_path)
            basis = native_source_basis(build_args)
            if action == "--archive-receipt":
                receipt_path.write_text(json.dumps(archive_receipt(archive, basis), sort_keys=True) + "\n")
            else:
                qualify_archive_receipt(archive, json.loads(receipt_path.read_text(), object_pairs_hook=unique_object), basis)
            return
        if len(sys.argv) == 3 and sys.argv[1] == "--digest":
            print(digest(Path(sys.argv[2])))
            return
        reference_model = len(sys.argv) > 1 and sys.argv[1] == "--reference-model"
        if reference_model:
            del sys.argv[1]
        if len(sys.argv) not in (2, 5):
            raise SystemExit("usage: qualify_focused_evidence.py INVENTORY [JUNIT ARCHIVE ARCHIVE_SHA256]")
        inventory = Path(sys.argv[1]).read_bytes()
        data = json.loads(inventory, object_pairs_hook=unique_object)
        selected = selected_tests(data, reference_model=reference_model)
        if len(sys.argv) == 2:
            print(f"Native selected test identities: {len(selected)}")
            return
        report = Path(sys.argv[2]).read_bytes()
        carrier = Path(sys.argv[3])
        run_id, executed = qualified_report(selected, ET.fromstring(report))
        carrier_digest = qualify_carrier(carrier, sys.argv[4])
        print(json.dumps({
            "standing": "QUALIFIED_FOCUSED_PASS",
            "archiveSha256": carrier_digest,
            "archiveBytes": carrier.stat().st_size,
            "runId": run_id,
            "tests": len(selected),
            "registeredCount": data["test-count"],
            "executedByBinary": executed,
            "buildHostTriple": data["rust-build-meta"]["platforms"]["host"]["platform"]["triple"],
            "inventorySha256": hashlib.sha256(inventory).hexdigest(),
            "junitSha256": hashlib.sha256(report).hexdigest(),
            "miseConfigSha256": digest(Path("mise.toml")),
            "cargoLockSha256": digest(Path("Cargo.lock")),
            "nextestConfigSha256": digest(Path(".config/nextest.toml")),
        }, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError) as exc:
        raise SystemExit(f"Focused evidence rejected: {exc}") from exc


if __name__ == "__main__":
    main()
