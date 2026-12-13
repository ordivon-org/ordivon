"""The caller can compare an explanation with an independently recomputed report."""

import copy
import json
import subprocess
import sys

import pytest
from verification_fixtures import _two_gate_manifest

MODULE = "ordivon_composition.verification_obligation_r1"
TARGET = "gate:candidate-contract"
OTHER = "gate:unrelated-property"


def invoke(*args):
    return subprocess.run(
        [sys.executable, "-m", MODULE, "impact-manifests", *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def cuts(tmp_path):
    before = _two_gate_manifest()
    after = copy.deepcopy(before)
    after["gateRequirements"][0]["guarantee"] += " changed"
    old, new, expected = (tmp_path / name for name in ("old.json", "new.json", "expected.json"))
    old.write_text(json.dumps(before), encoding="utf-8")
    new.write_text(json.dumps(after), encoding="utf-8")
    return old, new, expected


@pytest.mark.parametrize("compact", [False, True])
def test_independent_result_match_preserves_existing_projection(cuts, compact):
    old, new, expected = cuts
    opts = ["--gate", TARGET] + (["--actions-only"] if compact else [])
    first = invoke(old, new, *opts)
    assert first.returncode == 0, first.stderr
    report = json.loads(first.stdout)
    # Formatting and object-key order are not evidence changes.
    expected.write_text(json.dumps(report, ensure_ascii=False, indent=4), encoding="utf-8")
    observed = invoke(old, new, *opts, "--expect-result", expected)
    assert observed.returncode == 0, observed.stderr
    assert observed.stdout == first.stdout
    assert report["proofReuseAdmissible"] is False
    assert report["goalNavigation"]["executionAuthorityGranted"] is False


@pytest.mark.parametrize(
    "fault",
    [
        "owner_label",
        "digest",
        "missing_evidence",
        "wrong_goal",
        "wrong_view",
        "changed_input",
        "duplicate_key",
    ],
)
def test_mismatched_readback_is_not_a_success(cuts, fault):
    old, new, expected = cuts
    opts = ["--gate", TARGET]
    first = invoke(old, new, *opts)
    assert first.returncode == 0, first.stderr
    report = json.loads(first.stdout)
    if fault == "owner_label":
        next(iter(report["goalNavigation"]["gateWitnesses"].values()))["verifierOwnerId"] = (
            "different-owner"
        )
    elif fault == "digest":
        report["currentObligationSetDigest"] = "sha256:" + "0" * 64
    elif fault == "missing_evidence":
        report["goalNavigation"]["changeEvidence"].clear()
    elif fault == "wrong_goal":
        opts = ["--gate", OTHER]
    elif fault == "wrong_view":
        opts.append("--actions-only")
    elif fault == "changed_input":
        manifest = json.loads(new.read_text(encoding="utf-8"))
        manifest["gateRequirements"][0]["guarantee"] += " revised again"
        new.write_text(json.dumps(manifest), encoding="utf-8")
    raw = json.dumps(report)
    if fault == "duplicate_key":
        raw = '{"kind":"ambiguous",' + raw[1:]
    expected.write_text(raw, encoding="utf-8")
    observed = invoke(old, new, *opts, "--expect-result", expected)
    assert observed.returncode != 0
    assert not observed.stdout
    assert (
        "manifest impact result differs" if fault != "duplicate_key" else "duplicate JSON key"
    ) in observed.stderr


def test_readback_binds_immutable_git_commit_even_for_same_content(cuts, tmp_path):
    old, new, expected = cuts
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=Composition test",
                "-c",
                "user.email=composition@example.invalid",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            text=True,
        ).strip()

    git("init", "-q")
    manifest = repo / "manifest.json"
    manifest.write_bytes(old.read_bytes())
    git("add", "manifest.json")
    git("commit", "-qm", "first source")
    previous = git("rev-parse", "HEAD")
    manifest.write_bytes(new.read_bytes())
    git("add", "manifest.json")
    git("commit", "-qm", "second source")
    current = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "same bytes different source cut")
    alias = git("rev-parse", "HEAD")
    assert alias != current
    assert git("rev-parse", f"{alias}:manifest.json") == git(
        "rev-parse", f"{current}:manifest.json"
    )
    base = [
        "manifest.json",
        "manifest.json",
        "--gate",
        TARGET,
        "--actions-only",
        "--git-repo",
        repo,
        "--previous-sourcecut",
        previous,
        "--current-sourcecut",
    ]
    first = invoke(*base, current)
    assert first.returncode == 0, first.stderr
    expected.write_text(first.stdout, encoding="utf-8")
    # A mutable worktree edit cannot replace the exact committed input.
    manifest.write_text("not a manifest", encoding="utf-8")
    same = invoke(*base, current, "--expect-result", expected)
    assert same.returncode == 0, same.stderr
    assert same.stdout == first.stdout
    mismatch = invoke(*base, alias, "--expect-result", expected)
    assert mismatch.returncode != 0
    assert not mismatch.stdout
    assert "manifest impact result differs" in mismatch.stderr


def test_readback_does_not_confuse_boolean_and_numeric_values(cuts):
    old, new, expected = cuts
    first = invoke(old, new, "--gate", TARGET, "--actions-only")
    assert first.returncode == 0, first.stderr
    report = json.loads(first.stdout)
    assert report["proofReuseAdmissible"] is False
    report["proofReuseAdmissible"] = 0
    expected.write_text(json.dumps(report), encoding="utf-8")
    observed = invoke(old, new, "--gate", TARGET, "--actions-only", "--expect-result", expected)
    assert observed.returncode != 0
    assert not observed.stdout
    assert "manifest impact result differs" in observed.stderr
