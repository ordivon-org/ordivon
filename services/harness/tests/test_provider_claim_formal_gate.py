"""Owner native formal model is mandatory, not prose-only."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_harness_queue_and_verify_require_formal_claim_model():
    tasks = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]
    for mode in ("verify", "queue"):
        assert tasks[mode]["run"] == f"bash scripts/verify-harness {mode}"
    assert "mise run formal:verify" in (ROOT / "scripts/verify-harness").read_text()
    formal = tasks["formal:verify"]["run"]
    assert 'export ORDIVON_TLA_TOOLS_JAR="$("$runtime_root/scripts/tla-formal" ensure)"' in formal
    assert "ProviderClaimR1.cfg" in formal
    assert "tlc2.TLC" in formal
    for label, invariant in (
        ("ack", "UnacknowledgedPhysicalCallIsUnreachable"),
        ("expiry", "ClaimReplacementIsUnreachable"),
        ("delivery", "DeliveryIsUnreachable"),
        ("privacy-fresh", "MetadataOnlyFreshAckIsUnreachable"),
        ("privacy-redacted", "MetadataOnlyRedactionIsUnreachable"),
    ):
        cfg = ROOT / "formal" / f"ProviderClaimR1.{label}-probe.cfg"
        assert cfg.is_file()
        assert f"INVARIANT {invariant}" in cfg.read_text()
        assert "Error: Invariant $predicate is violated." in formal


def test_public_pinned_formal_toolchain_is_explicit():
    repo = ROOT.parents[1]
    seams = tomllib.loads((repo / "tools/repo/dependency_contracts.toml").read_text())["seams"]
    formal = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]["formal:verify"]["run"]
    project = ROOT.relative_to(repo).as_posix()
    (edge,) = (
        row
        for row in seams
        if row["source_glob"] == project + "/mise.toml"
        and row["kind"] == "PUBLIC_PINNED_FORMAL_TOOLCHAIN"
    )
    fragment = edge["allowed_fragment"]
    assert f'runtime_root="$(realpath {fragment})"' in formal.splitlines()
    provider = (ROOT / fragment).resolve(strict=True)
    assert provider == repo / "services" / "runtime"
    assert edge["from_owner"] == "//" + project
    assert edge["to_owner"] == "//" + provider.relative_to(repo).as_posix()
