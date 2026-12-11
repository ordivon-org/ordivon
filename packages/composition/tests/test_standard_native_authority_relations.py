"""The external-standard catalog consumes validated profile relations."""

import json

import pytest

from ordivon_composition import standard_native_enterprise_r2 as profile


def test_authority_decisions_match_original_profile_rows():
    receipt = json.loads(profile.RECEIPT.read_text(encoding="utf-8"))
    rows = [row for case in receipt["cases"] for row in case["authorityDecisions"]]
    result = profile.authority_decision_ids()
    assert result.required == frozenset(
        row["id"] for row in rows if row["disposition"] != "DEFERRED"
    )
    assert result.deferred == frozenset(
        row["id"] for row in rows if row["disposition"] == "DEFERRED"
    )


def test_authority_decisions_reject_invalid_profile_disposition(monkeypatch, tmp_path):
    receipt = json.loads(profile.RECEIPT.read_text(encoding="utf-8"))
    receipt["cases"][0]["authorityDecisions"][0]["disposition"] = "INVALID"
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setattr(profile, "RECEIPT", invalid)
    with pytest.raises(SystemExit):
        profile.authority_decision_ids()
