"""Bounded readback of local research evidence. No exchange or broker access."""

import json
import os
import subprocess
from pathlib import Path
from typing import Annotated, Literal

from finance_opportunity_mcp import register_opportunities
from finance_universe_mcp import Counts, Selection, Symbol, register_universe
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ordivon_capital.markets.usdm_universe import CaptureBudget

ROOT = Path(__file__).resolve().parents[1]
Kind = Literal["depth20@100ms", "depth@100ms", "bookTicker", "aggTrade", "trade"]
Timestamp = Annotated[str, Field(pattern=r"^[0-9]{1,19}$")]


class Delivery(BaseModel):
    name: str
    observed: int
    max_lag_ms: int
    over_2s: int
    clock_ahead: int
    last_late_ns: int


class Stream(BaseModel):
    delivery: Delivery | None
    lastLagMs: int
    name: str
    events: int
    first_ns: str
    received_ns: str
    event_ms: int
    epoch: str
    update_id: int
    gaps: int
    reconnects: int
    state: str


class Poll(BaseModel, extra="allow"):
    count: int
    firstId: int | None
    lastId: int | None
    lastPollIntervalMs: int | None = None
    crossPageGapCount: int = 0
    lastCrossPageKind: Literal["RESUMED", "FULL_PAGE", "SHORT_PAGE"] | None = None
    lastCrossPageFirstId: int | None = None
    lastCrossPageLastId: int | None = None
    lastPageInternalMissingIds: int = 0
    resumeCount: int = 0
    lastPageResumed: bool = False
    lastPollNs: str
    nextPollNs: str
    lastTradeMs: int | None
    weight1m: int | None
    backfillCount: int
    failures: int
    gaps: int
    state: str


class Health(BaseModel):
    source: str
    at_ns: str
    detail: str
    state: str


class Status(BaseModel, extra="allow"):
    nowNs: str
    collectorRunning: bool
    streams: dict[str, Stream]
    trades: dict[str, Poll]
    capture: CaptureBudget | None = None
    selected: dict[str, Selection]
    screenState: str
    screenCounts: Counts | None
    workers: dict[str, Health]
    latestContractNs: str | None
    issues: list[str]
    totalBytes: int
    tapeBytes: int
    freeBytes: int
    diskReserveBytes: int
    tradePollSeconds: int
    depthCadenceMs: int
    financialWrites: Literal[False]


class Observation(BaseModel):
    receivedNs: Timestamp
    id: int
    tradeMs: int
    eventMs: int | None = None
    epoch: str | None = None
    blockDigest: str | None = None
    data: dict


class ReadArgs(BaseModel, extra="forbid"):
    symbol: Symbol
    kind: Kind
    start_ns: Timestamp
    end_ns: Timestamp
    limit: int
    after_id: int


class Batch(BaseModel):
    nextArgs: ReadArgs | None = None
    symbol: Symbol
    kind: Kind
    entries: list[Observation]
    digest: str
    nextStartNs: str | None
    nextAfterId: int | None
    financialWrites: Literal[False]


def request(operation, **params):
    env = dict(
        PATH="/usr/bin:/bin",
        PYTHONPATH=str(ROOT / "src"),
        PYTHONDONTWRITEBYTECODE="1",
        OPENBLAS_NUM_THREADS="1",
    )
    if operation not in {
        "read",
        "status",
        "replay",
        "print_continuity",
        "universe",
        "focus",
        "next_market",
    }:
        if not os.getenv("ORDIVON_RESEARCH_DSN"):
            raise ValueError("RESEARCH_PG_UNCONFIGURED")
        env["ORDIVON_RESEARCH_DSN"] = os.environ["ORDIVON_RESEARCH_DSN"]
    try:
        result = subprocess.run(
            [str(ROOT / ".venv/bin/python"), "-m", "ordivon_capital.applications.finance_p0"],
            env=env,
            cwd=ROOT,
            timeout=60,
            input=json.dumps([operation, params]),
            capture_output=True,
            text=True,
        )
        value = json.loads(result.stdout)
    except OSError, ValueError, subprocess.SubprocessError:
        raise ValueError("P0_UNAVAILABLE_QUERY_RECEIPT_BEFORE_RETRY") from None
    if result.returncode or "error" in value:
        raise ValueError(value.get("error", "P0_UNAVAILABLE"))
    return value


def register_tape(server):
    from finance_continuity_mcp import register_continuity
    from finance_exit_mcp import register_exit
    from finance_flow_mcp import register_flow
    from finance_next_mcp import register_next
    from finance_signal_mcp import register_signal

    register_continuity(server, request)
    register_flow(server, request)
    register_exit(server, request)
    register_signal(server, request)
    register_next(server, request)
    register_universe(server, request)
    register_opportunities(server, request)
    read = ToolAnnotations(read_only_hint=True, open_world_hint=False, destructive_hint=False)

    @server.tool(annotations=read)
    def finance_tape_status() -> Status:
        """Start here. Local L2/aggregate stream epochs, gaps, REST trade ID coverage and free space. Nanosecond times are strings. Quiet streams need recent book evidence for replay."""
        r = request("status")
        for group in ("streams", "trades", "workers"):
            for row in r[group].values():
                for k in ("first_ns", "received_ns", "at_ns", "lastPollNs", "nextPollNs"):
                    if k in row:
                        row[k] = str(row[k])
        if r["latestContractNs"] is not None:
            r["latestContractNs"] = str(r["latestContractNs"])
        return Status(**r)

    @server.tool(annotations=read)
    def finance_tape_read(
        symbol: Symbol,
        kind: Kind,
        start_ns: Timestamp,
        end_ns: Timestamp,
        limit: Annotated[int, Field(ge=1, le=100)] = 10,
        after_id: int | None = None,
    ) -> Batch:
        """Read [start_ns,end_ns) by LOCAL receipt time. trade is individual REST; aggTrade is not. depth20 is full top 20; depth is deltas. Resume with nextStartNs and nextAfterId. Never join across epochs."""
        page = Batch(
            **request(
                "read",
                symbol=symbol,
                kind=kind,
                start_ns=start_ns,
                end_ns=end_ns,
                limit=limit,
                after_id=after_id,
            )
        )
        if page.nextStartNs is not None:
            page.nextArgs = ReadArgs(
                symbol=symbol,
                kind=kind,
                start_ns=page.nextStartNs,
                end_ns=end_ns,
                limit=limit,
                after_id=page.nextAfterId,
            )
        return page
