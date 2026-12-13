import json
from copy import deepcopy
from dataclasses import replace
from itertools import permutations

import pytest
from test_usdm_universe import BASE, NOW, book, instrument, ticker

from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_universe as universe


def fixture(count=4, continuity=()):
    names = [f"S{i}USDT" for i in range(count)]
    snapshot, _ = universe.screen(
        [instrument(s, onboardDate=0) for s in names],
        [ticker(s) for s in names],
        [book(s) for s in names],
        NOW,
        replace(BASE, continuity=list(continuity)),
    )
    snapshot["state"] = "CURRENT"
    return snapshot


def pick(s, selected=None, leases=None, visited=None, now=NOW, excluded=(), **kwargs):
    from ordivon_capital.markets.coverage_rotation import choose

    return choose(s, selected or {}, leases or {}, visited or {}, now, set(excluded), **kwargs)


def test_lease_is_a_claim_even_if_contract_is_absent_and_ranked_is_replaceable():
    s = fixture(6, ["S0USDT"])
    leases = {"DELISTEDUSDT": NOW + 1, "S1USDT": NOW + 1, "S2USDT": NOW}
    selected = universe.select(s, leases, NOW)
    assert len(selected) == 3
    r = pick(s, selected, leases)
    assert r["state"] == "BLOCKED" and r["symbol"] is None and "FOCUS_CAPACITY" in r["reasons"]
    assert (r["reservedSlots"], r["availableSlots"]) == (3, 0)
    r = pick(s, selected, leases, now=NOW + 1, excluded={"S3USDT"})
    assert r["symbol"] == "S4USDT"
    assert selection.can_reserve(s, leases, r["symbol"], NOW + 1)


def test_blind_spots_then_oldest_cohort_bounds_starvation():
    s = fixture()
    s["products"][0]["quoteVolume"] = "999999999"
    v = {"S0USDT": 1}
    assert pick(s, visited=v)["symbol"] == "S1USDT"
    v = {r["symbol"]: i + 1 for i, r in enumerate(s["products"])}
    v["S0USDT"] = 6
    for i in range(7, 67):
        r = pick(s, visited=v)
        chosen = r["symbol"]
        assert r["ageRounds"] == max(v.values()) - v[chosen]
        assert r["unvisitedCount"] == 0
        assert v[chosen] < min(v.values()) + 3
        v[chosen] = i
        assert i - min(v.values()) <= len(v) + 3


def test_causal_motion_and_contribution_accounting():
    s = fixture(2)
    previous = deepcopy(s)
    previous["observedMs"] -= 1000
    for row in previous["products"]:
        row["quoteMs"] -= 1000
    previous["products"][1].update(bid="90", ask="90.01")
    before = deepcopy((s, previous))
    result = pick(s, previous=previous)
    assert result["symbol"] == "S1USDT"
    assert result["components"]["move"] > 0
    assert result["score"] == sum(result["components"].values())
    assert json.loads(json.dumps(result)) == result
    assert (s, previous) == before
    for data in permutations(s["products"]):
        assert pick(s | {"products": list(data)}, previous=previous) == result
    previous["products"][1]["quoteMs"] = NOW + 1
    assert pick(s, previous=previous)["symbol"] == "S0USDT"
    assert pick(s, previous=s)["components"]["move"] == 0
    assert pick(s, now=s["expiresMs"])["symbol"] is None
    assert pick(s, now=NOW - 1)["symbol"] is None
    assert pick(s | {"state": "HISTORICAL"})["symbol"] is None
    assert pick(s, excluded={"S0USDT", "S1USDT"})["state"] == "EXHAUSTED"


@pytest.mark.parametrize(
    ("field", "better"),
    [
        ("spreadBps", "0.1"),
        ("quoteVolume", "2000000"),
        ("topPerSideUSDT", "1000"),
        ("tradeCount", 10000),
    ],
)
def test_economic_terms_strict_and_ineligible_never_selected(field, better):
    s = fixture(2)
    s["products"][1][field] = better
    assert pick(s)["symbol"] == "S1USDT"
    s["products"][1]["eligible"] = False
    assert pick(s)["symbol"] == "S0USDT"


