"""Single-owner USD-M intent log, trade receipts and PG accounting recovery."""

from __future__ import annotations

import hashlib
import time
from dataclasses import asdict
from decimal import Decimal as D

import psycopg
from psycopg.types.json import Jsonb

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.accounting.substrate import (
    AccountingAccount,
    LedgerApplyStatus,
    stable_accounting_id,
)
from ordivon_capital.risk.risk_limit_evaluation import opening_capacity, reinvested_budget
from ordivon_capital.trading.usdm_protocol import (
    OPEN,
    SYMBOLS,
    TERMINAL,
    CapitalFlow,
    Fill,
    Funding,
    IncomeHistoryError,
    Intent,
    Report,
    canonical,
    decimal,
    minor,
    require,
)


def plan_intent(config, plan, cid: str) -> Intent:
    """Bind the entire requested clip. Only venue receipts can determine filled quantity."""
    require(
        config.signed and plan.rules.symbol == config.symbol, "directional equity plan required"
    )
    plan.expected_fill(config)
    return Intent(
        config.symbol,
        cid,
        "BUY" if plan.side == 1 else "SELL",
        "LONG" if plan.position_side == 1 else "SHORT",
        format(decimal(config.lot) * plan.requested_lots, "f"),
        plan.book.ask if plan.side == 1 else plan.book.bid,
    )


def fact_key(item):
    if isinstance(item, CapitalFlow):
        return "transfer:" + item.tid
    return ("trade:" if isinstance(item, Fill) else "funding:") + item.symbol + ":" + item.tid


def project(events):
    positions = {}
    # Debit costs immediately, release positive carry and rebates only as the leg closes.
    deferred = {}
    fees = realized = funding = trades = 0
    for item in sorted(events, key=lambda r: (r.ts, isinstance(r, Fill), int(r.tid))):
        if isinstance(item, Funding):
            amount = minor(item.amount)
            funding += amount
            if amount > 0:
                legs = [k for k, (qty, _) in positions.items() if k[0] == item.symbol and qty]
                require(len(legs) == 1, "unattributed funding credit")
                deferred[legs[0]] = deferred.get(legs[0], 0) + amount
            continue
        key = item.symbol, item.leg
        qty, entry = positions.get(key, (D(0), D(0)))
        size, price = decimal(item.quantity), decimal(item.price)
        if (item.side == "BUY") == (item.leg == "LONG"):
            require(minor(item.realized) == 0, "opening realized pnl")
            positions[key] = (qty + size, (entry * qty + price * size) / (qty + size))
            deferred[key] = deferred.get(key, 0) + max(0, -minor(item.commission))
        else:
            require(size <= qty, "unbacked hedge reduction")
            expected = (price - entry) * size * (1 if item.leg == "LONG" else -1)
            require(
                abs(expected - decimal(item.realized)) <= D("0.00000001"),
                "venue realized pnl mismatch",
            )
            # Round down to the smallest ledger unit. Final reduction releases the remainder.
            credit = deferred[key]
            deferred[key] = credit - credit * minor(item.quantity) // minor(str(qty))
            positions[key] = (qty - size, entry)
        trades += 1
        realized += minor(item.realized)
        fees += minor(item.commission)
    return (
        {k: v for k, v in positions.items() if v[0]},
        dict(
            fills=trades,
            fees_minor=fees,
            realized_minor=realized,
            funding_minor=funding,
            deferred_minor=sum(deferred.values()),
            reinvestable_minor=realized + funding - fees - sum(deferred.values()),
        ),
    )


