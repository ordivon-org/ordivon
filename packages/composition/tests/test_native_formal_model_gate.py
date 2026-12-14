"""Composition Formal is executable Owner evidence, not a documentation-only PASS."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CONFIGS = (
    "Lego21OwnerBoundary.cfg",
    "Lego21OwnerBoundary.direct-local.cfg",
    "Lego21OwnerBoundary.direct-egress.cfg",
    "Lego21OwnerBoundary.harness-local.cfg",
)


def test_four_mode_tlc_is_mandatory_in_composition_owner_verify():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    assert "mise run formal:verify" in tasks["verify"]["run"]
    formal = tasks["formal:verify"]["run"]
    assert "tlc2.TLC" in formal
    assert "Lego21OwnerBoundary.tla" in formal
    for config in CONFIGS:
        assert (ROOT / "formal" / config).is_file()
        assert config in formal


def test_admission_witness_model_requires_a_real_network_change_counterexample():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    formal = tasks["formal:verify"]["run"]
    probe = ROOT / "formal" / "Lego21OwnerBoundary.readiness-probe.cfg"
    assert probe.is_file()
    assert "INVARIANT NetworkNeverDegradesAfterAdmission" in probe.read_text()
    assert probe.name in formal
    assert "Error: Invariant NetworkNeverDegradesAfterAdmission is violated." in formal


def test_typed_foreign_consumer_evidence_has_a_live_tlc_negative_witness():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    formal = tasks["formal:verify"]["run"]
    probe = ROOT / "formal" / "Lego21OwnerBoundary.foreign-evidence-probe.cfg"
    assert probe.is_file()
    assert "INVARIANT ForeignEvidenceIsUnreachable" in probe.read_text()
    assert probe.name in formal
    assert "Error: Invariant ForeignEvidenceIsUnreachable is violated." in formal


def test_pending_terminal_receipt_has_live_counterexample_and_safety_gate():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    formal = tasks["formal:verify"]["run"]
    model = (ROOT / "formal" / "Lego21OwnerBoundary.tla").read_text()
    probe = ROOT / "formal" / "Lego21OwnerBoundary.receipt-probe.cfg"
    assert probe.is_file()
    assert "INVARIANT PendingMatchedTerminalReceiptIsUnreachable" in probe.read_text()
    assert probe.name in formal
    assert "Error: Invariant PendingMatchedTerminalReceiptIsUnreachable is violated." in formal
    assert "NoHostAcceptanceWithoutCommittedTerminalReceipt" in model
    for config in CONFIGS:
        cfg = (ROOT / "formal" / config).read_text()
        assert "NoHostAcceptanceWithoutCommittedTerminalReceipt" in cfg


def test_foreign_terminal_receipt_is_represented_and_rejected_not_vacuously():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    formal = tasks["formal:verify"]["run"]
    model = (ROOT / "formal" / "Lego21OwnerBoundary.tla").read_text()
    probe = ROOT / "formal" / "Lego21OwnerBoundary.foreign-receipt-probe.cfg"
    assert probe.is_file()
    assert "INVARIANT ForeignTerminalReceiptIsUnreachable" in probe.read_text()
    assert "Error: Invariant ForeignTerminalReceiptIsUnreachable is violated." in formal
    assert probe.name in formal
    assert '"foreign"' in model
    assert "RuntimeObserveForeignReceipt" in model
    assert "NoHostAcceptanceWithoutCommittedTerminalReceipt" in model
    assert "NoHostAcceptanceWithoutAttemptBoundReceipt" in model
    assert "receiptAttemptBinding" in model
    assert "RuntimeBindCommittedReceipt" in model
    assert "NoForeignReceiptBlocksLocalRecovery" in model
    assert "TLC foreign receipt Host-guard mutation negative control: PASS" in formal
    assert "TLC foreign receipt recovery mutation negative control: PASS" in formal
    assert "NoForeignReceiptBlocksLocalRecovery is violated." in formal
    assert "NoHostAcceptanceWithoutAttemptBoundReceipt is violated." in formal
    assert "Host receipt guard mutation unexpectedly passed" in formal
    for config in CONFIGS:
        assert "NoHostAcceptanceWithoutAttemptBoundReceipt" in (ROOT / "formal" / config).read_text(
            encoding="utf-8"
        )


def test_formal_toolchain_uses_runtime_verified_public_admission():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    formal = tasks["formal:verify"]["run"]
    assert 'export ORDIVON_TLA_TOOLS_JAR="$("$runtime_root/scripts/tla-formal" ensure)"' in formal
    repo = ROOT.parents[1]
    policy = tomllib.loads((repo / "tools/repo/dependency_contracts.toml").read_text())
    project = ROOT.relative_to(repo).as_posix()
    (edge,) = (
        row
        for row in policy["seams"]
        if row["source_glob"] == project + "/mise.toml"
        and row["kind"] == "PUBLIC_PINNED_FORMAL_TOOLCHAIN"
    )
    fragment = edge["allowed_fragment"]
    assert f'runtime_root="$(realpath {fragment})"' in formal.splitlines()
    provider = (ROOT / fragment).resolve(strict=True)
    assert provider == repo / "services" / "runtime"
    assert edge["from_owner"] == "//" + project
    assert edge["to_owner"] == "//" + provider.relative_to(repo).as_posix()


def test_same_work_wrong_source_cut_reachable_and_rejected():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    formal = tasks["formal:verify"]["run"]
    probe = ROOT / "formal" / "Lego21OwnerBoundary.sourcecut-probe.cfg"
    model = (ROOT / "formal" / "Lego21OwnerBoundary.tla").read_text()
    assert probe.is_file()
    assert "INVARIANT WrongSourceEvidenceIsUnreachable" in probe.read_text()
    assert "NoHostAcceptanceWithWrongSource" in model
    assert 'sourceEvidenceBinding = "admission-bound"' in model
    assert probe.name in formal
    assert "Error: Invariant WrongSourceEvidenceIsUnreachable is violated." in formal


def test_native_formal_rejects_changed_model_and_toolchain_inputs():
    # A source-level assertion on the existing consumed task. Actual RED and
    # GREEN acceptance is exercised with a Java shim and a live TLC run.
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    script = tasks["formal:verify"]["run"]
    assert 'formal_cut_before="$(sha256sum "' in script
    assert 'formal_cut_after="$(sha256sum "' in script
    assert 'if [[ "$formal_cut_before" != "$formal_cut_after" ]]; then' in script
    for prerequisite in (
        "Lego21OwnerBoundary.tla",
        "Lego21OwnerBoundary.cfg",
        "Lego21OwnerBoundary.*.cfg",
        "$ORDIVON_TLA_TOOLS_JAR",
        "$runtime_root/formal/toolchain.lock.json",
        "$runtime_root/scripts/tla-formal",
    ):
        assert prerequisite in script
    assert "TLC SourceCut input bytes changed during this verification window: UNKNOWN" in script


def test_qualified_progress_requires_independent_recovery_and_fairness_controls():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    formal = tasks["formal:verify"]["run"]
    model = (ROOT / "formal" / "Lego21OwnerBoundary.tla").read_text(encoding="utf-8")
    for config in CONFIGS:
        text = (ROOT / "formal" / config).read_text(encoding="utf-8")
        assert "SPECIFICATION QualifiedProgressSpec" in text
        assert "NoBadEvidenceBlocksQualifiedRecovery" in text
        assert "PROPERTIES" in text
        assert "CommittedWithAvailableEvidenceEventuallyAccepted" in text
    assert "ConsumerEvidenceAvailable ==" in model
    assert "ConsumerBindQualifiedEvidence ==" in model
    assert "SF_vars(HostAccept)" not in model
    assert "WF_vars(HostAccept)" in model
    for name, invariant in (
        ("bad-evidence-recovery-probe", "BadEvidenceWithAvailableRecoveryIsUnreachable"),
        ("qualified-acceptance-probe", "QualifiedAcceptanceIsUnreachable"),
    ):
        probe = ROOT / "formal" / f"Lego21OwnerBoundary.{name}.cfg"
        assert f"INVARIANT {invariant}" in probe.read_text(encoding="utf-8")
        assert f"{name} {invariant}" in formal
    weak = ROOT / "formal" / "Lego21OwnerBoundary.weak-acceptance-probe.cfg"
    assert "SPECIFICATION WeakAcceptanceSpec" in weak.read_text(encoding="utf-8")
    assert "PROPERTY CommittedWithAvailableEvidenceEventuallyAccepted" in weak.read_text(
        encoding="utf-8"
    )
    assert weak.name in formal
    assert "NoBadEvidenceBlocksQualifiedRecovery is violated." in formal
    assert "TLC consumer recovery mutation negative control: PASS" in formal
    assert "TLC weak acceptance fairness negative control: PASS" in formal


def test_authority_epoch_is_distinct_from_latest_presentation():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
    formal = tasks["formal:verify"]["run"]
    model = (ROOT / "formal" / "Lego21OwnerBoundary.tla").read_text(encoding="utf-8")
    for config in CONFIGS:
        cfg = (ROOT / "formal" / config).read_text(encoding="utf-8")
        for obligation in (
            "BindingHistoryMonotone",
            "AcceptanceHistoryMonotone",
            "CurrentAcceptanceHasHistory",
            "NoFutureQualification",
            "NoHistoryFromFuture",
        ):
            assert obligation in cfg
    assert "AuthorityAdvanceEpoch ==" in model
    assert "RuntimeObserveMatchingReceipt ==" in model
    assert "LegacyForeignOverwrite ==" in model
    assert "verifiedEpoch = epoch" in model
    assert "TLC stale epoch qualification negative control: PASS" in formal
    for name, invariant in (
        ("foreign-after-acceptance-probe", "ForeignAfterAcceptanceIsUnreachable"),
        ("revoked-history-probe", "RevokedHistoricalAcceptanceIsUnreachable"),
        ("requalified-epoch-probe", "RequalifiedSecondEpochIsUnreachable"),
        ("unbound-matching-probe", "MatchingPresentationWithoutBindingIsUnreachable"),
    ):
        cfg = ROOT / "formal" / f"Lego21OwnerBoundary.{name}.cfg"
        assert f"INVARIANT {invariant}" in cfg.read_text(encoding="utf-8")
        assert f"{name} {invariant}" in formal
