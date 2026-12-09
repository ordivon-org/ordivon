"""Compare search implementations on one configured catalog (no service mutation).

The qrels below are deliberately small, fixed positive anchors, not exhaustive
relevance judgments. Precision and recall are relative to these anchors.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter

from ordivon_skills.catalog import SkillCatalog
from ordivon_skills.config import load_skills_mcp_config

SOURCE_QUERIES = {
    "ECC": "ecc-native",
    "Matt": "matt-native",
    "Superpowers": "obra-superpowers",
    "Spec Kit": "spec-kit-native",
    "REA": "rea-native",
}
TASK_QUERIES = {
    "rust migration": {"ecc-native/rust-patterns"},
    "rust refactoring": {"ecc-native/rust-patterns"},
    "migrate Python to Rust": {"ecc-native/rust-patterns"},
    "Rust 原生化": {"ecc-native/rust-patterns"},
    "code review": {"matt-native/code-review", "obra-superpowers/receiving-code-review",
                    "obra-superpowers/requesting-code-review"},
    "test-driven development": {"obra-superpowers/test-driven-development", "matt-native/tdd"},
}
NEGATIVE_QUERIES = ("PostgreSQL migration", "matt-native/implement-spec")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=10)
    args = parser.parse_args()
    if args.repeat < 2:
        parser.error("--repeat must be at least 2")
    cfg = load_skills_mcp_config(args.config)
    start = perf_counter()
    catalog = SkillCatalog.scan(cfg.sources, audited_skill_ids=cfg.audited_skill_ids,
                                user_explicit_skill_ids=cfg.user_explicit_skill_ids)
    scan_ms = (perf_counter() - start) * 1000
    queries = [*SOURCE_QUERIES, *TASK_QUERIES, *NEGATIVE_QUERIES]
    actual = {q: catalog.search(q, limit=5) for q in queries}
    recall, precision, mrr, ndcg = [], [], [], []
    for query, qrels in TASK_QUERIES.items():
        ids = [r.skill_id for r in actual[query]]
        hits = [int(i in qrels) for i in ids]
        recall.append(sum(hits) / len(qrels))
        precision.append(sum(hits) / 5)
        mrr.append(next((1 / i for i, hit in enumerate(hits, 1) if hit), 0))
        ideal = sum(1 / math.log2(i + 1) for i in range(1, min(5, len(qrels)) + 1))
        ndcg.append(sum(hit / math.log2(i + 1) for i, hit in enumerate(hits, 1)) / ideal)
    times = []
    for _ in range(args.repeat):
        for q in queries:
            start = perf_counter()
            catalog.search(q, limit=5)
            times.append((perf_counter() - start) * 1000)
    explicit = catalog.search("matt-native/implement-spec", invocation_mode="explicit", limit=5)
    print(json.dumps({
        "catalogRevision": catalog.catalog_revision,
        "implicitSnapshotRevision": catalog.view().snapshot_revision,
        "scanMs": round(scan_ms, 3),
        "sourceAccuracyAt1": sum(bool(actual[q]) and actual[q][0].source_id == source
                                 for q, source in SOURCE_QUERIES.items()) / len(SOURCE_QUERIES),
        "anchorRecallAt5": sum(recall) / len(recall),
        "anchorPrecisionAt5": sum(precision) / len(precision),
        "anchorMRR": sum(mrr) / len(mrr),
        "anchorNDCGAt5": sum(ndcg) / len(ndcg),
        "taskZeroResultRate": sum(not actual[q] for q in TASK_QUERIES) / len(TASK_QUERIES),
        "latencyMs": {"p50": median(times), "p95": quantiles(times, n=100)[94],
                      "p99": quantiles(times, n=100)[98]},
        "queries": {q: [r.skill_id for r in rows] for q, rows in actual.items()},
        "explicitExact": [r.skill_id for r in explicit],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
