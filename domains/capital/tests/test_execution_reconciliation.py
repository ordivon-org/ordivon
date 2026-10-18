from ordivon_capital.trading.execution_reconciliation import reconcile_fix_intent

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

def test_exact_authoritative_negative_lookup_can_release():
 exact={'venue':'BINANCE','instrumentId':'BTCUSDT','clientOrderId':'C-1','authoritative':True,'querySucceeded':True,'orderFound':False,'fillFound':False}
 x=reconcile_fix_intent(intent=INTENT,reality=reality(),exact_lookup=exact)
 assert x['standing']=='PROVEN_NO_EFFECT'; assert x['reservationResolution']=='VOID_PENDING_TRANSFER'

def test_unverified_private_read_permission_retains():
 x=reconcile_fix_intent(intent=INTENT,reality=reality(permission='NOT_VERIFIED'))
 assert x['standing']=='UNKNOWN'; assert x['reservationResolution']=='NO_MUTATION'


def test_authoritative_binance_usdm_snapshot_can_reconcile_without_false_permission_rejection():
 provider = reality(orders=[order('NEW','0')],permission='USER_DATA_GET_VERIFIED')
 provider.update({'product':'USDⓈ-M_FUTURES','sourceStatus':'READ_ONLY_PRIVATE_REALITY_CAPTURED'})
 result=reconcile_fix_intent(intent=INTENT,reality=provider)
 assert result['standing']=='PARTIAL_OPEN'
 assert result['reservationResolution']=='NO_MUTATION'


def test_partial_or_wrong_product_binance_snapshot_never_admits_execution():
 for product, status in [('USDⓈ-M_FUTURES','READ_ONLY_PRIVATE_REALITY_PARTIAL'),('SPOT','READ_ONLY_PRIVATE_REALITY_CAPTURED')]:
  provider=reality(orders=[order('FILLED','0.1')],permission='USER_DATA_GET_VERIFIED')
  provider.update({'product':product,'sourceStatus':status})
  result=reconcile_fix_intent(intent=INTENT,reality=provider)
  assert result['standing']=='UNKNOWN'
  assert result['reservationResolution']=='NO_MUTATION'


def test_duplicate_client_id_on_different_instrument_never_proves_target_fill():
 mismatched = {**order('FILLED','0.1'),'instrumentId':'SOXLUSDT'}
 result=reconcile_fix_intent(intent=INTENT,reality=reality(history=[mismatched],fills=[fill()]))
 assert result['standing']=='UNKNOWN'
 assert result['reservationResolution']=='NO_MUTATION'


def test_missing_executed_quantity_cannot_be_interpreted_as_terminal_zero_fill():
 for removed in ('executedQty','originalQty'):
  malformed = order('CANCELED','0')
  malformed.pop(removed)
  result=reconcile_fix_intent(intent=INTENT,reality=reality(history=[malformed],fills_complete=True))
  assert result['standing']=='UNKNOWN'
  assert result['reservationResolution']=='NO_MUTATION'
