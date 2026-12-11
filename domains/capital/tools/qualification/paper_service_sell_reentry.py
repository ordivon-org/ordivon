"""Native recovery of a risk-exit sale from a preseeded, explicit synthetic fixture."""
import asyncio
import json
import os
import signal
import subprocess
import sys
from decimal import Decimal as D

import psycopg

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.applications.paper_execution_journal import (
    FEE,
    LOT,
    SEED,
    FrozenQuote,
    Intent,
    Journal,
    load_execution,
    minor,
)
from ordivon_capital.applications.paper_service import Policy, run
from ordivon_capital.markets.paper_hourly_history import latest_complete_close
from ordivon_capital.research.paper_hourly_policy import HOUR_MS

DSN = os.environ["PAPER_TEST_DSN"]
if psycopg.conninfo.conninfo_to_dict(DSN).get("dbname") == "ordivon_paper":
    raise ValueError("disposable qualification database required")
STREAM="sell-reentry-fixture"
NOW=1800000010000

class Fixture:
    def __init__(self, hours): self.hours=hours
    def now_ms(self): return NOW + self.hours*HOUR_MS
    def page(self,start,end,limit):
        def price(t):
            h=(t-(NOW//HOUR_MS*HOUR_MS))//HOUR_MS
            if h<0: return str(1000+h)
            if h==0: return "800"
            return str(1100+h)
        return [[t,"1","1","1",price(t),"1",t+HOUR_MS-1] for t in range(start,end+1,HOUR_MS)][:limit]
    async def quotes(self):
        bid,ask=("90","90.01") if self.hours==1 else ("110","110.01")
        for i in range(1,4):
            yield FrozenQuote.parse(dict(ts=self.now_ms()*1000000+i*1000000,bid=bid,ask=ask,bid_size="10",ask_size="10"))
            await asyncio.sleep(.05)

def inspect():
    l=PostgresAccountingLedger(DSN,paper_events=True)
    j=Journal(DSN,STREAM+":execution",l)
    settled,pending,cash,units=load_execution(j)
    p=Policy(Journal(DSN,STREAM+":policy",l))
    return len(settled),pending,cash,units,p.state.target,p.state.locked

def seed():
    l=PostgresAccountingLedger(DSN,paper_events=True)
    p=Policy(Journal(DSN,STREAM+":policy",l))
    assert p.refresh(Fixture(0))==169 and p.state.target==2
    j=Journal(DSN,STREAM+":execution",l)
    assert load_execution(j)[0]==[]
    for n in (1,2):
        q=FrozenQuote.parse(dict(ts=NOW*1000000+n*1000000,bid="100",ask="100.01",bid_size="10",ask_size="10"))
        intent=Intent(f"intent:{n}",latest_complete_close(NOW),2,1,q)
        j.append(intent.identity,intent.document())
        j.append("fill:"+intent.identity,intent.expected_fill(),minor(intent.cash_delta()))
    print("EXPLICIT_SYNTHETIC_PRESEED",flush=True)

def child(mode):
    if mode=="crash":
        orig=Journal.append
        def append(self,ident,doc,delta=0):
            if doc.get("kind")=="sandbox_fill" and doc["side"]==-1:
                print("SIGKILL_AT_SELL_BEFORE_COMMIT",ident,flush=True)
                os.kill(os.getpid(),signal.SIGKILL)
            orig(self,ident,doc,delta)
        Journal.append=append
    asyncio.run(run(DSN,STREAM,Fixture(24 if mode=="reentry" else 1)))

if __name__=="__main__":
    if len(sys.argv)>1: child(sys.argv[1])
    else:
        seed()
        first=subprocess.run([sys.executable,__file__,"crash"],timeout=90)
        assert first.returncode==-signal.SIGKILL
        n,p,c,u,t,l=inspect()
        assert n==2 and p.side==-1 and c==SEED-202020000 and u==2 and t==0 and l
        resumed=subprocess.run([sys.executable,__file__,"resume"],timeout=90)
        assert resumed.returncode==0
        closed=inspect()
        assert closed==(4,None,SEED-24020000,0,0,True),closed
        reentry=subprocess.run([sys.executable,__file__,"reentry"],timeout=90)
        assert reentry.returncode==0
        final=inspect()
        assert final==(6,None,SEED-24020000-2*minor(LOT*D("110.01")+FEE),2,2,False),final
        print("SELL_CRASH_RISK_EXIT_REENTRY_PASS",json.dumps({"closed_cash":closed[2],"final_cash":final[2],"final_units":2,"settled":6}),flush=True)
