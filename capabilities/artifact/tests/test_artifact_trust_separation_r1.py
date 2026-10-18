from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_trust_vsa_facade_delegates_to_separated_policy_sigstore_and_cosign_modules() -> None:
    import artifact_trust.cosign as cosign
    import artifact_trust.policy as policy
    import artifact_trust.sigstore as sigstore
    import artifact_trust.vsa as vsa

    assert vsa.validate_vsa_trust_policy is policy.validate_vsa_trust_policy
    assert vsa.TrustToolchainConfig is cosign.TrustToolchainConfig
    assert vsa.default_trust_toolchain_config is cosign.default_trust_toolchain_config
    assert vsa.cosign_tool_fact is cosign.cosign_tool_fact
    assert vsa.verify_sigstore_vsa_bundle_shape is sigstore.verify_sigstore_vsa_bundle_shape


def test_vsa_orchestrator_has_no_direct_external_tool_process_implementation() -> None:
    source = (ROOT / "artifact_trust/vsa.py").read_text(encoding="utf-8")
    assert "import subprocess" not in source
    assert "import shutil" not in source
    assert "subprocess.run" not in source
    assert "subprocess.Popen" not in source


def test_trust_policy_reuses_core_json_validation_instead_of_copying_it() -> None:
    source = (ROOT / "artifact_trust/policy.py").read_text(encoding="utf-8")
    assert "from artifact_core.json_validation import" in source
    assert "def validate_json_document(" not in source
