from ordivon_capital.trading.binance_key_permission import attest
from ordivon_capital.trading.execution_reconciliation import reconcile_fix_intent
from ordivon_capital.trading.private_reality import normalize_binance_usdm_observer

GRANTS = {
    "enableReading": True,
    "enableSpotAndMarginTrading": False,
    "enableFutures": False,
    "enableWithdrawals": False,
    "permitsUniversalTransfer": False,
    "enableInternalTransfer": False,
    "enableFixApiTrade": False,
}


def envelope(restrictions):
    return {
        "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
        "externalFinancialWriteAttempted": False,
        "credentialRestrictions": restrictions,
        "calls": {
            "account_information_v3": {"ok": True, "data": {}},
            "futures_account_balance_v3": {"ok": True, "data": []},
            "position_information_v3": {"ok": True, "data": []},
            "current_all_open_orders": {"ok": True, "data": []},
            "account_trade_list": {"ok": True, "data": []},
        },
    }


def test_one_account_snapshot_keeps_independent_capability_facts():
    for transfer in (True, False):
        grants = dict(GRANTS, enableFutures=True, permitsUniversalTransfer=transfer)
        x = normalize_binance_usdm_observer(envelope(attest(grants)))
        assert x["permissionStanding"] == x["readAuthorityStanding"] == "READ_ATTESTED"
        assert x["credentialObservedGrants"] == grants
        assert x["executionAdmitted"] is False


def test_unavailable_attestation_never_upgrades_to_read_only():
    x = normalize_binance_usdm_observer(
        envelope({"standing": "ATTESTATION_UNAVAILABLE", "observed": {}, "class": "UNATTESTED"})
    )
    assert x["permissionStanding"] == "USER_DATA_GET_VERIFIED"
    assert x["readAuthorityStanding"] == "UNATTESTED"
    assert x["credentialObservedGrants"] is None


def test_attested_read_authority_unblocks_reconciliation():
    intent = {
        "protocol": "FIX.4.4",
        "msgType": "D",
        "exDestination": "BINANCE",
        "symbol": "BTCUSDT",
        "clOrdId": "c1",
        "orderQty": "0.1",
    }
    reality = {
        "venue": "BINANCE",
        "readAuthorityStanding": "READ_ATTESTED",
        "permissionStanding": "ORDER_CAPABLE_READ_ATTESTED",
        "externalFinancialWriteAttempted": False,
        "openOrders": [
            {
                "clientOrderId": "c1",
                "venueOrderId": "1",
                "instrumentId": "BTCUSDT",
                "status": "NEW",
                "originalQty": "0.1",
                "executedQty": "0",
            }
        ],
        "orderHistory": [],
        "fills": [],
        "coverage": {"fillsComplete": True},
    }
    result = reconcile_fix_intent(intent=intent, reality=reality)
    assert result["standing"] == "PARTIAL_OPEN"
    assert result["reservationResolution"] == "NO_MUTATION"


def test_unattested_read_authority_still_yields_unknown():
    intent = {
        "protocol": "FIX.4.4",
        "msgType": "D",
        "exDestination": "BINANCE",
        "symbol": "BTCUSDT",
        "clOrdId": "c1",
        "orderQty": "0.1",
    }
    reality = {
        "venue": "BINANCE",
        "readAuthorityStanding": "UNATTESTED",
        "permissionStanding": "USER_DATA_GET_VERIFIED",
        "externalFinancialWriteAttempted": False,
        "openOrders": [],
        "orderHistory": [],
        "fills": [],
        "coverage": {"fillsComplete": True},
    }
    assert reconcile_fix_intent(intent=intent, reality=reality)["standing"] == "UNKNOWN"


def _spot_envelope(observed):
    return {
        "status": "success",
        "extensions": {
            "externalFinancialWriteAttempted": False,
            "credentialRestrictions": attest(observed),
        },
        "calls": {"account_get_account": {"ok": True, "response": {"data": {"balances": []}}}},
    }


def test_spot_reports_grants_without_turning_transfer_into_a_read_block():
    from ordivon_capital.trading.private_reality import normalize_binance_observer

    clean = normalize_binance_observer(
        _spot_envelope(
            {
                "enableReading": True,
                "enableSpotAndMarginTrading": False,
                "enableWithdrawals": False,
                "permitsUniversalTransfer": False,
                "enableInternalTransfer": False,
            }
        )
    )
    assert clean["permissionStanding"] == "READ_ATTESTED"

    transferring = normalize_binance_observer(
        _spot_envelope(
            {
                "enableReading": True,
                "enableSpotAndMarginTrading": False,
                "enableWithdrawals": False,
                "permitsUniversalTransfer": True,
            }
        )
    )
    assert transferring["permissionStanding"] == "READ_ATTESTED"
    assert transferring["credentialObservedGrants"]["permitsUniversalTransfer"] is True


