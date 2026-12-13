from contextlib import closing

import pytest

from ordivon_capital.applications.finance_p0 import MS, read_tape, replay, tape_status
from ordivon_capital.markets import usdm_tape as tape

S = "QQQUSDT"
K = "depth20@100ms"
NAME = S.lower() + "@" + K
T = 1797173680000
SPEC = dict(
    symbol=S,
    side="LONG",
    entry_ms=T + 50,
    exit_ms=T + 350,
    quantity="0.1",
    latency_ms=10,
    depth_fraction="1",
    max_gap_ms=1000,
    entry_limit="101",
    exit_limit="99",
    planned_risk_usdt="0.1",
)


def event(i, offset=None, delay=5):
    ms = T + (i - 1) * 100 if offset is None else T + offset
    return [
        ms * MS,
        ms * MS - 30,
        {
            "stream": NAME,
            "data": dict(
                e="depthUpdate",
                E=ms - delay,
                T=ms - delay,
                s=S,
                U=i,
                u=i,
                pu=i - 1,
                b=[["100.00", "1.00"]],
                a=[["100.01", "1.00"]],
            ),
        },
    ]


def rules(s):
    lot = dict(minQty="0.01", stepSize="0.01", maxQty="100")
    return dict(
        symbol=s,
        baseAsset=s[:-4],
        marginAsset="USDT",
        quoteAsset="USDT",
        status="TRADING",
        contractType="TRADIFI_PERPETUAL",
        underlyingType="EQUITY",
        timeInForce=["IOC"],
        orderTypes=["LIMIT"],
        filters=[dict(filterType=f, **lot) for f in ("LOT_SIZE", "MARKET_LOT_SIZE")]
        + [
            dict(filterType="PRICE_FILTER", minPrice="0.01", maxPrice="20000", tickSize="0.01"),
            dict(filterType="MIN_NOTIONAL", notional="5"),
        ],
    )


def contracts(db):
    tape.archive_contracts(
        db,
        T * MS - 1,
        {
            s: dict(instrument=rules(s), takerFee="0.0004", feeObservedMs=T - 500)
            for s in ("QQQUSDT", "SPYUSDT", "UVXYUSDT")
        },
    )


def test_index_is_atomic_recoverable_and_idempotent(tmp_path):
    with closing(tape.writer(tmp_path)) as db:
        tape.health(db, "public", "RECEIVING", "a")
        invalid = event(2)
        invalid[-1]["data"]["s"] = "SPYUSDT"
        with pytest.raises(ValueError, match="STREAM_MISMATCH"):
            tape.commit(db, "public", "a", [event(1), invalid])
        assert db.execute("select count(*) from blocks").fetchone() == (0,)
        tape.commit(db, "public", "a", [event(1), event(2), event(4, delay=3000)])
        with db:
            db.execute("DELETE FROM delivery")
    for _ in range(2):
        tape.writer(tmp_path).close()
        r = tape.status(tmp_path, (T + 400) * MS)["streams"][NAME]
        assert (r["events"], r["gaps"], r["delivery"]["observed"], r["delivery"]["over_2s"]) == (
            3,
            1,
            3,
            1,
        )
        assert r["state"] == "DELIVERY_LAG"


def test_interval_cursor_and_integrity(tmp_path):
    with closing(tape.writer(tmp_path)) as db:
        tape.commit(db, "public", "a", [event(1), event(2), event(3, 100), event(4)])
        page = read_tape(tmp_path, S, K, (T + 100) * MS, (T + 300) * MS, 1)
        assert page["entries"][0]["id"] == 2
        tail = read_tape(
            tmp_path, S, K, int(page["nextStartNs"]), (T + 300) * MS, 1, page["nextAfterId"]
        )
        assert tail["entries"][0]["id"] == 3 and tail["nextStartNs"] is None
        with db:
            db.execute("UPDATE blocks SET payload=x'1234'")
        with pytest.raises(ValueError, match="TAPE_CORRUPT"):
            read_tape(tmp_path, S, K, T * MS, (T + 400) * MS)


@pytest.mark.parametrize(
    "epoch,skip,reason",
    [("a", 0, None), ("b", 0, "EXIT_EPOCH_BREAK"), ("a", 1, "EXIT_UPDATE_CHAIN_GAP")],
)
def test_causal_replay_across_reopen(tmp_path, epoch, skip, reason):
    assert "TAPE_UNINITIALIZED" in tape_status(tmp_path)["issues"]
    with closing(tape.writer(tmp_path)) as db:
        contracts(db)
        tape.commit(db, "public", "a", [event(1), event(2)])
    with closing(tape.writer(tmp_path)) as db:
        tape.health(db, "public", "RECEIVING", epoch)
        tape.commit(db, "public", epoch, [event(i + skip, (i - 1) * 100) for i in (3, 4, 5)])
    row = tape.status(tmp_path, (T + 500) * MS)["streams"][NAME]
    assert (row["events"], row["reconnects"], row["gaps"]) == (5, int(epoch != "a"), skip)
    result = replay(SPEC, tmp_path)
    assert result == replay(SPEC, tmp_path)
    assert result["contractDigest"] and not result["financialWrites"]
    if reason:
        assert (
            result["state"] == "INCOMPLETE"
            and reason in result["reasons"]
            and result["netUSDT"] is None
        )
    else:
        assert result["state"] == "CLOSED" and result["netUSDT"] == "-0.0090004"


def test_fee_evidence_not_backdated(tmp_path):
    with closing(tape.writer(tmp_path)) as db:
        contracts(db)
    with pytest.raises(ValueError, match="NO_POINT_IN_TIME_CONTRACT"):
        tape.contract_at(tmp_path, S, T * MS - 2)
    with pytest.raises(ValueError, match="CONTRACT_STALE"):
        tape.contract_at(tmp_path, S, T * MS + 3600 * 10**9)
    result = replay(SPEC | dict(entry_ms=T - 100), tmp_path)
    assert result["state"] == "INCOMPLETE" and result["netUSDT"] is None


def test_replay_accepts_bound_registration_or_standalone_spec(monkeypatch):
    from ordivon_capital.applications import finance_p0

    monkeypatch.setattr(finance_p0, "replay", lambda plan: plan)
    assert finance_p0.execute("replay", SPEC)["experiment"] == "0" * 64
    bound = finance_p0.execute("replay", SPEC | dict(experiment="a" * 64))
    assert bound["experiment"] == "a" * 64
    assert finance_p0.execute("replay", bound) == bound
