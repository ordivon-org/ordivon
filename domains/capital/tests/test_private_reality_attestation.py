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


def test_attested_read_authority_is_reported_as_a_fact_not_a_verdict():
    x = normalize_binance_usdm_observer(envelope(attest(GRANTS)))
    assert x["permissionStanding"] == "READ_ATTESTED"
    assert x["readAuthorityStanding"] == "READ_ATTESTED"
    assert x["offVenueEgress"] == "OFF_VENUE_EGRESS_ABSENT"
    assert x["credentialObservedGrants"]["enableReading"] is True
    assert x["executionAdmitted"] is False


def test_futures_grant_does_not_change_read_authority():
    # A USD-M reader necessarily carries enableFutures. Authority is what the venue
    # attested, not a role name derived from it.
    x = normalize_binance_usdm_observer(envelope(attest(dict(GRANTS, enableFutures=True))))
    assert x["permissionStanding"] == "READ_ATTESTED"
    assert x["readAuthorityStanding"] == "READ_ATTESTED"
    assert x["offVenueEgress"] == "OFF_VENUE_EGRESS_ABSENT"
    assert x["executionAdmitted"] is False


def test_transfer_grants_are_facts_and_only_withdrawals_open_egress():
    transfer_only = dict(GRANTS, enableSpotAndMarginTrading=True, permitsUniversalTransfer=True)
    x = normalize_binance_usdm_observer(envelope(attest(transfer_only)))
    assert x["permissionStanding"] == "READ_ATTESTED"
    assert x["offVenueEgress"] == "OFF_VENUE_EGRESS_ABSENT"

    withdrawing = normalize_binance_usdm_observer(
        envelope(attest(dict(GRANTS, enableWithdrawals=True)))
    )
    assert withdrawing["offVenueEgress"] == "OFF_VENUE_EGRESS_POSSIBLE"
    # Egress is still only a fact: the snapshot never becomes a policy verdict.
    assert withdrawing["permissionStanding"] == "READ_ATTESTED"


def test_unavailable_attestation_never_upgrades_to_read_attested():
    x = normalize_binance_usdm_observer(
        envelope({"standing": "ATTESTATION_UNAVAILABLE", "observed": {}})
    )
    assert x["permissionStanding"] == "USER_DATA_GET_VERIFIED"
    assert x["readAuthorityStanding"] == "READ_UNATTESTED"
    assert x["offVenueEgress"] == "OFF_VENUE_EGRESS_UNKNOWN"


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
            "credentialRestrictions": {"standing": "ATTESTED", "observed": observed},
        },
        "calls": {
            "account_get_account": {"ok": True, "response": {"data": {"balances": []}}}
        },
    }


def test_spot_lane_reads_the_same_authority_record():
    from ordivon_capital.trading.private_reality import normalize_binance_observer

    clean = normalize_binance_observer(_spot_envelope({
        "enableReading": True,
        "enableSpotAndMarginTrading": False,
        "enableWithdrawals": False,
        "permitsUniversalTransfer": False,
        "enableInternalTransfer": False,
    }))
    assert clean["permissionStanding"] == "READ_ATTESTED"
    assert clean["offVenueEgress"] == "OFF_VENUE_EGRESS_ABSENT"

    # A transfer grant is a fact, not a permission verdict; only withdrawals open egress.
    transferring = normalize_binance_observer(_spot_envelope({
        "enableReading": True,
        "enableSpotAndMarginTrading": False,
        "enableWithdrawals": False,
        "permitsUniversalTransfer": True,
    }))
    assert transferring["permissionStanding"] == "READ_ATTESTED"
    assert transferring["offVenueEgress"] == "OFF_VENUE_EGRESS_ABSENT"

    withdrawing = normalize_binance_observer(_spot_envelope({
        "enableReading": True,
        "enableWithdrawals": True,
    }))
    assert withdrawing["offVenueEgress"] == "OFF_VENUE_EGRESS_POSSIBLE"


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


def test_exact_lookup_proves_no_effect():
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
    assert result["standing"] == "PROVEN_NO_EFFECT"
    assert result["reservationResolution"] == "VOID_PENDING_TRANSFER"


def test_exact_lookup_reaches_positive_execution_with_fills():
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
    result = reconcile_fix_intent(intent=_intent(), reality=snap)
    assert result["standing"] == "POSITIVE_EXECUTION"
    assert result["matchedFillCount"] == 1


