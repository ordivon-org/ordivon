from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_agent_entrypoints_describe_current_provider_ownership():
    gluetun = (ROOT / "capabilities/gluetun/README.md").read_text()
    browserless = (ROOT / "consumers/browserless/README.md").read_text()

    assert "production default" in gluetun.lower()
    assert "Production authority: none" not in gluetun
    assert "current legacy production WireGuard realization remains active" not in gluetun

    assert "compatibility" in browserless.lower()
    assert "Gluetun" in browserless
    assert "single physical provider-carrier owner" not in browserless
    assert "Steady-state provider selection uses" not in browserless


def test_top_level_readme_does_not_promote_stale_evidence_to_current_truth():
    readme = (ROOT / "README.md").read_text()
    assert "Last accepted WSL evidence standing: **LOCAL_WSL_GRADUATED**." in readme
    assert "Current WSL platform standing: **LOCAL_WSL_GRADUATED**." not in readme
    assert "task evidence:verify-local" in readme
    assert "current readiness" in readme.lower()


def test_lego_plan_projects_current_state_and_core_boundaries():
    plan = json.loads((ROOT / "planning/lego-plan-r1.json").read_text())
    assert plan["truthRole"] == "planning-projection-not-project-truth"
    state = plan["currentState"]
    assert state["productionProviderRealization"] == "gluetun-v3.41.3-r1"
    assert state["rollbackRealization"] == "legacy-wireguard-r1"
    assert state["stableConsumerProxy"] == "http://10.252.246.2:19680"
    assert state["evidenceCurrentness"] == "verify-before-promote"

    labels = {node["label"] for node in plan["nodes"]}
    assert {
        "RequirementAuthority",
        "CapabilityRouter",
        "ProviderEgressAuthority",
        "ProviderIdentity",
        "PhysicalRealization",
        "MechanismComposition",
        "ConsumerPolicy",
        "VerificationCurrentnessRollback",
    } <= labels

    router = next(node for node in plan["nodes"] if node["label"] == "CapabilityRouter")
    assert "network mutation" in router["mustNotOwn"]
    consumer = next(node for node in plan["nodes"] if node["label"] == "ConsumerPolicy")
    assert "physical provider lifecycle" in consumer["mustNotOwn"]


def test_upstream_convergence_doc_marks_pre_adoption_sequence_as_history():
    doc = (ROOT / "docs/UPSTREAM_FIRST_CONVERGENCE_R1.md").read_text()
    assert "Historical migration sequence" in doc
    assert "current boundary above is authoritative for present-tense ownership" in doc


def test_provider_bound_consumer_docs_do_not_promote_compatibility_names_to_authority():
    docs = [
        ROOT / "consumers/finance/README.md",
        ROOT / "consumers/supply-chain/README.md",
        ROOT / "consumers/claude/README.md",
    ]
    forbidden = (
        "Network v2 Browserless provider carrier",
        "runs inside `nv2-browserless-prod`",
        "Carrier: existing `network-v2-browserless.target`",
    )
    for path in docs:
        text = path.read_text()
        for phrase in forbidden:
            assert phrase not in text, (path, phrase)
        assert "provider-egress" in text, path
