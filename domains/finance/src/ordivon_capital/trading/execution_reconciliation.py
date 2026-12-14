from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any


class ReconciliationError(ValueError):
    pass


# FIX lifecycle vocabulary only. Venue facts remain authoritative; FIX 4.4 remains a legacy wire profile.
_BINANCE_FIX = {
    'NEW': ('0', '0'),               # ExecType=New, OrdStatus=New
    'PARTIALLY_FILLED': ('F', '1'),  # ExecType=Trade, OrdStatus=PartiallyFilled
    'FILLED': ('F', '2'),            # ExecType=Trade, OrdStatus=Filled
    'PENDING_CANCEL': ('6', '6'),    # PendingCancel
    'CANCELED': ('4', '4'),          # Canceled
    'REJECTED': ('8', '8'),          # Rejected
    'EXPIRED_IN_MATCH': ('C', 'C'),
    'EXPIRED': ('C', 'C'),           # Expired
}
_OKX_FIX = {
    'live': ('0', '0'),
    'partially_filled': ('F', '1'),
    'filled': ('F', '2'),
    'canceled': ('4', '4'),
    'mmp_canceled': ('4', '4'),
}

_TERMINAL_ZERO = {('4', '4'), ('8', '8'), ('C', 'C')}


def _read_authority_attested(reality: dict[str, Any]) -> bool:
    """Provider-attested read authority; legacy READ_ONLY_VERIFIED snapshots still qualify."""
    return (
        reality.get('readAuthorityStanding') == 'READ_ATTESTED'
        or reality.get('permissionStanding') == 'READ_ONLY_VERIFIED'
    )


_RESOLUTION_BY_STANDING = {
    "UNKNOWN": "NO_MUTATION",
    "AMBIGUOUS": "NO_MUTATION",
    "PARTIAL_OPEN": "NO_MUTATION",
    "PARTIAL_EXECUTION_UNSETTLED": "NO_MUTATION",
    "CONTRADICTORY": "NO_MUTATION",
    "RECONCILED_PARTIAL_TERMINAL": "POST_EXECUTED_RELEASE_REMAINDER",
    # Historical issued proofs remain decodable. An order lookup cannot issue one.
    "PROVEN_NO_EFFECT": "VOID_PENDING_TRANSFER",
    "RECONCILED_ZERO_FILL_TERMINAL": "VOID_PENDING_TRANSFER",
    "POSITIVE_EXECUTION": "POST_PENDING_TRANSFER",
}


def reservation_resolution_for_standing(standing: str) -> str:
    try:
        return _RESOLUTION_BY_STANDING[standing]
    except KeyError as exc:
        raise ReconciliationError(f"unsupported reconciliation standing: {standing}") from exc


def _dec(value: Any) -> Decimal:
    try:
        result = Decimal(str(value if value is not None else '0'))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ReconciliationError(f'invalid quantity: {value!r}') from exc
    if not result.is_finite() or result < 0:
        raise ReconciliationError(f'invalid nonnegative finite quantity: {value!r}')
    return result


def _status_to_fix(venue: str, status: str | None) -> tuple[str | None, str | None]:
    if not status:
        return None, None
    if venue == 'BINANCE':
        return _BINANCE_FIX.get(status.upper(), (None, None))
    if venue == 'OKX':
        return _OKX_FIX.get(status.lower(), (None, None))
    raise ReconciliationError(f'unsupported venue: {venue}')


def _instruments(intent: dict[str, Any]) -> tuple[str, ...]:
    # Native private snapshots use BTCUSDT; Nautilus uses BTCUSDT.BINANCE.
    symbol = intent.get("symbol")
    venue = str(intent.get("exDestination") or "").upper()
    return (symbol, f"{symbol}.{venue}") if type(symbol) is str and symbol else ()


def venue_order_fills(
    trades: list[dict[str, Any]], intent: dict[str, Any], order_id: str,
) -> list[dict[str, Any]]:
    """Select the same exact instrument and venue order for proof and turnover."""
    instruments = _instruments(intent)
    return [
        row for row in trades if isinstance(row, dict)
        and str(row.get("venueOrderId")) == order_id and row.get("instrumentId") in instruments
    ]