DDL = """
CREATE TABLE IF NOT EXISTS ordivon_capital.usdm_sessions(
 scope text PRIMARY KEY, origin bigint NOT NULL, cursor_ms bigint NOT NULL,
 seed numeric(39,0) NOT NULL, phase text NOT NULL);
ALTER TABLE ordivon_capital.usdm_sessions ADD COLUMN IF NOT EXISTS reinvestable_minor numeric(39,0);
ALTER TABLE ordivon_capital.usdm_sessions ADD COLUMN IF NOT EXISTS checkpoint jsonb;
CREATE TABLE IF NOT EXISTS ordivon_capital.usdm_orders(
 scope text NOT NULL REFERENCES ordivon_capital.usdm_sessions, cid text NOT NULL,
 terms jsonb NOT NULL, status text NOT NULL, oid text, executed text, cancel_claimed boolean NOT NULL DEFAULT false,
 PRIMARY KEY(scope,cid));
CREATE UNIQUE INDEX IF NOT EXISTS usdm_symbol_order ON ordivon_capital.usdm_orders(scope,(terms->>'symbol'),oid);
CREATE TABLE IF NOT EXISTS ordivon_capital.usdm_facts(
 scope text NOT NULL REFERENCES ordivon_capital.usdm_sessions,
 identity text NOT NULL, body jsonb NOT NULL, confirmed boolean NOT NULL,
 PRIMARY KEY(scope,identity));
"""


def owner_key(scope):
    return int.from_bytes(
        hashlib.sha256(("usdm:" + scope).encode()).digest()[:8], "big", signed=True
    )


def order_receipt(dsn, scope, cid):
    with psycopg.connect(
        dsn,
        connect_timeout=3,
        options="-c default_transaction_read_only=on -c statement_timeout=3000",
    ) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        row = db.execute(
            """SELECT terms,status,oid,executed,cancel_claimed FROM ordivon_capital.usdm_orders
                       WHERE scope=%s AND cid=%s""",
            (scope, cid),
        ).fetchone()
        if not row:
            return dict(orderStatus="NOT_FOUND", nextRead="VERIFY_CLIENT_ID")
        terms, status, oid, executed, cancel = row
        trades = (
            db.execute(
                """SELECT body,confirmed FROM ordivon_capital.usdm_facts
                      WHERE scope=%s AND body->>'symbol'=%s AND body->>'oid'=%s""",
                (scope, terms["symbol"], oid),
            ).fetchall()
            if oid
            else []
        )
    confirmed = [Fill(**body) for body, ok in trades if ok]
    total = sum((D(f.quantity) for f in confirmed), D(0))
    gap = D(executed) - total if executed is not None else None
    pending = len(trades) - len(confirmed)
    return dict(
        orderStatus=status,
        symbol=terms["symbol"],
        cancelClaimed=cancel,
        confirmedFills=len(confirmed),
        pendingFills=pending,
        confirmedQuantity=str(total),
        reportedQuantity=executed,
        missingQuantity=str(gap) if gap is not None else None,
        ledgerDeltaMinor=sum(minor(f.realized) - minor(f.commission) for f in confirmed),
        nextRead="LOOKUP_BY_CLIENT_ID"
        if not oid or status == "UNKNOWN"
        else "VERIFY_TRADE_HISTORY"
        if gap != 0 or pending
        else "CHECK_ORDER"
        if status in ("NEW", "PARTIALLY_FILLED", "PENDING_CANCEL")
        else "CHECK_SESSION",
    )


