from contextlib import contextmanager
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.registration_protocol import identity
from ordivon_capital.trading.usdm_protocol import require


def key(revision, config):
    return digest(["flow.paper.v1", revision, config])


def runs(db):
    return dict(
        db.execute("""SELECT DISTINCT ON(experiment) experiment,body->>'kind'
    FROM public.research_flow_events WHERE body->>'kind' IN ('START','RESUME','PAUSE')
    ORDER BY experiment,seq DESC""").fetchall()
    )


@contextmanager
def fence(db, eid):
    require(db.autocommit, "INDEPENDENT_TRANSACTION_REQUIRED")
    k = "flow:" + eid
    db.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))", (k,))
    try:
        yield
    finally:
        db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (k,))


@dataclass
class Run:
    eid: str
    revision: str
    config: dict
    seq: int = -1
    stamp: int = 0
    receipt: str = ""
    enabled: bool = False
    allowed: tuple = ()
    screened: dict = field(default_factory=dict)
    last: dict | None = None
    rounds: int = 0
    visited: dict = field(default_factory=dict)
    plans: dict = field(default_factory=dict)
    rotationUntil: int = 0
    errors: list = field(default_factory=list)
    measured: set = field(default_factory=set)
    panels: dict = field(default_factory=dict)
    attempts: set = field(default_factory=set)
    requested: int | None = None
    record: dict | None = None

    def fold(self, seq, receipt, b):
        kind = b["kind"]
        require(
            self.eid == b["experiment"]
            and b["seq"] == seq == self.seq + 1
            and b["previous"] == self.receipt
            and b["atMs"] >= self.stamp
            and receipt == digest(b),
            "FLOW_CHAIN_MISMATCH",
        )
        if kind in ("START", "RESUME"):
            require(
                b.get("allowedEffects") == ["PUBLIC_CAPTURE", "RESEARCH_PG"], "MISSING_FLOW_EFFECTS"
            )
            self.allowed = tuple(b["allowedEffects"])
        if seq == 0:
            require(
                kind == "START" and self.eid == key(b["revision"], b["config"]), "FLOW_IDENTITY"
            )
            self.revision = b["revision"]
            self.config = b["config"]
            self.enabled = True
        elif kind == "ROUND":
            x = b["value"]
            require(
                self.enabled
                and x["ordinal"] == self.rounds + 1
                and (not self.last or x["atMs"] >= self.last["nextMs"]),
                "FLOW_ROUND_CONFLICT",
            )
            self.rounds += 1
            self.last = x
            if "adaptive" in x:
                p = x["adaptive"]
                self.panels[self.rounds] = (receipt, p)
                if "stopping" in self.config:
                    from ordivon_capital.research import stopping_study as study

                    require(
                        bool(p["trials"]) == ("study" in p)
                        and p["mode"] != "SELECT"
                        and (x["action"] == "STOP_POLICY")
                        == (p.get("study", {}).get("action") == "ENTER"),
                        "STOP_ROUTE",
                    )
                    if "study" in p:
                        d = p["study"]
                        require(
                            d["regime"]["windowDigest"] == p["windowDigest"]
                            and x["ranked"][d["allocation"]["index"]] == p["signal"]
                            and (d["action"] != "ENTER" or p["route"] == "ABSTAIN"),
                            "STOP_SUBJECT",
                        )
                        study.validate(
                            d,
                            [t["plan"] for t in p["trials"]],
                            self.config,
                            x["atMs"],
                            self.allowed,
                        )
                style = p.get("route", "TAKER" if x["plan"] else "ABSTAIN")
                if "joint" in self.config:
                    from ordivon_capital.research.execution_routing import route

                    require(
                        style == p.get("route")
                        and bool(x["plan"]) == (style == "TAKER")
                        and bool(x["opportunity"]) == bool(x["plan"])
                        and (x["action"] == "QUEUE") == (style == "MAKER")
                        and (x["action"] == "REGISTER") == (style == "TAKER"),
                        "FLOW_ROUTE_MISMATCH",
                    )
                    if style != "ABSTAIN":
                        matches = [t for t in p["trials"] if t["holdMs"] == p["holdMs"]]
                        require(
                            len(matches) == 1 and not matches[0]["unresolved"],
                            "FLOW_ROUTE_MISMATCH",
                        )
                        trial = matches[0]
                        j = trial["joint"]
                        routes = self.config["probeRoutes"]
                        is_probe = p["mode"] == "PROBE"
                        expected = route(
                            not x["reasons"],
                            True,
                            "RESEARCH_PG" in self.allowed,
                            "PUBLIC_CAPTURE" in self.allowed,
                            j["state"] == "INSUFFICIENT",
                            self.rounds <= self.config["adaptive"]["probeRounds"]
                            and p["holdMs"] == self.config["holdMs"],
                            routes[(self.rounds - 1) % len(routes)] == "MAKER",
                            j["route"] == "TAKER",
                            j["route"] == "MAKER",
                        )
                        require(
                            expected.name == style
                            and (j["state"] == "INSUFFICIENT") == is_probe
                            and j["state"] in ("INSUFFICIENT", "QUALIFIED")
                            and x["selection"]["window"]["endMs"] <= x["atMs"]
                            and x["selection"]["window"]["digest"] == p["windowDigest"]
                            and (style != "TAKER" or x["plan"] == trial["plan"]),
                            "FLOW_ROUTE_MISMATCH",
                        )
                require(
                    (p["mode"] in ("PROBE", "SELECT")) == (style != "ABSTAIN")
                    and all(
                        t["plan"]["experiment"] == self.eid
                        and t["plan"]["entry_ms"] > b["atMs"]
                        and t["plan"]["symbol"] == p["signal"]
                        and t["plan"]["exit_ms"] - t["plan"]["entry_ms"] == t["holdMs"]
                        for t in p["trials"]
                    ),
                    "FLOW_PANEL_MISMATCH",
                )
                if x["plan"]:
                    require(
                        any(
                            t["plan"] == x["plan"]
                            and t["holdMs"] == p["holdMs"]
                            and not t["unresolved"]
                            and t["edge"]["state"]
                            == ("INSUFFICIENT" if p["mode"] == "PROBE" else "QUALIFIED")
                            for t in p["trials"]
                        ),
                        "FLOW_PANEL_MISMATCH",
                    )
            self.errors = []
            if self.requested == self.rounds:
                self.record = dict(round=x, decisionReceipt=receipt, errors=self.errors)
            self.measured.update(x["measured"])
            for symbol in x["selected"]:
                self.visited[symbol] = self.rounds
            if x["rotation"]:
                self.attempts.add(x["rotation"])
                self.visited[x["rotation"]] = self.rounds
                self.rotationUntil = x["atMs"] + self.config["rotationMinutes"] * 60000
            if x["plan"]:
                spec = x["plan"]
                require(
                    x["opportunity"] == identity(spec)
                    and spec["experiment"] == self.eid
                    and x["selection"]["window"]["endMs"] <= x["atMs"] < spec["entry_ms"],
                    "FLOW_PLAN_MISMATCH",
                )
                self.plans[x["opportunity"]] = spec
                if x.get("adaptive", {}).get("mode", "SELECT") == "SELECT":
                    self.screened[x["opportunity"]] = spec
        elif kind == "ERROR":
            require(self.last is not None, "FLOW_MISSING_ROUND")
            self.errors.append(b["value"])
        else:
            require(kind == ("PAUSE" if self.enabled else "RESUME"), "FLOW_CONTROL_CONFLICT")
            self.enabled = not self.enabled
        self.seq, self.receipt, self.stamp = seq, receipt, b["atMs"]

    def append(self, db, kind, value=None):
        b = dict(
            kind=kind,
            experiment=self.eid,
            seq=self.seq + 1,
            previous=self.receipt,
            atMs=ledger._clock(db),
            value=value,
        )
        if kind in ("START", "RESUME"):
            b.update(
                revision=self.revision,
                config=self.config,
                allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"],
            )
        h = digest(b)
        self.fold(b["seq"], h, b)
        db.execute(
            "INSERT INTO public.research_flow_events VALUES (%s,%s,%s,%s)",
            (self.eid, self.seq, h, Jsonb(b)),
        )

    def heads(self, db):
        heads = ledger._heads(db, eid=self.eid)
        require(
            all(self.plans.get(h["opportunity"]) == h["spec"] for h in heads), "FLOW_FOREIGN_ORDER"
        )
        return heads


def load(db, eid, revision=None, config=None, ordinal=None):
    r = Run(eid, revision, config, receipt=eid, requested=ordinal)
    for row in db.execute(
        "SELECT seq,receipt,body FROM public.research_flow_events WHERE experiment=%s ORDER BY seq",
        (eid,),
    ):
        r.fold(*row)
    require(r.seq >= 0 or config and key(revision, config) == eid, "UNKNOWN_FLOW")
    return r


def check_registration(db, spec, token):
    require(
        db.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
            ("flow:" + spec["experiment"],),
        ).fetchone()[0],
        "FLOW_BUSY",
    )
    latest = db.execute(
        "SELECT receipt,body FROM public.research_flow_events WHERE experiment=%s ORDER BY seq DESC LIMIT 1",
        (spec["experiment"],),
    ).fetchone()
    if latest or token:
        require(
            latest
            and token == latest[0] == digest(latest[1])
            and latest[1]["kind"] == "ROUND"
            and latest[1]["value"]["plan"] == spec,
            "FLOW_BINDING_REQUIRED",
        )

        return latest[1]["value"]["screen"]
