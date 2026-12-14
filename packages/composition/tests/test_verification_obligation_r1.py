from __future__ import annotations

import copy

import pytest
from verification_fixtures import _manifest, _statuses

from ordivon_composition.cognitive_circuit_r1 import CircuitContractError
from ordivon_composition.verification_obligation_r1 import (
    compare_gate_source_scopes,
    compile_verification_obligations,
    select_impacted_obligations,
)


def test_gate_source_delta_preserves_independent_parallel_branch() -> None:
    before = _manifest()
    before["stages"].append(
        {
            "id": "stage:parallel",
            "ownerId": "parallel",
            "responsibility": "Independent branch.",
            "dependsOn": [],
            "methodBindings": [],
            "capabilityBindings": [],
            "inputs": [],
            "outputs": ["parallel-output"],
        }
    )
    after = copy.deepcopy(before)
    after["stages"][-1]["responsibility"] = "Independent branch v2."
    before_set = compile_verification_obligations(before)
    after_set = compile_verification_obligations(after)
    # Existing obligationDigest includes the whole manifest, so the old
    # admission receipt still correctly becomes stale.
    assert (
        before_set["obligations"][0]["obligationDigest"]
        != after_set["obligations"][0]["obligationDigest"]
    )
    delta = compare_gate_source_scopes(before, after)
    assert delta["unchangedGateIds"] == ["gate:candidate-contract"]
    assert delta["changedGateIds"] == []
    assert delta["previousManifestDigest"] != delta["currentManifestDigest"]
    assert delta["proofReuseAdmissible"] is False


@pytest.mark.parametrize(
    "mutation", ["gate", "producer", "consumer", "global_assumption", "incoming_edge"]
)
def test_gate_source_delta_detects_every_known_upstream_contract_change(mutation: str) -> None:
    before = _manifest()
    after = copy.deepcopy(before)
    if mutation == "gate":
        after["gateRequirements"][0]["guarantee"] = "Completely different guarantee."
    elif mutation == "producer":
        after["stages"][0]["responsibility"] = "Different producer responsibility."
    elif mutation == "consumer":
        after["stages"][1]["responsibility"] = "Different consumer responsibility."
    elif mutation == "global_assumption":
        after["unresolvedAssumptions"].append("Network is unavailable.")
    elif mutation == "incoming_edge":
        after["edges"][0]["contractRef"] = "contract:candidate-v2"
    delta = compare_gate_source_scopes(before, after)
    assert delta["changedGateIds"] == ["gate:candidate-contract"]
    assert delta["unchangedGateIds"] == []
    assert delta["proofReuseAdmissible"] is False


def test_gate_source_delta_normalizes_independent_order_without_unsafe_acceptance() -> None:
    before = _manifest()
    before["stages"].append(
        {
            "id": "stage:parallel",
            "ownerId": "parallel",
            "responsibility": "Independent.",
            "dependsOn": [],
            "methodBindings": [],
            "capabilityBindings": [],
            "inputs": [],
            "outputs": ["parallel"],
        }
    )
    after = copy.deepcopy(before)
    after["stages"].reverse()
    delta = compare_gate_source_scopes(before, after)
    assert delta["changedGateIds"] == []
    assert delta["unchangedGateIds"] == ["gate:candidate-contract"]
    assert delta["proofReuseAdmissible"] is False


def test_gate_source_delta_rejects_invalid_or_different_circuit() -> None:
    before = _manifest()
    after = copy.deepcopy(before)
    after["circuitId"] = "circuit:different"
    with pytest.raises(CircuitContractError, match="same circuitId"):
        compare_gate_source_scopes(before, after)
    after = copy.deepcopy(before)
    after["edges"][0]["to"]["port"] = "missing"
    with pytest.raises(CircuitContractError, match="target port is not declared"):
        compare_gate_source_scopes(before, after)


def test_gate_source_delta_can_feed_existing_impact_selector_without_verdict() -> None:
    before = _manifest()
    after = copy.deepcopy(before)
    after["gateRequirements"][0]["guarantee"] = "Changed."
    delta = compare_gate_source_scopes(before, after)
    impact = select_impacted_obligations(
        authority_refs=["source:runtime"],
        obligations=[
            {
                "id": "gate:candidate-contract",
                "dependsOn": ["source:runtime"],
                "dependenciesComplete": True,
            }
        ],
        changed_refs=delta["changedGateIds"],
    )
    assert _statuses(impact)["gate:candidate-contract"] == "RECHECK_REQUIRED"
    assert impact["proofReuseAdmissible"] is False