def session_status(dsn):
    scope = "LIVE:binance-primary"
    key = owner_key(scope)
    with psycopg.connect(
        dsn,
        connect_timeout=3,
        options="-c default_transaction_read_only=on -c statement_timeout=3000",
    ) as db:
        if not db.execute("SELECT to_regclass('ordivon_capital.usdm_sessions')").fetchone()[0]:
            return {"phase": "EMPTY"}
        row = db.execute(
            """
            SELECT phase,cursor_ms,reinvestable_minor,checkpoint,EXISTS(
                SELECT 1 FROM pg_locks WHERE locktype='advisory' AND objsubid=1 AND granted
                AND mode='ExclusiveLock' AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                AND classid=%s AND objid=%s),
                (SELECT count(*) FROM ordivon_capital.usdm_orders WHERE scope=%s AND status='UNKNOWN'),
                (SELECT count(*) FROM ordivon_capital.usdm_facts WHERE scope=%s AND NOT confirmed)
            FROM ordivon_capital.usdm_sessions WHERE scope=%s
        """,
            ((key >> 32) & 0xFFFFFFFF, key & 0xFFFFFFFF, scope, scope, scope),
        ).fetchone()
        if not row:
            return {"phase": "EMPTY"}
        phase, cursor, net, details, owned, unknown, pending = row
        details = details or {}
        reasons = details.get("reasons", [])
        if (
            owned
            and phase in ("OPEN", "READY")
            and not -1000 <= time.time_ns() // 1000000 - cursor <= 90000
        ):
            phase = "RECONCILE"
            reasons = ["STALE_CHECKPOINT"]
        current = owned and phase == "READY" and not unknown and not pending
        if not current:
            net = None
        return dict(
            phase=phase if owned else "DISCONNECTED",
            cursorMs=cursor,
            ownerPresent=owned,
            reinvestableMinor=int(net) if net is not None and owned and phase == "READY" else None,
            unknownOrders=unknown,
            pendingFills=pending,
            reasons=reasons,
            lastIncomeFailure=details.get("lastIncomeFailure"),
            openCapacityUSDT=details.get("capacity") if current else None,
            availableWithinBudgetUSDT=details.get("available") if current else None,
            positions=details.get("positions") if current else None,
            confirmedFills=details.get("fills"),
            feesMinor=details.get("fees_minor"),
            realizedMinor=details.get("realized_minor"),
            fundingMinor=details.get("funding_minor"),
            capitalFlowMinor=details.get("capital_minor"),
        )


