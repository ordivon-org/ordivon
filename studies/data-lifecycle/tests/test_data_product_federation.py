import hashlib
import json
import re
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
P = ROOT / "evidence/data-products-r1"


def load(name: str) -> dict:
    return json.loads((P / name).read_text())


def uuid_urn(value: str) -> str:
    return f"urn:uuid:{UUID(value)}"


def digest_urn(value: str) -> str:
    assert re.fullmatch(r"[0-9a-f]{64}", value)
    return f"urn:sha256:{value}"


def test_federation_binds_receipt_to_catalog_and_provenance_bytes():
    a = load("acceptance.json")
    for name, key in (
        ("federated-catalog.dcat.jsonld", "dcatJsonldSha256"),
        ("product-provenance.prov.jsonld", "provJsonldSha256"),
    ):
        assert hashlib.sha256((P / name).read_bytes()).hexdigest() == a["catalog"][key]
    assert a["standing"] == "PASS_TWO_DOMAIN_ODPS_ODCS_DCAT_PROV"
    assert a["rdfValidation"]["standing"] == "PASS"
    d = load("federated-catalog.dcat.jsonld")
    assert d["@type"] == "dcat:Catalog"
    assert d["dct:conformsTo"]["@id"] == "https://www.w3.org/TR/vocab-dcat-3/"
    assert d["@context"]["odrl"] == "http://www.w3.org/ns/odrl/2/"
    products = [a[domain] for domain in ("research", "finance")]
    datasets = d["dcat:dataset"]
    by_id = {ds["dct:identifier"]: ds for ds in datasets}
    assert len(datasets) == len(by_id) == len(products) == a["catalog"]["datasetCount"]
    assert set(by_id) == {p["productId"] for p in products}
    assert sum(len(ds["dcat:distribution"]) for ds in datasets) == a["catalog"]["distributionCount"]
    for product in products:
        ds = by_id[product["productId"]]
        assert ds["@id"] == uuid_urn(product["productId"])
        assert ds["dcat:version"] == product["productVersion"]
        assert ds["prov:wasDerivedFrom"]["@id"] == digest_urn(product["sourceSha256"])
        assert {"dcat:Dataset", "odrl:Asset"} <= set(ds["@type"])
        policy = product["governancePolicyUid"]
        assert policy == uuid_urn(policy.removeprefix("urn:uuid:"))
        assert ds["odrl:hasPolicy"]["@id"] == ds["dct:rights"]["@id"] == policy
        dist, = ds["dcat:distribution"]
        assert dist["dct:identifier"] == f"sha256:{product['sourceSha256']}"
        assert dist["dcat:accessURL"]["@id"].startswith("file://")


def test_provenance_preserves_source_product_activity_and_output_identity():
    a = load("acceptance.json")
    graph = load("product-provenance.prov.jsonld")["@graph"]
    nodes = {node["@id"]: node for node in graph}
    assert len(nodes) == len(graph)
    for domain, output_key in (
        ("research", "verificationArtifactSha256"),
        ("finance", "decisionArtifactSha256"),
    ):
        row = a[domain]
        source = digest_urn(row["sourceSha256"])
        product = f"{uuid_urn(row['productId'])}?version={row['productVersion']}"
        run = uuid_urn(row["openLineageRunId"])
        output = digest_urn(row[output_key])
        assert len({source, product, run, output}) == 4
        assert nodes[source]["@type"] == nodes[product]["@type"] == nodes[output]["@type"] == "prov:Entity"
        assert nodes[product]["prov:wasDerivedFrom"]["@id"] == source
        assert nodes[run]["@type"] == "prov:Activity"
        assert nodes[run]["prov:generated"]["@id"] == output
        assert nodes[output]["prov:wasGeneratedBy"]["@id"] == run
        used = nodes[run]["prov:used"]
        derived = nodes[output]["prov:wasDerivedFrom"]
        expected = {product}
        if domain == "research":
            result = digest_urn(row["robustnessResultSha256"])
            assert result not in {source, product, run, output}
            assert nodes[result]["prov:wasDerivedFrom"]["@id"] == source
            assert nodes[result]["prov:wasGeneratedBy"]["@id"] != run
            assert nodes[output]["dct:type"] == "verification-not-scientific-result-generation"
            expected.add(result)
        assert {x["@id"] for x in (used if isinstance(used, list) else [used])} == expected
        assert {x["@id"] for x in (derived if isinstance(derived, list) else [derived])} == expected
        agent = nodes[nodes[run]["prov:wasAssociatedWith"]["@id"]]
        assert agent["@type"] == "prov:Agent"
        assert re.fullmatch(r"[0-9a-f]{40}", row["repositoryRevision"])
        assert agent["dct:identifier"].rsplit("@", 1)[-1] == row["repositoryRevision"]