def reconcile_fix_intent(
    *,
    intent: dict[str, Any],
    reality: dict[str, Any],
    exact_lookup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # A snapshot may carry its own provider-attested, client-order-scoped lookup;
    # use it unless the caller supplies a different one.
    if exact_lookup is None and isinstance(reality.get('exactLookup'), dict):
        exact_lookup = reality['exactLookup']

    if intent.get('protocol') != 'FIX.4.4' or intent.get('msgType') != 'D':
        raise ReconciliationError('intent must be FIX 4.4 NewOrderSingle')
    venue=str(intent.get('exDestination') or '').upper()
    if reality.get('venue') != venue:
        raise ReconciliationError('intent venue and reality venue differ')
    if reality.get('externalFinancialWriteAttempted') is not False:
        raise ReconciliationError('reality snapshot is not read-only evidence')
    if not _read_authority_attested(reality):
        standing='UNKNOWN'
        return _result(intent, venue, standing, None, [], 'private read permission not verified')


    clid=str(intent.get('clOrdId') or '')
    if not clid:
        raise ReconciliationError('FIX ClOrdID required')
    rows = [
        row for bucket in ("openOrders", "orderHistory")
        for row in reality.get(bucket) or [] if isinstance(row, dict)
    ]
    trades = [row for row in reality.get("fills") or [] if isinstance(row, dict)]
    orders = [row for row in rows if row.get("clientOrderId") == clid]
    order_ids = {str(r.get("venueOrderId") or "") for r in orders}
    candidates = [r for r in trades if r.get("venueOrderId") and str(r["venueOrderId"]) in order_ids]

    if len(order_ids) > 1:
        return _result(intent, venue, 'AMBIGUOUS', None, candidates,
                       'client order identity maps to multiple venue orders')
    if orders:
        # Positive partial execution is evidence of a fill, not proof that an
        # order-wide pending reservation can be posted in full.
        order = orders[-1]
        exec_type, ord_status = _status_to_fix(venue, order.get('status'))
        lifecycle = _lifecycle(order, exec_type, ord_status)
        oid = str(order.get("venueOrderId") or "")
        allowed_instruments = _instruments(intent)
        fills = venue_order_fills(candidates, intent, oid)
        # USD-M order IDs can repeat across symbols. Ignore only identifiable
        # other symbols, never missing instruments or an explicit client conflict.
        def other_symbol(row: dict[str, Any]) -> bool:
            symbol = row.get("instrumentId")
            return (
                venue == "BINANCE" and type(symbol) is str and symbol not in allowed_instruments
                and re.fullmatch(r"[A-Z0-9_]+(?:[.]BINANCE)?", symbol) is not None
            )

        foreign = [r for r in candidates if r.get("instrumentId") not in allowed_instruments]
        if (
            not allowed_instruments
            or any(row.get("instrumentId") not in allowed_instruments for row in orders)
            or (foreign and not fills and _dec(order.get("executedQty")) > 0)
            or any(r.get("clientOrderId") == clid or not other_symbol(r) for r in foreign)
        ):
            return _result(
                intent, venue, 'CONTRADICTORY', lifecycle, fills,
                'venue order/fill instrument differs from committed FIX intent',
            )
        for key in ("side","positionSide","accountRef","venueOrderId"):
            expected = intent.get(key)
            if expected is None:
                continue
            if key == "side":
                expected = {"1":"BUY","2":"SELL"}.get(expected,expected)
            for row in (*orders,*fills):
                actual=row.get(key,reality.get(key) if key=="accountRef" else None)
                if actual is None:
                    return _result(intent, venue, "AMBIGUOUS", lifecycle, fills, f"missing {key}")
                if key=="side":
                    actual=str(actual).upper()
                if str(actual)!=str(expected):
                    return _result(intent, venue, "CONTRADICTORY", lifecycle, fills, f"unmatched {key}")
        if not order.get("venueOrderId") or order.get("executedQty") is None:
            return _result(intent,venue,"AMBIGUOUS",lifecycle,fills,"missing venue identity or quantity")
        # Native account trades may omit clientOrderId. The matching order must
        # bind it uniquely; a contradictory ID must not be silently filtered out.
        if any(
            str(r.get("venueOrderId")) == oid and r.get("instrumentId") in allowed_instruments
            and r.get("clientOrderId") != clid for r in rows
        ) or any(r.get("clientOrderId", clid) != clid for r in fills):
            return _result(intent, venue, "CONTRADICTORY", lifecycle, fills,
                           "venue order maps to a different client intent")
        if any(r.get("clientOrderId") == clid and str(r.get("venueOrderId")) != oid for r in trades):
            return _result(intent, venue, "CONTRADICTORY", lifecycle, fills,
                           "client trade does not bind the venue order")
        if any(not r.get("venueOrderId") and not other_symbol(r) for r in trades):
            return _result(intent, venue, "AMBIGUOUS", lifecycle, fills,
                           "trade without a venue order cannot establish complete coverage")
        requested = _dec(intent.get('orderQty'))
        original = _dec(order.get('originalQty'))
        executed = _dec(order.get('executedQty'))
        if requested <= 0 or original != requested or executed > original:
            return _result(intent, venue, 'CONTRADICTORY', lifecycle, fills,
                           'order amount differs from committed intent or exceeds original')

        complete=(reality.get("coverage") or {}).get("fillsComplete") is True
        if any(_dec(r.get("executedQty"))>executed or _dec(r.get("originalQty"))!=requested for r in orders):
            return _result(intent,venue,"CONTRADICTORY",lifecycle,fills,"inconsistent order history")
        for row in orders[:-1]:
            prior = _status_to_fix(venue, row.get("status"))
            if (prior in _TERMINAL_ZERO or prior[1] == "2") and (
                prior != (exec_type, ord_status) or _dec(row.get("executedQty")) != executed
            ):
                return _result(intent, venue, "CONTRADICTORY", lifecycle, fills,
                               "conflicting terminal order history")
        if fills:
            trade_ids = [row.get('venueTradeId') for row in fills]
            if any(not isinstance(t, str) or not t.strip() for t in trade_ids) or len(set(trade_ids)) != len(trade_ids):
                return _result(intent, venue, 'CONTRADICTORY', lifecycle, fills,
                               'venue trade identity absent or duplicated')
            amounts = [_dec(row.get('qty')) for row in fills]
            if any(amount <= 0 for amount in amounts):
                return _result(intent, venue, 'CONTRADICTORY', lifecycle, fills,
                               'fill quantity must be positive')
            fill_sum = sum(amounts, Decimal('0'))
            if fill_sum > executed or (complete and fill_sum != executed):
                return _result(intent, venue, 'CONTRADICTORY', lifecycle, fills,
                               'venue fill quantity contradicts cumulative execution')
            if fill_sum < executed:
                return _result(intent, venue, 'AMBIGUOUS', lifecycle, fills,
                               'incomplete fill coverage; complete reconciliation required')

        if ord_status == '2':
            if executed == original and (not fills or not complete):
                return _result(intent, venue, 'AMBIGUOUS', lifecycle, fills,
                               'filled order report lacks complete per-trade execution evidence')
            if executed == original:
                return _result(intent, venue, 'POSITIVE_EXECUTION', lifecycle, fills,
                               'venue reports fully filled intent with reconciled trade quantities')
            return _result(intent, venue, 'CONTRADICTORY', lifecycle, fills,
                           'FILLED status contradicts incomplete executed quantity')
        if executed > 0:
            if ord_status=="8" or (ord_status in {"0","1","4","6","C"} and executed==requested):
                return _result(intent,venue,"CONTRADICTORY",lifecycle,fills,"invalid terminal quantities")
            if (exec_type,ord_status) in _TERMINAL_ZERO and fills and complete:
                return _result(intent,venue,"RECONCILED_PARTIAL_TERMINAL",lifecycle,fills,
                               "post actual fills and release only the remainder")
            return _result(intent, venue, 'PARTIAL_EXECUTION_UNSETTLED', lifecycle, fills,
                           'positive partial execution; whole reservation remains unresolved')
        if ord_status == '1':
            return _result(intent, venue, 'CONTRADICTORY', lifecycle, fills,
                           'partially filled status has no executed quantity')
        coverage = reality.get('coverage') or {}
        fills_complete = coverage.get('fillsComplete') is True
        if (exec_type, ord_status) in _TERMINAL_ZERO and fills_complete:
            return _result(intent, venue, 'RECONCILED_ZERO_FILL_TERMINAL', lifecycle, fills,
                           'terminal zero-fill order with complete fill query')
        return _result(intent, venue, 'PARTIAL_OPEN', lifecycle, fills,
                       'order exists but terminal zero-fill or complete execution is not proven')

    if exact_lookup is not None:
        if exact_lookup.get('venue') != venue or exact_lookup.get('clientOrderId') != clid:
            raise ReconciliationError('exact lookup identity mismatch')
        if exact_lookup.get('authoritative') is not True or exact_lookup.get('querySucceeded') is not True:
            return _result(intent,venue,'UNKNOWN',None,[], 'exact lookup not authoritative/current')
        if exact_lookup.get('orderFound') is False and exact_lookup.get('fillFound') is False:
            return _result(intent,venue,'UNKNOWN',None,[], 'order query miss cannot establish no execution')
        return _result(intent,venue,'AMBIGUOUS',None,[], 'exact lookup did not prove no effect')

    return _result(intent,venue,'UNKNOWN',None,[], 'absence from broad snapshot is not proof of no effect')


def _lifecycle(order: dict[str,Any] | None, exec_type: str | None, ord_status: str | None) -> dict[str,Any]:
    if not order:
        return {'execType':exec_type,'ordStatus':ord_status}
    original=_dec(order.get('originalQty','0'))
    cumulative=_dec(order.get('executedQty','0'))
    leaves=max(Decimal('0'),original-cumulative)
    return {
        'execType':exec_type,
        'ordStatus':ord_status,
        'cumQty':format(cumulative,'f'),
        'leavesQty':'0' if (exec_type,ord_status) in _TERMINAL_ZERO else format(leaves,'f'),
        'canceledQty':format(leaves,'f') if (exec_type,ord_status) in _TERMINAL_ZERO else '0',
        'venueOrderId':order.get('venueOrderId'),
        'clientOrderId':order.get('clientOrderId'),
    }


def _result(intent: dict[str,Any], venue: str, standing: str, lifecycle: dict[str,Any] | None, fills: list[dict[str,Any]], reason: str) -> dict[str,Any]:
    resolution = reservation_resolution_for_standing(standing)
    return {
        'schemaVersion':2,
        'kind':'ordivon.capital.governance.execution-reconciliation',
        'protocol':'FIX.4.4',
        'clOrdId':intent.get('clOrdId'),
        'venue':venue,
        'standing':standing,
        'reservationResolution':resolution,
        'fixLifecycle':lifecycle,
        'matchedFillCount':len(fills),
        'reason':reason,
        'externalFinancialWriteAttempted':False,
    }
