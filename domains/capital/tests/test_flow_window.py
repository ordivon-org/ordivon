from contextlib import closing
from decimal import Decimal, localcontext

import pytest

from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.flow_window import read

MS = 1_000_000
START = 1_700_000_000_000
END = START + 2000
SYMBOL = "SOLUSDT"


def raw(depth):
    for i, offset in enumerate([0, 800, 1700, 2000], 1):
        stamp = START + offset
        kind = "depth20@100ms" if depth else "aggTrade"
        packet = dict(s=SYMBOL, T=stamp - 35, E=stamp - 5)
        if depth:
            packet.update(
                e="depthUpdate",
                U=i * 2 - 1,
                u=i * 2,
                pu=i * 2 - 2,
                b=[[str(98 + i), "1"], ["94", "2"]],
                a=[[str(100 + i), "1"]],
            )
        else:
            packet.update(e="aggTrade", a=i, f=2 * i, l=2 * i + 1, p="100", q=str(i), m=i == 2)
        yield [stamp * MS, stamp * MS - 1, dict(stream=SYMBOL.lower() + "@" + kind, data=packet)]


def fixture(root, mutate=None):
    book = list(raw(True))
    trades = list(raw(False))
    if mutate:
        mutate(book, trades)
    with closing(tape.writer(root)) as db:
        tape.commit(db, "public", "b", book)
        tape.commit(db, "market", "a", trades)


def window(root):
    return read(root, SYMBOL, END, 2, 1000)


def test_end_exclusive_durable_events_and_exact_signed_flow(tmp_path):
    fixture(tmp_path)
    result = window(tmp_path)
    assert result["tradeKind"] == "aggTrade"
    assert result["startMs"] == START and result["endMs"] == END
    assert result["frames"] == result["prints"] == 3
    assert (result["firstDepthId"], result["lastDepthId"]) == (2, 6)
    assert (result["firstTradeId"], result["lastTradeId"]) == (1, 3)
    assert (result["depthEpoch"], result["tradeEpoch"]) == ("b", "a")
    assert (result["bid"], result["ask"], result["mid"]) == ("101", "103", "102")
    assert result["buyUSDT"] == "400" and result["sellUSDT"] == "200"
    assert abs(Decimal(result["flow"]) * 3 - 1) < Decimal("1e-24")
    assert Decimal(result["imbalance"]) == Decimal("0.5")
    assert Decimal(result["changeBps"]) == 200
    assert abs(Decimal(result["spreadBps"]) * 102 - 20000) < Decimal("1e-20")
    with localcontext(prec=4):
        assert window(tmp_path) == result

    def future_change(b, t):
        t[-1][2]["data"]["q"] = "700"
        b[-1][2]["data"]["b"][0][1] = "123"

    other = tmp_path / "other"
    other.mkdir()
    fixture(other, future_change)
    assert result == window(other)
    changed = tmp_path / "changed"
    changed.mkdir()
    fixture(changed, lambda b, t: t[0][2]["data"].update(q="1.1"))
    assert result["digest"] != window(changed)["digest"]


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda b, t: b[1][2].update(_epoch="other"), "DEPTH_EPOCH_BREAK"),
        (lambda b, t: t[2][2].update(_epoch="other"), "AGG_EPOCH_BREAK"),
        (lambda b, t: b[1][2]["data"].update(pu=1), "DEPTH_ID_GAP"),
        (lambda b, t: t[1][2]["data"].update(a=4), "AGG_ID_GAP"),
        (lambda b, t: t[1][2]["data"].update(f=3), "AGG_TRADE_RANGE"),
        (lambda b, t: t[2][2]["data"].update(m=0), "AGG_INVALID_SIDE"),
        (lambda b, t: b[2][2]["data"].update(E=START + 1701), "DEPTH_DELIVERY"),
        (lambda b, t: t[1][2]["data"].update(T=START - 201), "AGG_DELIVERY"),
        (lambda b, t: b[1][2]["data"].update(b=[["102", "1"]]), "INVALID_FLOW_DEPTH"),
        (lambda b, t: b[1][2]["data"].update(b=[["90", "1"], ["91", "1"]]), "INVALID_FLOW_DEPTH"),
        (lambda b, t: t[0][2]["data"].update(q="-1"), "INVALID_FLOW_DECIMAL"),
        (lambda b, t: t[1][2]["data"].update(q="NaN"), "INVALID_FLOW_DECIMAL"),
        (lambda b, t: b.pop(-1), "DEPTH_NOT_FLUSHED"),
        (lambda b, t: t.pop(-1), "AGG_NOT_FLUSHED"),
        (lambda b, t: t.pop(-2), "AGG_RECEIPT_GAP"),
        (lambda b, t: b.pop(-2), "DEPTH_RECEIPT_GAP"),
        (lambda b, t: t.__delitem__(slice(0, 3)), "AGG_EMPTY"),
    ],
)
def test_tape_discontinuity_is_not_signal(tmp_path, mutate, reason):
    fixture(tmp_path, mutate)
    with pytest.raises(ValueError, match=reason):
        window(tmp_path)


def test_window_requires_closed_and_valid_clock(tmp_path, monkeypatch):
    import time

    fixture(tmp_path)
    monkeypatch.setattr(time, "time_ns", lambda: END * MS - 1)
    with pytest.raises(ValueError, match="FLOW_NOT_CLOSED"):
        window(tmp_path)
    monkeypatch.setattr(time, "time_ns", lambda: END * MS)
    assert window(tmp_path)["endMs"] == END
    for args in [(END, True, 1000), (END, 2, 0), (END, "2", 500), (0, 2, 1)]:
        with pytest.raises(ValueError, match="INVALID_FLOW_WINDOW"):
            read(tmp_path, SYMBOL, *args)


def test_equal_timestamps_and_corrupted_storage_must_not_score(tmp_path):
    def simultaneous(b, t):
        t[1][0] = t[0][0]
        t[1][2]["data"].update(E=START, T=START)

    fixture(tmp_path, simultaneous)
    with pytest.raises(ValueError, match="AGG_RECEIPT_GAP"):
        window(tmp_path)
    with closing(tape.writer(tmp_path)) as db, db:
        db.execute("UPDATE blocks SET payload=x'1234' WHERE source='public'")
    with pytest.raises(ValueError, match="TAPE_CORRUPT"):
        window(tmp_path)


def test_receipt_age_is_not_rounded_down_to_a_whole_millisecond(tmp_path):
    def late(b, t):
        t[1][0] += 1
        t[1][2]["data"].update(T=START - 200)

    fixture(tmp_path, late)
    with pytest.raises(ValueError, match="AGG_DELIVERY"):
        window(tmp_path)


def test_missing_or_nonfinite_source_packets_report_a_stable_code(tmp_path):
    with pytest.raises(ValueError, match="FLOW_STORAGE_ERROR"):
        window(tmp_path)
    fixture(tmp_path, lambda b, t: t[0][2]["data"].update(q=float("nan")))
    with pytest.raises(ValueError, match="INVALID_FLOW_PACKET"):
        window(tmp_path)
