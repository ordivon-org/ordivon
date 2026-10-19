import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / 'catalogs/capabilities/packages/engineering-method-routing-r1.json'
CARD = ROOT / 'catalogs/capabilities/packages/engineering.md'
ROUTING_CARD = ROOT / 'catalogs/capabilities/packages/engineering-method-routing-r1.md'

EXPECTED_SOURCE_COUNTS = {
    'ecc-native': 311,
    'matt-native': 38,
    'obra-superpowers': 14,
    'ordivon-native-tools': 2,
    'project-ordivon-next': 30,
    'rea-native': 1,
    'spec-kit-native': 10,
}

def load_catalog():
    return json.loads(CATALOG.read_text())

def test_rea_native_revision_matches_installed_rea_skill_generation():
    payload = load_catalog()
    assert payload['sources']['rea-native']['revision'] == (
        'rea-agents-6.5.0 bundled skill v42; REA CLI 6.5.0'
    )


def test_catalog_shape_and_complete_native_supply():
    payload = load_catalog()
    inventory = payload['inventory']
    assert payload['schemaVersion'] == 1
    assert len(inventory) == 406
    assert Counter(item['sourceId'] for item in inventory) == Counter(EXPECTED_SOURCE_COUNTS)
    assert payload['sourceCounts'] == dict(sorted(EXPECTED_SOURCE_COUNTS.items()))
    assert len({item['skillId'] for item in inventory}) == len(inventory)

def test_every_inventory_item_is_routable_without_claiming_authority():
    payload = load_catalog()
    for item in payload['inventory']:
        assert item['nativeCategories']
        assert item['capabilityClasses']
        assert item['phases']
        assert item['standing']
    assert 'routing guidance only' in payload['standingSemantics']
    assert any('Skills provide procedure' in p for p in payload['principles'])
    assert any('Host owns durable collaboration truth' in p for p in payload['principles'])

def test_ecc_preserves_native_module_coverage():
    ecc = [i for i in load_catalog()['inventory'] if i['sourceId'] == 'ecc-native']
    assert len(ecc) == 311
    assert all(i['nativeCategories'] for i in ecc)
    assert all(i['capabilityClasses'] for i in ecc)

def test_deprecated_spec_kit_compatibility_skill_is_not_default_routed():
    items = {i['skillId']: i for i in load_catalog()['inventory']}
    item = items['spec-kit-native/speckit-taskstoissues']
    assert item['standing'] == 'RETIRED_EXPLICIT'
    assert item['description'].startswith('Deprecated:')

def test_default_routing_keeps_thin_waist_and_separate_owners():
    payload = load_catalog()
    routes = payload['routing']
    assert set(routes) == {'FRAME', 'PLAN', 'EXECUTE', 'VERIFY', 'DELIVER', 'MULTI_AGENT', 'RESOURCE'}
    verify = json.dumps(routes['VERIFY'])
    execute = json.dumps(routes['EXECUTE'])
    assert 'obra-superpowers/verification-before-completion' in verify
    assert 'obra-superpowers/subagent-driven-development' in execute
    assert 'services/runtime' in execute

def test_engineering_card_points_to_current_method_supply_without_becoming_a_lifecycle():
    text = CARD.read_text()
    assert 'Last census: 2026-10-16' in text
    assert 'engineering-method-routing-r1.md' in text
    assert '406-Skill census' in text
    assert 'not another workflow engine or authority layer' in text

def test_engineering_contract_hardens_feedback_verification_and_review_identity():
    text = CARD.read_text()
    routing = ROUTING_CARD.read_text()
    payload = load_catalog()

    assert 'Feedback before non-trivial repair' in text
    assert 'Baseline and after-state are distinct evidence' in text
    assert 'Testing is conditional; **verification is mandatory**' in text
    assert 'V1 PASS != V2 PASS != V3 PASS' in text
    assert 'Review binds exact candidate content' in text
    assert 'A reviewer may directly repair when authorized' in text
    assert 'No Skill activation grants repository, Runtime, credential, provider, merge, release, publication or semantic-acceptance authority.' in text
    assert 'Do **not** create an Engineering OS, global Engineering Controller, Engineering Registry, second task database or mandatory universal lifecycle' in text

    invariants = payload['engineeringInvariants']
    assert len(invariants) == 9
    assert any('feedback' in item.lower() for item in invariants)
    assert any('baseline' in item.lower() for item in invariants)
    assert any('mechanical' in item.lower() and 'semantic' in item.lower() for item in invariants)
    assert any('reviewer' in item.lower() and 'producer' in item.lower() for item in invariants)

    review = payload['reviewContract']
    assert review['candidateIdentity'] == 'current admitted requirement/spec + base + candidate content identity + carrier identity + diff + evidence + review axes'
    assert 'content equivalence' in review['contentIdentityRule']
    assert 'producer' in review['directRepairRule']
    assert 'independent' in review['strictQualificationRule']

    assert 'Task units are defined by responsibility, interface and independent verifiability' in routing
    assert 'TDD' in routing and 'not mandatory globally' in routing
    assert 'V1 PASS != V2 PASS != V3 PASS' in routing


def test_engineering_lego_map_is_complete_atomic_and_reenterable():
    text = CARD.read_text()
    payload = load_catalog()
    legos = payload['engineeringLegos']

    assert [item['id'] for item in legos] == [f'E{i}' for i in range(13)]
    assert len({item['id'] for item in legos}) == 13
    for item in legos:
        assert item['responsibility']
        assert item['owner']
        assert item['proof']
        assert item['forbiddenAuthority']

    assert legos[0]['owner'] == 'natural domain/product/Work owner'
    assert 'second durable task truth' in legos[5]['forbiddenAuthority']
    assert 'merge, release, publication' in legos[7]['forbiddenAuthority']
    assert 'semantic completion' in legos[8]['forbiddenAuthority']
    assert 'producer' in legos[10]['directRepairConsequence']
    assert 'new current evidence may supersede old PASS' in legos[12]['reentryRule']

    assert 'Engineering must not invent product priority, scientific value or business authority' in text
    assert 'transient decomposition must not create a second durable task truth' in text
    assert 'an old PASS is not immortal' in text
    assert 'repair the first broken LEGO that explains the evidence' in text


def test_review_content_identity_is_distinct_from_carrier_identity():
    text = CARD.read_text()
    routing = ROUTING_CARD.read_text()
    payload = load_catalog()

    review = payload['reviewContract']
    assert 'candidate content identity + carrier identity' in review['candidateIdentity']
    assert 'Carrier-only commit/ref/workspace changes may preserve a content verdict' in review['contentIdentityRule']
    assert 'content mutation creates a new review candidate' in review['contentIdentityRule']

    e10 = payload['engineeringLegos'][10]
    assert 'candidate content identity' in e10['proof']
    assert 'carrier identity' in e10['proof']
    assert 'content-equivalence proof' in e10['forbiddenAuthority']

    assert 'Content identity and carrier identity are different.' in text
    assert 'If only commit metadata/ref changes and exact content equivalence is proved' in text
    assert 'Candidate **content identity K** and **carrier identity C** are separate.' in routing
