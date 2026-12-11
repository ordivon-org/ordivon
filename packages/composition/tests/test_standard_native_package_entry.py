"""The existing cross-domain acceptance consumer uses native distribution metadata."""

import json
from importlib.metadata import distribution


def test_standard_native_acceptance_is_discoverable_and_callable(capsys):
    dist = distribution("ordivon-composition")
    (entry,) = dist.entry_points.select(
        group="console_scripts", name="ordivon-standard-native-acceptance"
    )
    assert entry.load()() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["standing"] == "PASS_CROSS_DOMAIN_DOGFOOD"
    assert {case["caseId"] for case in result["cases"]} == {
        "research",
        "runtime",
        "game",
    }
    assert result["universalVerdictNormalizationApplied"] is False
