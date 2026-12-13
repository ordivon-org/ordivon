"""Pure explanation of one declared readback cut. No issuer or action authority."""

from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from jsonschema import Draft202012Validator

from .claim_support import Index, Rules, reachable, reverse_edges, supports
from .interface_contract_r2 import READBACK_SCHEMA, evaluate_readback, readback_standing
from .json_evidence import CircuitContractError, _canonical_bytes, _load_json, canonical_digest

type Document = dict[str, Any]


def claim_schema() -> Document:
    defs = _load_json(READBACK_SCHEMA)["$defs"]
    ref = {"$ref": "#/$defs/id"}
    names = {"$ref": "#/$defs/names"}

    def record(**properties):
        return {
            "type": "object",
            "additionalProperties": False,
            "required": list(properties),
            "properties": properties,
        }

    def array(item, limit):
        return {"type": "array", "items": item, "maxItems": limit, "uniqueItems": True}

    sample = record(
        observation={"$ref": "#/$defs/observation"},
        expectation={"$ref": "#/$defs/expectation"},
        cost={"type": "integer", "minimum": 0},
    )
    rule = record(id=ref, when=names, then=ref)
    transfer = record(**{"from": ref, "to": ref, "requires": names})
    schema = record(goal=ref, samples=array(sample, 10), rules=array(rule, 128))
    schema["properties"].update(
        withdraw=array(defs["binding"]["properties"]["sample"], 10),
        disable=array(ref, 128),
        transfers=array(transfer, 64),
        polarities={
            "type": "object",
            "propertyNames": ref,
            "additionalProperties": {"enum": ["supported", "refuted"]},
        },
    )
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$defs": defs, **schema}


@dataclass(frozen=True)
class Cut:
    rules: Rules
    direct: dict[str, dict[str, str]]
    positive: Index
    usable: Index
    affected: set[str]
    declarations: list[Document]


def _support_inputs(direct: dict[str, dict[str, str]]) -> tuple[dict[str, set[str]], set[str]]:
    roots = {p: {k for k, v in rows.items() if v == "supported"} for p, rows in direct.items()}
    blocked = {
        p for p, rows in direct.items() if {"refuted", "conflict"}.intersection(rows.values())
    }
    return roots, blocked


def _rule_bodies(rules: Rules, head: str) -> set[frozenset[str]]:
    return {frozenset(body) for body in rules.get(head, [])}


def _derive(request: Document, previous: Cut | None = None, *, scenario: bool = False) -> Cut:
    removed = set(request.get("withdraw", [])) if scenario else set()
    disabled = set(request.get("disable", [])) if scenario else set()
    seeds: set[str] = set()
    rules: Rules = {}
    declarations = []
    for rule in request["rules"]:
        if rule["id"] in disabled:
            seeds.add(rule["then"])
        else:
            declarations.append(rule)
            rules.setdefault(rule["then"], []).append(rule["when"])
    direct: dict[str, dict[str, str]] = {}
    for row in request["samples"]:
        obs = row["observation"]
        key = obs["binding"]["sample"]
        if key in removed:
            seeds.update(obs["facts"])
        else:
            expected = set(row["expectation"]["requires"])
            for name, status in obs["facts"].items():
                status = readback_standing(
                    status, request.get("polarities", {}).get(name, "supported")
                )
                if name not in expected and status == "supported":
                    continue
                direct.setdefault(name, {})[key] = status

    roots, blocked = _support_inputs(direct)
    # Preserve the counterexample even when there is another, cheaper derivation.
    safe_rules = {p: bodies for p, bodies in rules.items() if p not in blocked}
    safe_roots = {p: ids if p not in blocked else set() for p, ids in roots.items()}
    edges = reverse_edges(rules)
    atoms = set(roots) | set(rules) | set(edges)
    safe_atoms = set(safe_roots) | set(safe_rules) | set(reverse_edges(safe_rules))
    region = None
    if previous is not None:
        old_roots, old_blocked = _support_inputs(previous.direct)
        seeds.update(old_blocked ^ blocked)
        seeds.update(
            p
            for p in old_roots.keys() | roots.keys()
            if old_roots.get(p, set()) != roots.get(p, set())
        )
        seeds.update(
            p
            for p in previous.rules.keys() | rules.keys()
            if _rule_bodies(previous.rules, p) != _rule_bodies(rules, p)
        )
        seeds.update(atoms ^ previous.positive.keys())
        seeds.update(safe_atoms ^ previous.usable.keys())
        # Both old and new dependency edges matter: deleted edges and cycles
        # cannot keep old conclusions alive, and new edges propagate new facts.
        old_edges = reverse_edges(previous.rules)
        union = {
            p: old_edges.get(p, set()) | edges.get(p, set())
            for p in old_edges.keys() | edges.keys()
        }
        region = reachable(seeds, union)
    positive = supports(
        roots, rules, previous=previous.positive if previous else None, affected=region
    )
    usable = supports(
        safe_roots, safe_rules, previous=previous.usable if previous else None, affected=region
    )
    # Drop atoms absent from the current cut, as a clean evaluation does.
    positive = {p: positive[p] for p in atoms}
    usable = {p: usable[p] for p in safe_atoms}
    return Cut(
        rules,
        direct,
        positive,
        usable,
        region if region is not None else set(positive),
        declarations,
    )


