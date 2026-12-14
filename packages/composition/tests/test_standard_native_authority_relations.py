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
    with pytest.raises(profile.ProfileValidationError):
        profile.authority_decision_ids()


@pytest.mark.parametrize("raw", ["{", "[]", '{"kind":"wrong"}'])
def test_malformed_profile_keeps_library_caller_alive(monkeypatch, tmp_path, raw):
    path = tmp_path / "invalid.json"
    path.write_text(raw, encoding="utf-8")
    monkeypatch.setattr(profile, "RECEIPT", path)
    with pytest.raises(profile.ProfileValidationError):
        profile.authority_decision_ids()
    with pytest.raises(SystemExit):
        profile.main()


@pytest.mark.parametrize(
    "field,value",
    [
        ("cases", [1, 2, 3]),
        ("cases", {}),
        ("observations", []),
    ],
)
def test_invalid_profile_carriers_rejected_before_projection(monkeypatch, tmp_path, field, value):
    receipt = json.loads(profile.RECEIPT.read_text(encoding="utf-8"))
    receipt[field] = value
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setattr(profile, "RECEIPT", path)
    with pytest.raises(profile.ProfileValidationError):
        profile.authority_decision_ids()


@pytest.mark.parametrize(
    "change", ["missing_shared", "extra_status", "duplicate_union", "equal_vocabularies"]
)
def test_recorded_verdict_relations_are_derived_from_cases(monkeypatch, tmp_path, change):
    receipt = json.loads(profile.RECEIPT.read_text(encoding="utf-8"))
    if change == "missing_shared":
        del receipt["cases"][0]["verdict"]["summary"]["PASS"]
    elif change == "extra_status":
        receipt["cases"][0]["verdict"]["summary"]["NEW_DOMAIN_STATUS"] = 1
    elif change == "duplicate_union":
        receipt["observations"]["unionVerdictStatuses"].append("PASS")
    else:
        summary = {status: 1 for status in receipt["observations"]["unionVerdictStatuses"]}
        for case in receipt["cases"]:
            case["verdict"]["summary"] = summary.copy()
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setattr(profile, "RECEIPT", path)
    with pytest.raises(profile.ProfileValidationError):
        profile.authority_decision_ids()
    with pytest.raises(SystemExit):
        profile.main()


def test_recorded_verdict_relations_ignore_union_order(monkeypatch, tmp_path, capsys):
    receipt = json.loads(profile.RECEIPT.read_text(encoding="utf-8"))
    receipt["observations"]["unionVerdictStatuses"].reverse()
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setattr(profile, "RECEIPT", path)
    assert profile.main() == 0
    assert json.loads(capsys.readouterr().out)["sharedVerdictStatuses"] == ["PASS"]
