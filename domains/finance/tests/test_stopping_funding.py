from itertools import product
from threading import Event
from time import monotonic

import pytest

from ordivon_capital.markets import stopping_funding as sf
from ordivon_capital.markets.equity_perp_paper_feed import BinancePerpPublic
from ordivon_capital.markets.usdm_public import BINDING
from ordivon_capital.research.perp_experiment import digest

S = "BTCUSDT"
H = 3_600_000
START = H + 120_000
END = START + 25_000
READY = END + 3000


def event(t, **kwargs):
    return dict(symbol=S, fundingTime=t, fundingRate="-0.00010", markPrice="140.50") | kwargs


def fake(monkeypatch, page):
    calls = []

    def get(self, path, **params):
        calls.append((self.binding, path, params))
        if isinstance(page, Exception):
            raise page
        return page

    monkeypatch.setattr(BinancePerpPublic, "_get", get)
    return calls


def test_closed_interval_time_order_amounts_and_evidence(monkeypatch):
    calls = fake(monkeypatch, [event(START), event(END, fundingRate="0.00036")])
    result = sf.settle(S, START, END, READY)
    assert calls == [
        (BINDING, "/fapi/v1/fundingRate", dict(symbol=S, startTime=START, endTime=END, limit=200))
    ]
    assert result["state"] == "OBSERVED" and not result["reasons"]
    assert result["events"] == [
        dict(time=START, rate="-0.00010", markPrice="140.50"),
        dict(time=END, rate="0.00036", markPrice="140.50"),
    ]
    assert result["venueCompleteness"] == "UNKNOWN"
    assert result.pop("digest") == digest(result)


@pytest.mark.parametrize(
    "valid,closed,available,published,near",
    list(product([False, True], repeat=5)),
)
def test_public_observation_truth_table(monkeypatch, valid, closed, available, published, near):
    end = H if near else END
    rows = [event(end)] if published else []
    calls = fake(monkeypatch, rows if available else RuntimeError("must not leak"))
    proof = sf.settle(S if valid else "?", end - 20_000, end, end + 2999 + int(closed))
    observed = valid and closed and available and (published or not near)
    assert (proof["state"] == "OBSERVED") is observed
    assert bool(proof["reasons"]) is not observed
    assert bool(proof["events"]) is (observed and published)
    assert len(calls) == int(valid and closed)
    assert "must not leak" not in str(proof)


@pytest.mark.parametrize(
    "page",
    [
        [event(START - 1)],
        [event(END + 1)],
        [event(END), event(START)],
        [event(END)] * 2,
        [event(START), event(END, symbol="ETHUSDT")],
        [event(END, fundingRate="NaN")],
        [event(END, fundingRate=0.1)],
        [event(END, markPrice="0")],
        [event(END, markPrice="1e-5000000")],
        [event(START + i) for i in range(200)],
        {},
        None,
        OSError("transport details"),
    ],
)
def test_malformed_partial_or_unbounded_response_never_means_zero(monkeypatch, page):
    calls = fake(monkeypatch, page)
    proof = sf.settle(S, START, END, READY)
    assert proof["state"] == "UNKNOWN" and proof["reasons"]
    assert not proof["events"] and len(calls) == 1
    assert "transport details" not in str(proof)


@pytest.mark.parametrize(
    "a,b,c",
    [(0, END, READY), (True, END, READY), (START, START, READY), (END, START, READY)],
)
def test_impossible_intervals_have_no_transport(monkeypatch, a, b, c):
    calls = fake(monkeypatch, [])
    assert sf.settle(S, a, b, c)["state"] == "UNKNOWN"
    assert not calls


def test_deadline_is_bounded_and_late_data_cannot_mutate_the_receipt(monkeypatch):
    release = Event()
    done = Event()

    def slow(self, start, end):
        release.wait(2)
        done.set()
        return []

    monkeypatch.setattr(BinancePerpPublic, "funding", slow)
    monkeypatch.setattr(sf, "TIMEOUT_SEC", 0.03)
    start = monotonic()
    try:
        proof = sf.settle(S, START, END, READY)
        assert monotonic() - start < 1
    finally:
        release.set()
    assert done.wait(1)
    assert proof["state"] == "UNKNOWN" and proof["reasons"] == ["FUNDING_TIMEOUT"]
    assert proof.pop("digest") == digest(proof)
