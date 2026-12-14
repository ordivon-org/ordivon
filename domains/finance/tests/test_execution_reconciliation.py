import pytest

from ordivon_capital.trading.execution_reconciliation import (
    ReconciliationError,
    reconcile_fix_intent,
)

INTENT={'protocol':'FIX.4.4','msgType':'D','clOrdId':'C-1','exDestination':'BINANCE','symbol':'BTCUSDT','orderQty':'0.1'}

def reality(*, orders=None, history=None, fills=None, permission='READ_ONLY_VERIFIED', fills_complete=True):
 return {'venue':'BINANCE','permissionStanding':permission,'openOrders':orders or [],'orderHistory':history or [],'fills':fills or [],'coverage':{'fillsComplete':fills_complete},'externalFinancialWriteAttempted':False}

def order(status='NEW',executed='0',oid='1'):
 return {'venueOrderId':oid,'clientOrderId':'C-1','instrumentId':'BTCUSDT','status':status,'originalQty':'0.1','executedQty':executed,'price':'50000'}

def fill(oid='1'):
 return {'venueTradeId':'7','venueOrderId':oid,'instrumentId':'BTCUSDT','qty':'0.1','price':'50010'}

def test_fill_consumes_effect_authority():
 x=reconcile_fix_intent(intent=INTENT,reality=reality(history=[order('FILLED','0.1')],fills=[fill()]))
 assert x['standing']=='POSITIVE_EXECUTION'; assert x['reservationResolution']=='POST_PENDING_TRANSFER'
 assert x['fixLifecycle']['execType']=='F'; assert x['fixLifecycle']['ordStatus']=='2'

def test_open_order_retains_effect_authority():
 x=reconcile_fix_intent(intent=INTENT,reality=reality(orders=[order('NEW','0')]))
 assert x['standing']=='PARTIAL_OPEN'; assert x['reservationResolution']=='NO_MUTATION'
 assert x['fixLifecycle']['ordStatus']=='0'

def test_terminal_zero_fill_releases_only_with_complete_fill_query():
 x=reconcile_fix_intent(intent=INTENT,reality=reality(history=[order('CANCELED','0')],fills_complete=True))
 assert x['standing']=='RECONCILED_ZERO_FILL_TERMINAL'; assert x['reservationResolution']=='VOID_PENDING_TRANSFER'
 y=reconcile_fix_intent(intent=INTENT,reality=reality(history=[order('CANCELED','0')],fills_complete=False))
 assert y['reservationResolution']=='NO_MUTATION'

def test_absence_from_snapshot_is_unknown_not_no_effect():
 x=reconcile_fix_intent(intent=INTENT,reality=reality())
 assert x['standing']=='UNKNOWN'; assert x['reservationResolution']=='NO_MUTATION'

def test_single_negative_lookup_retains_reservation():
 exact={'venue':'BINANCE','clientOrderId':'C-1','authoritative':True,'querySucceeded':True,'orderFound':False,'fillFound':False}
 x=reconcile_fix_intent(intent=INTENT,reality=reality(),exact_lookup=exact)
 assert x['standing']=='UNKNOWN'; assert x['reservationResolution']=='NO_MUTATION'

def test_unverified_private_read_permission_retains():
 x=reconcile_fix_intent(intent=INTENT,reality=reality(permission='NOT_VERIFIED'))
 assert x['standing']=='UNKNOWN'; assert x['reservationResolution']=='NO_MUTATION'


def test_partial_fill_cannot_consume_entire_reservation():
    observed = dict(fill())
    observed["qty"] = "0.04"
    x = reconcile_fix_intent(
        intent=INTENT,
        reality=reality(orders=[order("PARTIALLY_FILLED", "0.04")], fills=[observed]),
    )
    assert x["standing"] == "PARTIAL_EXECUTION_UNSETTLED"
    assert x["reservationResolution"] == "NO_MUTATION"
    assert x["matchedFillCount"] == 1
    assert x["fixLifecycle"]["cumQty"] == "0.04"
    assert x["fixLifecycle"]["leavesQty"] == "0.06"


def test_cancel_after_partial_fill_is_not_zero_fill_cancellation():
    x = reconcile_fix_intent(
        intent=INTENT, reality=reality(
            history=[order("CANCELED", "0.04")],
            fills=[dict(fill(), qty="0.04")],
        ),
    )
    assert x["standing"] == "RECONCILED_PARTIAL_TERMINAL"
    assert x["reservationResolution"] == "POST_EXECUTED_RELEASE_REMAINDER"
    assert x["fixLifecycle"]["canceledQty"]=="0.06"
    assert x["fixLifecycle"]["leavesQty"]=="0"
    assert x["fixLifecycle"]["ordStatus"] == "4"


def test_filled_with_mismatched_intent_quantity_cannot_settle_full_reservation():
    modified = dict(INTENT, orderQty="0.2")
    x = reconcile_fix_intent(
        intent=modified, reality=reality(history=[order("FILLED", "0.1")], fills=[fill()]),
    )
    assert x["standing"] == "CONTRADICTORY"
    assert x["reservationResolution"] == "NO_MUTATION"


