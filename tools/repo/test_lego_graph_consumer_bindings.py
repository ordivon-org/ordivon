from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.repo import check_architecture_docs as module

ROOT = Path(__file__).resolve().parents[2]


def test_phase1_web_cross_security_effect_and_http_lego_boundaries() -> None:
    """Validate declared roles/evidence; native Web tests verify HTTP behavior."""
    plan = json.loads(
        (ROOT / "apps/web/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )
    nodes = {n["id"]: n for n in plan["nodes"]}
    assert set(nodes) == {f"W0{i}" for i in range(1, 7)}
    module.validate_owner_lego_graph(plan)
    module.validate_owner_lego_dependencies(plan, "apps/web")
    module.validate_owner_lego_source_evidence(
        ROOT, "apps/web/planning/lego-plan-r1.json", plan
    )
    # This repository gate validates graph roles and source evidence only.
    # HTTP dispatch, Security admission, exact replay and commit behavior are
    # exercised through createWebApp in the native Web acceptance suite.
    # Do not require private functions to live in one source file or keep
    # historical names: those literals do not establish runtime behavior.

    assert {"W03", "W04"} <= set(nodes["W05"]["dependencies"])
    assert {f"W0{i}" for i in range(1, 6)} == set(nodes["W06"]["dependencies"])
    assert {edge["from"] for edge in plan["edges"]
            if edge["to"] == "W06" and edge["type"] == "COMPOSITION"} == {
                f"W0{i}" for i in range(1, 6)
            }
    for node in nodes.values():
        assert all(node.get(key) for key in
                   ("inputs", "outputs", "behavioralContract", "acceptance", "evidence"))
        assert "UNKNOWN" in node["sourceStanding"]
        for witness in node["consumerBindings"]:
            assert witness["standing"] in {
                "SOURCE_HANDLER_OR_TEST_NOT_INSTALLED",
                "SOURCE_BOOTSTRAP_ONLY", "STATIC_TEST_ONLY",
            }
            assert (ROOT / witness["path"]).is_file()
    # This is a source-only claim: CI cannot elevate it to installed/domain PASS.
    assert all("DEPLOYED_CURRENTNESS_UNKNOWN" in n["sourceStanding"] for n in nodes.values())

def test_skills_r21_semantic_node_consumer_source_falsification() -> None:
    """A new Skills LEGO must point to a real source-defined consumer surface.

    This is a source/symbol negative control, NOT dynamic client/installed proof.
    """
    import ast
    import copy

    plan = json.loads(
        (ROOT / "extensions/chatgpt-skills-mcp/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )

    def qualify_source_symbols(candidate: dict) -> None:
        for node in candidate["nodes"]:
            assert all(node[key] for key in (
                "id", "responsibility", "inputs", "outputs",
                "behavioralContract", "acceptance", "formalObligations",
            ))
            assert node["actualConsumers"]
            for consumer in node["actualConsumers"]:
                relative = Path(consumer["path"])
                assert not relative.is_absolute() and ".." not in relative.parts
                path = ROOT / "extensions/chatgpt-skills-mcp" / relative
                assert path.is_file()
                names = {
                    ast_node.name for ast_node in ast.walk(
                        ast.parse(path.read_text(encoding="utf-8"))
                    )
                    if isinstance(
                        ast_node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                    )
                }
                assert consumer["symbol"] in names, (
                    f"{node['id']} has no such static consumer entrypoint: "
                    f"{consumer['path']}::{consumer['symbol']}"
                )
                assert consumer["standing"] in {
                    "SOURCE_STATIC_CALL",
                    "SOURCE_STATIC_FUNCTION; EXTERNAL_CLIENT_SOURCE_UNRESOLVED",
                }

    qualify_source_symbols(plan)
    falsified = copy.deepcopy(plan)
    falsified["nodes"][3]["actualConsumers"][0]["symbol"] = "NOT_REAL_CONSUMER"
    with pytest.raises(AssertionError, match="no such static consumer entrypoint"):
        qualify_source_symbols(falsified)


def test_gateway_native_recipes_exist_and_retired_worker_is_not_an_owner() -> None:
    import ast

    plan = json.loads(
        (ROOT / "services/gateway/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )
    native = {
        "G08": [
            ("src/ordivon_gateway/service.py", "GatewayService", "capability_resolve"),
            ("tests/test_research_capability_resolution.py", None,
             "test_research_resolve_binds_exact_current_skill_without_executing_it"),
        ],
    }
    for identity, sources in native.items():
        lego = next(item for item in plan["nodes"] if item["id"] == identity)
        assert lego["inputs"] and lego["outputs"] and lego["behavioralContract"]
        assert lego["environmentQualification"]["installed"] == "UNKNOWN"
        assert lego["formalObligations"]
        for path, cls_name, method in sources:
            source = ROOT / "services/gateway" / path
            assert source.is_file()
            syntax = ast.parse(source.read_text(encoding="utf-8"))
            member = syntax.body
            if cls_name is not None:
                owner = next(
                    (item for item in syntax.body
                     if isinstance(item, ast.ClassDef) and item.name == cls_name),
                    None,
                )
                assert owner is not None
                member = owner.body
            assert any(
                isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and item.name == method for item in member
            ), (identity, path, method)
    # A retired source can no longer count as an installed or source-qualified LEGO.
    assert all(node["id"] != "G09" for node in plan["nodes"])
    assert all("G09" not in (edge["from"], edge["to"]) for edge in plan["edges"])
    assert not (ROOT / "services/gateway/src/ordivon_gateway/external_worker.py").exists()
    assert not any(
        edge["from"] == "G08" and edge["to"] == "G03" and edge["type"] == "AUTHORITY"
        for edge in plan["edges"]
    )


def test_composition_r21_crossdomain_consumers_are_actual_source_symbols() -> None:
    """Qualify Composition-owned cross-domain consumers against source syntax.

    Names in strings, missing aliases, or fabricated functions must not
    receive even SOURCE_STATIC qualification. This is not execution proof.
    """
    import ast
    import copy

    plan = json.loads(
        (ROOT / "packages/composition/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )

    authority_plan = json.loads(
        (ROOT / "catalogs/authorities/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )

    def qualify(candidate: dict, owner_path: str, expected_ids: set[str]) -> None:
        assert candidate["kind"] == "ordivon.project-lego-plan"
        assert {row["id"] for row in candidate["nodes"]} == expected_ids
        for node in candidate["nodes"]:
            for key in ("responsibility", "inputs", "outputs", "behavioralContract", "acceptance", "formalObligations"):
                assert node[key], (node["id"], key)
            assert node["consumerBindings"], node["id"]
            for row in node["consumerBindings"]:
                relative = Path(row["path"])
                assert not relative.is_absolute() and ".." not in relative.parts
                source = ROOT / owner_path / relative
                tree = ast.parse(source.read_text(encoding="utf-8"))
                defined = {
                    n.name for n in ast.walk(tree)
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                }
                imported = {
                    alias.asname or alias.name.split(".")[0]
                    for n in ast.walk(tree)
                    if isinstance(n, (ast.ImportFrom, ast.Import))
                    for alias in n.names
                }
                called = set()
                for call in ast.walk(tree):
                    if not isinstance(call, ast.Call):
                        continue
                    if isinstance(call.func, ast.Name):
                        called.add(call.func.id)
                    elif isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
                        called.add(call.func.value.id)
                for name in row["symbols"]:
                    assert name in defined | imported, (row["path"], name)
                    assert name in called, (row["path"], f"not syntactically called: {name}")
                assert "SOURCE" in row["standing"]

    scoped = {"kind": plan["kind"], "nodes": [v for v in plan["nodes"] if v["id"] in {"C07", "C08", "C09"}]}
    qualify(scoped, "packages/composition", {"C07", "C08", "C09"})
    qualify(authority_plan, "catalogs/authorities", {"NX01"})
    forged = copy.deepcopy(scoped)
    forged["nodes"][1]["consumerBindings"][0]["symbols"] = ["made_up_lego_consumer"]
    with pytest.raises(AssertionError):
        qualify(forged, "packages/composition", {"C07", "C08", "C09"})


def _mcp_decorated_route_functions(
    file: Path, receiver: str, *, source_override: str | None = None
) -> dict[str, object]:
    """Find actual registered MCP functions, not names mentioned in a document."""
    import ast
    source = ast.parse(file.read_text(encoding="utf-8")
                       if source_override is None else source_override)
    found = {}
    for node in ast.walk(source):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            fun = decorator.func
            if (not isinstance(fun, ast.Attribute) or fun.attr != "tool"
                    or not isinstance(fun.value, ast.Name) or fun.value.id != receiver):
                continue
            route = next((kw.value.value for kw in decorator.keywords
                          if kw.arg == "name" and isinstance(kw.value, ast.Constant)
                          and isinstance(kw.value.value, str)), None)
            if route:
                assert route not in found, f"duplicate MCP route {route}"
                found[route] = node
    return found


def _host_registered_routes(path: Path, entry: str, owner: str) -> dict:
    """Source-only reachability witness for direct native registrar composition.

    Follow only relative imported registrars actually invoked with the same
    MCP server, Store and request-id factory. Do not scan detached files or
    confuse an advertised decorator with an installed/native behavior proof.
    """
    import ast

    visited: set[tuple[Path, str]] = set()
    routes: dict = {}

    def visit(module_path: Path, function_name: str) -> None:
        key = (module_path.resolve(), function_name)
        assert key not in visited, f"duplicate or cyclic registrar {key}"
        visited.add(key)
        tree = ast.parse(module_path.read_text(encoding="utf-8"))
        register = next(
            n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == function_name
        )
        assert [a.arg for a in register.args.args] == ["mcp", owner, "request_id"]
        # Only definitions directly executed in this registrar body bind tools.
        direct = ast.Module(
            body=[n for n in register.body
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))],
            type_ignores=[],
        )
        local = _mcp_decorated_route_functions(
            module_path, "mcp", source_override=ast.unparse(direct))
        assert not routes.keys() & local.keys(), "duplicate reachable MCP routes"
        routes.update(local)
        imports = {
            alias.asname or alias.name: (n.module, alias.name)
            for n in tree.body if isinstance(n, ast.ImportFrom) and n.level == 1
            and n.module and "." not in n.module
            for alias in n.names
        }
        for statement in register.body:
            if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
                continue
            call = statement.value
            if not isinstance(call.func, ast.Name) or call.func.id not in imports:
                continue
            if not call.func.id.startswith("register_"):
                continue
            assert not call.keywords and [
                a.id if isinstance(a, ast.Name) else None for a in call.args
            ] == ["mcp", owner, "request_id"], "registrar must preserve owner binding"
            module_name, child = imports[call.func.id]
            visit(module_path.with_name(module_name + ".py"), child)

    visit(path, entry)
    return routes


def _gateway_host_route_source() -> str:
    """Concatenate actual registered route definitions for source graph checks."""
    base = ROOT / "services/gateway/src/ordivon_gateway"
    return "\n".join(
        (base / "capabilities" / "host" / f"{owner}.py").read_text(encoding="utf-8").replace(
            "from __future__ import annotations\n", ""
        )
        for owner in ("work", "social", "attention")
    )


def _host_core_parent_consumer_contract(plan: dict, host_text: str,
                                        gateway_text: str) -> None:
    import ast
    nodes = {n["id"]: n for n in plan["nodes"]}
    parents = {"O01", "O02", "O03", "O04"}
    host_mcp_path = ROOT / "services/host/src/ordivon_host_v2/mcp_tool_registration.py"
    attention_mcp_path = ROOT / "services/host/src/ordivon_host_v2/mcp_attention_tools.py"
    work_mcp_path = ROOT / "services/host/src/ordivon_host_v2/mcp_work_tools.py"
    social_mcp_path = ROOT / "services/host/src/ordivon_host_v2/mcp_social_tools.py"
    host_registrar = ast.parse(host_mcp_path.read_text(encoding="utf-8"))
    # The source graph must prove the new registrar is actually invoked by the
    # public Host composition root; a detached decorated function is insufficient.
    assert any(
        isinstance(n, ast.ImportFrom) and n.level == 1
        and n.module == "mcp_attention_tools"
        and any(a.name == "register_attention_tools" for a in n.names)
        for n in host_registrar.body
    )
    register = next(
        n for n in host_registrar.body
        if isinstance(n, ast.FunctionDef) and n.name == "register_social_work_tools"
    )
    assert any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        and n.func.id == "register_attention_tools"
        and [a.id if isinstance(a, ast.Name) else None for a in n.args]
        == ["mcp", "attention", "_request_id"]
        for n in ast.walk(register)
    ), "Attention tools are detached from the Host northbound registrar"
    # WorkStore remains the single authoritative Work transaction owner. Prove
    # its extracted registrar is imported AND invoked by the public composition.
    assert any(
        isinstance(n, ast.ImportFrom) and n.level == 1
        and n.module == "mcp_work_tools"
        and any(a.name == "register_work_tools" for a in n.names)
        for n in host_registrar.body
    )
    assert any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        and n.func.id == "register_work_tools"
        and [a.id if isinstance(a, ast.Name) else None for a in n.args]
        == ["mcp", "work", "_request_id"]
        for n in ast.walk(register)
    ), "Work tools are detached from the Host northbound registrar"
    # The SocialStore remains the sole Space/Topic/Message authority. An
    # unconsumed detached registrar is not a current semantic consumer.
    assert any(
        isinstance(n, ast.ImportFrom) and n.level == 1
        and n.module == "mcp_social_tools"
        and any(a.name == "register_social_tools" for a in n.names)
        for n in host_registrar.body
    )
    assert any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        and n.func.id == "register_social_tools"
        and [a.id if isinstance(a, ast.Name) else None for a in n.args]
        == ["mcp", "social", "_request_id"]
        for n in ast.walk(register)
    ), "Social tools are detached from the Host northbound registrar"
    direct_routes = _mcp_decorated_route_functions(host_mcp_path, "mcp")
    work_routes = _host_registered_routes(work_mcp_path, "register_work_tools", "work")
    social_routes = _host_registered_routes(social_mcp_path, "register_social_tools", "social")
    attention_routes = _host_registered_routes(attention_mcp_path, "register_attention_tools", "attention")
    assert not direct_routes, "The top-level Host registrar must only compose native owners"
    assert not (work_routes.keys() & (social_routes.keys() | attention_routes.keys()))
    assert not (social_routes.keys() & attention_routes.keys())
    actual_host = {**work_routes, **social_routes, **attention_routes}
    gateway_registrar = ast.parse(
        (ROOT / "services/gateway/src/ordivon_gateway/capabilities/host/tools.py").read_text(
            encoding="utf-8"
        )
    )
    gateway_register = next(
        node for node in gateway_registrar.body
        if isinstance(node, ast.FunctionDef) and node.name == "register_host_tools"
    )
    for owner in ("work", "social", "attention"):
        registration = f"register_host_{owner}_tools"
        assert any(
            isinstance(node, ast.ImportFrom) and node.level == 1
            and node.module == owner
            and any(alias.name == registration for alias in node.names)
            for node in gateway_registrar.body
        ), f"Gateway {owner} adapter not imported"
        assert any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == registration
            and [arg.id if isinstance(arg, ast.Name) else None for arg in node.args]
            == (["server", "_host", "project_error"] if owner == "work" else ["server", "_host"])
            for node in ast.walk(gateway_register)
        ), f"Gateway {owner} adapter not registered"
    actual_gateway = _mcp_decorated_route_functions(
        ROOT / "services/gateway/src/ordivon_gateway/capabilities/host/tools.py", "server",
        source_override=gateway_text)
    # Bind real registrar composition to the northbound entry point, not
    # detached source declarations that happen to mention tool names.
    assert "register_host_tools(server, gateway, _owner_boundary, _owner_error_result)" in (
        ROOT / "services/gateway/src/ordivon_gateway/mcp_server.py"
    ).read_text()
    dispatches = {
        "work.create": ("work", "create_work"),
        "work.get": ("work", "get_work"),
        "work.snapshot.commit": ("work", "commit_snapshot"),
        "space.create": ("social", "create_space"),
        "message.post": ("social", "post_message"),
        "topic.resume": ("social", "resume_topic"),
        "attention.delta": ("attention", "delta"),
        "attention.reentry": ("attention", "reentry"),
    }
    expected = {
        "O01": {"work.create", "work.get", "work.snapshot.commit"},
        "O02": {"space.create", "message.post", "topic.resume"},
        "O03": {"attention.delta", "attention.reentry"},
    }
    for identity in parents:
        node = nodes[identity]
        assert node["consumers"] and node["formalObligations"]
        assert node["consumerEvidence"]
        assert node["evidenceScope"]["formalProof"] == "UNKNOWN"
        assert node["evidenceScope"]["installedCurrentness"] == "UNKNOWN"
        assert node["evidenceScope"]["replacementOrDeletionAuthorized"] is False
        assert node["evidenceScope"]["qualification"] == "SOURCE_CONSUMER_BOUND_ONLY"
        for witness in node["consumerEvidence"]:
            rel, sep, symbol = witness.partition("::")
            file = ROOT / (rel if rel.startswith("services/") else "services/host/" + rel)
            assert file.is_file(), f"missing current source consumer {identity} {rel}"
            if sep:
                tree = ast.parse(file.read_text(encoding="utf-8"))
                definitions = {entry.name for entry in ast.walk(tree)
                               if isinstance(entry, (ast.FunctionDef, ast.AsyncFunctionDef))}
                assert symbol in definitions, f"missing current test {identity} {witness}"
    for identity, routes in expected.items():
        source = {"O01": work_routes, "O02": social_routes, "O03": attention_routes}[identity]
        source_name = {
            "O01": "mcp_work_tools:",
            "O02": "mcp_social_tools:",
            "O03": "mcp_attention_tools:",
        }[identity]
        declared = {x.split(":", 1)[1] for x in nodes[identity]["consumers"]
                    if x.startswith(source_name)}
        assert declared == routes
        assert routes <= source.keys(), (identity, routes - source.keys())
        for route in routes:
            assert route in actual_host
            node = actual_host[route]
            obj, method = dispatches[route]
            # The advertised route must call the expected real Host Store.
            assert any(isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                       and c.func.attr == method and isinstance(c.func.value, ast.Name)
                       and c.func.value.id == obj for c in ast.walk(node)), route
        for remote in nodes[identity]["consumers"]:
            if remote.startswith("Gateway Host adapter:"):
                route = remote.split(":", 1)[1]
                assert route in actual_gateway
                node = actual_gateway[route]
                assert any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                           and c.func.id == "_host"
                           and c.args and isinstance(c.args[0], ast.Constant)
                           and c.args[0].value == route for c in ast.walk(node)), route

    # The persistence parent is not a fictitious MCP endpoint. It is consumed
    # as a service schema fence and DB dependency of all three stores.
    assert {"HostService schema gate", "WorkStore PostgreSQL transaction consumer",
            "SocialStore PostgreSQL transaction consumer",
            "AttentionStore PostgreSQL transaction consumer"} <= set(nodes["O04"]["consumers"])
    # Bind the live Host service schema gate to the actual Alembic source
    # HEAD, not a duplicate hard-coded version in this consumer test.
    migrations = ROOT / "services/host/migrations/versions"
    latest = max(
        int(path.name.split("_", 1)[0])
        for path in migrations.glob("????_*.py")
    )
    assert f"REQUIRED_SCHEMA_VERSION = {latest}" in host_text
    assert "schema_version" in host_text


def test_host_registered_route_graph_ignores_detached_and_rejects_wrong_owner(tmp_path: Path) -> None:
    root = tmp_path / "mcp_social_tools.py"
    leaf = tmp_path / "mcp_message_tools.py"
    root.write_text(
        "from .mcp_message_tools import register_message_tools\n"
        "def register_social_tools(mcp, social, request_id):\n"
        "    register_message_tools(mcp, social, request_id)\n"
    )
    leaf.write_text(
        "def register_message_tools(mcp, social, request_id):\n"
        "    @mcp.tool(name='message.post')\n"
        "    def post(): return social.post_message()\n"
        "def detached(mcp):\n"
        "    @mcp.tool(name='message.detached')\n"
        "    def fake(): pass\n"
    )
    assert set(_host_registered_routes(root, "register_social_tools", "social")) == {"message.post"}
    original = root.read_text()
    root.write_text(original.replace(
        "register_message_tools(mcp, social, request_id)", "pass"))
    assert not _host_registered_routes(root, "register_social_tools", "social")
    root.write_text(original.replace(
        "register_message_tools(mcp, social, request_id)",
        "register_message_tools(mcp, wrong_owner, request_id)"))
    with pytest.raises(AssertionError, match="owner binding"):
        _host_registered_routes(root, "register_social_tools", "social")


def test_host_core_parent_lego_consumer_refinement_is_bound_to_real_calls() -> None:
    plan = json.loads((ROOT / "services/host/planning/lego-plan-r1.json").read_text())
    host_text = (ROOT / "services/host/src/ordivon_host_v2/service.py").read_text()
    gateway_text = _gateway_host_route_source()
    _host_core_parent_consumer_contract(plan, host_text, gateway_text)
    # These are formerly unqualified *declarations*, not a formal proof or
    # evidence that current installed Windows/Linux binaries match Git.
    from tools.repo import exhaustive_coverage
    for n in plan["nodes"]:
        if n["id"] in {"O01", "O02", "O03", "O04"}:
            assert exhaustive_coverage.declared_values(
                n, exhaustive_coverage.FIELDS["CONSUMER"])
            assert exhaustive_coverage.declared_values(
                n, exhaustive_coverage.FIELDS["FORMAL"])


@pytest.mark.parametrize("mutation", ["consumer", "formal", "proof", "gateway"])
def test_host_parent_refinement_fails_on_lost_consumption_or_false_proof(
    mutation: str,
) -> None:
    plan = json.loads((ROOT / "services/host/planning/lego-plan-r1.json").read_text())
    host_text = (ROOT / "services/host/src/ordivon_host_v2/service.py").read_text()
    gateway_text = _gateway_host_route_source()
    if mutation == "consumer":
        next(n for n in plan["nodes"] if n["id"] == "O01")["consumers"] = [
            "mcp_work_tools:work.does_not_exist"]
    elif mutation == "formal":
        next(n for n in plan["nodes"] if n["id"] == "O02")["formalObligations"] = []
    elif mutation == "proof":
        next(n for n in plan["nodes"] if n["id"] == "O03")["evidenceScope"]["formalProof"] = "VERIFIED"
    else:
        gateway_text = gateway_text.replace('return await _host("work.get",',
                                            'return await _host("work.removed",')
    with pytest.raises(AssertionError):
        _host_core_parent_consumer_contract(plan, host_text, gateway_text)

def test_repository_formal_gaps_close_without_forging_consumer_currentness() -> None:
    """Reuse main's existing consumer/contract evidence; only formal gap is new."""
    from tools.repo import exhaustive_coverage
    plan = json.loads((ROOT / "tools/repo/planning/lego-plan-r1.json").read_text())
    assert {n["id"] for n in plan["nodes"]} == {"RG1_SOURCE", "RG2_OWNER"}
    for n in plan["nodes"]:
        assert n["consumerBindings"] and n["behavioralContract"]
        assert len(n["formalObligations"]) == 3
        assert n["inputs"] and n["outputs"]
        assert n["formalVerificationStanding"] == (
            "DECLARED_UNPROVED_REQUIRES_INDEPENDENT_FORMAL_CHECK"
        )
        assert n["installedCurrentness"] == "UNKNOWN"
        assert n["deletionAuthorized"] is False
        assert all(exhaustive_coverage.declared_values(n, aliases)
                   for aliases in exhaustive_coverage.FIELDS.values())


def test_repository_formal_declaration_removed_reopens_only_formal_gap() -> None:
    """Removing the obligation does not remove main's actual consumers/contracts."""
    from tools.repo import exhaustive_coverage
    plan = json.loads((ROOT / "tools/repo/planning/lego-plan-r1.json").read_text())
    for n in plan["nodes"]:
        copy = dict(n)
        copy.pop("formalObligations")
        assert exhaustive_coverage.declared_values(
            copy, exhaustive_coverage.FIELDS["CONSUMER"]
        )
        assert exhaustive_coverage.declared_values(
            copy, exhaustive_coverage.FIELDS["CONTRACT"]
        )
        assert not exhaustive_coverage.declared_values(
            copy, exhaustive_coverage.FIELDS["FORMAL"]
        )


def test_host_r3_semantic_alignment_is_total_source_projection_not_equivalence() -> None:
    r1 = json.loads((ROOT / "services/host/planning/lego-plan-r1.json").read_text())
    r3 = json.loads((ROOT / "services/host/planning/lego-plan-r3.json").read_text())
    module.validate_host_r3_semantic_alignment(ROOT, r3)
    assert set(r3["semanticAlignment"]["mapping"]) == {
        row["id"] for row in r3["retained"]
    }
    assert {
        target
        for targets in r3["semanticAlignment"]["mapping"].values()
        for target in targets
    } == {row["id"] for row in r1["nodes"]}
    slice_ = next(row for row in r1["slices"] if row["id"] == "HR3ALIGN")
    assert slice_["status"] == "IMPLEMENTED"
    assert "UNKNOWN" in " ".join(slice_["acceptance"])


@pytest.mark.parametrize("mutation", ("missing_retained", "unknown_target", "source_revision"))
def test_host_r3_semantic_alignment_fails_closed(mutation: str, tmp_path: Path) -> None:
    r1_path = tmp_path / "services/host/planning/lego-plan-r1.json"
    r3_path = tmp_path / "services/host/planning/lego-plan-r3.json"
    r1_path.parent.mkdir(parents=True)
    r1_path.write_bytes((ROOT / "services/host/planning/lego-plan-r1.json").read_bytes())
    r3_path.write_bytes((ROOT / "services/host/planning/lego-plan-r3.json").read_bytes())
    r3 = json.loads(r3_path.read_text())
    if mutation == "missing_retained":
        del r3["semanticAlignment"]["mapping"][r3["retained"][0]["id"]]
        message = "retained coverage drift"
    elif mutation == "unknown_target":
        r3["semanticAlignment"]["mapping"][r3["retained"][0]["id"]] = ["NOT_A_R1_NODE"]
        message = "unknown Host R1 node"
    else:
        r3["semanticAlignment"]["sourceRevision"] = "0" * 40
        message = "source revision drift"
    r3_path.write_text(json.dumps(r3))
    with pytest.raises(module.ArchitectureDocsError, match=message):
        module.validate_host_r3_semantic_alignment(
            tmp_path, json.loads(r3_path.read_text())
        )
