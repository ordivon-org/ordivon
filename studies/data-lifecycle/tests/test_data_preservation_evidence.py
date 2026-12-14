from __future__ import annotations

import json
import re
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
PRES = ROOT / "evidence/preservation-r1"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_preservation_receipt_conserves_payload_and_fixity() -> None:
    receipt = load(PRES / "acceptance.json")
    expected = receipt["submission"]["canonicalInterchange"]["payloadFileCountBeforeSourceManifest"]
    falsifier = receipt["falsifier"]
    failed = falsifier["sourceFileChecks"]
    accepted = receipt["accepted"]
    payload = accepted["payloadExactFiles"]
    fixity = accepted["fixity"]
    counts = (
        expected, failed["expected"], failed["exact"], payload["expected"],
        payload["verified"], fixity["allAipsPassed"], fixity["allAipsScanned"],
    )
    assert all(type(value) is int for value in counts)
    assert failed["expected"] == expected
    missing = len(failed["missing"])
    assert failed["exact"] >= 0 and missing > 0
    assert len(set(failed["missing"])) == missing
    assert failed["exact"] + missing == expected
    assert falsifier["standing"] == "REJECTED_FOR_EXACT_PRESERVATION_CLAIM"
    assert payload["expected"] == payload["verified"] == expected
    assert payload["standing"] == accepted["metsXml"] == accepted["premisNamespace"] == "PASS"
    assert accepted["aipBagItValidation"] == "PASS"
    assert accepted["standing"] == "PASS_LOCAL_DURABLE_PRESERVATION"
    assert re.fullmatch(r"[0-9a-f]{64}", accepted["aipSha256"])
    assert accepted["aipBytes"] > 0
    assert accepted["masterReplicaByteEqual"] is True
    assert UUID(accepted["master"]["aipUuid"]) != UUID(accepted["replica"]["aipUuid"])
    assert UUID(accepted["master"]["locationUuid"]) != UUID(accepted["replica"]["locationUuid"])
    assert 2 <= fixity["allAipsPassed"] == fixity["allAipsScanned"]
    assert fixity["masterPassed"] is fixity["replicaPassed"] is True


def test_preservation_standings_preserve_scope_and_provider_boundary() -> None:
    receipt = load(PRES / "acceptance.json")
    boundary = receipt["operationalBoundary"]
    assessment = load(PRES / "ndsa-2.1-assessment.json")
    assert boundary["independentFailureDomain"] is False
    assert receipt["standing"] == "PASS_WITH_LOCAL_FAILURE_DOMAIN_BOUNDARY"
    assert assessment["dimensions"]["storage"]["standing"] == "PARTIAL"
    assert assessment["dimensions"]["integrity"]["standing"] == "STRONG_LOCAL"
    assert assessment["dimensions"]["sustainability"]["standing"] == "NOT_ASSESSED"

    adapter = receipt["submission"]["archivematicaAdapter"]
    assert adapter["bagItVersion"] != "1.0"
    assert adapter["standing"] == "PROVIDER_ADAPTER_ONLY_NOT_RFC8493_CONFORMANCE"
    canonical = receipt["submission"]["canonicalInterchange"]
    assert canonical["format"] == "E-ARK SIP / CSIP"
    assert canonical["validation"]["failedMust"] == 0


def test_latest_census_consumes_bounded_preservation_receipt() -> None:
    censuses = [load(path) for path in ROOT.glob("data-lifecycle-census-r*.json")]
    assert censuses
    version = max(census["schemaVersion"] for census in censuses)
    current, = [census for census in censuses if census["schemaVersion"] == version]
    receipt = load(PRES / "acceptance.json")
    preservation, = [row for row in current["lifecycle"] if row["name"] == "raw-preservation"]
    assert preservation["standing"] == receipt["accepted"]["standing"]
    if not receipt["operationalBoundary"]["independentFailureDomain"]:
        pending = current["p0Queue"] + current["p1Queue"]
        assert any(row["id"] == "independent-preservation-copy" for row in pending)
