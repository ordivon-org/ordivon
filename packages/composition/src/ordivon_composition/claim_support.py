"""Inclusion-minimal supports for finite positive rules with nonempty premises."""

from collections import defaultdict, deque
from collections.abc import Iterable

from .json_evidence import CircuitContractError

type Rules = dict[str, list[list[str]]]
type Family = set[frozenset[str]]
type Index = dict[str, Family]


def _minimal(items: Iterable[frozenset[str]]) -> Family:
    kept: Family = set()
    for item in sorted(set(items), key=len):
        if not any(previous <= item for previous in kept):
            kept.add(item)
    return kept


def reverse_edges(rules: Rules) -> dict[str, set[str]]:
    edges: dict[str, set[str]] = defaultdict(set)
    for head, alternatives in rules.items():
        for body in alternatives:
            if not body:
                raise CircuitContractError("empty derivation")
            for atom in body:
                edges[atom].add(head)
    return edges


def reachable(start: set[str], edges: dict[str, set[str]]) -> set[str]:
    seen = start.copy()
    pending = list(start)
    while pending:
        for atom in edges.get(pending.pop(), ()):
            if atom not in seen:
                seen.add(atom)
                pending.append(atom)
    return seen


def supports(
    roots: dict[str, set[str]],
    rules: Rules,
    *,
    previous: Index | None = None,
    affected: set[str] | None = None,
) -> Index:
    edges = reverse_edges(rules)
    # Reset the whole dependent region, including cycles. Cached output is
    # internal to one query; it never crosses the evidence admission boundary.
    changed = set(roots) | set(rules) | set(edges) if affected is None else affected
    known = {} if previous is None else previous.copy()
    for atom in changed:
        known[atom] = {frozenset([key]) for key in roots.get(atom, ())}
    pending = deque(sorted(changed.intersection(rules)))
    queued = set(pending)
    budget = 250000
    while pending:
        head = pending.popleft()
        queued.remove(head)
        result = known[head]
        for body in rules[head]:
            if any(not known.get(term) for term in body):
                continue
            products: Family = {frozenset()}
            for term in body:
                choices = known[term]
                budget -= len(products) * len(choices)
                if budget < 0:
                    raise CircuitContractError("support expansion limit exceeded")
                products = _minimal(left | right for left in products for right in choices)
            result = _minimal(result | products)
        if result != known[head]:
            known[head] = result
            for consumer in sorted(edges.get(head, ())):
                if consumer not in queued:
                    pending.append(consumer)
                    queued.add(consumer)
    return known
