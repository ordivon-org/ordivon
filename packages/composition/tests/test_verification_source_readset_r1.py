from __future__ import annotations

from itertools import product

import pytest

from ordivon_composition.cognitive_circuit_r1 import CircuitContractError, canonical_digest
from ordivon_composition.verification_obligation_r1 import (
    select_source_readset_impacts,
)


def _source_readset_fixture(*, complete_second: bool = False):
    # Owner-neutral fixture: this unit test exercises the generic Composition
    # bridge. Real Runtime paths/readsets are produced and tested by Runtime.
    scope = "git:repo:" + ("1" * 64)
    current = "a" * 40
    first = scope + ":path:owner/a.py"
    second = scope + ":path:owner/b.py"
    delta = {
        "kind": "ordivon.git-source-membership-delta",
        "truthRole": "exact-git-source-delta-no-proof-acceptance",
        "queryPrefix": "owner/",
        "sourceScopeRef": scope,
        "sourceCuts": {"previous": "b" * 40, "current": current},
        "authorityRefs": [first, second],
        "changedRefs": [first],
        "gitSourceQueryComplete": True,
        "proofReuseAdmissible": False,
    }
    evidence = {
        "kind": "ordivon.source-readset-evidence",
        "truthRole": "test-owner-source-readsets-not-proof-or-consumer-authority",
        "sourceCut": current,
        "scopePrefix": "owner/",
        "items": [
            {
                "id": "proof:test:a",
                "sourcePaths": ["owner/a.py"],
                "dependenciesComplete": False,
            },
            {
                "id": "proof:test:b",
                "sourcePaths": ["owner/b.py"],
                "dependenciesComplete": complete_second,
            },
        ],
        "dependencyQualification": "TEST_OWNER_DECLARED_NOT_CLOSED",
        "proofReuseAdmissible": False,
    }
    return delta, evidence


def test_source_readset_impact_follows_three_valued_product_law():
    # Exhaust every independent changed/completeness bit for the two consumers.
    for complete_a, complete_b, changed_a, changed_b in product((False, True), repeat=4):
        delta, evidence = _source_readset_fixture(complete_second=complete_b)
        evidence["items"][0]["dependenciesComplete"] = complete_a
        changed = (changed_a, changed_b)
        complete = (complete_a, complete_b)
        delta["changedRefs"] = [
            ref for ref, flag in zip(delta["authorityRefs"], changed, strict=True) if flag
        ]
        result = select_source_readset_impacts(
            git_source_delta=delta, source_readset_evidence=evidence
        )
        expected = {
            item["id"]: "RECHECK_REQUIRED" if dirty else "REUSE_CANDIDATE" if closed else "UNKNOWN"
            for item, dirty, closed in zip(evidence["items"], changed, complete, strict=True)
        }
        assert {
            row["id"]: row["standing"] for row in result["selection"]["standingByObligation"]
        } == expected
        assert result["selection"]["unindexedChangeRefs"] == []
        assert (
            result["proofReuseAdmissible"] is result["selection"]["proofReuseAdmissible"] is False
        )


def test_source_readset_namespace_membership_is_explicit_and_selective():
    """A new namespace member invalidates a glob consumer, not an unrelated file consumer."""
    delta, evidence = _source_readset_fixture(complete_second=True)
    member = delta["sourceScopeRef"] + ":members:owner/"
    newcomer = delta["sourceScopeRef"] + ":path:owner/new.py"
    delta["membershipRef"] = member
    delta["authorityRefs"].extend([member, newcomer])
    delta["changedRefs"] += [member, newcomer]
    evidence["items"].append(
        {
            "id": "proof:test:namespace-enumerator",
            "sourcePaths": ["owner/b.py"],
            "dependenciesComplete": True,
            "dependsOnScopeMembership": True,
        }
    )
    result = select_source_readset_impacts(git_source_delta=delta, source_readset_evidence=evidence)
    statuses = {row["id"]: row["standing"] for row in result["selection"]["standingByObligation"]}
    assert statuses == {
        "proof:test:a": "RECHECK_REQUIRED",  # independently changed file
        "proof:test:b": "REUSE_CANDIDATE",  # only unchanged explicit input
        "proof:test:namespace-enumerator": "RECHECK_REQUIRED",  # new member
    }
    assert result["selection"]["unindexedChangeRefs"] == []
    assert result["proofReuseAdmissible"] is False


