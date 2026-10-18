from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any


class PrivateRealityError(ValueError):
    pass


def _d(value: Any, label: str) -> str:
    try:
        return format(Decimal(str(value)), 'f')
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise PrivateRealityError(f'invalid decimal for {label}') from exc


def _optional_d(value: Any, label: str) -> str | None:
    if value in (None, ''):
        return None
    return _d(value, label)


def _call_data(call: Any) -> Any:
    if not isinstance(call, dict) or call.get('ok') is not True:
        return None
    response = call.get('response')
    if not isinstance(response, dict):
        return None
    data = response.get('data')
    # OKX native read result nests provider payload under response.data.data.
    if isinstance(data, dict) and isinstance(data.get('data'), list):
        return data['data']
    return data


def normalize_binance_observer(envelope: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        raise PrivateRealityError('Binance observer envelope must be an object')
    if (envelope.get('extensions') or {}).get('externalFinancialWriteAttempted') is not False:
        raise PrivateRealityError('Binance observer must prove externalFinancialWriteAttempted=false')
    calls = envelope.get('calls') or {}
    account = _call_data(calls.get('account_get_account'))
    permission_safe = isinstance(account, dict)
    balance_data = account.get('balances') if isinstance(account, dict) else None
    balance_rows_valid = isinstance(balance_data, list) and all(
        isinstance(row, dict)
        and str(row.get('asset') or '').strip()
        and all(row.get(field) not in (None, '') for field in ('free', 'locked'))
        for row in balance_data
    )
    balances: list[dict[str, str]] = []
    if balance_rows_valid:
        for row in balance_data:
            if not isinstance(row, dict):
                continue
            asset = str(row.get('asset') or '').strip()
            if not asset:
                continue
            free = _d(row.get('free', '0'), f'{asset}.free')
            locked = _d(row.get('locked', '0'), f'{asset}.locked')
            total = format(Decimal(free) + Decimal(locked), 'f')
            balances.append({'asset': asset, 'available': free, 'locked': locked, 'total': total})

    open_orders: list[dict[str, Any]] = []
    order_history: list[dict[str, Any]] = []
    fills: list[dict[str, Any]] = []
    for key, call in calls.items():
        if not isinstance(key, str):
            continue
        rows = _call_data(call)
        if not isinstance(rows, list):
            continue
        if key.endswith(':account_open_orders'):
            open_orders.extend(_normalize_binance_orders(rows))
        elif key.endswith(':account_all_orders'):
            order_history.extend(_normalize_binance_orders(rows))
        elif key.endswith(':account_my_trades'):
            fills.extend(_normalize_binance_fills(rows))

    return {
        'schemaVersion': 2,
        'kind': 'ordivon.capital.trading.private-reality-snapshot',
        'venue': 'BINANCE',
        'product': 'SPOT',
        'sourceAuthority': 'BINANCE_USER_DATA',
        'sourceStatus': envelope.get('status'),
        'permissionStanding': 'USER_DATA_GET_VERIFIED' if permission_safe else 'NOT_VERIFIED',
        'balances': sorted(balances, key=lambda x: x['asset']),
        'positions': [],
        'openOrders': open_orders,
        'orderHistory': order_history,
        'fills': fills,
        'coverage': {
            'accountComplete': balance_rows_valid,
            # Instrument-scoped reads cannot prove whole-account order coverage.
            'openOrdersComplete': False,
            'openOrdersScope': (
                'SYMBOL_SCOPED'
                if any(isinstance(k, str) and k.endswith(':account_open_orders') for k in calls)
                else 'UNKNOWN'
            ),
            'orderHistoryComplete': False,
            'fillsComplete': False,
            'orderHistoryScope': (
                'SYMBOL_SCOPED'
                if any(isinstance(k, str) and k.endswith(':account_all_orders') for k in calls)
                else 'UNKNOWN'
            ),
            'fillsScope': (
                'SYMBOL_SCOPED'
                if any(isinstance(k, str) and k.endswith(':account_my_trades') for k in calls)
                else 'UNKNOWN'
            ),
        },
        'externalFinancialWriteAttempted': False,
    }


def _normalize_binance_orders(rows: Iterable[Any]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append({
            'venueOrderId': str(r.get('orderId')) if r.get('orderId') is not None else None,
            'clientOrderId': r.get('clientOrderId') or r.get('origClientOrderId'),
            'instrumentId': r.get('symbol'),
            'side': r.get('side'),
            'orderType': r.get('type'),
            'timeInForce': r.get('timeInForce'),
            'status': r.get('status'),
            'originalQty': _d(r.get('origQty', '0'), 'binance.origQty'),
            'executedQty': _d(r.get('executedQty', '0'), 'binance.executedQty'),
            'price': _d(r.get('price', '0'), 'binance.price'),
            'venueTimestampMs': r.get('updateTime') or r.get('time'),
        })
    return out


def _normalize_binance_fills(rows: Iterable[Any]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append({
            'venueTradeId': str(r.get('id')) if r.get('id') is not None else None,
            'venueOrderId': str(r.get('orderId')) if r.get('orderId') is not None else None,
            'instrumentId': r.get('symbol'),
            'qty': _d(r.get('qty', '0'), 'binance.trade.qty'),
            'price': _d(r.get('price', '0'), 'binance.trade.price'),
            'commission': _d(r.get('commission', '0'), 'binance.trade.commission'),
            'commissionAsset': r.get('commissionAsset'),
            'venueTimestampMs': r.get('time'),
        })
    return out


def normalize_okx_observer(envelope: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        raise PrivateRealityError('OKX observer envelope must be an object')
    if envelope.get('externalFinancialWriteAttempted') not in (False, None):
        raise PrivateRealityError('OKX observer must not claim an external write')
    calls = envelope.get('calls') or {}
    config_rows = _call_data(calls.get('config') or calls.get('account_get_config'))
    permission_read_only = False
    if isinstance(config_rows, list) and config_rows:
        perm = str((config_rows[0] or {}).get('perm') or '').lower()
        permission_read_only = 'read' in perm and 'trade' not in perm and 'withdraw' not in perm

    balance_rows = _call_data(calls.get('balance') or calls.get('account_get_balance'))
    balances: list[dict[str, str]] = []
    if isinstance(balance_rows, list):
        for account in balance_rows:
            if not isinstance(account, dict):
                continue
            for row in account.get('details') or []:
                if not isinstance(row, dict):
                    continue
                asset = str(row.get('ccy') or '').strip()
                if not asset:
                    continue
                available = _d(row.get('availBal', row.get('cashBal', '0')), f'{asset}.availBal')
                total = _d(row.get('eq', row.get('cashBal', '0')), f'{asset}.eq')
                locked = format(Decimal(total) - Decimal(available), 'f')
                balances.append({'asset': asset, 'available': available, 'locked': locked, 'total': total})

    position_rows = _call_data(calls.get('positions') or calls.get('account_get_positions'))
    positions = []
    if isinstance(position_rows, list):
        for r in position_rows:
            if not isinstance(r, dict):
                continue
            positions.append({
                'instrumentId': r.get('instId'),
                'instrumentType': r.get('instType'),
                'positionId': r.get('posId'),
                'side': r.get('posSide'),
                'marginMode': r.get('mgnMode'),
                'quantity': _d(r.get('pos', '0'), 'okx.position.pos'),
                'availableQuantity': _optional_d(r.get('availPos'), 'okx.position.availPos'),
                'avgPx': _d(r.get('avgPx', '0'), 'okx.position.avgPx'),
                'markPx': _d(r.get('markPx', '0'), 'okx.position.markPx'),
                'leverage': _optional_d(r.get('lever'), 'okx.position.lever'),
                'liquidationPx': _optional_d(r.get('liqPx'), 'okx.position.liqPx'),
                'unrealizedPnl': _optional_d(r.get('upl'), 'okx.position.upl'),
                'unrealizedPnlRatio': _optional_d(r.get('uplRatio'), 'okx.position.uplRatio'),
                'initialMarginRequirement': _optional_d(r.get('imr'), 'okx.position.imr'),
                'maintenanceMarginRequirement': _optional_d(r.get('mmr'), 'okx.position.mmr'),
                'margin': _optional_d(r.get('margin'), 'okx.position.margin'),
                'notionalUsd': _optional_d(r.get('notionalUsd'), 'okx.position.notionalUsd'),
                'venueTimestampMs': r.get('uTime'),
            })

    open_rows = _call_data(calls.get('openOrders') or calls.get('swap_get_orders'))
    fill_rows = _call_data(calls.get('fills') or calls.get('swap_get_fills'))
    open_orders = _normalize_okx_orders(open_rows if isinstance(open_rows, list) else [])
    fills = _normalize_okx_fills(fill_rows if isinstance(fill_rows, list) else [])

    return {
        'schemaVersion': 2,
        'kind': 'ordivon.capital.trading.private-reality-snapshot',
        'venue': 'OKX',
        'product': 'ACCOUNT',
        'sourceAuthority': 'OKX_PRIVATE_GET',
        'sourceStatus': envelope.get('status'),
        'permissionStanding': 'READ_ONLY_VERIFIED' if permission_read_only else 'NOT_VERIFIED',
        'balances': sorted(balances, key=lambda x: x['asset']),
        'positions': positions,
        'openOrders': open_orders,
        'orderHistory': [],
        'fills': fills,
        'coverage': {
            'accountComplete': isinstance(balance_rows,list),
            'positionsComplete': isinstance(position_rows,list),
            'openOrdersComplete': isinstance(open_rows,list),
            'orderHistoryComplete': False,
            'fillsComplete': isinstance(fill_rows,list),
        },
        'externalFinancialWriteAttempted': False,
    }


def _normalize_okx_orders(rows: Iterable[Any]) -> list[dict[str, Any]]:
    out=[]
    for r in rows:
        if not isinstance(r,dict): continue
        out.append({
            'venueOrderId': r.get('ordId'),
            'clientOrderId': r.get('clOrdId'),
            'instrumentId': r.get('instId'),
            'side': r.get('side'),
            'orderType': r.get('ordType'),
            'timeInForce': None,
            'status': r.get('state'),
            'originalQty': _d(r.get('sz','0'),'okx.order.sz'),
            'executedQty': _d(r.get('accFillSz','0'),'okx.order.accFillSz'),
            'price': _d(r.get('px','0'),'okx.order.px'),
            'venueTimestampMs': r.get('uTime') or r.get('cTime'),
        })
    return out


def _normalize_okx_fills(rows: Iterable[Any]) -> list[dict[str, Any]]:
    out=[]
    for r in rows:
        if not isinstance(r,dict): continue
        out.append({
            'venueTradeId': r.get('tradeId'),
            'venueOrderId': r.get('ordId'),
            'instrumentId': r.get('instId'),
            'qty': _d(r.get('fillSz','0'),'okx.fill.fillSz'),
            'price': _d(r.get('fillPx','0'),'okx.fill.fillPx'),
            'commission': _d(r.get('fee','0'),'okx.fill.fee'),
            'commissionAsset': r.get('feeCcy'),
            'venueTimestampMs': r.get('fillTime') or r.get('ts'),
        })
    return out


def _sdk_data(call: Any) -> Any:
    if not isinstance(call, dict) or call.get('ok') is not True:
        return None
    return call.get('data')


USDM_ACCOUNT_RISK_FIELDS = (
    'total_initial_margin', 'total_maint_margin', 'total_wallet_balance',
    'total_unrealized_profit', 'total_margin_balance', 'available_balance',
)

USDM_REQUIRED_ROW_FIELDS: dict[str, tuple[str, ...]] = {
    'futures_account_balance_v3': ('asset', 'balance', 'available_balance'),
    'position_information_v3': ('symbol', 'position_amt'),
    'current_all_open_orders': (
        'order_id', 'symbol', 'orig_qty', 'executed_qty', 'price',
    ),
    'current_all_algo_open_orders': ('algo_id', 'symbol'),
    'account_trade_list': ('id', 'order_id', 'symbol', 'qty', 'price'),
    'get_income_history': ('income',),
}


def validated_usdm_rows(name: str, value: Any) -> list[dict[str, Any]] | None:
    """Validate the minimum provider identity/amount fields, without inventing zeroes."""
    if isinstance(value, dict):
        value = value.get('actual_instance')
    required = USDM_REQUIRED_ROW_FIELDS.get(name)
    if required is None or not isinstance(value, list):
        return None
    if all(
        isinstance(row, dict)
        and all(row.get(field) not in (None, '') for field in required)
        for row in value
    ):
        return value
    return None


def normalize_binance_usdm_observer(envelope: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        raise PrivateRealityError('Binance USD-M observer envelope must be an object')
    if envelope.get('externalFinancialWriteAttempted') is not False:
        raise PrivateRealityError('Binance USD-M observer must prove externalFinancialWriteAttempted=false')

    calls = envelope.get('calls') or {}
    permission_safe = any(
        isinstance(value, dict) and value.get('ok') is True
        for value in calls.values()
    )

    account = _sdk_data(calls.get('account_information_v3'))
    account_fields = USDM_ACCOUNT_RISK_FIELDS
    account_complete = isinstance(account, dict) and all(
        field in account and account[field] not in (None, '') for field in account_fields
    )
    balance_rows = validated_usdm_rows('futures_account_balance_v3', _sdk_data(calls.get('futures_account_balance_v3')))
    config = _sdk_data(calls.get('futures_account_configuration'))
    multi_assets = _sdk_data(calls.get('get_current_multi_assets_mode'))
    position_mode = _sdk_data(calls.get('get_current_position_mode'))
    bracket_data = _sdk_data(calls.get('notional_and_leverage_brackets'))
    adl_data = _sdk_data(calls.get('position_adl_quantile_estimation'))
    position_rows = validated_usdm_rows('position_information_v3', _sdk_data(calls.get('position_information_v3')))
    order_rows = validated_usdm_rows('current_all_open_orders', _sdk_data(calls.get('current_all_open_orders')))
    algo_rows = validated_usdm_rows('current_all_algo_open_orders', _sdk_data(calls.get('current_all_algo_open_orders')))
    trade_rows = validated_usdm_rows('account_trade_list', _sdk_data(calls.get('account_trade_list')))

    balances: list[dict[str, Any]] = []
    for row in balance_rows or []:
        asset = str(row.get('asset') or '').strip()
        if not asset:
            continue
        total = _d(row.get('balance', '0'), f'{asset}.balance')
        available = _d(row.get('available_balance', '0'), f'{asset}.available_balance')
        locked = format(Decimal(total) - Decimal(available), 'f')
        balances.append({
            'asset': asset,
            'available': available,
            'locked': locked,
            'total': total,
            'crossWalletBalance': _d(row.get('cross_wallet_balance', '0'), f'{asset}.cross_wallet_balance'),
            'crossUnPnl': _d(row.get('cross_un_pnl', '0'), f'{asset}.cross_un_pnl'),
            'marginAvailable': row.get('margin_available'),
            'venueTimestampMs': row.get('update_time'),
        })

    positions: list[dict[str, Any]] = []
    for row in position_rows or []:
        symbol = str(row.get('symbol') or '').strip()
        if not symbol:
            continue
        qty = _d(row.get('position_amt', '0'), f'{symbol}.position_amt')
        positions.append({
            'instrumentId': symbol,
            'positionSide': row.get('position_side'),
            'quantity': qty,
            'entryPx': _d(row.get('entry_price', '0'), f'{symbol}.entry_price'),
            'breakEvenPx': _d(row.get('break_even_price', '0'), f'{symbol}.break_even_price'),
            'markPx': _d(row.get('mark_price', '0'), f'{symbol}.mark_price'),
            'unrealizedPnl': _d(row.get('un_realized_profit', '0'), f'{symbol}.un_realized_profit'),
            'liquidationPx': _d(row.get('liquidation_price', '0'), f'{symbol}.liquidation_price'),
            'notional': _d(row.get('notional', '0'), f'{symbol}.notional'),
            'marginAsset': row.get('margin_asset'),
            'initialMargin': _d(row.get('initial_margin', '0'), f'{symbol}.initial_margin'),
            'maintenanceMargin': _d(row.get('maint_margin', '0'), f'{symbol}.maint_margin'),
            'positionInitialMargin': _d(row.get('position_initial_margin', '0'), f'{symbol}.position_initial_margin'),
            'openOrderInitialMargin': _d(row.get('open_order_initial_margin', '0'), f'{symbol}.open_order_initial_margin'),
            'adl': row.get('adl'),
            'venueTimestampMs': row.get('update_time'),
        })

    open_orders = []
    for row in order_rows or []:
        open_orders.append({
            'venueOrderId': str(row.get('order_id')) if row.get('order_id') is not None else None,
            'clientOrderId': row.get('client_order_id'),
            'instrumentId': row.get('symbol'),
            'side': row.get('side'),
            'positionSide': row.get('position_side'),
            'orderType': row.get('type'),
            'timeInForce': row.get('time_in_force'),
            'status': row.get('status'),
            'reduceOnly': row.get('reduce_only'),
            'closePosition': row.get('close_position'),
            'originalQty': _d(row.get('orig_qty', '0'), 'binance_usdm.orig_qty'),
            'executedQty': _d(row.get('executed_qty', '0'), 'binance_usdm.executed_qty'),
            'price': _d(row.get('price', '0'), 'binance_usdm.price'),
            'venueTimestampMs': row.get('update_time') or row.get('time'),
        })

    # Binance native Algo conditional orders live outside the ordinary open-orders list.
    # Keep them distinct; do not silently claim ordinary-order coverage is complete.
    algo_orders = [{
        'venueAlgoId': str(row.get('algo_id')),
        'clientAlgoId': row.get('client_algo_id'),
        'instrumentId': row.get('symbol'),
        'side': row.get('side'),
        'positionSide': row.get('position_side'),
        'orderType': row.get('order_type'),
        'status': row.get('algo_status'),
        'closePosition': row.get('close_position'),
        'quantity': _optional_d(row.get('quantity'), 'binance_usdm.algo.quantity'),
        'triggerPrice': _optional_d(row.get('trigger_price'), 'binance_usdm.algo.trigger_price'),
    } for row in algo_rows or []]

    fills = []
    for row in trade_rows or []:
        fills.append({
            'venueTradeId': str(row.get('id')) if row.get('id') is not None else None,
            'venueOrderId': str(row.get('order_id')) if row.get('order_id') is not None else None,
            'instrumentId': row.get('symbol'),
            'side': row.get('side'),
            'positionSide': row.get('position_side'),
            'qty': _d(row.get('qty', '0'), 'binance_usdm.trade.qty'),
            'price': _d(row.get('price', '0'), 'binance_usdm.trade.price'),
            'commission': _d(row.get('commission', '0'), 'binance_usdm.trade.commission'),
            'commissionAsset': row.get('commission_asset'),
            'realizedPnl': _d(row.get('realized_pnl', '0'), 'binance_usdm.trade.realized_pnl'),
            'venueTimestampMs': row.get('time'),
        })

    return {
        'schemaVersion': 2,
        'kind': 'ordivon.capital.trading.private-reality-snapshot',
        'venue': 'BINANCE',
        'product': 'USDⓈ-M_FUTURES',
        'sourceAuthority': 'BINANCE_USDM_USER_DATA_GET_ONLY',
        'sourceStatus': envelope.get('standing'),
        'permissionStanding': 'USER_DATA_GET_VERIFIED' if permission_safe else 'NOT_VERIFIED',
        'balances': sorted(balances, key=lambda x: x['asset']),
        'positions': positions,
        'openOrders': open_orders,
        'algoOpenOrders': algo_orders,
        'orderHistory': [],
        'fills': fills,
        'coverage': {
            'accountComplete': account_complete,
            'balancesComplete': balance_rows is not None,
            'positionsComplete': position_rows is not None,
            'openOrdersComplete': order_rows is not None and algo_rows is not None and not envelope.get('symbol'),
            'standardOpenOrdersComplete': order_rows is not None,
            'algoOpenOrdersComplete': algo_rows is not None,
            'algoOpenOrdersScope': 'SYMBOL' if envelope.get('symbol') else 'ACCOUNT',
            'fillsComplete': trade_rows is not None,
            'leverageBracketComplete': bracket_data is not None,
            'adlComplete': adl_data is not None,
        },
        'accountRisk': {
            'totalInitialMargin': _optional_d(account.get('total_initial_margin'), 'account.total_initial_margin') if isinstance(account, dict) else None,
            'totalMaintenanceMargin': _optional_d(account.get('total_maint_margin'), 'account.total_maint_margin') if isinstance(account, dict) else None,
            'totalWalletBalance': _optional_d(account.get('total_wallet_balance'), 'account.total_wallet_balance') if isinstance(account, dict) else None,
            'totalUnrealizedPnl': _optional_d(account.get('total_unrealized_profit'), 'account.total_unrealized_profit') if isinstance(account, dict) else None,
            'totalMarginBalance': _optional_d(account.get('total_margin_balance'), 'account.total_margin_balance') if isinstance(account, dict) else None,
            'availableBalance': _optional_d(account.get('available_balance'), 'account.available_balance') if isinstance(account, dict) else None,
        },
        'accountConfiguration': config,
        'multiAssetsMode': multi_assets,
        'positionMode': position_mode,
        'leverageBracket': bracket_data,
        'positionAdlQuantile': adl_data,
        'tradFiAgreementStanding': 'UNKNOWN_NO_READ_ONLY_STATUS_API',
        'tradeEligibilityStanding': 'NOT_INFERRED_FROM_READ_SURFACE',
        'executionAdmitted': False,
        'externalFinancialWriteAttempted': False,
    }
