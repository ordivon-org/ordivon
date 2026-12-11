from __future__ import annotations

import json
import tempfile
import unittest
from itertools import product
from pathlib import Path

from artifact_capabilities.publication import (
    CarrierObservation,
    evaluate_publication_contract,
    load_publication_contract,
)

ROOT = Path(__file__).resolve().parents[1]


class PublicationCarrierR1Tests(unittest.TestCase):
    def _contract(self) -> dict:
        return {
            "schemaVersion": 1,
            "kind": "publication-carrier-contract",
            "id": "test-fse-like",
            "authority": [{"url": "https://example.invalid/venue", "observedAt": "2026-09-21"}],
            "mechanical": {
                "requireQpdfPass": True,
                "requireAllFontsEmbedded": True,
                "maxType3Fonts": 0,
                "maxOverfullBoxes": 0,
                "maxUndefinedCitations": 0,
                "maxUndefinedReferences": 0,
            },
            "textSemantics": {
                "requiredRegex": [
                    {"id": "ccs", "pattern": r"CCS Concepts"},
                    {
                        "id": "keywords",
                        "pattern": r"(?:Additional Key Words and Phrases|Keywords)",
                    },
                ],
                "forbiddenRegex": [
                    {"id": "epoch-year", "pattern": r"\b1970\b"},
                ],
                "forbidMarkdownHeadingResidue": True,
                "detectDuplicateFigureCaptions": True,
            },
            "pageRules": {
                "totalPagesMax": 22,
                "headings": [
                    {
                        "id": "conclusion",
                        "pattern": r"^\s*(?:\d+\.\s+)?Conclusion\s*$",
                        "maxPage": 18,
                    },
                    {
                        "id": "data-availability",
                        "pattern": r"^\s*Data Availability\s*$",
                        "mustFollow": "conclusion",
                    },
                    {
                        "id": "references",
                        "pattern": r"^\s*References\s*$",
                        "minPage": 19,
                    },
                ],
            },
            "reviewerExperience": {
                "humanPerceptualSignoffRequired": True,
            },
        }

    def _observation(self, text: str, pages: tuple[str, ...]) -> CarrierObservation:
        return CarrierObservation(
            pdf_sha256="a" * 64,
            page_count=len(pages),
            text=text,
            pages=pages,
            qpdf_pass=True,
            all_fonts_embedded=True,
            type3_fonts=0,
            overfull_boxes=0,
            undefined_citations=0,
            undefined_references=0,
            human_perceptual_signoff=False,
        )

    def test_contract_loader_rejects_missing_authority(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "contract.json"
            value = self._contract()
            value["authority"] = []
            p.write_text(json.dumps(value))
            with self.assertRaises(ValueError):
                load_publication_contract(p)

    def test_contract_loader_rejects_unknown_must_follow_heading(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "contract.json"
            value = self._contract()
            p.write_text(json.dumps(value))
            self.assertEqual(load_publication_contract(p), value)
            value["pageRules"]["headings"][1]["mustFollow"] = "missing-heading"
            p.write_text(json.dumps(value))
            with self.assertRaises(ValueError):
                load_publication_contract(p)

    def test_text_semantics_product(self) -> None:
        contract = self._contract()
        for ccs, keywords, epoch, markdown, duplicate, review in product((False, True), repeat=6):
            with self.subTest(
                ccs=ccs,
                keywords=keywords,
                epoch=epoch,
                markdown=markdown,
                duplicate=duplicate,
                review=review,
            ):
                first = ["Fig. 1. Study object"]
                if ccs:
                    first.append("CCS Concepts: Software and its engineering")
                if keywords:
                    first.append("Keywords: OpenAPI")
                if epoch:
                    first.append("Publication date: January 1970")
                if markdown:
                    first.append("## 2. Background and Related Work")
                if duplicate:
                    first.append("Figure 1: Study object")
                conclusion = (
                    "859   7. Conclusion\n871   Data Availability"
                    if review
                    else "7. Conclusion\nData Availability"
                )
                references = "887   References" if review else "References"
                pages = ("\n".join(first),) + ("body",) * 16 + (conclusion, references)
                obs = self._observation("\f".join(pages), pages)
                result = evaluate_publication_contract(obs, contract)
                expected = {
                    finding
                    for condition, finding in (
                        (not ccs, "ccs"),
                        (not keywords, "keywords"),
                        (epoch, "epoch-year"),
                        (markdown, "markdown-heading-residue"),
                        (duplicate, "duplicate-figure-caption:1"),
                    )
                    if condition
                }
                self.assertEqual({item["id"] for item in result["findings"]}, expected)
                self.assertEqual(result["machineStanding"], "FAIL" if expected else "PASS")
                self.assertEqual(result["standing"], "FAIL" if expected else "PENDING_HUMAN")
                self.assertEqual(result["humanGates"], ["HUMAN_PERCEPTUAL_SIGNOFF"])

    def test_heading_location_and_page_bound_product(self) -> None:
        contract = self._contract()
        headings = ("conclusion", "data-availability", "references")
        titles = ("7. Conclusion", "Data Availability", "References")
        for total in (18, 19, 22, 23):
            positions = [None] + [
                (page, slot)
                for page, slot in ((1, 0), (18, 0), (18, 1), (19, 0), (22, 0), (23, 0))
                if page <= total
            ]
            for conclusion, availability, references in product(positions, repeat=3):
                locs = (conclusion, availability, references)
                occupied = [loc for loc in locs if loc is not None]
                if len(set(occupied)) != len(occupied):
                    continue
                with self.subTest(total=total, locations=locs):
                    rows = [[] for _ in range(total)]
                    rows[0].extend(("CCS Concepts", "Keywords"))
                    for loc, title in sorted(
                        (
                            (loc, title)
                            for loc, title in zip(locs, titles, strict=True)
                            if loc is not None
                        ),
                        key=lambda entry: entry[0],
                    ):
                        rows[loc[0] - 1].append(title)
                    pages = tuple("\n".join(row) if row else "body" for row in rows)
                    result = evaluate_publication_contract(
                        self._observation("\f".join(pages), pages), contract
                    )
                    expected = {
                        f"{heading}:missing"
                        for heading, loc in zip(headings, locs, strict=True)
                        if loc is None
                    }
                    if total > 22:
                        expected.add("total-pages")
                    if conclusion is not None and conclusion[0] > 18:
                        expected.add("conclusion:max-page")
                    if references is not None and references[0] < 19:
                        expected.add("references:min-page")
                    if (
                        conclusion is not None
                        and availability is not None
                        and availability <= conclusion
                    ):
                        expected.add("data-availability:order")
                    self.assertEqual({item["id"] for item in result["findings"]}, expected)
                    self.assertEqual(result["standing"], "FAIL" if expected else "PENDING_HUMAN")

    def test_mechanical_observation_and_standing_product(self) -> None:
        contract = self._contract()
        pages = (
            ("CCS Concepts\nKeywords",)
            + ("body",) * 16
            + (
                "7. Conclusion\nData Availability",
                "References",
            )
        )
        for qpdf, fonts, type3, signoff, signoff_required in product(
            (False, True),
            (False, True),
            (0, 1),
            (False, True),
            (False, True),
        ):
            contract["reviewerExperience"]["humanPerceptualSignoffRequired"] = signoff_required
            for metrics in product((None, 0, 1), repeat=3):
                with self.subTest(
                    qpdf=qpdf,
                    fonts=fonts,
                    type3=type3,
                    signoff=signoff,
                    signoff_required=signoff_required,
                    metrics=metrics,
                ):
                    obs = CarrierObservation(
                        pdf_sha256="b" * 64,
                        page_count=len(pages),
                        text="\f".join(pages),
                        pages=pages,
                        qpdf_pass=qpdf,
                        all_fonts_embedded=fonts,
                        type3_fonts=type3,
                        overfull_boxes=metrics[0],
                        undefined_citations=metrics[1],
                        undefined_references=metrics[2],
                        human_perceptual_signoff=signoff,
                    )
                    expected = {
                        finding
                        for condition, finding in (
                            (not qpdf, "qpdf"),
                            (not fonts, "fonts-embedded"),
                            (type3 > 0, "type3-fonts"),
                        )
                        if condition
                    }
                    for finding, observed in zip(
                        ("overfull-boxes", "undefined-citations", "undefined-references"),
                        metrics,
                        strict=True,
                    ):
                        if observed is None:
                            expected.add(f"{finding}:unobserved")
                        elif observed > 0:
                            expected.add(finding)
                    result = evaluate_publication_contract(obs, contract)
                    self.assertEqual({item["id"] for item in result["findings"]}, expected)
                    pending = signoff_required and not signoff
                    self.assertEqual(
                        result["humanGates"], ["HUMAN_PERCEPTUAL_SIGNOFF"] if pending else []
                    )
                    self.assertEqual(result["machineStanding"], "FAIL" if expected else "PASS")
                    self.assertEqual(
                        result["standing"],
                        "FAIL" if expected else ("PENDING_HUMAN" if pending else "PASS"),
                    )

    def test_repository_contains_external_authority_bound_fse_profile(self) -> None:
        profile = ROOT.parents[1] / "catalogs/authorities/venues/fse-2027-research-r1.json"
        value = json.loads(profile.read_text())
        self.assertEqual(value["kind"], "publication-carrier-contract")
        self.assertEqual(value["id"], "fse-2027-research-r1")
        urls = {x["url"] for x in value["authority"]}
        self.assertIn(
            "https://conf.researchr.org/track/fse-2027/fse-2027-papers",
            urls,
        )

    def test_research_profile_keeps_truth_with_study_authority(self) -> None:
        profile = ROOT.parents[1] / "profiles/research/publication/publication-closure-r1.json"
        value = json.loads(profile.read_text())
        self.assertEqual(value["truthRole"], "composition-profile-not-scientific-truth")
        self.assertEqual(value["runtimeOwner"], None)
        self.assertEqual(
            value["ownerBindings"]["carrierMechanics"],
            "capabilities/artifact",
        )
        self.assertEqual(value["freezeOrder"][-1], "SUBMISSION_FREEZE")


if __name__ == "__main__":
    unittest.main()
