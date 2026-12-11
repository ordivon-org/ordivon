from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ordivon_gateway.capabilities.research import resolve_research_capability
from ordivon_gateway.logic.research_routes import research_capabilities
from ordivon_gateway.logic.routing import default_routes
from ordivon_gateway.service import GatewayError, GatewayService


class ResolverCaller:
    def __init__(
        self,
        responses: dict[tuple[str, str], dict[str, Any]] | None = None,
        configured: set[str] | None = None,
        configuration_errors: dict[str, str] | None = None,
    ) -> None:
        self.responses = responses or {}
        self.configured = configured or set()
        self.configuration_errors = configuration_errors or {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def is_configured(self, owner_id: str) -> bool:
        return owner_id in self.configured

    def configuration_error(self, owner_id: str) -> str | None:
        return self.configuration_errors.get(owner_id)

    async def call_tool(
        self, owner_id: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((owner_id, tool_name, arguments))
        return self.responses[(owner_id, tool_name)]


def skill_resolution(name: str) -> dict[str, Any]:
    return {
        "resolved": {
            "skillId": f"codex-user/{name}",
            "name": name,
            "instructionDigest": "sha256:" + "1" * 64,
            "packageRevision": "sha256:" + "2" * 64,
            "instructionAuthority": "ADVISORY",
        },
        "snapshotRevision": "sha256:" + "3" * 64,
        "snapshotInvocationMode": "explicit",
    }


def test_research_projection_is_discoverable_without_becoming_an_execution_owner() -> None:
    caller = ResolverCaller()
    service = GatewayService(caller)

    projection = asyncio.run(service.capability_describe("research.statistical.analysis"))
    item = projection.capabilities[0]
    assert item.owner_id == "research.composition"
    assert item.category == "research"
    assert item.configured is True
    assert item.available is False  # no real provider readiness observation
    assert "UNKNOWN" in (item.observation_error or "")
    assert "scientific truth" in item.truth_boundary
    assert caller.calls == []

    result = asyncio.run(service.capability_search(query="statistical analysis"))
    assert result.total_matches == 1
    assert result.matches[0].capability.capability == "research.statistical.analysis"
    # UNKNOWN entries remain discoverable even with an availability filter;
    only_ready = asyncio.run(
        service.capability_search(query="statistical analysis", include_unavailable=False)
    )
    assert only_ready.total_matches == 1
    assert only_ready.matches[0].capability.available is False
    assert "UNKNOWN" in (only_ready.matches[0].capability.observation_error or "")
    assert caller.calls == []


def test_research_metadata_catalog_never_claims_live_provider_readiness() -> None:
    # Finite source-cut invariant over every declared research composition route.
    caller = ResolverCaller()
    projection = asyncio.run(GatewayService(caller).capability_describe())
    research = [item for item in projection.capabilities if item.category == "research"]
    assert {item.capability for item in research} == set(research_capabilities())
    assert research
    for item in research:
        assert item.configured is True  # native metadata resolver exists
        assert item.available is False  # no provider readiness observation
        assert "UNKNOWN" in (item.observation_error or "")
        assert "scientific truth" in item.truth_boundary
    assert caller.calls == []


def test_research_resolve_binds_exact_current_skill_without_executing_it() -> None:
    caller = ResolverCaller(
        {("skills", "skills.resolve"): skill_resolution("paper-lookup")},
        {"skills"},
    )
    service = GatewayService(caller)

    resolved = asyncio.run(
        service.capability_resolve(
            capability="research.literature.discovery",
            workspace_id="ordivon-next",
            agent_id="agent-research",
        )
    )

    assert resolved.truth_role == "non-authoritative-composition-route"
    assert resolved.semantic_owner == "study.method-and-source-authorities"
    assert resolved.completion_owner == "study"
    assert resolved.selected_skill is not None
    assert resolved.selected_skill.ref == "paper-lookup"
    assert resolved.selected_skill.skill_id == "codex-user/paper-lookup"
    assert resolved.selected_skill.instruction_authority == "ADVISORY"
    assert resolved.resolution_digest.startswith("sha256:")
    assert resolved.observation_errors == []
    assert [recipe.kind for recipe in resolved.invocation_recipes] == ["skill"]
    assert caller.calls == [
        (
            "skills",
            "skills.resolve",
            {
                "ref": "paper-lookup",
                "invocationMode": "explicit",
                "forceRefresh": False,
                "workspaceId": "ordivon-next",
                "agentId": "agent-research",
            },
        )
    ]


@pytest.mark.parametrize(
    "authority",
    ["EXECUTION", "ALLOW", "advisory", "arbitrary prose", " ADVISORY", "", None, True, 1, {}],
)
def test_research_rejects_non_advisory_skill_authority(authority: Any) -> None:
    response = skill_resolution("paper-lookup")
    response["resolved"]["instructionAuthority"] = authority
    caller = ResolverCaller({("skills", "skills.resolve"): response}, {"skills"})
    resolved = asyncio.run(
        GatewayService(caller).capability_resolve(
            capability="research.literature.discovery", workspace_id="ordivon-next"
        )
    )
    assert resolved.selected_skill is None
    assert resolved.observation_errors
    assert resolved.execution_capability is None
    assert all(name == "skills.resolve" for _, name, _ in caller.calls)


@pytest.mark.parametrize("capability", sorted(research_capabilities()))
def test_research_route_cannot_be_submitted_as_execution(capability: str) -> None:
    caller = ResolverCaller()
    service = GatewayService(caller)
    with pytest.raises(GatewayError):
        asyncio.run(
            service.execution_submit(
                capability=capability,
                request_id="research-route-probe",
                workspace_id="probe",
                executable="/usr/bin/true",
                args=[],
            )
        )
    assert caller.calls == []


def test_research_rejects_missing_skill_authority() -> None:
    response = skill_resolution("paper-lookup")
    del response["resolved"]["instructionAuthority"]
    caller = ResolverCaller({("skills", "skills.resolve"): response}, {"skills"})
    resolved = asyncio.run(
        GatewayService(caller).capability_resolve(capability="research.literature.discovery")
    )
    assert resolved.selected_skill is None
    assert resolved.execution_capability is None
    assert resolved.observation_errors
    assert all(name == "skills.resolve" for _, name, _ in caller.calls)


def test_research_resolution_owner_seam_matches_public_gateway_contract() -> None:
    """Composition may move out of the catalog, but exact Skill bytes and digest do not."""
    owner_responses = {("skills", "skills.resolve"): skill_resolution("paper-lookup")}
    facade_caller = ResolverCaller(owner_responses, {"skills"})
    adapter_caller = ResolverCaller(owner_responses, {"skills"})
    arguments = {
        "capability": "research.literature.discovery",
        "workspace_id": "workspace-source-cut",
        "agent_id": "agent-research-owner",
    }

    via_gateway = asyncio.run(GatewayService(facade_caller).capability_resolve(**arguments))
    via_adapter = asyncio.run(
        resolve_research_capability(adapter_caller, default_routes(), **arguments)
    )
    assert via_gateway.model_dump(mode="json") == via_adapter.model_dump(mode="json")
    assert via_gateway.resolution_digest == via_adapter.resolution_digest
    assert facade_caller.calls == adapter_caller.calls
    assert len(facade_caller.calls) == 1


def test_research_resolve_preserves_unknown_skills_owner_as_observation_gap() -> None:
    caller = ResolverCaller(
        configured=set(),
        configuration_errors={"skills": "owner endpoint is not configured"},
    )
    service = GatewayService(caller)

    resolved = asyncio.run(service.capability_resolve(capability="research.statistical.analysis"))
    assert resolved.selected_skill is None
    assert resolved.skill_candidates == ["statistical-analysis"]
    assert resolved.observation_errors == ["skills: owner endpoint is not configured"]
    assert resolved.completion_owner == "study"
    assert caller.calls == []


@pytest.mark.parametrize("capability", ("research.study.verify", "research.scholarly.intelligence"))
def test_unqualified_mise_recipe_is_not_advertised_as_agent_execution(
    capability: str,
) -> None:
    caller = ResolverCaller()
    resolved = asyncio.run(GatewayService(caller).capability_resolve(capability=capability))
    assert resolved.semantic_owner
    assert resolved.completion_owner == "study"
    assert resolved.execution_capability is None
    assert resolved.invocation_recipes == []
    assert resolved.selected_skill is None
    assert any("No source-qualified invocation recipe" in text for text in resolved.non_claims)
    assert all("research-study:verify" not in str(recipe) for recipe in resolved.invocation_recipes)
    assert caller.calls == []


def test_all_advertised_mise_recipes_resolve_in_native_mise_task_directory() -> None:
    """A frozen string is not a runnable consumer: ask the existing native task owner."""
    mise = shutil.which("mise")
    if mise is None:
        pytest.skip("native Mise is not installed in this environment")
    root = Path(__file__).resolve().parents[3]
    for name, spec in research_capabilities().items():
        for recipe in spec.invocation_recipes:
            if recipe.kind != "mise-task":
                continue
            assert recipe.command[:2] == ("mise", "run"), (name, recipe.command)
            assert len(recipe.command) == 3, (name, recipe.command)
            probe = subprocess.run(
                [mise, "tasks", "info", recipe.command[2]],
                cwd=root,
                check=False,
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert probe.returncode == 0, (
                f"Gateway advertised an unregistered native Mise task for {name}: "
                f"{recipe.command}; {probe.stderr[-500:]}"
            )


def test_capability_resolve_does_not_pretend_generic_execution_has_composition_semantics() -> None:
    with pytest.raises(GatewayError, match="no composition resolver"):
        asyncio.run(
            GatewayService(ResolverCaller()).capability_resolve(capability="execution.linux")
        )


def test_research_route_index_has_existing_monorepo_sources_and_explicit_owner_boundaries() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    specs = research_capabilities()
    assert len(specs) >= 10
    for capability, spec in specs.items():
        assert capability.startswith("research.")
        assert spec.semantic_owner
        assert spec.completion_owner
        assert spec.source_refs
        assert "scientific truth" in spec.truth_boundary
        for source_ref in spec.source_refs:
            if source_ref.startswith("research-v2:"):
                # Explicit external Study owner: monorepo source presence is
                # neither required nor a claim of external scientific truth.
                assert source_ref.removeprefix("research-v2:").strip()
                continue
            source_path = (repo_root / source_ref).resolve()
            # Native Gateway SourceCut check: no path traversal, symlink to
            # an external authority or retired/fictional current file.
            assert source_path.is_relative_to(repo_root.resolve()), source_ref
            assert source_path.is_file(), f"unqualified missing current source ref: {source_ref}"
        for recipe in spec.invocation_recipes:
            assert recipe.kind in {"skill", "mise-task", "owner-cli"}
            if recipe.kind == "skill":
                assert recipe.owner_id == "skills"
        if spec.preferred_skills:
            assert any(recipe.kind == "skill" for recipe in spec.invocation_recipes)


def test_three_study_route_dogfood_preserves_axis_and_authority_separation() -> None:
    service = GatewayService(
        ResolverCaller(
            configured=set(),
            configuration_errors={"skills": "owner endpoint is not configured"},
        )
    )

    paper1 = asyncio.run(service.capability_resolve(capability="research.publication.closure"))
    assert paper1.semantic_owner == "study.publication-authority"
    assert paper1.completion_owner == "study-and-human-submission-authority"
    assert paper1.execution_capability is None

    paper2 = asyncio.run(service.capability_resolve(capability="research.literature.discovery"))
    assert paper2.semantic_owner == "study.method-and-source-authorities"
    assert paper2.completion_owner == "study"
    assert paper2.execution_capability is None

    paper3 = asyncio.run(
        service.capability_resolve(capability="research.publication.perceptual-conformance")
    )
    assert paper3.semantic_owner == "publication-perceptual-observer-protocol"
    assert paper3.completion_owner == "study.publication-authority"
    assert paper3.execution_capability is None

    for resolved in (paper1, paper2, paper3):
        assert resolved.selected_skill is None
        assert resolved.observation_errors == ["skills: owner endpoint is not configured"]
        assert any("not authorization" in item for item in resolved.non_claims)
        assert any("Runtime execution success" in item for item in resolved.non_claims)


def test_research_study_birth_source_refs_preserve_external_repository_authority() -> None:
    """Public resolution must not describe research-v2 references as monorepo-only."""
    caller = ResolverCaller()
    resolved = asyncio.run(
        GatewayService(caller).capability_resolve(capability="research.study.birth")
    )
    assert caller.calls == []  # no unobserved owner execution or availability claim
    assert {ref for ref in resolved.source_refs if ref.startswith("research-v2:")} == {
        "research-v2:profiles/research_birth_policy.toml",
        "research-v2:src/ordivon_research/study_birth.py",
    }
    source_claims = [claim for claim in resolved.non_claims if "sourceRefs" in claim]
    assert len(source_claims) == 1
    assert "unprefixed" in source_claims[0]
    assert "repository-prefixed" in source_claims[0]
    assert "source authority" in source_claims[0]
    assert "revision" in source_claims[0]
    assert resolved.selected_skill is None
    assert resolved.observation_errors == []


@pytest.mark.parametrize(
    ("capability", "expected_scope"),
    (
        ("research.study.verify", "No full profile/currentness verifier is exposed"),
        ("research.scholarly.intelligence", "no cross-axis executable scholarly qualifier"),
    ),
)
def test_unqualified_research_descriptions_do_not_promise_execution(
    capability: str,
    expected_scope: str,
) -> None:
    """A research agent sees its actual executable scope before choosing a recipe."""
    result = asyncio.run(GatewayService(ResolverCaller()).capability_describe(capability))
    assert len(result.capabilities) == 1
    assert expected_scope in result.capabilities[0].description


def test_research_module_identity_is_unique_and_native_candidates_are_preserved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ordivon_gateway.logic import research_routes

    specs = research_routes.research_capabilities()
    caller = ResolverCaller()
    service = GatewayService(caller)
    for capability, spec in specs.items():
        result = asyncio.run(service.capability_resolve(capability=capability))
        assert result.skill_candidates == list(spec.preferred_skills)
        assert result.semantic_owner == spec.semantic_owner
        assert result.completion_owner == spec.completion_owner
        assert result.source_refs == list(spec.source_refs)
        assert result.execution_capability == spec.execution_capability
    assert caller.calls == []
    first = next(iter(specs.values()))
    monkeypatch.setattr(research_routes, "_PROJECTED", (first, first))
    with pytest.raises(ValueError, match="duplicate Research capability identity"):
        research_routes.research_capabilities()
