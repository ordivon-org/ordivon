"""Actual PG and native Sandbox process crashes at three distinct economic boundaries."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys

import psycopg

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.applications.paper_execution_journal import (
    SEED,
    FrozenQuote,
    Journal,
    load_execution,
)
from ordivon_capital.applications.paper_service import run
from ordivon_capital.research.paper_hourly_policy import HOUR_MS

NOW = 1800000000000 + 10000
DSN = os.environ["PAPER_TEST_DSN"]
if psycopg.conninfo.conninfo_to_dict(DSN).get("dbname") == "ordivon_paper":
    raise ValueError("disposable qualification database required")

class Fixture:
    def now_ms(self): return NOW
    def page(self, start, end, limit):
        return [[t, "1","1","1",str(100 + t // HOUR_MS),"1",t+HOUR_MS-1]
                for t in range(start,end+1,HOUR_MS)][:limit]
    async def quotes(self):
        for i in range(1,4):
            yield FrozenQuote.parse(dict(ts=NOW*1000000+i*1000000,bid="100.00",ask="100.01",bid_size="10",ask_size="10"))
            await asyncio.sleep(.05)

def child(stream, mode):
    if mode != "resume":
        original = Journal.append
        def injected(self, ident, doc, delta=0):
            if doc.get("kind") == "sandbox_fill" and mode == "before_fill_commit":
                print("KILL_BEFORE_FILL_COMMIT", ident, flush=True)
                os.kill(os.getpid(), signal.SIGKILL)
            original(self, ident, doc, delta)
            if ((doc.get("kind") == "paper_intent" and mode == "after_intent")
                or (doc.get("kind") == "sandbox_fill" and mode == "after_fill_commit")):
                print("KILL_AFTER_DURABLE_COMMIT", ident, flush=True)
                os.kill(os.getpid(), signal.SIGKILL)
        Journal.append = injected
    asyncio.run(run(DSN, stream, Fixture()))

def inspect(stream):
    l=PostgresAccountingLedger(DSN,paper_events=True)
    j=Journal(DSN,stream+":execution",l)
    settled,pending,cash,units=load_execution(j)
    with psycopg.connect(DSN) as db:
        n=db.execute("SELECT count(*) FROM ordivon_capital.paper_event_receipts WHERE stream_id=%s",(stream+":policy",)).fetchone()[0]
        assert n==169
    return len(settled),bool(pending),cash,units

if __name__ == "__main__":
    if len(sys.argv)>1: child(*sys.argv[1:])
    else:
        mode=os.environ["PAPER_FAULT_MODE"]
        stream="test-"+mode
        args=[sys.executable,__file__,stream]
        first=subprocess.run([*args,mode],timeout=75)
        assert first.returncode == -signal.SIGKILL, first.returncode
        cut=inspect(stream)
        if mode=="after_fill_commit":
            assert cut==(1,False,SEED-101010000,1),cut
        else:
            assert cut==(0,True,SEED,0),cut
        resumed=subprocess.run([*args,"resume"],timeout=75)
        assert resumed.returncode==0,resumed.returncode
        final=inspect(stream)
        assert final==(2,False,SEED-202020000,2),final
        # Reopening the journal independently proves both virtual transfers unique.
        print("FAULT_RECOVERY_PASS",json.dumps({"mode":mode,"cut":cut,"final":final}),flush=True)
