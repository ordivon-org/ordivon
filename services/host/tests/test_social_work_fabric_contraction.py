from pathlib import Path

ROOT = Path(__file__).parents[1]
REPO = ROOT.parents[1]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_retired_optional_legos_are_absent_from_current_models_and_stores() -> None:
    social_work = _read("src/ordivon_host_v2/social_work.py")
    work_store = _read("src/ordivon_host_v2/work_store.py")
    social_graph = _read("src/ordivon_host_v2/social_graph.py")
    social_store = _read("src/ordivon_host_v2/social_store.py")
    contracts = _read("src/ordivon_host_v2/social_contracts.py")

    for retired in ("WorkRelationKind", "WorkRelationInput"):
        assert retired not in social_work
        assert retired not in work_store
    for retired in ("IntentStanding", "CoordinationIntentInput"):
        assert retired not in social_graph
        assert retired not in social_store
    for retired in ("WorkRelationResponse", "WorkRelationsResponse", "CoordinationIntentResponse"):
        assert retired not in contracts
    assert "class TopicState" not in social_graph


def test_attention_no_longer_fans_in_retired_optional_legos() -> None:
    source = _read("src/ordivon_host_v2/social_attention.py")
    assert "work_relations" not in source
    assert "coordination_intents" not in source
    assert "own_coordination_intent" not in source


def test_schema_11_physically_retires_empty_optional_tables_fail_closed() -> None:
    migration = _read("migrations/versions/0011_retire_unproven_optional_legos.py")
    assert 'revision = "0011"' in migration
    assert 'down_revision = "0010"' in migration
    assert "IF EXISTS (SELECT 1 FROM work_relations)" in migration
    assert "IF EXISTS (SELECT 1 FROM coordination_intents)" in migration
    assert "DROP TABLE work_relations" in migration
    assert "DROP TABLE coordination_intents" in migration
    assert "schema_version=11" in migration
    service = _read("src/ordivon_host_v2/service.py")
    assert "REQUIRED_SCHEMA_VERSION = 11" in service


def test_agent_skill_marks_optional_legos_retired_not_held() -> None:
    skill = (REPO / ".agents/skills/social-work-collaboration/SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "WorkRelation" in skill
    assert "CoordinationIntent" in skill
    assert "retired" in skill.lower()
    assert "use only after a real hierarchy/dependency workload" not in skill
    assert "use only after measured coordination pressure" not in skill