def test_policy_strict_and_configurable():
    from ordivon_capital.markets.coverage_rotation import DEFAULT, validate

    for change in [
        {"ageBandRounds": True},
        {"ageBandRounds": 0},
        {"moveScaleBps": 0},
        {"surprise": 1},
        {"spreadWeight": -1},
    ]:
        with pytest.raises(ValueError):
            validate(DEFAULT | change)
    assert validate(DEFAULT) == DEFAULT
    s = fixture(2)
    s["products"][1]["spreadBps"] = "0.1"
    assert pick(s, policy=DEFAULT | {"spreadWeight": 0})["symbol"] == "S0USDT"


def test_websocket_and_rest_are_distinct_with_continuity_first_and_old_screens():
    from ordivon_capital.applications.usdm_capture import Roster

    s = fixture(20, ["S9USDT"])
    s["policy"].update(slots=16, restSlots=10)
    leases = {"S8USDT": NOW + 1}
    active = universe.select(s, leases, NOW)
    budget = universe.capture_budget(s, active)
    assert budget["restTrades"] == ["S9USDT", *[r["symbol"] for r in s["products"][:9]]]
    assert set(budget["websocket"]) == active.keys()
    assert len(budget["websocketOnly"]) == 6
    assert "S8USDT" in budget["websocketOnly"]
    assert budget == universe.capture_budget(s, dict(reversed(list(active.items()))))
    roster = Roster()
    roster.adopt(s, active)
    assert roster() == frozenset(active)
    assert roster.rest() == frozenset(budget["restTrades"])
    s["policy"].pop("restSlots")
    s["policy"]["slots"] = 3
    roster.adopt(s, universe.select(s, {}, NOW))
    assert roster() == roster.rest() and len(roster()) == 3


def test_public_channel_limits_follow_native_source_capacity():
    from ordivon_capital.markets.usdm_prints import PERIOD, REQUEST_INTERVAL_NS, N
    from ordivon_capital.markets.usdm_tape import CHANNELS

    assert universe.policy().slots > universe.policy().restSlots
    max_ws = 1024 // max(map(len, CHANNELS.values()))
    max_rest = PERIOD * N // REQUEST_INTERVAL_NS
    replace(BASE, slots=max_ws, restSlots=max_rest)
    for c in [
        dict(slots=max_ws + 1),
        dict(restSlots=max_rest + 1),
        dict(restSlots=True),
        dict(restSlots=-1),
        dict(continuity=["XUSDT", "YUSDT"], restSlots=1),
    ]:
        with pytest.raises(ValueError):
            replace(BASE, **c)


def test_status_distinguishes_raw_budget_from_stream_health(tmp_path, monkeypatch):
    from contextlib import closing

    from ordivon_capital.applications import finance_p0 as api

    assert api.tape_status(tmp_path)["capture"] is None
    names = [f"S{i}USDT" for i in range(6)]
    snapshot, records = universe.screen(
        [instrument(s) for s in names],
        [ticker(s) for s in names],
        [book(s) for s in names],
        NOW,
        replace(BASE, slots=6, restSlots=2, continuity=[names[-1]]),
    )
    with closing(api.tape.writer(tmp_path)) as db:
        db.executescript(selection.DDL)
        selection.publish(db, NOW * api.MS, snapshot, records)
    monkeypatch.setattr(api.time, "time_ns", lambda: NOW * api.MS)
    monkeypatch.setattr(api, "owner_running", lambda _: True)
    monkeypatch.setattr(api.prints, "_space", lambda _: True)
    monkeypatch.setattr(api.tape, "capacity", lambda _: True)
    result = api.tape_status(tmp_path)
    assert set(result["trades"]) == {names[-1], names[0]}
    assert result["capture"]["websocketOnly"] == names[1:-1]
    assert names[0] + ":UNINITIALIZED" in result["issues"]
    assert not any(s + ":UNINITIALIZED" in result["issues"] for s in names[1:-1])
    assert all(s.lower() + "@aggTrade:MISSING" in result["issues"] for s in names)

    page = api.universe(tmp_path, active_only=True)
    statuses = {r["symbol"]: r["tradeState"] for r in page["entries"]}
    assert all(statuses[s] == "WS_ONLY" for s in names[1:-1])
    assert statuses[names[0]] == "UNINITIALIZED"
    assert all(r["tradeState"] is None for r in api.universe(tmp_path, at_ms=NOW)["entries"])