def test_filled_with_incomplete_reported_quantity_cannot_settle():
    x = reconcile_fix_intent(
        intent=INTENT, reality=reality(history=[order("FILLED", "0.04")],
                                      fills=[dict(fill(), qty="0.04")]),
    )
    assert x["standing"] == "CONTRADICTORY"
    assert x["reservationResolution"] == "NO_MUTATION"


def test_filled_with_conflicting_complete_fill_sum_cannot_settle():
    x = reconcile_fix_intent(
        intent=INTENT, reality=reality(
            history=[order("FILLED", "0.1")], fills=[dict(fill(), qty="0.04")],
            fills_complete=True,
        ),
    )
    assert x["standing"] == "CONTRADICTORY"
    assert x["reservationResolution"] == "NO_MUTATION"


def test_filled_with_two_complete_deduplicable_slices_settles():
    a = dict(fill(), qty="0.04")
    b = dict(fill(), venueTradeId="8", qty="0.06")
    x = reconcile_fix_intent(
        intent=INTENT, reality=reality(history=[order("FILLED", "0.1")], fills=[a, b]),
    )
    assert x["standing"] == "POSITIVE_EXECUTION"
    assert x["reservationResolution"] == "POST_PENDING_TRANSFER"
    assert x["matchedFillCount"] == 2


def test_reported_full_execution_without_fills_is_not_settlement_proof():
    x = reconcile_fix_intent(
        intent=INTENT,
        reality=reality(history=[order("FILLED", "0.1")], fills_complete=False),
    )
    assert x["standing"] == "AMBIGUOUS"
    assert x["reservationResolution"] == "NO_MUTATION"


def test_nonfinite_quantity_must_not_mutate_money():
    with pytest.raises(ReconciliationError, match="quantity"):
        reconcile_fix_intent(intent=INTENT, reality=reality(history=[order("FILLED", "NaN")]))


def test_reused_client_order_id_with_distinct_venue_order_ids_cannot_settle():
    x = reconcile_fix_intent(
        intent=INTENT,
        reality=reality(history=[order("FILLED", "0.1", oid="first"),
                                 order("FILLED", "0.1", oid="second")]),
    )
    assert x["standing"] == "AMBIGUOUS"
    assert x["reservationResolution"] == "NO_MUTATION"


def test_duplicate_venue_trade_ids_are_not_twice_counted_as_full_fill():
    first = dict(fill(), qty="0.05")
    second = dict(first)
    x = reconcile_fix_intent(
        intent=INTENT, reality=reality(history=[order("FILLED", "0.1")],
                                      fills=[first, second]),
    )
    assert x["standing"] == "CONTRADICTORY"
    assert x["reservationResolution"] == "NO_MUTATION"


@pytest.mark.parametrize(
    ("order_symbol", "fill_symbol"),
    (
        ("ETHUSDT", "BTCUSDT"),
        ("BTCUSDT", "ETHUSDT"),
        ("BTCUSDT.OKX", "BTCUSDT.BINANCE"),
        ("BTCUSDT.BINANCE", "BTCUSDT.OKX"),
        ("BTCUSDT.BINANCE", "ETHUSDT.BINANCE"),
    ),
)
def test_wrong_instrument_cannot_settle_reservation_even_when_trade_ids_and_qty_match(
    order_symbol, fill_symbol,
):
    """Venue order/trade identity is not sufficient without instrument identity."""
    observed_order = dict(order("FILLED", "0.1"), instrumentId=order_symbol)
    observed_fill = dict(fill(), instrumentId=fill_symbol)
    result = reconcile_fix_intent(
        intent=INTENT,
        reality=reality(history=[observed_order], fills=[observed_fill]),
    )
    assert result["standing"] == "CONTRADICTORY"
    assert result["reservationResolution"] == "NO_MUTATION"


@pytest.mark.parametrize("field,bad", [("side","SELL"),("positionSide","SHORT"),("accountRef","wrong")])
def test_wrong_economic_identity_never_settles(field,bad):
    terms=dict(side="BUY",positionSide="LONG",accountRef="account")
    expected=dict(INTENT,**terms)
    expected["side"]="1"
    actual=dict(order("FILLED","0.1"),**terms)
    trade=dict(fill(),**terms)
    trade[field]=bad
    x=reconcile_fix_intent(intent=expected,reality=reality(history=[actual],fills=[trade]))
    assert x["standing"]=="CONTRADICTORY"
    assert x["reservationResolution"]=="NO_MUTATION"


def test_missing_fill_coverage_keeps_partial_reservation():
    x=reconcile_fix_intent(intent=INTENT,reality=reality(history=[order("CANCELED","0.04")],
        fills=[dict(fill(),qty="0.04")],fills_complete=False))
    assert x["reservationResolution"]=="NO_MUTATION"


