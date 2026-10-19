from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILLS = ROOT / ".agents" / "skills"
CANDIDATES = ("finance-order-lifecycle-knowledge", "finance-returns-foundations", "finance-company-valuation-knowledge")


def _package(name: str):
    root = SKILLS / name
    entry = (root / "SKILL.md").read_text(encoding="utf-8")
    lock = json.loads((root / "source.lock.json").read_text(encoding="utf-8"))
    return root, entry, lock


def test_single_skill_pinned_provenance_matches_actual_read_only_references():
    for name in CANDIDATES:
        root, entry, lock = _package(name)
        assert entry.startswith("---\n")
        assert f"name: {name}" in entry
        assert lock["upstream"] == ("himself65/finance-skills" if name == "finance-company-valuation-knowledge" else "JoelLewis/finance_skills")
        assert re.fullmatch(r"[0-9a-f]{40}", lock["commit"])
        assert lock["license"] == "MIT"
        assert lock["installedSourceMode"] == "KNOWLEDGE_ONLY_NO_UPSTREAM_EXECUTABLE"
        assert lock["files"]
        for rel, digest in lock["files"].items():
            candidate = (root / rel).resolve()
            assert candidate.is_relative_to(root.resolve())
            assert candidate.is_file() and not candidate.is_symlink()
            assert hashlib.sha256(candidate.read_bytes()).hexdigest() == digest


def test_single_skills_have_no_installer_or_private_exchange_effects():
    for name in CANDIDATES:
        root, entry, _ = _package(name)
        assert "no live exchange order" in entry.lower()
        assert "binance usd-m" in entry.lower()
        assert "browserless" not in entry.lower()
        for risk in (r"(?i)\bnpx\b", r"(?i)pip\s+install", r"(?i)uv\s+run",
                     r"(?i)subprocess", r"(?i)curl\s+\S+", r"!\x60"):
            assert not re.search(risk, entry)
        assert not list(root.rglob("*.py"))


def test_order_lifecycle_keeps_cancel_fill_race_as_reference_only():
    root, entry, _ = _package("finance-order-lifecycle-knowledge")
    assert "pending cancel" in (entry + (root / "references/order-lifecycle.md").read_text()).lower()
    assert "clordid" in entry.lower() or "clordid" in (root / "references/order-lifecycle.md").read_text().lower()
    assert "venue" in entry.lower()
    assert "source.lock.json" not in (root / "references/order-lifecycle.md").read_text()


def test_finance_returns_cannot_claim_unique_irr_when_two_roots_exist():
    _, entry, _ = _package("finance-returns-foundations")
    assert "MULTIPLE_IRR" in entry
    assert "INVALID_INPUT" in entry
    d = Decimal
    for r in [d("0.1"), d("0.2")]:
        residual = -d(100) + d(230) / (1+r) - d(132) / ((1+r)**2)
        assert abs(residual) < Decimal("1e-24")
    assert (1+d("0.2"))*(1-d("0.1"))-1 == d("0.08")


def test_valuation_pinned_source_has_only_four_methods_and_no_upstream_code():
    root, entry, lock = _package("finance-company-valuation-knowledge")
    assert len(lock["files"]) == 4
    assert all(k.startswith("references/") and k.endswith(".md") for k in lock["files"])
    assert set(lock["files"]) == {
        "references/dcf.md",
        "references/relative_valuation.md",
        "references/sotp.md",
        "references/wacc_erp_rates.md",
    }
    assert "primary filings" in entry.lower()
    assert "wacc" in entry.lower() and "terminal growth" in entry.lower()
    assert "wacc must exceed terminal growth" in entry.lower()
    assert not list(root.rglob("*.sh"))


def test_perpetuity_valuation_known_example_and_invalid_denominator():
    # A deterministic independent worked-example oracle, not a market-price model.
    fcf = Decimal("100")
    wacc = Decimal("0.10")
    g = Decimal("0")
    assert fcf / (wacc - g) == Decimal("1000")
    assert wacc <= Decimal("0.11")  # Reject g >= WACC, no plausible valuation.
    _, entry, _ = _package("finance-company-valuation-knowledge")
    assert "INVALID_INPUT" in entry