def _trace(cut: Cut, goal: str, selected: set[str]) -> list[Document]:
    # Pick an acyclic witness even if a cheaper path is hidden behind recursion.
    reached = {
        p
        for p, rows in cut.direct.items()
        if cut.usable.get(p) and any(k in selected and v == "supported" for k, v in rows.items())
    }
    steps = []
    while goal not in reached:
        before = len(reached)
        for rule in cut.declarations:
            head = rule["then"]
            if head not in reached and cut.usable.get(head) and reached.issuperset(rule["when"]):
                reached.add(head)
                steps.append(rule)
        if len(reached) == before:
            raise CircuitContractError("support without a grounded derivation")
    needed = {goal}
    witness = []
    for rule in reversed(steps):
        if rule["then"] in needed:
            needed.update(rule["when"])
            witness.append(rule)
    return witness[::-1]


def _explain(cut: Cut, goal: str, costs: dict[str, int], transfers: list[Document]) -> Document:
    reverse = reverse_edges(cut.rules)
    required = {
        head: {atom for body in bodies for atom in body} for head, bodies in cut.rules.items()
    }
    relevant = sorted(reachable({goal}, required))
    tracked = set(relevant) | {row["from"] for row in transfers}
    negative = {
        p: sorted(k for k, v in cut.direct.get(p, {}).items() if v in {"refuted", "conflict"})
        for p in tracked
    }

    def status(p):
        if "conflict" in cut.direct.get(p, {}).values() or (negative[p] and cut.positive.get(p)):
            return "conflict"
        if negative[p]:
            return "refuted"
        return "supported" if cut.usable.get(p) else "unknown"

    def rank(path):
        return (sum(costs[i] for i in path), len(path), sorted(path))

    def best(paths):
        if not paths:
            return None
        cost, _, keys = rank(min(paths, key=rank))
        return {"cost": cost, "samples": keys}

    why = best(cut.usable.get(goal))
    how = _trace(cut, goal, set(why["samples"])) if why else []
    return dict(
        standing=status(goal),
        basis="declared_rule" if how else ("pinned_sample" if why else "no_usable_support"),
        transfers=[
            {
                **row,
                "standing": "hypothesis",
                "sourceStanding": status(row["from"]),
                "sourceWitness": best(cut.usable.get(row["from"])),
                "targetAcceptanceEstablished": False,
            }
            for row in transfers
        ],
        why=why,
        alternativeCount=len(cut.usable.get(goal, ())),
        counterevidence={p: ids for p, ids in negative.items() if ids},
        conditionalPositiveWitnesses={
            p: best(cut.positive[p])
            for p in relevant
            if status(p) == "conflict" and cut.positive.get(p)
        },
        how=how,
        rules=[rule for rule in cut.declarations if rule["then"] in relevant],
        alternativeGaps=[p for p in relevant if status(p) != "supported"] if why else [],
        remaining=[
            {
                "predicate": p,
                "state": status(p),
                "observations": cut.direct.get(p, {}),
                "nextCheck": {
                    "unknown": "supply_bound_evidence",
                    "conflict": "resolve_conflict",
                    "refuted": "review_counterexample",
                }[status(p)],
            }
            for p in relevant
            if not why and status(p) != "supported"
        ],
        dependents=sorted(reachable({goal}, reverse) - {goal}),
    )


