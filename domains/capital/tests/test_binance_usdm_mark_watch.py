import asyncio
import json

import pytest

from ordivon_capital.markets.binance_usdm_mark_watch import (
    MarkWatchError,
    observe_mark_updates,
    parse_mark_update,
)


def event(t, p="90.12", s="SOXLUSDT"):
    return json.dumps({"e":"markPriceUpdate","s":s,"E":t,"p":p})


def test_strict_mark():
    assert parse_mark_update(event(1000),now_ms=1100)["markPrice"]=="90.12"
    for raw, now in [(event(1000,s="BTCUSDT"),1100),(event(1000,p="NaN"),1100),
                     (event(1000,p="-1"),1100),(event(1000),30000),
                     (event(5000),1000)]:
        with pytest.raises(MarkWatchError): parse_mark_update(raw,now_ms=now)


class Socket:
    def __init__(self, messages): self.messages=iter(messages)
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def recv(self):
        v=next(self.messages,EOFError("end"))
        if isinstance(v,BaseException): raise v
        return v


class Connector:
    def __init__(self,sessions): self.sessions=iter(sessions); self.urls=[]
    def __call__(self,url,**kwargs):
        self.urls.append((url,kwargs.get("proxy")))
        return Socket(next(self.sessions))


def test_reconnect_dedup():
    fake=Connector([[event(1000),EOFError("lost")],[event(1000),event(2000)]])
    out=asyncio.run(observe_mark_updates(count=2,max_connections=2,
        now_ms=lambda:2100,connect_factory=fake,retry_delay_seconds=0))
    assert out["standing"]=="PASS_PUBLIC_MARK_HEALTH"
    assert out["receivedUniqueCount"]==2 and out["duplicateCount"]==1
    assert out["connectionCount"]==2
    assert out["financialActionsAllowed"] is False
    assert all(u.endswith("/market/ws/soxlusdt@markPrice@1s") for u,_ in fake.urls)


def test_incomplete_feed_blocks():
    fake=Connector([[event(1000),TimeoutError("stale")]])
    out=asyncio.run(observe_mark_updates(count=2,max_connections=1,
        now_ms=lambda:1200,connect_factory=fake,retry_delay_seconds=0))
    assert out["standing"]=="BLOCK_INCOMPLETE_MARK_FEED"
    assert out["financialActionsAllowed"] is False


def test_out_of_order_blocks():
    fake=Connector([[event(2000),event(1000)]])
    with pytest.raises(MarkWatchError):
        asyncio.run(observe_mark_updates(count=2,max_connections=1,
            now_ms=lambda:2200,connect_factory=fake,retry_delay_seconds=0))