@pytest.mark.parametrize(
    "scope_name", ["source", "source space", "source%20space", "源", "source-\udcff", "source-%FF"]
)
def test_native_git_membership_add_and_delete_recheck_only_enumerator(
    tmp_path, monkeypatch, scope_name
):
    """Actual Git objects: newly appearing/disappearing members are dependencies."""
    import json
    import subprocess
    import sys
    from pathlib import Path

    source_repo = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(source_repo))
    from tools.repo.source_history_legos import source_membership_delta

    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Ordivon graph-test")
    git("config", "user.email", "source-graph@example.invalid")
    scope = tmp_path / scope_name
    prefix = scope_name + "/"
    scope.mkdir()
    (scope / "existing.txt").write_text("unchanged\n", encoding="utf-8")
    git("add", "--", scope_name)
    git("commit", "-qm", "before")
    first = git("rev-parse", "HEAD")

    def select(old, new):
        delta = source_membership_delta(tmp_path, old, new, prefix)
        proof = {
            "kind": "ordivon.source-readset-evidence",
            "sourceCut": new,
            "scopePrefix": prefix,
            "dependencyQualification": "TASK_LOCAL_GIT_EXAMPLE_ONLY",
            "proofReuseAdmissible": False,
            "items": [
                {
                    "id": "proof:consumer:namespace",
                    "sourcePaths": [prefix + "existing.txt"],
                    "dependsOnScopeMembership": True,
                    "dependenciesComplete": True,
                },
                {
                    "id": "proof:consumer:single-file",
                    "sourcePaths": [prefix + "existing.txt"],
                    "dependenciesComplete": True,
                },
            ],
        }
        from urllib.parse import quote_from_bytes

        expected = (
            delta["sourceScopeRef"]
            + ":members:"
            + quote_from_bytes(prefix.encode("utf-8", "surrogateescape"), safe="/")
        )
        assert delta["membershipRef"] == expected
        selected = select_source_readset_impacts(
            git_source_delta=delta, source_readset_evidence=proof
        )
        assert selected["proofReuseAdmissible"] is False
        assert selected["proofAcceptanceEstablished"] is False
        if expected != delta["sourceScopeRef"] + ":members:" + prefix:
            # Even if the caller adds the forged spelling to authorityRefs,
            # the bridge must use the producer's exact encoded query identity.
            forged = {**delta, "membershipRef": delta["sourceScopeRef"] + ":members:" + prefix}
            forged["authorityRefs"] = [*delta["authorityRefs"], forged["membershipRef"]]
            with pytest.raises(CircuitContractError, match="exact native Git scope reference"):
                select_source_readset_impacts(
                    git_source_delta=forged, source_readset_evidence=proof
                )
        # Exercise the supported CLI too: requalification of real native Git
        # evidence must preserve the exact encoded scope.
        delta_file = tmp_path / "delta.json"
        proof_file = tmp_path / "readsets.json"
        delta_file.write_text(json.dumps(delta), encoding="utf-8")
        proof_file.write_text(json.dumps(proof), encoding="utf-8")
        cli = subprocess.run(
            [
                sys.executable,
                "-m",
                "ordivon_composition.verification_obligation_r1",
                "impact-readsets",
                str(delta_file),
                str(proof_file),
                "--repo",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert cli.returncode == 0, cli.stderr
        assert json.loads(cli.stdout) == selected
        graph_file = tmp_path / "graph.json"
        graph_file.write_text(
            json.dumps(
                [
                    {
                        "id": "proof:consumer:namespace",
                        "dependsOn": [expected],
                        "dependenciesComplete": True,
                    }
                ]
            ),
            encoding="utf-8",
        )
        generic = subprocess.run(
            [
                sys.executable,
                "-m",
                "ordivon_composition.verification_obligation_r1",
                "select-impact",
                str(delta_file),
                str(graph_file),
                "--repo",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert generic.returncode == 0, generic.stderr
        assert json.loads(generic.stdout)["standingByObligation"] == [
            {"id": "proof:consumer:namespace", "standing": "RECHECK_REQUIRED"}
        ]
        return delta, {
            row["id"]: row["standing"] for row in selected["selection"]["standingByObligation"]
        }

    (scope / "new.txt").write_text("added\n", encoding="utf-8")
    git("add", "--", scope_name)
    git("commit", "-qm", "add member")
    second = git("rev-parse", "HEAD")
    delta, statuses = select(first, second)
    assert delta["addedPaths"] == [prefix + "new.txt"]
    assert delta["membershipChanged"] is True
    assert statuses == {
        "proof:consumer:namespace": "RECHECK_REQUIRED",
        "proof:consumer:single-file": "REUSE_CANDIDATE",
    }

    (scope / "new.txt").unlink()
    git("add", "-u")
    git("commit", "-qm", "remove member")
    third = git("rev-parse", "HEAD")
    delta, statuses = select(second, third)
    assert delta["removedPaths"] == [prefix + "new.txt"]
    assert delta["membershipChanged"] is True
    assert statuses == {
        "proof:consumer:namespace": "RECHECK_REQUIRED",
        "proof:consumer:single-file": "REUSE_CANDIDATE",
    }


def test_git_byte_scope_digest_preserves_legacy_scalar_and_exact_byte_identity():
    import hashlib
    import json
    from urllib.parse import quote_from_bytes

    from ordivon_composition.json_evidence import _git_scope_projection_digest

    # Every single high byte is represented losslessly, not by replacement
    # characters or the display spelling of a percent escape.
    digests = set()
    identities = set()
    for raw in [bytes([i]) for i in range(128, 256)] + [
        b"%FF",
        b"\\udcff",
        "é".encode(),
        "e\u0301".encode(),
        "源".encode(),
    ]:
        path = (b"source-" + raw + b"/").decode("utf-8", "surrogateescape")
        assert path.encode("utf-8", "surrogateescape") == b"source-" + raw + b"/"
        body = {"queryPrefix": path, "ordinary": "中文"}
        # Independent fixed JSON skeleton; escape the path using the standard
        # JSON scalar encoder only, then encode the separately known field.
        path_json = json.dumps(path, ensure_ascii=False)
        expected = (
            b'{"ordinary":"'
            + "中文".encode()
            + b'","queryPrefix":'
            + path_json.encode("utf-8", "backslashreplace")
            + b"}"
        )
        digest = _git_scope_projection_digest(body)
        assert digest == "sha256:" + hashlib.sha256(expected).hexdigest()
        if not any(0xDC80 <= ord(c) <= 0xDCFF for c in path):
            assert digest == canonical_digest(body)
        digests.add(digest)
        identities.add(quote_from_bytes(path.encode("utf-8", "surrogateescape"), safe="/"))
    assert len(digests) == len(identities) == 133

    with pytest.raises(CircuitContractError, match="non-Unicode scalar"):
        canonical_digest({"queryPrefix": "source-\udcff/"})
    for bad in ({"ordinary": "\udcff"}, {"nested": {"queryPrefix": "\udcff"}}):
        with pytest.raises(CircuitContractError, match="invalid Unicode scalar"):
            _git_scope_projection_digest({"queryPrefix": "source-\udcff/", **bad})
    with pytest.raises(CircuitContractError, match="non-JSON representation"):
        _git_scope_projection_digest({"queryPrefix": "source-\udcff/", "ordinary": (1, 2)})
    for malformed in ("\ud800", "\udc00"):
        with pytest.raises(CircuitContractError, match="invalid Unicode scalar"):
            _git_scope_projection_digest({"queryPrefix": malformed})
    with pytest.raises(CircuitContractError, match="noncanonical Git byte path"):
        _git_scope_projection_digest({"queryPrefix": "\udcc3\udca9/"})
    cycle = []
    cycle.append(cycle)
    with pytest.raises(CircuitContractError):
        _git_scope_projection_digest({"queryPrefix": "source-\udcff/", "ordinary": cycle})


def test_source_readset_byte_scope_rejects_noncanonical_alias_and_malformed_path():
    delta, evidence = _source_readset_fixture()
    for invalid in ("\ud800", "\udc00", "\udcc3\udca9"):
        mutated_delta = {**delta, "queryPrefix": invalid + "/"}
        mutated_evidence = {**evidence, "scopePrefix": invalid + "/"}
        with pytest.raises(CircuitContractError, match="Unicode scalar|noncanonical Git byte path"):
            select_source_readset_impacts(
                git_source_delta=mutated_delta, source_readset_evidence=mutated_evidence
            )
    evidence["items"][0]["sourcePaths"] = ["owner/\ud800.py"]
    with pytest.raises(CircuitContractError, match="invalid Unicode scalar"):
        select_source_readset_impacts(git_source_delta=delta, source_readset_evidence=evidence)


def test_source_readset_namespace_membership_rejects_malformed_claim():
    delta, evidence = _source_readset_fixture(complete_second=True)
    member = delta["sourceScopeRef"] + ":members:owner/"
    delta["membershipRef"] = member
    delta["authorityRefs"].append(member)
    evidence["items"][0]["dependsOnScopeMembership"] = True
    good = select_source_readset_impacts(git_source_delta=delta, source_readset_evidence=evidence)
    assert good["selection"]["standingByObligation"]
    for invalid in ("true", 1, None, [], {}):
        evidence["items"][0]["dependsOnScopeMembership"] = invalid
        with pytest.raises(CircuitContractError):
            select_source_readset_impacts(git_source_delta=delta, source_readset_evidence=evidence)
    evidence["items"][0]["dependsOnScopeMembership"] = True
    delta["membershipRef"] = member + "incorrect"
    with pytest.raises(CircuitContractError):
        select_source_readset_impacts(git_source_delta=delta, source_readset_evidence=evidence)


@pytest.mark.parametrize("mutation", ["sourcecut", "scope", "missing-path", "duplicate-path"])
def test_source_readset_impact_fails_closed_on_unqualified_bridge(mutation):
    delta, evidence = _source_readset_fixture()
    if mutation == "sourcecut":
        evidence["sourceCut"] = "c" * 40
    elif mutation == "scope":
        evidence["scopePrefix"] = "other/"
    elif mutation == "missing-path":
        evidence["items"][0]["sourcePaths"] = ["owner/missing.py"]
    else:
        evidence["items"][0]["sourcePaths"] = [
            "owner/a.py",
            "owner/a.py",
        ]
    with pytest.raises(CircuitContractError):
        select_source_readset_impacts(
            git_source_delta=delta,
            source_readset_evidence=evidence,
        )


@pytest.mark.parametrize(
    "bad_path", [{"unexpected": "object"}, ["nested", "array"], "owner/\ud800.py"]
)
def test_source_readset_impact_rejects_invalid_paths(bad_path):
    delta, evidence = _source_readset_fixture()
    evidence["items"][0]["sourcePaths"] = [bad_path]
    with pytest.raises(CircuitContractError):
        select_source_readset_impacts(
            git_source_delta=delta,
            source_readset_evidence=evidence,
        )


@pytest.mark.parametrize("field", ["authorityRefs", "changedRefs"])
def test_source_readset_impact_rejects_unhashable_git_ref_members(field):
    delta, evidence = _source_readset_fixture()
    delta[field] = [{"unexpected": "object"}]
    with pytest.raises(CircuitContractError):
        select_source_readset_impacts(
            git_source_delta=delta,
            source_readset_evidence=evidence,
        )


def test_source_readset_existing_cli_requalifies_git_and_preserves_unknown_boundary(tmp_path):
    """Real Git delta + owner readset evidence uses existing Composition CLI."""
    import json
    import subprocess
    import sys
    from pathlib import Path

    subject = tmp_path / "source-readset-cli"
    subject.mkdir()
    source_repo = Path(__file__).resolve().parents[3]

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(subject), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Ordivon Test")
    git("config", "user.email", "readset@example.invalid")
    (subject / "a").mkdir()
    (subject / "a/source.txt").write_text("before\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "before")
    previous = git("rev-parse", "HEAD")
    (subject / "a/source.txt").write_text("after\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "after")
    current = git("rev-parse", "HEAD")

    delta_output = subprocess.check_output(
        [
            sys.executable,
            str(source_repo / "tools/repo/source_history_legos.py"),
            "--repo",
            str(subject),
            "--left",
            previous,
            "--right",
            current,
            "--impact-prefix",
            "a/",
        ],
        text=True,
    )
    delta_file = tmp_path / "delta.json"
    evidence_file = tmp_path / "readsets.json"
    delta_file.write_text(delta_output, encoding="utf-8")
    evidence_file.write_text(
        json.dumps(
            {
                "kind": "ordivon.source-readset-evidence",
                "truthRole": "test-owner-positive-source-readsets",
                "sourceCut": current,
                "scopePrefix": "a/",
                "items": [
                    {
                        "id": "proof:test:changed",
                        "sourcePaths": ["a/source.txt"],
                        "dependenciesComplete": False,
                    }
                ],
                "dependencyQualification": "TEST_OWNER_DECLARED_NOT_CLOSED",
                "proofReuseAdmissible": False,
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ordivon_composition.verification_obligation_r1",
            "impact-readsets",
            str(delta_file),
            str(evidence_file),
            "--repo",
            str(subject),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["kind"] == "ordivon.task-local-source-readset-impact"
    assert result["sourceCut"] == current
    assert result["proofReuseAdmissible"] is False
    assert result["selection"]["proofReuseAdmissible"] is False
    assert result["selection"]["standingByObligation"] == [
        {
            "id": "proof:test:changed",
            "standing": "RECHECK_REQUIRED",
        }
    ]

    # Same valid Git delta cannot launder readsets from another SourceCut.
    forged = json.loads(evidence_file.read_text(encoding="utf-8"))
    forged["sourceCut"] = previous
    evidence_file.write_text(json.dumps(forged), encoding="utf-8")
    denied = subprocess.run(
        [
            sys.executable,
            "-m",
            "ordivon_composition.verification_obligation_r1",
            "impact-readsets",
            str(delta_file),
            str(evidence_file),
            "--repo",
            str(subject),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert denied.returncode != 0
    assert "exact current Git scope" in denied.stderr
    assert "Traceback" not in denied.stderr

    # A caller can supply arbitrary JSON Unicode, including ill-formed
    # surrogate code points that cannot denote a Git filename's
    # surrogateescape-decoded bytes. This must stay inside the typed CLI
    # rejection boundary, not surface a Python Unicode traceback.
    for malformed in ("a/\ud800.txt", "a/\udc00.txt"):
        malformed_evidence = dict(forged)
        malformed_evidence["sourceCut"] = current
        malformed_evidence["items"] = [
            {
                "id": "proof:test:invalid-unicode",
                "sourcePaths": [malformed],
                "dependenciesComplete": True,
            },
        ]
        evidence_file.write_text(
            json.dumps(malformed_evidence, ensure_ascii=True), encoding="utf-8"
        )
        unqualified = subprocess.run(
            [
                sys.executable,
                "-m",
                "ordivon_composition.verification_obligation_r1",
                "impact-readsets",
                str(delta_file),
                str(evidence_file),
                "--repo",
                str(subject),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert unqualified.returncode != 0
        assert "invalid Unicode scalar in JSON evidence" in unqualified.stderr
        assert "Traceback" not in unqualified.stderr

    # Valid Git filenames are arbitrary byte strings (except NUL and '/').
    # Repo can produce a correct %FF Git-ref from a 0xFF filename, so the
    # Composition input boundary must accept its precise surrogateescape
    # sourcePaths value while still rejecting arbitrary JSON surrogates.
    import os

    exact_path = b"a/" + bytes([0xFF]) + b".bin"
    raw_name = os.fsencode(subject) + b"/" + exact_path
    descriptor = os.open(raw_name, os.O_CREAT | os.O_WRONLY, 0o644)
    os.write(descriptor, b"valid Git byte pathname\\n")
    os.close(descriptor)
    git("add", ".")
    git("commit", "-qm", "raw byte Git filename")
    byte_cut = git("rev-parse", "HEAD")
    source = subprocess.check_output(
        [
            sys.executable,
            str(source_repo / "tools/repo/source_history_legos.py"),
            "--repo",
            str(subject),
            "--left",
            current,
            "--right",
            byte_cut,
            "--impact-prefix",
            "a/",
        ],
        text=True,
    )
    byte_delta = json.loads(source)
    assert byte_delta["gitSourceQueryComplete"] is True
    assert any("%FF" in ref for ref in byte_delta["changedRefs"])
    delta_file.write_text(source, encoding="utf-8")
    evidence_file.write_text(
        json.dumps(
            {
                "kind": "ordivon.source-readset-evidence",
                "truthRole": "test-owner-positive-source-readsets",
                "sourceCut": byte_cut,
                "scopePrefix": "a/",
                "items": [
                    {
                        "id": "proof:test:git-byte-path",
                        "sourcePaths": [os.fsdecode(exact_path)],
                        "dependenciesComplete": False,
                    }
                ],
                "dependencyQualification": "TEST_OWNER_DECLARED_NOT_CLOSED",
                "proofReuseAdmissible": False,
            },
            ensure_ascii=True,
        ),
        encoding="utf-8",
    )
    byte_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ordivon_composition.verification_obligation_r1",
            "impact-readsets",
            str(delta_file),
            str(evidence_file),
            "--repo",
            str(subject),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert byte_proc.returncode == 0, byte_proc.stderr
    byte_selection = json.loads(byte_proc.stdout)
    assert byte_selection["selection"]["standingByObligation"] == [
        {"id": "proof:test:git-byte-path", "standing": "RECHECK_REQUIRED"}
    ]
    assert byte_selection["proofReuseAdmissible"] is False