class Session:
    def __init__(self, dsn, account, venue, *, limit="100"):
        require(account and decimal(limit) > 0, "account and risk limit required")
        self.venue = venue
        self.limit = decimal(limit)
        self.live = getattr(venue, "external", False)
        require(not self.live or account == "binance-primary", "account binding mismatch")
        self.lock = None
        self.scope = ("LIVE:" if self.live else "PAPER:") + account
        self.ledger = PostgresAccountingLedger(dsn)
        self.db = psycopg.connect(dsn, autocommit=True)
        self.phase = "DISCONNECTED"
        self.positions = {}
        self.open = set()
        self.wallet = stable_accounting_id("usdm:wallet", self.scope)
        self.contra = stable_accounting_id("usdm:contra", self.scope)

    def __enter__(self):
        try:
            lock = owner_key(self.scope)
            require(
                self.db.execute("SELECT pg_try_advisory_lock(%s)", (lock,)).fetchone()[0],
                "session already owned",
            )
            self.lock = lock
            self.db.execute(DDL)
            self.disconnect()
            return self
        except BaseException:
            self.db.close()
            raise

    def __exit__(self, *_):
        try:
            if not self.db.closed:
                self.disconnect()
        finally:
            self.db.close()

    def _atomic(self, fn):
        def owned(db):
            key = self.lock
            require(
                key is not None
                and db.execute(
                    """
                SELECT 1 FROM pg_locks WHERE locktype='advisory' AND objsubid=1 AND granted
                AND mode='ExclusiveLock' AND pid=pg_backend_pid() AND classid=%s AND objid=%s
            """,
                    ((key >> 32) & 0xFFFFFFFF, key & 0xFFFFFFFF),
                ).fetchone(),
                "session owner lost",
            )
            return fn(db)

        return self.ledger._atomic(owned, owner=self.db)

    def _phase(self, phase):
        self.phase = phase
        self._atomic(
            lambda db: db.execute(
                "UPDATE ordivon_capital.usdm_sessions SET phase=%s WHERE scope=%s",
                (phase, self.scope),
            )
        )

    def disconnect(self):
        self._phase("DISCONNECTED")

    def _orders(self):
        return [
            (Intent(**r[0]), *r[1:])
            for r in self.db.execute(
                "SELECT terms,status,oid,cancel_claimed FROM ordivon_capital.usdm_orders WHERE scope=%s",
                (self.scope,),
            )
        ]

    def _cash(self, db, key, amount):
        if not amount:
            return
        debit, credit = (self.contra, self.wallet) if amount > 0 else (self.wallet, self.contra)
        result = self.ledger._apply_in_transaction(
            db,
            transfer_id=stable_accounting_id("usdm:cash", self.scope, key),
            debit_account_id=debit,
            credit_account_id=credit,
            amount=abs(amount),
            operation="IMMEDIATE",
            pending_id=0,
        )
        require(result == LedgerApplyStatus.CREATED, "cash receipt conflict")

    def _bootstrap(self, snapshot):
        require(not snapshot.positions and not snapshot.open_orders, "unowned positions or orders")

        def seed(db):
            cash = minor(snapshot.cash)
            require(cash >= 0, "negative opening collateral")
            for account in (self.wallet, self.contra):
                require(
                    self.ledger._create_account_in_transaction(db, AccountingAccount(account))
                    == LedgerApplyStatus.CREATED,
                    "orphan account",
                )
            db.execute(
                "INSERT INTO ordivon_capital.usdm_sessions(scope,origin,cursor_ms,seed,phase) VALUES(%s,%s,%s,%s,'RECONCILE')",
                (self.scope, snapshot.ts, snapshot.ts, cash),
            )
            self._cash(db, "opening", cash)

        self._atomic(seed)

    def _fact(self, db, item, confirmed):
        trade = isinstance(item, Fill)
        key = fact_key(item)
        # Keep historical Ledger IDs; Binance's funding IDs are scoped by
        # account and income type, not by the symbol embedded in those IDs.
        candidates = (
            [f"funding:{symbol}:{item.tid}" for symbol in sorted(SYMBOLS)]
            if isinstance(item, Funding) else [key]
        )
        rows = db.execute(
            "SELECT body,confirmed FROM ordivon_capital.usdm_facts WHERE scope=%s AND identity=ANY(%s) FOR UPDATE",
            (self.scope, candidates),
        ).fetchall()
        if rows:
            row = rows[0]
            if len(rows) != 1 or row[0] != asdict(item):
                if not trade:
                    times = [item.ts, *(body["ts"] for body, _ in rows)]
                    kind = "FUNDING_FEE" if isinstance(item, Funding) else "TRANSFER"
                    raise IncomeHistoryError("INCOME_ID_CONFLICT", kind, min(times), max(times))
                raise ValueError("conflicting economic event")
            if row[1] or not confirmed:
                return
            db.execute(
                "UPDATE ordivon_capital.usdm_facts SET confirmed=true WHERE scope=%s AND identity=%s",
                (self.scope, key),
            )
        else:
            db.execute(
                "INSERT INTO ordivon_capital.usdm_facts VALUES(%s,%s,%s,%s)",
                (self.scope, key, Jsonb(asdict(item)), confirmed),
            )
        if confirmed:
            if trade:
                self._cash(db, key + ":fee", -minor(item.commission))
                self._cash(db, key + ":realized", minor(item.realized))
            else:
                self._cash(db, key, minor(item.amount))

    def observe(self, message):
        kind = message["e"]
        if kind == "listenKeyExpired":
            self.disconnect()
            return
        self._phase("RECONCILE")
        if kind != "ORDER_TRADE_UPDATE":
            return
        r = message["o"]
        intent, _, oid, _ = next(
            (row for row in self._orders() if row[0].cid == r["c"]), (None, None, None, None)
        )
        require(intent is not None and (not oid or oid == str(r["i"])), "foreign private order")
        require(
            (intent.symbol, intent.side, intent.leg) == (r["s"], r["S"], r["ps"]),
            "private order mismatch",
        )
        if r["x"] == "TRADE":
            fill = Fill.stream(r)
            fill.validate(intent, str(r["i"]))
            self._atomic(lambda db: self._fact(db, fill, False))

    def _view(self, db, seed, history, start, end):
        facts = db.execute(
            "SELECT identity,body,confirmed FROM ordivon_capital.usdm_facts WHERE scope=%s",
            (self.scope,),
        ).fetchall()
        events = []
        capital = []
        classes = {"trade": Fill, "funding": Funding, "transfer": CapitalFlow}
        for k, body, confirmed in facts:
            kind = classes.get(k.partition(":")[0])
            require(kind is not None, "invalid event key")
            item = kind(**body)
            require(fact_key(item) == k and (confirmed or kind is Fill), "invalid event key")
            if confirmed:
                (capital if kind is CapitalFlow else events).append(item)
        by_order = {}
        for event in events:
            if isinstance(event, Fill):
                by_order.setdefault((event.symbol, event.oid), []).append(event)
        for terms, status, oid, executed in db.execute(
            "SELECT terms,status,oid,executed FROM ordivon_capital.usdm_orders WHERE scope=%s",
            (self.scope,),
        ):
            intent = Intent(**terms)
            if status == "UNKNOWN":
                require(oid is None and executed is None, "invalid unknown order")
                continue
            Report(oid, status, executed, by_order.pop((intent.symbol, oid), [])).validate(intent)
        require(not by_order, "orphaned settlement")
        receipts = set()

        def expect(key, amount):
            if amount:
                debit, credit = (
                    (self.contra, self.wallet) if amount > 0 else (self.wallet, self.contra)
                )
                receipts.add(
                    (
                        str(stable_accounting_id("usdm:cash", self.scope, key)),
                        str(debit),
                        str(credit),
                        abs(amount),
                        "IMMEDIATE",
                        "POSTED",
                        None,
                    )
                )

        expect("opening", seed)
        for flow in capital:
            expect(fact_key(flow), minor(flow.amount))
        for item in events:
            if isinstance(item, Fill):
                key = "trade:" + item.symbol + ":" + item.tid
                expect(key + ":fee", -minor(item.commission))
                expect(key + ":realized", minor(item.realized))
            else:
                expect("funding:" + item.symbol + ":" + item.tid, minor(item.amount))
        rows = db.execute(
            """SELECT id,debit_id,credit_id,amount,operation,status,pending_id
              FROM ordivon_capital.transfers WHERE debit_id=%s OR credit_id=%s""",
            (str(self.wallet), str(self.wallet)),
        )
        require(set(rows) == receipts, "transfer receipt mismatch")
        if history is not None:
            require(
                set(history) == {e for e in events if isinstance(e, Fill) and start <= e.ts <= end},
                "unmatched account trades",
            )
        pos, view = project(events)
        view["capital_minor"] = sum(minor(f.amount) for f in capital)
        cash = (
            seed
            + view["capital_minor"]
            + view["funding_minor"]
            + view["realized_minor"]
            - view["fees_minor"]
        )
        w, c = (self.ledger._account_in_transaction(db, k) for k in (self.wallet, self.contra))
        require(
            not any((w.credits_pending, w.debits_pending, c.credits_pending, c.debits_pending))
            and w.credits_posted == c.debits_posted
            and w.debits_posted == c.credits_posted
            and cash == w.credits_posted - w.debits_posted,
            "wallet ledger mismatch",
        )
        return pos, dict(
            view,
            wallet_minor=cash,
            positions={":".join(k): canonical(str(v[0])) for k, v in pos.items()},
            unconfirmed=sum(not confirmed for _, _, confirmed in facts),
        )

    def recover(self, *, idle_refresh=False):
        try:
            return self._refresh(idle_refresh)
        except IncomeHistoryError as err:
            self.phase = "RECONCILE"
            issue = err.issue
            self._atomic(
                lambda db: db.execute(
                    """UPDATE ordivon_capital.usdm_sessions SET phase='RECONCILE',
                       checkpoint=coalesce(checkpoint,'{}'::jsonb) || %s WHERE scope=%s""",
                    (Jsonb({"reasons": [issue["reason"]], "lastIncomeFailure": issue}), self.scope),
                )
            )
            raise
        except Exception:
            # A failed observation must never leave a reusable READY in this process or PG.
            if self.phase != "RECONCILE":
                self._phase("RECONCILE")
            raise

    def _refresh(self, idle_refresh):
        # A quiet observer tick publishes only on atomic replacement.
        # Event receipt, dispatch, restart and the read-side age bound invalidate it.
        if not idle_refresh or self.phase != "READY":
            self._phase("RECONCILE")
        snap = self.venue.snapshot()

        def cursor():
            return self.db.execute(
                "SELECT origin,cursor_ms,seed FROM ordivon_capital.usdm_sessions WHERE scope=%s",
                (self.scope,),
            ).fetchone()

        if not cursor():
            self._bootstrap(snap)
        origin, last, seed = cursor()
        require(snap.ts >= last, "venue clock regression")
        # An inclusive overlap catches late funding. Never advance a disputed interval.
        start = max(origin, last - 3600000)
        rates = self.venue.funding(start, snap.ts)
        # Bootstrap already captured the wallet at origin. Income endpoints are inclusive.
        first = max(start, origin + 1)
        flows = (
            self.venue.capital_flows(first, snap.ts)
            if first <= snap.ts and (self.live or hasattr(self.venue, "capital_flows"))
            else []
        )
        history = (
            self.venue.history(start, snap.ts)
            if self.live or hasattr(self.venue, "history")
            else None
        )
        updates = []
        unknown = []
        opened = set()
        for order, status, oid, canceled in self._orders():
            if status in TERMINAL:
                continue
            report = self.venue.lookup(order)
            if report is None:
                unknown.append(order.cid)
                continue
            require(oid is None or report.oid == oid, "venue identity changed")
            trades = report.validate(order)
            require(all(t.ts >= origin for t in trades), "trade predates stream")
            if report.status in OPEN:
                opened.add((order.symbol, order.cid))
            updates.append((order, report, trades))

        def settle(db):
            for order, report, trades in updates:
                for trade in trades:
                    self._fact(db, trade, True)
                recorded = db.execute(
                    """SELECT body FROM ordivon_capital.usdm_facts WHERE scope=%s
                        AND body->>'symbol'=%s AND body->>'oid'=%s""",
                    (self.scope, order.symbol, report.oid),
                ).fetchall()
                require(
                    {Fill(**r[0]) for r in recorded} == set(trades),
                    "missing or regressive trade history",
                )
                db.execute(
                    "UPDATE ordivon_capital.usdm_orders SET status=%s,oid=%s,executed=%s WHERE scope=%s AND cid=%s",
                    (report.status, report.oid, report.executed, self.scope, order.cid),
                )
            for flow in flows:
                require(
                    isinstance(flow, CapitalFlow) and first <= flow.ts <= snap.ts,
                    "foreign capital window",
                )
                self._fact(db, flow, True)
            for rate in rates:
                require(origin <= rate.ts <= snap.ts, "foreign funding window")
                self._fact(db, rate, True)
            pos, view = self._view(db, int(seed), history, start, snap.ts)
            reasons = []
            if unknown:
                reasons.append("ORDER_UNKNOWN")
            if opened != snap.open_orders:
                reasons.append("OPEN_ORDER_DRIFT")
            if view["unconfirmed"]:
                reasons.append("UNCONFIRMED_TRADE")
            if any(t.ts > snap.ts for _, _, ts in updates for t in ts):
                reasons.append("STALE_SNAPSHOT")
            if minor(snap.cash) != view["wallet_minor"]:
                reasons.append("WALLET_DRIFT")
            if {k: v[0] for k, v in pos.items()} != snap.positions:
                reasons.append("POSITION_DRIFT")
            if snap.entries is not None and any(
                k not in snap.entries or abs(v[1] - snap.entries[k]) > D("0.00000001")
                for k, v in pos.items()
            ):
                reasons.append("ENTRY_DRIFT")
            if not self.venue.clock_ok():
                reasons.append("CLOCK_RECHECK_REQUIRED")
            phase = "RECONCILE" if reasons else "OPEN" if opened else "READY"
            watermark = last if reasons else snap.ts
            details = {
                k: view[k]
                for k in (
                    "positions",
                    "fills",
                    "fees_minor",
                    "realized_minor",
                    "funding_minor",
                    "capital_minor",
                )
            }
            details["reasons"] = reasons
            if self.live and phase == "READY":
                budget = opening_capacity(
                    self.limit,
                    view["reinvestable_minor"],
                    snap.positions,
                    snap.entries,
                    self.venue.marks,
                )
                details.update(
                    capacity=canonical(str(budget)),
                    available=canonical(str(max(D(0), min(budget, self.venue.available)))),
                )
            db.execute(
                "UPDATE ordivon_capital.usdm_sessions SET phase=%s,cursor_ms=%s,reinvestable_minor=%s,checkpoint=%s WHERE scope=%s",
                (
                    phase,
                    watermark,
                    view["reinvestable_minor"] if not reasons else None,
                    Jsonb(details),
                    self.scope,
                ),
            )
            return pos, dict(
                view, phase=phase, reasons=reasons, unknown=unknown, cursor_ms=watermark
            )

        self.positions, view = self._atomic(settle)
        self.settled_minor = view["reinvestable_minor"]
        self.open = opened
        self.phase = view["phase"]
        return view

    def confirmed_net(self, venue):
        require(
            self.live and self.venue is venue and self.phase == "READY", "unreconciled live session"
        )
        row = self._atomic(
            lambda db: db.execute(
                "SELECT reinvestable_minor FROM ordivon_capital.usdm_sessions WHERE scope=%s AND phase='READY'",
                (self.scope,),
            ).fetchone()
        )
        require(row and row[0] == self.settled_minor, "stale settlement checkpoint")
        return int(row[0])

    def _dispatch(self, order, cancel):
        # Persist the irreversible claim before crossing the network boundary.
        def claim(db):
            if cancel:
                count = db.execute(
                    """UPDATE ordivon_capital.usdm_orders SET cancel_claimed=true
                      WHERE scope=%s AND cid=%s AND NOT cancel_claimed""",
                    (self.scope, order.cid),
                ).rowcount
            else:
                count = db.execute(
                    """INSERT INTO ordivon_capital.usdm_orders(scope,cid,terms,status)
                      VALUES(%s,%s,%s,'UNKNOWN') ON CONFLICT DO NOTHING""",
                    (self.scope, order.cid, Jsonb(asdict(order))),
                ).rowcount
            require(count == 1, "intent already claimed")
            db.execute(
                "UPDATE ordivon_capital.usdm_sessions SET phase='RECONCILE' WHERE scope=%s",
                (self.scope,),
            )

        require(self.venue.clock_ok(), "stale session clock")
        if self.live:
            self.venue.preflight(order, cancel=cancel, limit=self.limit, session=self)
        self.phase = "RECONCILE"
        try:
            self._atomic(claim)
        except BaseException:
            if self.live:
                self.venue.permit = None
            raise
        try:
            (self.venue.cancel if cancel else self.venue.send)(order)
        except Exception:
            return dict(phase=self.phase, receipt="UNKNOWN")
        return dict(phase=self.phase, receipt="ACK_REQUIRES_LOOKUP")

    def submit(self, order: Intent):
        require(self.phase == "READY", "reconciliation required")
        key = order.symbol, order.leg
        if order.opening:
            risk = sum(q * p for q, p in self.positions.values()) + decimal(order.price) * decimal(
                order.quantity
            )
            require(
                risk <= reinvested_budget(self.limit, self.settled_minor),
                "gross exposure exceeds limit",
            )
            require(
                not any(sym == order.symbol and leg != order.leg for sym, leg in self.positions),
                "flatten opposing leg first",
            )
        else:
            require(
                self.positions.get(key, (D(0),))[0] >= decimal(order.quantity),
                "reduction exceeds leg",
            )
        return self._dispatch(order, False)

    def cancel(self, cid):
        order = next(
            (
                o
                for o, status, _, claimed in self._orders()
                if o.cid == cid and status in OPEN and not claimed
            ),
            None,
        )
        require(
            order and self.phase == "OPEN" and (order.symbol, cid) in self.open,
            "unconfirmed or already canceled order",
        )
        return self._dispatch(order, True)