def test_incomplete_fill_page_cannot_settle_even_when_visible_qty_matches():
    x=reconcile_fix_intent(intent=INTENT,reality=reality(history=[order("FILLED","0.1")],fills=[fill()],fills_complete=False))
    assert x["reservationResolution"]=="NO_MUTATION"


def test_regressive_execution_snapshot_cannot_release_funds():
    x=reconcile_fix_intent(intent=INTENT,reality=reality(orders=[order("PARTIALLY_FILLED","0.01")],history=[order("CANCELED","0")]))
    assert x["standing"]=="CONTRADICTORY" and x["reservationResolution"]=="NO_MUTATION"


@pytest.mark.parametrize("bucket", ["openOrders", "orderHistory", "fills"])
def test_one_venue_order_cannot_witness_two_client_intents(bucket):
    row = order("FILLED", "0.1")
    trade = fill()  # The native trade list has no client ID; the order row binds it.
    snapshot = reality(history=[row], fills=[trade])
    if bucket == "fills":
        trade["clientOrderId"] = "other"
    else:
        snapshot[bucket].append(dict(row, clientOrderId="other"))
    result = reconcile_fix_intent(intent=INTENT, reality=snapshot)
    assert (result["standing"], result["reservationResolution"]) == ("CONTRADICTORY", "NO_MUTATION")


@pytest.mark.parametrize("oid", ["other", None])
def test_fill_naming_the_client_but_not_the_venue_order_cannot_be_discarded(oid):
    snapshot = reality(history=[order("CANCELED")], fills=[dict(fill(oid), clientOrderId="C-1")])
    result = reconcile_fix_intent(intent=INTENT, reality=snapshot)
    assert result["reservationResolution"] == "NO_MUTATION"


def test_conflicting_terminal_rows_do_not_settle_in_either_order():
    rows = [order("CANCELED"), order("FILLED", "0.1")]
    for history in (rows, rows[::-1]):
        out = reconcile_fix_intent(intent=INTENT, reality=reality(history=history, fills=[fill()]))
        assert out["standing"] == "CONTRADICTORY" and out["reservationResolution"] == "NO_MUTATION"


def test_unattributed_trade_is_not_proof_of_zero_fills():
    snapshot = reality(history=[order("CANCELED")], fills=[fill(None)])
    out = reconcile_fix_intent(intent=INTENT, reality=snapshot)
    assert out["standing"] == "AMBIGUOUS" and out["reservationResolution"] == "NO_MUTATION"


def test_mixed_symbol_account_trades_are_scoped_by_order_and_instrument():
    from ordivon_capital.trading.binance_key_permission import attest
    from ordivon_capital.trading.private_reality import normalize_binance_usdm_observer

    # Synthetic SDK rows through the actual observer. Neither trade has a client ID.
    row = dict(order_id=1, symbol="BTCUSDT", side="BUY")
    trade = dict(row, id=7, qty="0.1", price="50010")
    snapshot = normalize_binance_usdm_observer({
        "externalFinancialWriteAttempted": False,
        "credentialRestrictions": attest({"enableReading": True}),
        "exactLookup": dict(orderFound=True, venueOrderId="1", fillsComplete=True),
        "calls": {
            "query_order": dict(ok=True, data=dict(row, client_order_id="C-1", status="FILLED",
                                                   orig_qty="0.1", executed_qty="0.1")),
            "account_trade_list": dict(ok=True, data=[dict(trade, symbol="ETHUSDT"), trade]),
        },
    })
    assert len(snapshot["fills"]) == 2 and snapshot["coverage"]["fillsComplete"]
    for fills in (snapshot["fills"], snapshot["fills"][::-1]):
        out = reconcile_fix_intent(intent=INTENT, reality=dict(snapshot, fills=fills))
        assert (out["standing"], out["matchedFillCount"]) == ("POSITIVE_EXECUTION", 1)


@pytest.mark.parametrize("instrument", [None, "", " ", 42, [], "BTCUSDT.OKX"])
def test_malformed_or_wrong_venue_trade_does_not_disappear(instrument):
    for row, fills in ((order("CANCELED"), []), (order("FILLED", "0.1"), [fill()])):
        for oid in ("1", None):
            suspect = dict(fill(oid), instrumentId=instrument)
            snapshot = reality(history=[row], fills=[suspect, *fills])
            out = reconcile_fix_intent(intent=INTENT, reality=snapshot)
            assert out["reservationResolution"] == "NO_MUTATION"


def test_cross_symbol_trade_claiming_the_same_client_is_conflicting_evidence():
    foreign = dict(fill(), instrumentId="ETHUSDT", clientOrderId="C-1")
    snapshot = reality(history=[order("FILLED", "0.1")], fills=[fill(), foreign])
    assert reconcile_fix_intent(intent=INTENT, reality=snapshot)["reservationResolution"] == "NO_MUTATION"
