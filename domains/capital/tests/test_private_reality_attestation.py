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


def test_attested_read_only_key_verifies_permission_from_the_venue():
    x = normalize_binance_usdm_observer(envelope(attest(GRANTS)))
    assert x["permissionStanding"] == "READ_ONLY_VERIFIED"
    assert x["readAuthorityStanding"] == "READ_ATTESTED"
    assert x["credentialClass"] == "OBSERVER_READ_ONLY"
    assert x["credentialFundSafe"] is True
    assert x["executionAdmitted"] is False


def test_order_capable_fund_safe_key_is_read_attested_not_read_only():
    # A USD-M reader necessarily carries enableFutures; it must not be forced
    # into a "read-only" label it can never earn at the venue.
    x = normalize_binance_usdm_observer(envelope(attest(dict(GRANTS, enableFutures=True))))
    assert x["permissionStanding"] == "ORDER_CAPABLE_READ_ATTESTED"
    assert x["readAuthorityStanding"] == "READ_ATTESTED"
    assert x["credentialFundSafe"] is True
    assert x["executionAdmitted"] is False


def test_key_that_can_move_funds_is_non_compliant_not_read_only():
    grants = dict(GRANTS, enableSpotAndMarginTrading=True, permitsUniversalTransfer=True)
    x = normalize_binance_usdm_observer(envelope(attest(grants)))
    assert x["permissionStanding"] == "NON_COMPLIANT_KEY"
    assert x["credentialClass"] == "MIXED_NON_COMPLIANT"
    assert x["credentialFundSafe"] is False
    assert x["readAuthorityStanding"] == "READ_ATTESTED"


def test_unavailable_attestation_never_upgrades_to_read_only():
    x = normalize_binance_usdm_observer(
        envelope({"standing": "ATTESTATION_UNAVAILABLE", "observed": {}, "class": "UNATTESTED"})
    )
    assert x["permissionStanding"] == "USER_DATA_GET_VERIFIED"
    assert x["readAuthorityStanding"] == "UNATTESTED"
    assert x["credentialClass"] == "UNATTESTED"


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
            "credentialRestrictions": {"safe": True, "observed": observed},
        },
        "calls": {
            "account_get_account": {"ok": True, "response": {"data": {"balances": []}}}
        },
    }


def test_spot_observer_requires_fund_safety_not_only_read_only():
    from ordivon_capital.trading.private_reality import normalize_binance_observer

    clean = normalize_binance_observer(_spot_envelope({
        "enableReading": True,
        "enableSpotAndMarginTrading": False,
        "enableWithdrawals": False,
        "permitsUniversalTransfer": False,
        "enableInternalTransfer": False,
    }))
    assert clean["permissionStanding"] == "READ_ONLY_VERIFIED"
    assert clean["credentialFundSafe"] is True

    transferring = normalize_binance_observer(_spot_envelope({
        "enableReading": True,
        "enableSpotAndMarginTrading": False,
        "enableWithdrawals": False,
        "permitsUniversalTransfer": True,
    }))
    assert transferring["permissionStanding"] == "NOT_VERIFIED"
    assert transferring["credentialFundSafe"] is False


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
            "fillsComplete":True,
            "venueOrderId": "42",
        },
        order=_ORDER_ROW,
        trades=[_TRADE_ROW],
    )
    snap = normalize_binance_usdm_observer(envelope)
    result = reconcile_fix_intent(intent=_intent(), reality=snap)
    assert result["standing"] == "POSITIVE_EXECUTION"
    assert result["matchedFillCount"] == 1