def test_gate_source_delta_detects_new_incoming_proof_requirement() -> None:
    before = _manifest()
    after = copy.deepcopy(before)
    extra = dict(after["gateRequirements"][0])
    extra["id"] = "gate:additional-consumer-premise"
    extra["guarantee"] = "Additional exact bound on the same consumer."
    after["gateRequirements"].append(extra)
    delta = compare_gate_source_scopes(before, after)
    assert delta["addedGateIds"] == ["gate:additional-consumer-premise"]
    assert delta["changedGateIds"] == ["gate:candidate-contract"]
    assert delta["proofReuseAdmissible"] is False


def test_gate_source_delta_retains_independent_local_source_when_parallel_gate_added() -> None:
    before = _manifest()
    before["stages"] += [
        {
            "id": "stage:parallel-producer",
            "ownerId": "another-producer",
            "responsibility": "Unrelated producer.",
            "dependsOn": [],
            "methodBindings": [],
            "capabilityBindings": [],
            "inputs": [],
            "outputs": ["parallel-port"],
        },
        {
            "id": "stage:parallel-consumer",
            "ownerId": "another-consumer",
            "responsibility": "Unrelated consumer.",
            "dependsOn": ["stage:parallel-producer"],
            "methodBindings": [],
            "capabilityBindings": [],
            "inputs": ["parallel-port"],
            "outputs": ["parallel-result"],
        },
    ]
    after = copy.deepcopy(before)
    after["gateRequirements"].append(
        {
            **after["gateRequirements"][0],
            "id": "gate:parallel",
            "producerStageId": "stage:parallel-producer",
            "consumerStageId": "stage:parallel-consumer",
            "guarantee": "Independent parallel guarantee.",
        }
    )
    delta = compare_gate_source_scopes(before, after)
    assert delta["addedGateIds"] == ["gate:parallel"]
    assert delta["unchangedGateIds"] == ["gate:candidate-contract"]
    assert delta["changedGateIds"] == []
    assert delta["proofReuseAdmissible"] is False