_ORDER_ROW = {
    "order_id": 42,
    "client_order_id": "c1",
    "symbol": "BTCUSDT",
    "status": "FILLED",
    "orig_qty": "0.1",
    "executed_qty": "0.1",
    "price": "0",
    "side": "BUY",
    "position_side": "BOTH",
    "type": "MARKET",
    "time_in_force": "GTC",
    "reduce_only": False,
    "close_position": False,
    "time": 1,
    "update_time": 2,
}

_TRADE_ROW = {
    "id": 7,
    "order_id": 42,
    "symbol": "BTCUSDT",
    "qty": "0.1",
    "price": "100",
    "commission": "0.01",
    "commission_asset": "USDT",
    "side": "BUY",
}


def _usdm_envelope(*, exact, order=None, trades=()):
    calls = {
        "account_information_v3": {"ok": True, "data": {}},
        "futures_account_balance_v3": {"ok": True, "data": []},
        "position_information_v3": {"ok": True, "data": []},
        "current_all_open_orders": {"ok": True, "data": []},
        "account_trade_list": {"ok": True, "data": list(trades)},
    }
    envelope = {
        "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
        "externalFinancialWriteAttempted": False,
        "credentialRestrictions": attest(dict(GRANTS, enableFutures=True)),
        "calls": calls,
        "exactLookup": exact,
    }
    if order is not None:
        envelope["calls"]["query_order"] = {"ok": True, "data": order}
    return envelope


def _intent():
    return {
        "protocol": "FIX.4.4",
        "msgType": "D",
        "exDestination": "BINANCE",
        "symbol": "BTCUSDT",
        "clOrdId": "c1",
        "orderQty": "0.1",
    }


def test_exact_lookup_order_is_visible_to_reconciliation():
    envelope = _usdm_envelope(
        exact={
            "venue": "BINANCE",
            "clientOrderId": "c1",
            "authoritative": True,
            "querySucceeded": True,
            "orderFound": True,
            "fillFound": True,
            "venueOrderId": "42",
        },
        order=_ORDER_ROW,
        trades=[_TRADE_ROW],
    )
    snap = normalize_binance_usdm_observer(envelope)
    assert [row["venueOrderId"] for row in snap["orderHistory"]] == ["42"]
    assert snap["exactLookup"]["orderFound"] is True


def test_negative_lookup_cannot_prove_no_effect():
    envelope = _usdm_envelope(
        exact={
            "venue": "BINANCE",
            "clientOrderId": "c1",
            "authoritative": True,
            "querySucceeded": True,
            "orderFound": False,
            "fillFound": False,
        }
    )
    snap = normalize_binance_usdm_observer(envelope)
    result = reconcile_fix_intent(intent=_intent(), reality=snap)
    assert result["standing"] == "UNKNOWN"
    assert result["reservationResolution"] == "NO_MUTATION"


def test_exact_lookup_reaches_positive_execution_with_fills():
    envelope = _usdm_envelope(
        exact={
            "venue": "BINANCE",
            "clientOrderId": "c1",
            "authoritative": True,
            "querySucceeded": True,
            "orderFound": True,
            "fillFound": True,
            "fillsComplete": True,
            "venueOrderId": "42",
        },
        order=_ORDER_ROW,
        trades=[_TRADE_ROW],
    )
    snap = normalize_binance_usdm_observer(envelope)
    result = reconcile_fix_intent(intent=_intent(), reality=snap)
    assert result["standing"] == "POSITIVE_EXECUTION"
    assert result["matchedFillCount"] == 1


def test_binance_snapshot_is_a_single_qualification_input():
    from pathlib import Path

    from ordivon_capital.governance.live_test_account import evaluate_live_test_account

    root = Path(__file__).resolve().parents[1]
    payload = envelope(attest(dict(GRANTS, enableFutures=True, permitsUniversalTransfer=True)))
    for expected in (True, False):
        reality = normalize_binance_usdm_observer(payload)
        decision = evaluate_live_test_account(
            repo=root,
            config_path=root / "config/execution_policy.json",
            reality=reality,
            quote_asset="USDT",
            clock_passed=True,
            reconciliation_healthy=True,
            venue_min_notional="5",
            max_test_notional="1",
        )
        assert decision["accountAdmitted"] is expected
        assert not decision["orderSendable"] and not decision["transferAuthorized"]
        payload["credentialRestrictions"]["standing"] = "ATTESTATION_UNAVAILABLE"
