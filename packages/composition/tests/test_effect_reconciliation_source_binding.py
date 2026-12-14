import json
from pathlib import Path

from test_effect_reconciliation_r1 import EFFECT, graph, qualify

from ordivon_composition.verification_obligation_r1 import select_impacted_obligations


def test_c04_to_c06_plan_consumer_binding_matches_real_import_and_call():
    """Exercise the declared consumer against the selector's public behavior."""
    root = Path(__file__).resolve().parents[1]
    plan = json.loads((root / "planning/lego-plan-r1.json").read_text())
    c04 = next(node for node in plan["nodes"] if node["id"] == "C04")
    c06 = next(node for node in plan["nodes"] if node["id"] == "C06")
    assert "C04" in c06["dependencies"]
    path = "packages/composition/src/ordivon_composition/effect_reconciliation_r1.py"
    bindings = [row for row in c04["consumerBindings"] if row["path"] == path]
    assert len(bindings) == 1
    assert "TASK_LOCAL_SELECTION_BEHAVIOR_MATCHED" in bindings[0]["standing"]
    assert "INSTALLED_AND_DOMAIN_EFFECT_UNKNOWN" in bindings[0]["standing"]
    for indexed in (True, False):
        g = graph(indexed=indexed)
        observed = qualify(indexed=indexed)
        assert observed["selection"] == select_impacted_obligations(
            authority_refs=g["authorityRefs"],
            obligations=g["obligations"],
            changed_refs=[],
            unknown_refs=[EFFECT],
        )
        standings = {
            row["id"]: row["standing"] for row in observed["selection"]["standingByObligation"]
        }
        assert standings["proof:consumer"] == "UNKNOWN"
        assert standings["proof:media"] == ("REUSE_CANDIDATE" if indexed else "UNKNOWN")
        assert observed["automaticRetryAdmissible"] is False
        assert observed["providerEffectEstablished"] is False
    assert "formal/EffectReplayFence.tla" in c06["evidence"]
    assert "tests/test_effect_reconciliation_r1.py" in c06["evidence"]
    assert "MODEL" in c06["qualification"] and "INSTALLED_EFFECT_UNKNOWN" in c06["qualification"]