def test_bounded_consumption_does_not_promote_receipt_to_effect_or_generation():
    a = load("acceptance.json")
    r, f = a["research"], a["finance"]
    assert r["consumerBinding"] == "PASS_POST_REGISTRATION_OPENLINEAGE_PRODUCT_AND_EXISTING_RESULT_TO_VERIFICATION"
    assert r["generationClaim"] == "EXPLICITLY_NOT_CLAIMED"
    assert f["consumerBinding"] == "PASS_POST_REGISTRATION_PRODUCT_TO_DECISION_OUTCOME_FEEDBACK_NO_EXTERNAL_EFFECT"
    for field in ("externalFinancialWritesAttempted", "privateAccountDataUsed", "brokerCredentialsUsed"):
        assert f[field] is False
    feedback = a["feedback"]
    assert f["decisionStanding"] == feedback["decision"] == "NO_EXECUTION_OR_DIRECTIONAL_ACTION_ADMITTED"
    assert f["actionStanding"] == feedback["action"] == "NO_EXTERNAL_EFFECT"
    assert f["outcomeStanding"] == feedback["outcome"] == "PASS_BOUNDARY_PRESERVED"
    assert f["feedbackChangeRequired"] is feedback["changeRequired"] is f["feedbackDisposition"]["changeRequired"] is False
    assert feedback["standing"] == "PASS_SELECTED_FINANCE_EXPLICIT_NO_CHANGE_DISPOSITION"
    for key in ("collectionPolicyDisposition", "qualityGateDisposition", "modelPolicyDisposition"):
        assert feedback[key] == f["feedbackDisposition"][key]
    p = a["semanticProvenance"]
    assert p["standing"] == "PASS_SELECTED_TWO_DOMAIN_OPENLINEAGE_PLUS_PROV"
    assert p["operationalOwner"] == "openlineage-spec"
    assert p["semanticOwner"] == "w3c-prov-o-2013"
    assert p["researchGenerationOverclaimPrevented"] is True


def test_governance_evidence_preserves_unresolved_boundaries():
    a = load("acceptance.json")
    g = a["governance"]
    assert g["standing"] == "PASS_FAIL_CLOSED_TWO_DOMAIN_RIGHTS_RETENTION_PRIVACY_BOUND"
    assert g["rightsPolicyModel"] == "w3c-odrl-2.2-2018"
    assert g["privacyRiskBaseline"] == "nist-privacy-framework-1.0"
    assert g["recordsManagementAuthority"] == "iso-15489-1-2016"
    for field in ("sourceRightsResolved", "formalPrivacyAssessmentComplete", "retentionSchedulesAssigned"):
        assert g[field] is False
    for domain in ("research", "finance"):
        row = a[domain]
        assert row["sourceLicenseStatus"] == "UNRESOLVED"
        assert row["redistributionStatus"] == "NOT_AUTHORIZED_BY_PRODUCT_METADATA"
        assert row["retentionScheduleStatus"] == "UNASSIGNED"
        digest_urn(row["governancePolicySha256"])