def test_reconnect_can_scale_to_large_rosters_without_an_oversized_uri(tmp_path, monkeypatch):
    from threading import Event
    from urllib.parse import unquote

    from ordivon_capital.applications import usdm_capture as capture

    names = frozenset("测" * 28 + str(i) + "USDT" for i in range(universe.MAX_WS_SLOTS))
    expected = capture.channels(names, "public")
    requested = []
    wire = []
    stop = Event()

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def send(self, payload):
            msg = json.loads(payload)
            assert msg["method"] == "SUBSCRIBE"
            requested.extend(msg["params"])
            self.ack = msg["id"]

        def recv(self, timeout):
            stop.set()
            return json.dumps({"result": None, "id": getattr(self, "ack", 0)})

    def connect(url, **kwargs):
        wire.append(url)
        requested.extend(unquote(url.split("?streams=")[1]).split("/"))
        return Session()

    monkeypatch.setattr(capture, "capacity", lambda _: True)
    monkeypatch.setattr(
        capture, "load_public_binding", lambda *_: {"authorities": {capture.WS[0]: {"proxy": None}}}
    )
    monkeypatch.setattr(capture, "connect", connect)
    capture.capture(tmp_path, "public", stop, lambda: names)
    assert sorted(requested) == sorted(expected)
    assert len(wire) == 1 and len(wire[0]) < len("".join(expected))


def test_rotation_motion_is_exact_and_cannot_use_future_data():
    from decimal import localcontext

    s = fixture(2)
    old = deepcopy(s)
    old["observedMs"] -= 1000
    for r in old["products"]:
        r["quoteMs"] -= 1000
    old["products"][1].update(bid="99.90", ask="99.91")
    result = pick(s, previous=old)
    assert result["symbol"] == "S1USDT"
    with localcontext() as context:
        context.prec = 2
        assert pick(s, previous=old) == result
    s["products"][1]["quoteMs"] = NOW + 1
    assert pick(s, previous=old)["symbol"] == "S0USDT"


def test_collector_dispatch_routes_only_rest_roster_to_durable_poll_gate(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from test_usdm_prints import Clock, trade

    from ordivon_capital.applications import usdm_capture as capture
    from ordivon_capital.markets import usdm_prints as prints

    jobs = {}

    class Job:
        def __init__(self, target, args, kwargs=None):
            jobs.setdefault(target, []).append(args)

        def start(self):
            pass

        def join(self):
            pass

    monkeypatch.setattr(capture, "ROOT", tmp_path)
    monkeypatch.setattr(
        capture, "signal", SimpleNamespace(SIGINT=2, SIGTERM=15, signal=lambda *_: None)
    )
    monkeypatch.setattr(
        capture,
        "threading",
        SimpleNamespace(Thread=Job, Event=lambda: SimpleNamespace(wait=lambda _: True)),
    )
    capture.main()
    roster = jobs[capture.contracts][0][-1]
    s = fixture(20, ["S9USDT"])
    s["policy"].update(slots=16, restSlots=10)
    roster.adopt(s, universe.select(s, {}, NOW))
    ws = {source: active() for _, source, _, active in jobs[capture.capture]}
    assert set(ws) == set(capture.CHANNELS) and all(len(v) == 16 for v in ws.values())
    rest = jobs[prints.collect][0][-1]
    clock = Clock(monkeypatch, 10)
    seen = []

    def fetch(symbol):
        seen.append(symbol)
        return 200, {}, json.dumps([trade(1)]).encode()

    monkeypatch.setattr(prints, "_fetch", fetch)
    prints.collect(tmp_path, clock, rest)
    assert len(rest()) == 10 and "S9USDT" in rest() and rest() < roster()
    assert seen == sorted(rest()) * 2
    assert set(prints.status(tmp_path)) == rest()