@dataclass(frozen=True)
class _QualifiedRequest:
    digest: str
    costs: dict[str, int]
    receipts: dict[str, Document]
    scope: Document | None


def _qualify(request: Document) -> _QualifiedRequest:
    digest = canonical_digest(request)
    error = next(Draft202012Validator(claim_schema()).iter_errors(request), None)
    if error:
        raise CircuitContractError(f"{error.json_path}: {error.validator}")
    costs = {}
    receipts = {}
    scope = None
    polarities = request.get("polarities", {})
    requested = set()
    for entry in request["samples"]:
        checked = evaluate_readback(entry["observation"], entry["expectation"])
        binding = checked["binding"]
        key = binding["sample"]
        if checked["bindingMismatches"] or checked["effectsOutsideBudget"]:
            raise CircuitContractError("unbound or effectful sample")
        if key in costs or type(entry["cost"]) is not int:
            raise CircuitContractError("duplicate sample or non-integer cost")
        costs[key] = entry["cost"]
        requires = entry["expectation"]["requires"]
        requested.update(requires)
        observed = {p: entry["observation"]["facts"].get(p, "unknown") for p in requires}
        receipts[key] = {
            "observed": observed,
            "expectationDigest": checked["expectationDigest"],
            "unmet": {
                p: state
                for p, v in observed.items()
                if (state := readback_standing(v, polarities.get(p, "supported"))) != "supported"
            },
            "cost": costs[key],
            "requires": entry["expectation"]["requires"],
        }
        # No inferred equivalence between generations. All non-fact payload
        # values must match as well as owner, operation, subject, source and context.
        identity = {k: v for k, v in binding.items() if k != "sample"}
        identity["valuesDigest"] = canonical_digest(entry["observation"]["values"])
        if scope is not None and identity != scope:
            raise CircuitContractError("mixed readback scopes")
        scope = identity
    rule_ids = {rule["id"] for rule in request["rules"]}
    if (
        len(rule_ids) != len(request["rules"])
        or polarities.keys() - requested
        or set(request.get("disable", [])) - rule_ids
        or set(request.get("withdraw", [])) - costs.keys()
    ):
        raise CircuitContractError("unbound rule or sample reference")
    return _QualifiedRequest(digest, costs, receipts, scope)


def _render(request: Document, qualified: _QualifiedRequest, cut: Cut) -> Document:
    goal = request["goal"]
    transfers = request.get("transfers", [])
    answer = _explain(cut, goal, qualified.costs, transfers)
    if request.get("withdraw") or request.get("disable"):
        changed = _derive(request, cut, scenario=True)
        answer["whatIf"] = {
            **_explain(changed, goal, qualified.costs, transfers),
            "recomputed": sorted(changed.affected),
            "withdraw": request.get("withdraw", []),
            "disable": request.get("disable", []),
        }
    return dict(
        kind="ordivon.claim-explanation",
        schemaVersion=1,
        truthRole="conditional-on-declared-rules-and-pinned-samples",
        goal=goal,
        queryDigest=qualified.digest,
        scope=qualified.scope,
        receipts=qualified.receipts,
        authorityGranted=False,
        automaticRetryAdmissible=False,
        currentnessEstablished=False,
        domainAcceptanceEstablished=False,
        proofReuseAdmissible=False,
        polarities=request.get("polarities", {}),
        **answer,
    )


