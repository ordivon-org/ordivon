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