def test_phase2_exact_git_impact_cli_rejects_ambiguous_proof_input(tmp_path) -> None:
    """Native Git change -> existing Composition CLI -> exact obligations.

    Invalid caller JSON must fail before a last-key-wins rewrite can cause a
    skipped proof; unchanged independent proofs remain reuse *candidates*.
    """
    import json
    import subprocess
    import sys
    from pathlib import Path

    subject = tmp_path / "source"
    subject.mkdir()
    source_repo = Path(__file__).resolve().parents[3]

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(subject), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Ordivon Test")
    git("config", "user.email", "orchestrator@example.invalid")
    (subject / "a").mkdir()
    (subject / "a/source.txt").write_text("version one\\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "before")
    previous = git("rev-parse", "HEAD")
    (subject / "a/source.txt").write_text("version two\\n", encoding="utf-8")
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
    delta = json.loads(delta_output)
    assert delta["gitSourceQueryComplete"] is True
    assert len(delta["changedRefs"]) == 1
    ref = delta["changedRefs"][0]
    unchanged = next(item for item in delta["authorityRefs"] if item != ref)
    source_delta = tmp_path / "delta.json"
    source_delta.write_text(delta_output, encoding="utf-8")
    obligations = tmp_path / "obligations.json"
    unknown = tmp_path / "unknown.json"
    args = [
        sys.executable,
        "-m",
        "ordivon_composition.verification_obligation_r1",
        "select-impact",
        str(source_delta),
        str(obligations),
        "--repo",
        str(subject),
    ]

    def select(*, unknown_file: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            args + (["--unknown-refs", str(unknown)] if unknown_file else []),
            capture_output=True,
            text=True,
            timeout=30,
        )

    obligations.write_text(
        json.dumps(
            [
                {"id": "proof:changed", "dependsOn": [ref], "dependenciesComplete": True},
                {"id": "proof:independent", "dependsOn": [unchanged], "dependenciesComplete": True},
            ]
        ),
        encoding="utf-8",
    )
    positive = select()
    assert positive.returncode == 0, positive.stderr
    result = json.loads(positive.stdout)
    assert {row["id"]: row["standing"] for row in result["standingByObligation"]} == {
        "proof:changed": "RECHECK_REQUIRED",
        "proof:independent": "REUSE_CANDIDATE",
    }
    assert result["proofReuseAdmissible"] is False

    goals = tmp_path / "alternatives.json"
    goals.write_text(
        json.dumps({"alternatives": [["proof:changed"], ["proof:changed", "proof:independent"]]})
    )
    view = json.loads(
        subprocess.check_output([*args, "--goal-alternatives", str(goals), "--actions-only"])
    )
    assert view["selectionBasisDigest"] == result["basisDigest"]
    assert view["goalNavigation"]["commonActions"] == [
        {"kind": "RECHECK_REQUIRED", "nextAction": "RECHECK_OBLIGATIONS", "refs": ["proof:changed"]}
    ]
    assert not view["proofReuseAdmissible"]
    assert not view["goalNavigation"]["proofAcceptanceEstablished"]

    # Native Git source is immutable, but the producer CLI was previously
    # invoked from mutable checkout bytes without any source qualification.
    # A changed running producer must not claim exact provenance via the same
    # committed source-cut pair.
    owner_tool = source_repo / "tools/repo/source_history_legos.py"
    before_bytes = owner_tool.read_bytes()
    try:
        owner_tool.write_bytes(
            before_bytes + b"\n# deliberately uncommitted owner producer drift\n"
        )
        drift = select()
        assert drift.returncode != 0
        assert "native Git query producer differs from its Git SourceCut" in drift.stderr
        assert "Traceback" not in drift.stderr
    finally:
        owner_tool.write_bytes(before_bytes)

    # Native owner query imports this local Python source for actual path
    # semantics; source identity must bind imported code as well as entrypoint.
    # This finite static-import frontier test forces re-qualification when
    # either native producer adds another local import.
    import ast

    local_producer_dir = source_repo / "tools/repo"
    sibling_modules = {path.stem for path in local_producer_dir.glob("*.py")}
    static_imports = {}
    for entry in (
        "source_history_legos",
        "affected_owners",
        "ci_mise_source_witness",
        "source_content_facets",
        "selector_source_contract",
    ):
        tree = ast.parse((local_producer_dir / (entry + ".py")).read_text())
        used = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in sibling_modules:
                used.add(node.module)
            elif isinstance(node, ast.Import):
                used.update(alias.name for alias in node.names if alias.name in sibling_modules)
        static_imports[entry] = used
    assert static_imports == {
        "source_history_legos": {"affected_owners", "source_content_facets"},
        "source_content_facets": {"affected_owners", "selector_source_contract"},
        "affected_owners": {"selector_source_contract", "ci_mise_source_witness"},
        "ci_mise_source_witness": set(),
        "selector_source_contract": set(),
    }, "native query acquired a local Python import outside qualified readset"

    for imported in (
        "affected_owners.py",
        "ci_mise_source_witness.py",
        "source_content_facets.py",
        "selector_source_contract.py",
    ):
        imported_producer = local_producer_dir / imported
        original_imported = imported_producer.read_bytes()
        try:
            imported_producer.write_bytes(
                original_imported + b"\n# uncommitted direct imported producer drift\n"
            )
            denied = select()
            assert denied.returncode != 0
            assert "native Git query producer differs from its Git SourceCut" in denied.stderr
            assert "Traceback" not in denied.stderr
        finally:
            imported_producer.write_bytes(original_imported)

    for ambiguous in (
        f'[{{"id":"proof:skipped","id":"proof:changed",'
        f'"dependsOn":["{ref}"],"dependenciesComplete":true}}]',
        f'[{{"id":"proof:changed","dependsOn":[],'
        f'"dependsOn":["{ref}"],"dependenciesComplete":true}}]',
        f'[{{"id":"proof:changed","dependsOn":["{ref}"],'
        f'"dependenciesComplete":true,"evidence":{{"a":1,"a":2}}}}]',
    ):
        obligations.write_text(ambiguous, encoding="utf-8")
        denied = select()
        assert denied.returncode != 0
        assert "duplicate JSON key" in denied.stderr
        assert "Traceback" not in denied.stderr

    obligations.write_text(
        json.dumps([{"id": "proof:changed", "dependsOn": [ref], "dependenciesComplete": True}]),
        encoding="utf-8",
    )
    unknown.write_text('["source:unknown", NaN]', encoding="utf-8")
    denied = select(unknown_file=True)
    assert denied.returncode != 0
    assert "invalid JSON constant" in denied.stderr
    assert "Traceback" not in denied.stderr


def test_phase2_git_owner_tree_mode_must_be_regular_before_impact_admission(tmp_path) -> None:
    """An exact Git SYMLINK blob is not an executable native query source.

    Exercise the actual package CLI from a separate source checkout: a 120000
    object can contain the same bytes as a regular worktree Python script.
    Byte equality alone was a false ACCEPT on the existing two-Git-cut seam.
    """
    import json
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    source_repo = Path(__file__).resolve().parents[3]
    subject = tmp_path / "subject"
    subject.mkdir()

    def git(root, *argv):
        return subprocess.check_output(["git", "-C", str(root), *argv], text=True).strip()

    git(subject, "init", "-q")
    git(subject, "config", "user.name", "Contract Test")
    git(subject, "config", "user.email", "contract@invalid.example")
    (subject / "src").mkdir()
    (subject / "src/checked.txt").write_text("before", encoding="utf-8")
    git(subject, "add", ".")
    git(subject, "commit", "-qm", "before")
    previous = git(subject, "rev-parse", "HEAD")
    (subject / "src/checked.txt").write_text("after", encoding="utf-8")
    git(subject, "add", ".")
    git(subject, "commit", "-qm", "after")
    current = git(subject, "rev-parse", "HEAD")
    delta = subprocess.check_output(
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
            "src/",
        ],
        text=True,
    ).strip()
    (subject / "delta.json").write_text(delta, encoding="utf-8")
    changed_ref = json.loads(delta)["changedRefs"][0]
    (subject / "proofs.json").write_text(
        json.dumps(
            [
                {
                    "id": "proof:changed",
                    "dependsOn": [changed_ref],
                    "dependenciesComplete": True,
                }
            ]
        ),
        encoding="utf-8",
    )

    owner = tmp_path / "owner"
    owner.mkdir()
    git(owner, "init", "-q")
    git(owner, "config", "user.name", "Contract Test")
    git(owner, "config", "user.email", "contract@invalid.example")
    shutil.copytree(
        source_repo / "packages/composition/src/ordivon_composition",
        owner / "packages/composition/src/ordivon_composition",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    producer = owner / "tools/repo/source_history_legos.py"
    producer.parent.mkdir(parents=True)
    # The symlink's Git blob bytes themselves form a legitimate Python
    # program once replaced with a regular worktree file.
    executable_text = "print(" + repr(delta) + ")"
    producer.symlink_to(executable_text)
    git(owner, "add", "tools/repo/source_history_legos.py")
    git(owner, "commit", "-qm", "symlink-only producer")
    assert git(owner, "ls-tree", "HEAD", "tools/repo/source_history_legos.py").startswith(
        "120000 blob "
    )
    producer.unlink()
    producer.write_text(executable_text, encoding="utf-8")
    assert not producer.is_symlink()
    assert producer.read_text(encoding="utf-8") == git(
        owner, "show", "HEAD:tools/repo/source_history_legos.py"
    )
    env = dict(os.environ, PYTHONPATH=str(owner / "packages/composition/src"))
    selection = subprocess.run(
        [
            sys.executable,
            "-m",
            "ordivon_composition.verification_obligation_r1",
            "select-impact",
            str(subject / "delta.json"),
            str(subject / "proofs.json"),
            "--repo",
            str(subject),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert selection.returncode != 0
    assert "native Git query producer Git tree mode is not regular" in selection.stderr
    assert "Traceback" not in selection.stderr


def test_native_git_source_delta_selects_cas_without_rechecking_tla(tmp_path, monkeypatch):
    """Real Git and existing Composition selector: red CAS != model-source delta.

    The Git reader owns only SOURCE facts. No acceptance or installed property
    follows from a REUSE_CANDIDATE returned by this task-local selector.
    """
    import subprocess
    from pathlib import Path

    source_repo = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(source_repo))
    from tools.repo.source_history_legos import source_membership_delta

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Ordivon Contract Test")
    git("config", "user.email", "contract@example.invalid")
    source_cut = "6e3b5e7205108662d3a0fa6cae23aa53411fce3c"
    # Consume the existing Runtime owner-facing formal trace manifest,
    # rather than embedding a second set of owner source paths in Composition.
    manifest_path = "services/runtime/formal/RuntimeDispatchR1.trace-r1.json"
    import json

    manifest = json.loads(
        subprocess.check_output(
            ["git", "-C", str(source_repo), "show", f"{source_cut}:{manifest_path}"],
        )
    )
    prefix = Path(manifest_path).parents[1].as_posix() + "/"
    cas = prefix + next(
        item["path"] for item in manifest["contractSeams"] if item["id"] == "Registry.dispatchCAS"
    )
    model = prefix + manifest["formalSpecification"]["modulePath"]
    other = prefix + "formal/README.md"
    for item in [cas, model]:
        output = subprocess.check_output(
            ["git", "-C", str(source_repo), "show", f"{source_cut}:{item}"]
        )
        location = tmp_path / item
        location.parent.mkdir(parents=True, exist_ok=True)
        location.write_bytes(output)
    (tmp_path / other).write_text("Unrelated Runtime documentation.")
    (tmp_path / "README.md").write_text("Outside scoped Git source.")
    git("add", ".")
    git("commit", "-qm", "frozen runtime source")
    baseline = git("rev-parse", "HEAD")

    def inspect(old: str, new: str, *, unknown: list[str] | None = None):
        delta = source_membership_delta(tmp_path, old, new, prefix)
        scoped = delta["sourceScopeRef"]
        claims = [
            {
                "id": "proof:CAS-implementation",
                "dependsOn": [scoped + ":path:" + cas],
                "dependenciesComplete": True,
            },
            {
                "id": "proof:RuntimeDispatch-TLA-model",
                "dependsOn": [scoped + ":path:" + model],
                "dependenciesComplete": True,
            },
            {
                "id": "proof:all-runtime-members",
                "dependsOn": [delta["membershipRef"]],
                "dependenciesComplete": True,
            },
            {
                "id": "proof:unrelated-doc",
                "dependsOn": [scoped + ":path:" + other],
                "dependenciesComplete": True,
            },
        ]
        result = select_impacted_obligations(
            authority_refs=delta["authorityRefs"],
            obligations=claims,
            changed_refs=delta["changedRefs"],
            unknown_refs=unknown,
        )
        return delta, result, {row["id"]: row["standing"] for row in result["standingByObligation"]}

    (tmp_path / "README.md").write_text("Unrelated Git change.")
    git("add", ".")
    git("commit", "-qm", "unrelated change")
    unrelated = git("rev-parse", "HEAD")
    _, baseline_selection, baseline_standing = inspect(baseline, unrelated)
    assert all(v == "REUSE_CANDIDATE" for v in baseline_standing.values())
    assert not baseline_selection["proofReuseAdmissible"]

    path = tmp_path / cas
    rust = path.read_bytes()
    start = rust.index(b"pub(super) fn mark_dispatch_issued(")
    end = rust.index(b"pub(crate) fn dispatch_issued_at_ms", start)
    method = rust[start:end]
    state_guard = (
        b"if attempt.state != AttemptState::Accepted\\n"
        b"            || attempt.row_version != expected_row_version\\n"
        b"            || attempt.bundle_digest.is_none()"
    ).replace(b"\\n", b"\n")
    sql_guard = b"AND state='accepted' AND row_version=?2 AND bundle_digest IS NOT NULL"
    assert method.count(state_guard) == 1 and method.count(sql_guard) == 1
    red = method.replace(state_guard, b"if attempt.bundle_digest.is_none()")
    red = red.replace(sql_guard, b"AND (?2 >= 0) AND bundle_digest IS NOT NULL")
    path.write_bytes(rust[:start] + red + rust[end:])
    git("add", ".")
    git("commit", "-qm", "red mutant on exact CAS implementation")
    red_cut = git("rev-parse", "HEAD")
    delta, selected, status = inspect(unrelated, red_cut)
    assert delta["changedValuePaths"] == [cas]
    assert delta["membershipChanged"] is False
    assert status["proof:CAS-implementation"] == "RECHECK_REQUIRED"
    assert status["proof:RuntimeDispatch-TLA-model"] == "REUSE_CANDIDATE"
    assert status["proof:all-runtime-members"] == "REUSE_CANDIDATE"
    assert status["proof:unrelated-doc"] == "REUSE_CANDIDATE"
    assert selected["proofReuseAdmissible"] is False

    # Agent-native path: existing repo CLI emits the scoped, immutable Git
    # delta; existing Composition CLI consumes it without inventing authority.
    import json
    import os
    import sys

    delta_output = subprocess.check_output(
        [
            sys.executable,
            str(source_repo / "tools/repo/source_history_legos.py"),
            "--repo",
            str(tmp_path),
            "--left",
            unrelated,
            "--right",
            red_cut,
            "--impact-prefix",
            prefix,
        ],
        text=True,
    )
    cli_delta = json.loads(delta_output)
    assert cli_delta == delta
    delta_file = tmp_path / "git-delta.json"
    claims_file = tmp_path / "claims.json"
    delta_file.write_text(delta_output, encoding="utf8")
    scope = delta["sourceScopeRef"]
    claims_file.write_text(
        json.dumps(
            [
                {
                    "id": "proof:CAS-implementation",
                    "dependsOn": [scope + ":path:" + cas],
                    "dependenciesComplete": True,
                },
                {
                    "id": "proof:RuntimeDispatch-TLA-model",
                    "dependsOn": [scope + ":path:" + model],
                    "dependenciesComplete": True,
                },
            ]
        ),
        encoding="utf8",
    )
    cli_status = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-m",
                "ordivon_composition.verification_obligation_r1",
                "select-impact",
                str(delta_file),
                str(claims_file),
                "--repo",
                str(tmp_path),
            ],
            text=True,
        )
    )
    assert {row["id"]: row["standing"] for row in cli_status["standingByObligation"]} == {
        "proof:CAS-implementation": "RECHECK_REQUIRED",
        "proof:RuntimeDispatch-TLA-model": "REUSE_CANDIDATE",
    }
    assert cli_status["proofReuseAdmissible"] is False

    # Package-only invocation matches CI: Composition is separately installed
    # and its subprocess does not inherit the monorepo root on sys.path.
    composition_root = Path(__file__).resolve().parents[1]
    restricted_env = dict(os.environ, PYTHONPATH=str(composition_root / "src"))
    package_only = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-m",
                "ordivon_composition.verification_obligation_r1",
                "select-impact",
                str(delta_file),
                str(claims_file),
                "--repo",
                str(tmp_path),
            ],
            cwd=composition_root,
            env=restricted_env,
            text=True,
        )
    )
    assert package_only == cli_status

    # A caller-supplied fake "owner certificate" cannot be promoted by CLI.
    untrusted = dict(cli_delta)
    untrusted["proofReuseAdmissible"] = True
    delta_file.write_text(json.dumps(untrusted), encoding="utf8")
    denied = subprocess.run(
        [
            sys.executable,
            "-m",
            "ordivon_composition.verification_obligation_r1",
            "select-impact",
            str(delta_file),
            str(claims_file),
            "--repo",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    assert denied.returncode != 0
    assert "cannot promote unqualified" in denied.stderr
    delta_file.write_text(delta_output, encoding="utf8")
    # A plausible report with correct cuts but missing an actual changed path
    # cannot be trusted for scheduling merely because proof grants are false.
    forged_changes = dict(cli_delta)
    forged_changes["changedRefs"] = []
    delta_file.write_text(json.dumps(forged_changes), encoding="utf8")
    omitted = subprocess.run(
        [
            sys.executable,
            "-m",
            "ordivon_composition.verification_obligation_r1",
            "select-impact",
            str(delta_file),
            str(claims_file),
            "--repo",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    assert omitted.returncode != 0
    assert "differs from exact native source delta" in omitted.stderr
    delta_file.write_text(delta_output, encoding="utf8")
    unknown_file = tmp_path / "unresolved-runtime-edges.json"
    unknown_file.write_text(json.dumps(["runtime:unindexed"]), encoding="utf8")
    bounded_unknown = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-m",
                "ordivon_composition.verification_obligation_r1",
                "select-impact",
                str(delta_file),
                str(claims_file),
                "--repo",
                str(tmp_path),
                "--unknown-refs",
                str(unknown_file),
            ],
            text=True,
        )
    )
    assert all(
        row["standing"] in {"RECHECK_REQUIRED", "UNKNOWN"}
        for row in bounded_unknown["standingByObligation"]
    )
    assert bounded_unknown["proofReuseAdmissible"] is False

    extra = tmp_path / (prefix + "providers/new.rs")
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text("fn new_provider() {}")
    git("add", ".")
    git("commit", "-qm", "new runtime provider appears")
    added_cut = git("rev-parse", "HEAD")
    delta, selected, status = inspect(red_cut, added_cut)
    assert delta["membershipChanged"]
    assert status["proof:all-runtime-members"] == "RECHECK_REQUIRED"
    assert status["proof:CAS-implementation"] == "REUSE_CANDIDATE"
    assert status["proof:RuntimeDispatch-TLA-model"] == "REUSE_CANDIDATE"
    assert not selected["proofReuseAdmissible"]

    # When a non-Git environmental dependency cannot be enumerated, the
    # existing selector fails closed instead of laundering stale evidence.
    _, selected, status = inspect(red_cut, added_cut, unknown=["runtime:ambient-unresolved"])
    assert all(v == "UNKNOWN" or v == "RECHECK_REQUIRED" for v in status.values())
    assert selected["proofReuseAdmissible"] is False
