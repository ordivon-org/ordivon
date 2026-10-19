"""Read-only bounded SOXL mark-stream health. Never a trade or Kline signal."""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from decimal import Decimal, InvalidOperation

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from .websocket_proxy_lifecycle import NetworkV2ProxyClientConnection

URL = 'wss://fstream.binance.com/market/ws/soxlusdt@markPrice@1s'
PROXY = 'http://127.0.0.1:19289'

class MarkWatchError(ValueError):
    pass


def parse_mark_update(raw, *, now_ms, max_age_ms=15000):
    try:
        row = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError) as error:
        raise MarkWatchError('invalid market envelope') from error
    if not isinstance(row, dict) or row.get('e')!='markPriceUpdate' or row.get('s')!='SOXLUSDT':
        raise MarkWatchError('wrong market event or instrument')
    event_time = row.get('E')
    if (type(event_time) is not int or type(now_ms) is not int
            or event_time-now_ms>1000 or now_ms-event_time>max_age_ms):
        raise MarkWatchError('stale or invalid source timestamp')
    try:
        value = Decimal(str(row['p']))
    except (KeyError, TypeError, ValueError, InvalidOperation) as error:
        raise MarkWatchError('bad mark price') from error
    if not value.is_finite() or value<=0:
        raise MarkWatchError('nonfinite or nonpositive mark')
    return {'symbol':'SOXLUSDT','eventTimeMs':event_time,'markPrice':format(value,'f')}


async def observe_mark_updates(*, count=3, max_connections=3, recv_timeout_seconds=5,
                               now_ms=None, connect_factory=connect, retry_delay_seconds=0.2):
    if not (1<=count<=30 and 1<=max_connections<=10 and
            0<recv_timeout_seconds<=30 and 0<=retry_delay_seconds<=10):
        raise MarkWatchError('invalid observation bounds')
    clock = now_ms or (lambda: time.time_ns()//1000000)
    unique=duplicate=attempts=0
    latest_time=latest_price=None
    for index in range(max_connections):
        attempts+=1
        try:
            async with connect_factory(URL,proxy=PROXY,open_timeout=10,close_timeout=3,
                                       ping_interval=20,ping_timeout=10,
                                       create_connection=NetworkV2ProxyClientConnection) as ws:
                for _ in range(max(30,count*20)):
                    raw = await asyncio.wait_for(ws.recv(),timeout=recv_timeout_seconds)
                    event = parse_mark_update(raw,now_ms=clock())
                    stamp = event['eventTimeMs']
                    if latest_time is not None and stamp<latest_time:
                        raise MarkWatchError('out-of-order event across reconnect')
                    if stamp==latest_time:
                        duplicate+=1
                        continue
                    latest_time=stamp
                    latest_price=event['markPrice']
                    unique+=1
                    if unique>=count:
                        return {'standing':'PASS_PUBLIC_MARK_HEALTH','sourceClass':'BINANCE_USDM_MARK_HEALTH_ONLY',
                                'symbol':'SOXLUSDT','receivedUniqueCount':unique,
                                'duplicateCount':duplicate,'connectionCount':attempts,
                                'lastEventTimeMs':latest_time,'lastMarkPrice':latest_price,
                                'financialActionsAllowed':False,'externalFinancialWriteAttempted':False,
                                'temporalDispatchAttempted':False}
        except MarkWatchError:
            raise
        except (TimeoutError, OSError, EOFError, ConnectionClosed):
            pass
        if index+1<max_connections:
            await asyncio.sleep(retry_delay_seconds)
    return {'standing':'BLOCK_INCOMPLETE_MARK_FEED','symbol':'SOXLUSDT',
            'receivedUniqueCount':unique,'duplicateCount':duplicate,
            'connectionCount':attempts,'lastEventTimeMs':latest_time,
            'financialActionsAllowed':False,'externalFinancialWriteAttempted':False,
            'temporalDispatchAttempted':False}


def main():
    parser=argparse.ArgumentParser(description='Read-only SOXLUSDT mark-stream health')
    parser.add_argument('--count',type=int,default=3)
    parser.add_argument('--max-connections',type=int,default=3)
    args=parser.parse_args()
    try:
        result=asyncio.run(observe_mark_updates(count=args.count,max_connections=args.max_connections))
    except (MarkWatchError,TimeoutError,OSError) as error:
        result={'standing':'BLOCK_INVALID_MARK_FEED','errorType':type(error).__name__,
                'financialActionsAllowed':False,'externalFinancialWriteAttempted':False,
                'temporalDispatchAttempted':False}
    print(json.dumps(result,sort_keys=True))
    return 0 if result['standing']=='PASS_PUBLIC_MARK_HEALTH' else 2


if __name__=='__main__':
    raise SystemExit(main())