def explain_claim(request: Document) -> Document:
    qualified = _qualify(request)
    return _render(request, qualified, _derive(request))


class IdentityChanges(TypedDict):
    added: list[str]
    removed: list[str]
    modified: list[str]


class ClaimChanges(TypedDict):
    samples: IdentityChanges
    rules: IdentityChanges
    polarities: list[str]


class ClaimComparison(TypedDict):
    kind: Literal["ordivon.claim-comparison"]
    schemaVersion: Literal[1]
    truthRole: Literal["comparison-of-declared-pinned-cuts"]
    scopeRelation: Literal["EXACT_MATCH", "DIFFERENT", "UNBOUND"]
    goalRelation: Literal["SAME_ID", "DIFFERENT_ID"]
    changes: ClaimChanges
    recomputedPredicates: list[str]
    retainedSupportPredicates: list[str]
    previous: Document
    current: Document
    authorityGranted: Literal[False]
    automaticRetryAdmissible: Literal[False]
    currentnessEstablished: Literal[False]
    domainAcceptanceEstablished: Literal[False]
    proofReuseAdmissible: Literal[False]


def _identity_changes(old: dict[str, Document], new: dict[str, Document]) -> IdentityChanges:
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "modified": sorted(
            k
            for k in old.keys() & new.keys()
            if _canonical_bytes(old[k]) != _canonical_bytes(new[k])
        ),
    }


def compare_claims(previous: Document, current: Document) -> ClaimComparison:
    """Compare two separately qualified cuts; reuse only the in-call derivation index."""
    old, new = _qualify(previous), _qualify(current)
    relation: Literal["EXACT_MATCH", "DIFFERENT", "UNBOUND"]
    if old.scope is None or new.scope is None:
        relation = "UNBOUND"
    elif _canonical_bytes(old.scope) == _canonical_bytes(new.scope):
        relation = "EXACT_MATCH"
    else:
        relation = "DIFFERENT"
    before = _derive(previous)
    after = _derive(current, before if relation == "EXACT_MATCH" else None)

    def samples(q: Document) -> dict[str, Document]:
        return {s["expectation"]["binding"]["sample"]: s for s in q["samples"]}

    def rules(q: Document) -> dict[str, Document]:
        return {r["id"]: r for r in q["rules"]}

    old_polarity, new_polarity = previous.get("polarities", {}), current.get("polarities", {})
    return {
        "kind": "ordivon.claim-comparison",
        "schemaVersion": 1,
        "truthRole": "comparison-of-declared-pinned-cuts",
        "scopeRelation": relation,
        "goalRelation": "SAME_ID" if previous["goal"] == current["goal"] else "DIFFERENT_ID",
        "changes": {
            "samples": _identity_changes(samples(previous), samples(current)),
            "rules": _identity_changes(rules(previous), rules(current)),
            "polarities": sorted(
                p
                for p in old_polarity.keys() | new_polarity.keys()
                if old_polarity.get(p) != new_polarity.get(p)
            ),
        },
        "recomputedPredicates": sorted(after.affected),
        "retainedSupportPredicates": (
            sorted((before.positive.keys() & after.positive.keys()) - after.affected)
            if relation == "EXACT_MATCH"
            else []
        ),
        "previous": _render(previous, old, before),
        "current": _render(current, new, after),
        "authorityGranted": False,
        "automaticRetryAdmissible": False,
        "currentnessEstablished": False,
        "domainAcceptanceEstablished": False,
        "proofReuseAdmissible": False,
    }
