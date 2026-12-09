#!/usr/bin/env python3
"""Classify the Runtime test surface by verification strength.

This is a static audit, not a proof. It answers one question: where is
behaviour currently guarded only by example-based unit tests or by
repository-text assertions, and where is it guarded by properties or a
formal model?

Categories per file:
  unit        #[test] / pytest test functions not otherwise classified
  property    proptest! / prop_assert / hypothesis
  formal      #[kani::proof]
  live        #[ignore] or an explicit live DSN gate
  text        include_str! of non-SQL source, or read_text()+assert on source

Usage:
  python3 scripts/test_surface_audit.py [--json PATH] [--min-tests N]
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"target", ".venv", "__pycache__", ".git"}

RUST_TEST = re.compile(r"^\s*#\[(?:tokio::)?test\]", re.M)
PY_TEST = re.compile(r"^def test_", re.M)
PROPERTY = re.compile(r"proptest!|prop_assert|prop_assume|from hypothesis|@given")
KANI = re.compile(r"#\[kani::proof\]")
IGNORE = re.compile(r"#\[ignore")
LIVE_DSN = re.compile(r"ORDIVON_[A-Z_]*TEST_DSN|ORDIVON_PG_TEST_DSN")
EXPLAIN = re.compile(r"EXPLAIN\s+QUERY\s+PLAN")
INCLUDE_SRC = re.compile(r'include_str!\(\s*"(?!.*\.sql)"[^)]*\)')
READ_TEXT = re.compile(r"read_text\(|read_to_string\(")
ASSERT = re.compile(r"\bassert")

TEXT_TARGETS = ("tools.rs", ".ps1", ".cs", "docs/", "runtime.rs", "windows.rs")


def classify_rust(path: Path) -> dict[str, int]:
    text = path.read_text(encoding="utf-8", errors="replace")
    unit = len(RUST_TEST.findall(text))
    prop = len(PROPERTY.findall(text))
    kani = len(KANI.findall(text))
    ignored = len(IGNORE.findall(text))
    live = len(LIVE_DSN.findall(text))
    text_oracle = 0
    if INCLUDE_SRC.search(text) and any(t in text for t in TEXT_TARGETS):
        text_oracle += 1
    if EXPLAIN.search(text):
        text_oracle += 1
    return {
        "tests": unit,
        "property": prop,
        "formal": kani,
        "ignored": ignored,
        "live": live,
        "text_oracle": text_oracle,
    }


def classify_python(path: Path) -> dict[str, int]:
    text = path.read_text(encoding="utf-8", errors="replace")
    tests = len(PY_TEST.findall(text))
    prop = len(PROPERTY.findall(text))
    text_oracle = 1 if READ_TEXT.search(text) and ASSERT.search(text) else 0
    return {
        "tests": tests,
        "property": prop,
        "formal": 0,
        "ignored": 0,
        "live": 0,
        "text_oracle": text_oracle,
    }


def as_int(value: object) -> int:
    return value if isinstance(value, int) else int(str(value))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path)
    parser.add_argument("--min-tests", type=int, default=10)
    args = parser.parse_args()

    rows: list[dict[str, object]] = []
    for path in sorted(ROOT.rglob("*")):
        if any(part in SKIP for part in path.parts):
            continue
        if not path.is_file():
            continue
        if path.suffix == ".rs" and ("/crates/" in str(path) or "/tests/" in str(path)):
            counts = classify_rust(path)
            kind = "rust"
        elif path.suffix == ".py" and "/tests/" in str(path):
            counts = classify_python(path)
            kind = "python"
        else:
            continue
        if counts["tests"] == 0 and counts["formal"] == 0 and counts["property"] == 0:
            continue
        rows.append(
            {
                "path": str(path.relative_to(ROOT)),
                "kind": kind,
                **counts,
                "strength": counts["formal"] + counts["property"],
            }
        )

    specs = sorted(p.name for p in (ROOT / "formal").glob("*.tla"))
    cfgs = sorted(p.name for p in (ROOT / "formal").glob("*.cfg"))

    total = {
        "files": len(rows),
        "tests": sum(as_int(r["tests"]) for r in rows),
        "property": sum(as_int(r["property"]) for r in rows),
        "formal": sum(as_int(r["formal"]) for r in rows),
        "ignored": sum(as_int(r["ignored"]) for r in rows),
        "live": sum(as_int(r["live"]) for r in rows),
        "text_oracle": sum(as_int(r["text_oracle"]) for r in rows),
        "tla_specs": len(specs),
        "tla_cfgs": len(cfgs),
    }

    # Hotspots: many examples, no property and no formal proof in the file.
    hotspots = [
        r
        for r in rows
        if as_int(r["tests"]) >= args.min_tests and r["strength"] == 0
    ]
    hotspots.sort(key=lambda r: -as_int(r["tests"]))
    text_oracles = [r for r in rows if as_int(r["text_oracle"]) > 0]
    text_oracles.sort(key=lambda r: -as_int(r["tests"]))

    report = {
        "total": total,
        "hotspots_without_property_or_formal": hotspots[:25],
        "text_oracle_files": text_oracles,
        "files": rows,
    }

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({"total": total}, indent=2))
    print("\nTop example-only files (tests, no property/formal):")
    for row in hotspots[:12]:
        print(f"  {row['tests']:4d}  {row['path']}")
    print("\nText-oracle files:")
    for row in text_oracles:
        print(f"  {row['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
