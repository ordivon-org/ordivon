from itertools import combinations

from ordivon_composition.claim_support import supports


def _subsets(items):
    ordered = sorted(items)
    for size in range(len(ordered) + 1):
        yield from map(frozenset, combinations(ordered, size))


def test_shared_evidence_withdrawal_breaks_unfounded_cycle():
    rules = {"G": [["P", "Q"], ["H"]], "H": [["G"]]}
    roots = {"P": {"a", "c"}, "Q": {"b", "c"}}
    both = supports(roots, rules)
    assert both["G"] == both["H"] == {frozenset("ab"), frozenset("c")}
    separate = supports({"P": {"a"}, "Q": {"b"}}, rules)
    assert separate["G"] == separate["H"] == {frozenset("ab")}
    withdrawn = supports({"P": set(), "Q": {"b"}}, rules)
    assert withdrawn == {"P": set(), "Q": {frozenset("b")}, "G": set(), "H": set()}


def test_minimal_supports_agree_with_all_boolean_models():
    # Entailment by intersection of models is independent of iteration order,
    # proof enumeration, cycle detection and the production pruning strategy.
    candidates = (
        ("G", ("P", "Q")),
        ("G", ("H",)),
        ("H", ("G",)),
        ("H", ("P",)),
        ("P", ("R",)),
        ("Q", ("Q",)),
    )
    roots = {"P": {"a", "c"}, "Q": {"b", "c"}}
    for clauses in _subsets(candidates):
        rules = {}
        atoms = set(roots)
        for head, body in sorted(clauses):
            rules.setdefault(head, []).append(list(body))
            atoms.update((head, *body))
        models = [
            m
            for m in _subsets(atoms)
            if all(head in m or not m.issuperset(body) for head, body in clauses)
        ]
        entailments = {}
        for evidence in _subsets("abc"):
            facts = {atom for atom, ids in roots.items() if ids & evidence}
            entailments[evidence] = set.intersection(atoms, *(m for m in models if facts <= m))
        for available in _subsets("abc"):
            active = {atom: ids & available for atom, ids in roots.items()}
            expected = {}
            for atom in atoms:
                sufficient = {
                    s
                    for s, true_atoms in entailments.items()
                    if s <= available and atom in true_atoms
                }
                expected[atom] = {s for s in sufficient if not any(t < s for t in sufficient)}
            assert supports(active, rules) == expected, (available, rules)
