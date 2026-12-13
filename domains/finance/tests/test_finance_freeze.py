from contextlib import closing
from copy import deepcopy

import pytest
from test_research_lab import CUT, REV, fixture
from test_usdm_tape import MS, K, S, T, event

from ordivon_capital.applications import research_lab as lab
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import perp_experiment as e


def trace(monkeypatch, corrupt=None):
    at = CUT + 1000
    monkeypatch.setattr(lab, "now_ms", lambda: at)

    def capture(start, days):
        panel = fixture(start, days)
        rows = panel[e.UNIVERSE[0]]
        if corrupt == "short":
            rows.pop()
        if corrupt == "funding":
            rows[8][3] = None
        if corrupt == "float":
            rows[1][0] = float(rows[1][0])
        if corrupt == "bool":
            rows[1][2] = True
        return panel

    monkeypatch.setattr(lab, "capture", capture)
    spec = lab.proposal(e.Hypothesis.CURRENT, CUT, REV)
    eid = e.digest(spec)
    begin = dict(
        experiment=eid, phase="PROPOSED", action="PROPOSE", previous=None, recordedMs=CUT, data=spec
    )
    rows = [(0, e.digest(begin), begin)]
    state, data = lab.advance(rows, e.Action.FREEZE, at)
    freeze = dict(
        experiment=eid, phase=state, action="FREEZE", previous=rows[0][1], recordedMs=at, data=data
    )
    return [*rows, (1, e.digest(freeze), freeze)]


@pytest.mark.parametrize("issue", ["short", "funding", "float", "bool"])
def test_bad_capture_cannot_be_frozen(monkeypatch, issue):
    with pytest.raises(ValueError):
        trace(monkeypatch, issue)


def test_post_freeze_drift_is_rejected_before_any_fit(monkeypatch):
    rows = trace(monkeypatch)
    freeze = rows[1][2]
    freeze["data"]["panel"][e.UNIVERSE[0]][100][2] = "999"
    rows[1] = (1, e.digest(freeze), freeze)
    with pytest.raises(ValueError, match="SNAPSHOT_CHANGED|EVIDENCE_MISMATCH"):
        lab.verify_chain(rows, rows[0][2]["experiment"])
    with pytest.raises(ValueError, match="SNAPSHOT_CHANGED|EVIDENCE_MISMATCH"):
        lab.advance(rows, e.Action.VALIDATE, CUT + 1000)


def test_frozen_manifest_exposes_unattested_data_and_exact_bounds(monkeypatch):
    rows = trace(monkeypatch)
    data = rows[1][2]["data"]
    evidence = data["dataEvidence"]
    assert evidence["source"] == "UNATTESTED"
    assert data["plan"]["plan"]["historicalSources"][0]["sourceId"] == evidence["source"]
    assert evidence["startMs"] == CUT - e.HISTORY * e.DAY
    assert evidence["endExclusiveMs"] == CUT and evidence["capturedMs"] == CUT + 1000
    assert set(evidence["symbols"]) == set(e.UNIVERSE)
    for item in evidence["symbols"].values():
        assert item["bars"] == 1440 and item["funding"] == 180
    assert lab.checkpoint(rows)["dataEvidence"] == evidence
    lab.verify_chain(rows, rows[0][2]["experiment"])
    for k, v in [
        ("source", "BINANCE_UM_1H_AND_FUNDING"),
        ("capturedMs", CUT + 1001),
        ("capturedMs", CUT - 1),
        ("endExclusiveMs", CUT + 1),
    ]:
        wrong = deepcopy(rows)
        forged = wrong[-1][2]
        forged["data"]["dataEvidence"][k] = v
        wrong[-1] = (1, e.digest(forged), forged)
        with pytest.raises(ValueError):
            lab.verify_chain(wrong, wrong[0][2]["experiment"])


@pytest.mark.parametrize(
    "mutation", ["events=events+1", "first_ns=first_ns-1", "last_ns=last_ns+1"]
)
def test_corrupt_tape_envelope_not_replayed(tmp_path, mutation):
    with closing(tape.writer(tmp_path)) as db:
        tape.commit(db, "public", "epoch", [event(1), event(2)])
        with db:
            db.execute("UPDATE blocks SET " + mutation)
        with pytest.raises(ValueError, match="TAPE_ENVELOPE_MISMATCH"):
            list(tape.scan(tmp_path, S, K, T * MS, (T + 500) * MS))


def test_clock_rollback_and_downgrade_cannot_hide_in_rehashed_freeze(monkeypatch):
    rows = trace(monkeypatch)
    stale = deepcopy(rows)
    event = stale[-1][2]
    event["recordedMs"] += 1
    stale[-1] = (1, e.digest(event), event)
    with pytest.raises(ValueError, match="INVALID_CAPTURE_TIME"):
        lab.verify_chain(stale, rows[0][2]["experiment"])

    from ordivon_capital.research import freeze_evidence

    del rows[0][2]["data"]["contract"]["sources"][freeze_evidence.SOURCE_FILE]
    with pytest.raises(ValueError, match="EVIDENCE_DOWNGRADE"):
        lab.verify_obs(rows)


def test_forward_batch_binding_is_per_symbol_and_contiguous(monkeypatch):
    from ordivon_capital.research import freeze_evidence

    rows = trace(monkeypatch)
    now = CUT + 2 * e.DAY
    monkeypatch.setattr(lab, "now_ms", lambda: now)
    panel = fixture(CUT, 2)
    evidence = freeze_evidence.seal(panel, CUT, 2, now)
    assert len({entry["digest"] for entry in evidence["symbols"].values()}) == len(e.UNIVERSE)
    forward = dict(forward=panel, dataEvidence=evidence)
    event = dict(action=e.Action.OBSERVE_PAPER, data=forward, recordedMs=now)
    batch = rows + [rows[1]] * 3 + [(5, e.digest(event), event)]
    lab.verify_obs(batch)
    forward["forward"][e.UNIVERSE[0]][-1][1] = "88"
    with pytest.raises(ValueError, match="EVIDENCE_MISMATCH"):
        lab.verify_obs(batch)
    forward["forward"] = fixture(CUT + e.DAY, 1)
    forward["dataEvidence"] = freeze_evidence.seal(forward["forward"], CUT + e.DAY, 1, now)
    with pytest.raises(ValueError, match="BAR_GAP_OR_INVALID"):
        lab.verify_obs(batch)
