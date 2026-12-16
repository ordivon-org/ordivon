#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tomllib
from collections import deque
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Literal, NamedTuple, TypedDict

import affected_owners
from pg_issuer_consumer import (
    RUNTIME_PG_CORE_ROOT as _RUNTIME_PG_CORE_ROOT,
)
from pg_issuer_consumer import (
    locate_original_harness_issuer_source as _original_harness_issuer_behavior_source,
)

DEPENDENCY_PATH = Path(__file__).with_name("dependency_contracts.toml")
ROOT_TASKS_PATH = Path(__file__).resolve().parents[2] / "mise.toml"


_TLA_TOOL_INPUTS = ("services/runtime/formal/toolchain.lock.json", "services/runtime/scripts/tla-formal")


# gatewayOwnerObservationFormal drives the whole gateway:formal:verify suite.
# Keep its inputs independent of worktree existence: a deleted model or
# counterexample must select the same checker as a modification.
_GATEWAY_OBSERVATION_INPUTS = {
    *(f"services/gateway/formal/Gateway{model}R1{ext}"
      for model in ("Routing", "OwnerObservation", "CapabilityAuthz",
                    "HostCutover", "AgentWorkspaceBinding")
      for ext in (".tla", ".cfg", ".unsafe.cfg", ".reachability.cfg")),
    "services/gateway/formal/GatewayCapabilityAuthzR1.unsafe-obligation.cfg",
    "services/gateway/formal/GatewayHostCutoverR1.bearer-unsafe.cfg",
    "services/gateway/formal/check_owner_status_contract.py",
    "services/gateway/src/ordivon_gateway/logic/capability_projection.py",
    "services/gateway/src/ordivon_gateway/logic/runtime_status.py",
    "services/gateway/src/ordivon_gateway/capabilities/discovery.py",
    "services/gateway/src/ordivon_gateway/capabilities/owner_observation.py",
    *_TLA_TOOL_INPUTS,
    "mise.toml", ".github/workflows/ci.yml", "tools/repo/convergence_plan.py",
}


def gateway_observation_project(
    projects: Iterable[affected_owners.VerificationProject], paths: Iterable[str]
) -> affected_owners.VerificationProject | None:
    if _GATEWAY_OBSERVATION_INPUTS.isdisjoint(map(affected_owners._normalize, paths)):
        return None
    return next((project for project in projects if project.root == "services/gateway/"), None)


# Public hosted shape selects exactly one existing Owner shard. Matching
# file paths (including removals) is independent of whether files still exist.
_GATEWAY_WAKE_NATIVE_FILES = frozenset({
    ".github/workflows/ci.yml", "mise.toml", "tools/repo/convergence_plan.py",
    "services/gateway/.python-version", "services/gateway/uv.lock",
    "services/gateway/pyproject.toml", "services/gateway/README.md",
    # Native test imports plus the exercised event wire, launch calls and
    # two transport negative suites. Not a wildcard over Gateway tools/tests.
    "services/gateway/src/ordivon_gateway/mcp_server.py",
    "services/gateway/src/ordivon_gateway/service.py",
    "services/gateway/src/ordivon_gateway/capabilities/execution/commands.py",
    "services/gateway/src/ordivon_gateway/capabilities/execution/observations.py",
    "services/gateway/src/ordivon_gateway/logic/owner_protocol.py",
    "services/gateway/src/ordivon_gateway/security/access_auth.py",
    "services/gateway/src/ordivon_gateway/security/authzen_authorizer.py",
    "services/gateway/src/ordivon_gateway/security/capability_authz.py",
    "services/gateway/src/ordivon_gateway/security/entrypoint.py",
    "services/gateway/src/ordivon_gateway/security/ingress_identity.py",
    "services/gateway/src/ordivon_gateway/transport/mcp_events.py",
    "services/gateway/src/ordivon_gateway/transport/upstream.py",
    "services/gateway/src/ordivon_gateway/transport/wake_owner_client.py",
    "services/gateway/src/ordivon_gateway/transport/wake_transport.py",
    "services/gateway/src/ordivon_gateway/transport/webhook.py",
    "services/gateway/tests/conftest.py",
    "services/gateway/tests/test_events_on_ingress.py",
    "services/gateway/tests/test_live_streamable_http_ingress.py",
    "services/gateway/tests/test_mcp_events.py",
    "services/gateway/tests/test_mcp_events_cli.py",
    "services/gateway/tests/test_native_same_lease_post.py",
    "services/gateway/tests/test_pg_real_runtime_owner.py",
    "services/gateway/tests/test_trusted_cloudflare_operator.py",
    "services/gateway/tests/test_wake_owner_client.py",
    "services/gateway/tests/test_wake_settlement_observation.py",
    "services/host/.python-version", "services/host/pyproject.toml", "services/host/README.md",
    "services/host/mise.toml", "services/host/uv.lock", "services/host/alembic.ini",
    "services/host/tests/wake_host.py",
    # The producer imports these Host boundaries and exercises follow/delta,
    # topic state/resume and an independently recorded message receipt.
    *(f"services/host/src/ordivon_host_v2/{source}.py" for source in (
        "__init__", "attention_delta_queries", "attention_sql", "attention_store",
        "canonical_json", "collaboration_inputs", "command_receipts",
        "postgres_connections", "references/actor_refs", "references/actor_store",
        "references/record_refs", "social_errors", "social_message_commands",
        "social_message_queries", "social_message_records", "social_space_commands",
        "social_store", "social_topic_commands", "social_topic_queries", "work_inputs",
    )),
    "services/runtime/sql/pg_wake_v1.sql", "services/runtime/sql/pg_wake_pilot_v1.sql",
    "services/runtime/sql/pg_wake_v2.sql",
    "services/runtime/scripts/verify-wake-transport-sql.py",
    "services/runtime/crates/ordivon-runtime-core/sql/pg_fresh_epoch.sql",
    "services/runtime/crates/ordivon-runtime-mcp/src/pg_main/wake_authority.rs",
    "services/runtime/crates/ordivon-runtime-mcp/src/pg_main/wake_owner.rs",
    "services/runtime/Cargo.toml", "services/runtime/Cargo.lock",
    "services/runtime/rust-toolchain.toml",
})
_GATEWAY_WAKE_NATIVE_PREFIXES = (
    "services/gateway/tests/pg_runtime_owner_cases/",
    "services/host/migrations/",
)


_GATEWAY_WAKE_SQL_FILES = frozenset({
    ".github/workflows/ci.yml", "tools/repo/ci_postgres_fixture.py",
    "services/runtime/sql/pg_wake_v1.sql", "services/runtime/sql/pg_wake_pilot_v1.sql",
    "services/runtime/sql/pg_wake_v2.sql",
    "services/runtime/crates/ordivon-runtime-core/sql/pg_fresh_epoch.sql",
    "services/runtime/scripts/verify-wake-transport-sql.py",
})


def gateway_wake_sql_required(paths: Iterable[str] | None) -> bool:
    return paths is None or not _GATEWAY_WAKE_SQL_FILES.isdisjoint(
        map(affected_owners._normalize, paths)
    )


def gateway_wake_native_task(
    paths: Iterable[str] | None, queue_tasks: Iterable[str]
) -> str:
    if paths is not None and not any(
        path in _GATEWAY_WAKE_NATIVE_FILES or path.startswith(_GATEWAY_WAKE_NATIVE_PREFIXES)
        for path in map(affected_owners._normalize, paths)
    ):
        return ""
    tasks = frozenset(queue_tasks)
    for task in ("//services/runtime:verify", "gateway:verify", "//services/host:queue"):
        if task in tasks:
            return task
    raise ValueError("physical wake verification has no selected Owner shard")


def _git(*args: str) -> str:
    proc = subprocess.run(
        # Pin SourceCut/tree identity to Git objects, not locally configured
        # replacement refs which could spoof a selected task's provenance.
        ["git", "--no-replace-objects", *args],
        env=affected_owners._source_git_env(),
        check=True,
        text=True,
        capture_output=True,
    )
    return proc.stdout.strip()


def _digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


# A public contract, package or locator is read by its consumer. Changes
# flow from provider to reader. Unclassified seams retain both directions.
_READER_SEAMS = frozenset({
    "PUBLIC_SOURCE_CONTRACT", "PUBLIC_PACKAGE_DEPENDENCY", "PUBLIC_OWNER_LOCATOR",
    "E2E_OWNER_LOCATOR", "TEST_ONLY_ENVIRONMENT_BINDING", "TEST_ONLY_OWNER_LOCATOR",
})


# Both native test consumers load Python from a locked project. Include the
# complete import tree and build inputs, including new and removed modules.
_GATEWAY_PYTHON_INPUTS = (
    "src/", "pyproject.toml", "uv.lock", ".python-version", "mise.toml", "README.md",
)


class _TestInput(NamedTuple):
    consumer: str
    provider: str
    path: str

    def matches(self, changed: str) -> bool:
        return changed == self.path.rstrip("/") or (
            self.path.endswith("/") and changed.startswith(self.path)
        )


def load_dependency_graph(
    owners: tuple[affected_owners.VerificationProject, ...] | None = None,
    path: Path = DEPENDENCY_PATH,
    *, test_only_consumers: list[_TestInput] | None = None,
    migration_consumers: list[tuple[str, str, str, str]] | None = None,
) -> dict[str, set[str]]:
    # A standalone graph uses the selector's own projects. A range or scoped
    # call supplies the subject explicitly, including a possibly empty tuple.
    if owners is None:
        owners = affected_owners.verification_projects()
    roots = {owner.name: owner.root for owner in owners}
    graph = {name: set() for name in roots}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError("dependency contract schema_version must be 1")
    if data.get("truth_role") != "repository-boundary-policy-not-domain-authority":
        raise ValueError("dependency contract truth_role must remain repository-boundary policy")
    seams = data.get("seams", [])
    if not isinstance(seams, list):
        raise ValueError("dependency contract seams must be a list")
    original_issuer_source: Path | None = None
    for index, seam in enumerate(seams):
        if not isinstance(seam, dict):
            raise ValueError(f"dependency seam {index} must be a table")
        left = seam.get("from_owner")
        right = seam.get("to_owner")
        if left not in roots or right not in roots:
            raise ValueError(f"dependency seam {index} references unknown owner: {left!r}->{right!r}")
        if left == right:
            raise ValueError(f"dependency seam {index} must cross owner boundaries")
        consumer_root, provider_root = roots[left], roots[right]
        # A pinned upstream verifier is a Tool dependency, not a live
        # Runtime/Composition consumer edge. Admit only its exact declared
        # public toolchain source; other kinds retain conservative closure.
        if seam.get("kind") == "PUBLIC_PINNED_FORMAL_TOOLCHAIN":
            # A public mathematical checker is not a business owner edge.
            # Permit only literal known consumer files, never an owner-pair
            # wildcard (which could erase an actual Runtime dependency).
            approved_tool_consumers = {
                (
                    "packages/composition/", "services/runtime/", "packages/composition/mise.toml",
                    "../../services/runtime", "services/runtime/formal/README.md",
                ),
                (
                    "services/harness/", "services/runtime/", "services/harness/mise.toml",
                    "../../services/runtime", "services/runtime/formal/README.md",
                ),
            }
            declared = (
                consumer_root, provider_root, seam.get("source_glob"),
                seam.get("allowed_fragment"), seam.get("contract_ref"),
            )
            if declared not in approved_tool_consumers:
                raise ValueError("unapproved upstream toolchain-only seam")
            if test_only_consumers is not None:
                test_only_consumers.extend(_TestInput(left, right, tool) for tool in _TLA_TOOL_INPUTS)
            continue
        # Gateway's disposable PostgreSQL E2E imports Harness *inside a test*.
        # Keep the source-import witness and the native PG acceptance fixtures.
        if (
            seam.get("kind") == "TEST_ONLY_NATIVE_RUNTIME_CONSUMER"
            and (consumer_root, provider_root) == ("services/gateway/", "services/harness/")
        ):
            source = "services/gateway/tests/test_pg_real_runtime_owner.py"
            contract = (
                "services/harness/rust-migration/consumer-acceptance/"
                "real_native_pg_temporal_boundary.md"
            )
            qualified_modules = {
                "ordivon_harness.agent_plugin",
                "ordivon_harness.plugin_gateway_effect",
                "ordivon_harness.runtime_port",
            }
            repo = Path(__file__).resolve().parents[2]
            file = repo / source
            attestation = repo / contract
            fragment = seam.get("allowed_fragment")
            if (
                seam.get("source_glob") != source
                or seam.get("contract_ref") != contract
                or seam.get("selection_scope") != "PATH"
                or fragment not in qualified_modules
                or not file.is_file()
                or file.is_symlink()
                or not attestation.is_file()
                or attestation.is_symlink()
                or fragment not in file.read_text(encoding="utf-8")
            ):
                raise ValueError("unapproved Gateway Harness test-only import")
            if test_only_consumers is not None:
                inputs = (*_GATEWAY_PYTHON_INPUTS, "LICENSE", "rust-migration/consumer-acceptance/")
                test_only_consumers.extend(
                    _TestInput(left, right, provider_root + item) for item in inputs
                )
            continue
        # Preserve the existing Gateway/Harness native consumer graph. These
        # six exact Runtime Rust TEST fixtures only read original Harness
        # publisher source for PG18 verification; they cannot create a
        # production Runtime-Harness owner-component dependency.
        if (
            seam.get("kind") == "TEST_ONLY_NATIVE_RUNTIME_CONSUMER"
            and (consumer_root, provider_root) == ("services/runtime/", "services/harness/")
        ):
            # The original Harness issuer is a *physical test behavior*,
            # not a permanent file address. Its bounded Rust owner source
            # root plus one unique, annotated libtest case is the consumer.
            test_sources = {
                _RUNTIME_PG_CORE_ROOT: "root",
                "services/runtime/crates/ordivon-runtime-mcp/tests/pg_vertical.rs": "repo_root",
            }
            source = seam.get("source_glob")
            prefix = test_sources.get(source)
            fixture = "services/harness/tests/original_pg_issuer_native_fixture.py"
            allowed_paths = {
                f'{prefix}.join("{fixture}")': fixture,
                f'{prefix}.join("services/harness/src")': "services/harness/src/",
                f'{prefix}.join("services/harness")': "services/harness/tests/",
            } if prefix is not None else {}
            fragment = seam.get("allowed_fragment")
            repo = Path(__file__).resolve().parents[2]
            if source == _RUNTIME_PG_CORE_ROOT:
                # Resolve the true test by executable Cargo behavior. No
                # exact pg_admission.rs/issuer_cases.rs file-shape assertion.
                # All rows refer to the same unique consumer in this graph
                # evaluation. Resolve it once; still check each row below.
                if original_issuer_source is None:
                    original_issuer_source = repo / _original_harness_issuer_behavior_source(repo)
                actual = original_issuer_source
            else:
                actual = repo / source if isinstance(source, str) else repo
            if (
                fragment not in allowed_paths
                or seam.get("contract_ref") != fixture
                or not actual.is_file()
                or actual.is_symlink()
                or not (repo / fixture).is_file()
                or (repo / fixture).is_symlink()
                or fragment not in actual.read_text(encoding="utf-8")
            ):
                raise ValueError("unapproved original Harness test-only source seam")
            if test_only_consumers is not None:
                test_only_consumers.append(
                    _TestInput(left, right, allowed_paths[fragment])
                )
            continue
        if seam.get("kind") == "BUILD_ONLY_TYPED_CONTRACT_PROJECTION":
            # The Gateway verification task regenerates the shipped Host types
            # and compares the native Host MCP catalog. Host build inputs
            # select that consumer, but Gateway edits do not require Host's
            # independent product queue. This is not a reciprocal product edge.
            source = "services/gateway/packaging/project_host_reads.py"
            module = seam.get("allowed_fragment")
            contracts = {
                "ordivon_host_v2.social_contracts": "services/host/src/ordivon_host_v2/social_contracts.py",
                "ordivon_host_v2.work_contracts": "services/host/src/ordivon_host_v2/work_contracts.py",
            }
            contract = contracts.get(module) if isinstance(module, str) else None
            repo = Path(__file__).resolve().parents[2]
            if (
                (consumer_root, provider_root, seam.get("source_glob")) !=
                ("services/gateway/", "services/host/", source)
                or seam.get("selection_scope") != "PATH"
                or contract is None
                or seam.get("contract_ref") != contract
                or not all(
                    (repo / path).is_file() and not (repo / path).is_symlink()
                    for path in (source, contract)
                )
            ):
                raise ValueError("unapproved build-only typed contract projection")
            # Actual imports and obsolete seams are checked by the existing
            # owner-boundary gate; the selector binds the literal source paths
            # without repeating its AST scan on every impact query.
            if test_only_consumers is not None:
                # The native MCP build imports more than the two DTOs. The
                # opt-in PG wake producer also runs Host's Alembic migrations.
                inputs = (*_GATEWAY_PYTHON_INPUTS, "tests/wake_host.py", "alembic.ini", "migrations/")
                test_only_consumers.extend(
                    _TestInput(left, right, provider_root + item) for item in inputs
                )
            continue
        if seam.get("kind") == "NATIVE_MIGRATION_CONSUMER":
            # The maintenance playbook consumes one immutable Runtime migration,
            # not the whole Runtime Owner. Verify both actual participants when
            # either endpoint changes; do not merge unrelated product scopes.
            source = "platform/workstation/ansible/postgresql-backup.yml"
            migration = (
                "services/runtime/crates/ordivon-runtime-core/sql/"
                "pg_workspace_activity_generation_r1.sql"
            )
            contract = "services/runtime/docs/operations.md"
            repo = Path(__file__).resolve().parents[2]
            if (
                (consumer_root, provider_root, seam.get("source_glob"), seam.get("allowed_fragment"),
                 seam.get("contract_ref")) !=
                ("platform/workstation/", "services/runtime/", source, migration, contract)
                or not all(
                    (repo / path).is_file() and not (repo / path).is_symlink()
                    for path in (source, migration, contract)
                )
                or migration not in (repo / source).read_text(encoding="utf-8")
            ):
                raise ValueError("unapproved native migration source contract")
            if migration_consumers is not None:
                migration_consumers.append((left, right, source, migration))
            continue
        if seam.get("kind") == "TEST_ONLY_SOURCE_CONTRACT":
            # One native test can consume a different Owner's actual source
            # contract without establishing a bidirectional business edge.
            # Derive the finite consumer/provider roots from the existing
            # mechanical Owner manifest, not one hard-coded test filename.
            source = seam.get("source_glob")
            fragment = seam.get("allowed_fragment")
            contract = seam.get("contract_ref")
            repo = Path(__file__).resolve().parents[2]

            def exact_regular_file(path: object, repo: Path = repo) -> bool:
                if not isinstance(path, str) or not path:
                    return False
                if (
                    path.startswith("/")
                    or ".." in path.split("/")
                    or "\\" in path
                    or any(char in path for char in "*?[]")
                ):
                    return False
                resolved = repo / path
                return resolved.is_file() and not resolved.is_symlink()

            def scoped_provider_fragment(
                path: object, provider_root: str = provider_root, repo: Path = repo
            ) -> bool:
                if not isinstance(path, str) or not path:
                    return False
                if (
                    path.startswith("/")
                    or ".." in path.split("/")
                    or "\\" in path
                    or any(char in path for char in "*?[]")
                    or not (
                        path == provider_root.rstrip("/")
                        or path.startswith(provider_root)
                    )
                ):
                    return False
                target = repo / path
                return target.exists() and not target.is_symlink()

            if not (
                exact_regular_file(source)
                and source.startswith(consumer_root)
                and "tests" in source[len(consumer_root):].split("/")
                and scoped_provider_fragment(fragment)
                and exact_regular_file(contract)
                and (
                    contract.startswith((consumer_root, provider_root))
                )
                and fragment in (repo / source).read_text(encoding="utf-8")
            ):
                raise ValueError("unapproved test-only source contract")
            if seam.get("selection_scope") != "PATH":
                raise ValueError("unknown test-only consumer selection scope")
            if test_only_consumers is not None:
                if source == "platform/workstation/tests/test_workstation_consequences.py":
                    # _project_pnpm_version reads only these files. Include the
                    # fallback spelling even when it is absent in this cut.
                    inputs = tuple(
                        provider_root + name for name in ("package.json", "mise.toml", ".mise.toml")
                    )
                else:
                    # Directory literals may omit the final slash. Match only
                    # the directory and descendants, excluding sibling prefixes.
                    inputs = (fragment.rstrip("/") + "/" if (repo / fragment).is_dir() else fragment,)
                test_only_consumers.extend(_TestInput(left, right, item) for item in inputs)
            continue
        graph[right].add(left)
        if seam.get("kind") not in _READER_SEAMS:
            graph[left].add(right)
    return graph


def connected_closure(seeds: Iterable[str], graph: dict[str, set[str]]) -> tuple[str, ...]:
    queue = deque(sorted(set(seeds)))
    seen: set[str] = set(queue)
    while queue:
        node = queue.popleft()
        for neighbor in sorted(graph[node]):
            if neighbor not in seen:
                seen.add(neighbor)
                queue.append(neighbor)
    return tuple(sorted(seen))


def component_id(members: Iterable[str]) -> str:
    members = tuple(sorted(set(members)))
    return "owner-component:" + "+".join(members)


def _is_cross_cutting(paths: Iterable[str]) -> bool:
    return any(
        affected_owners._normalize(path) in affected_owners.CROSS_CUTTING_PATHS
        for path in paths
    )


def _mise_tasks(directory: Path, *args: str) -> object:
    try:
        native = subprocess.run(
            ["mise", "--cd", str(directory), "tasks", *args, "--json"],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("selected queue tasks require native mise task validation") from exc
    if native.returncode != 0:
        raise ValueError("selected queue tasks fail native mise task validation")
    try:
        return json.loads(native.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("selected queue tasks require structured native mise validation") from exc


def _project_ci_lookup(name: str, rows: list[dict]) -> str | None:
    """Match the selector's local TOML marker against the native namespace."""
    project, _, role = name.rpartition(":")
    alias = affected_owners.CI_ALIAS
    lookup = f"{project}:{alias}"
    targets = []
    for row in rows:
        task = row.get("name")
        if not isinstance(task, str) or not task.startswith(project + ":"):
            continue
        aliases = row.get("aliases")
        # Native validate permits a real task to shadow an alias. An alias
        # declared inside a script is also outside the Git TOML contract.
        if (task == lookup or not isinstance(aliases, list)
                or not all(isinstance(a, str) for a in aliases)
                or (alias in aliases and row.get("file") is not None)):
            raise ValueError(f"native project alias conflict: {lookup}")
        targets.extend(task for a in aliases if a == alias)
    marked = role in ("queue", "ci")
    if targets != ([name] if marked else []):
        raise ValueError(f"native project alias binding mismatch: {lookup}")
    return lookup if marked else None


def _independent_of_empty_tasks(
    rows: list[dict], requested: list[str], warnings: set[str],
) -> bool:
    """Only independent inline runners can ignore another task's warning.

    Use the same native inventory as binding. Mise deps omits run objects,
    and validating a caller alone skips warnings on its callees.
    """
    names = {row.get("name") for row in rows}
    if not warnings <= names:
        return False
    for task in requested:
        keys = {task} if task.startswith("//") else {task, "//:" + task}
        matches = [row for row in rows if row.get("name") in keys]
        if len(matches) != 1 or keys & warnings:
            return False
        row = matches[0]
        if (row.get("file") is not None
                or any(row.get(field) != [] for field in ("depends", "depends_post", "wait_for"))
                or not isinstance(row.get("run"), list) or not row["run"]
                or not all(isinstance(step, str) and step.strip() and "mise" not in step
                           for step in row["run"])):
            return False
    return True


def _validate_task_bindings(
    tasks: list[str], projects: dict[str, affected_owners.VerificationProject],
) -> tuple[Callable[[], None] | None, list[dict]]:
    repo = ROOT_TASKS_PATH.parent
    recheck = None
    if projects:
        from ci_mise_source_witness import check_project_source, project_script, qualify

        recheck = qualify(repo)
    rows = _mise_tasks(repo, "ls", "--all", "--hidden")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("invalid native mise task validation inventory")
    selected = []
    for name in tasks:
        project = projects.get(name)
        directory = repo / project.root if project else None
        # Mise reports a lexical dir even for missing or redirected trees.
        if directory is not None and (not directory.is_dir() or directory.resolve() != directory):
            raise ValueError(f"native project working directory mismatch: {name}")
        source = repo / (project.queue_source if project else "mise.toml")
        child = name.startswith("//")
        keys = (name,) if child else (name, "//:" + name)
        matches = [row for row in rows if row.get("name") in keys]
        file = None
        if project and child:
            check_project_source(source, directory, name.rpartition(":")[2])
            if project_script(source):
                file = str(source)
        if (len(matches) != 1 or matches[0].get("global") is not False
                or matches[0].get("source") != str(source)
                or matches[0].get("config_sources") != [str(source)]
                or matches[0].get("file") != file
                or (directory and matches[0].get("dir") != str(directory))):
            if child:
                raise ValueError(f"native project task binding mismatch: {name}")
            raise ValueError(f"selected queue task has no root mise runner: {name}")
        row = matches[0]
        if file is not None:
            if row.get("run") != []:
                raise ValueError(f"native project file task binding mismatch: {name}")
        elif not row.get("run") and not row.get("depends"):
            raise ValueError(f"native mise task validation found no local execution: {name}")
        if project:
            selected.append((row["name"], row))
            if child and (lookup := _project_ci_lookup(name, rows)):
                selected.append((lookup, row))
    fields = ("name", "aliases", "source", "config_sources", "dir", "file", "run", "depends")
    for lookup, row in selected:
        info = _mise_tasks(repo, "info", lookup)
        if not isinstance(info, dict) or any(k not in info or info[k] != row.get(k) for k in fields):
            raise ValueError(f"native project task info mismatch: {lookup}")
    return recheck, rows


def _finance_z3_changed(repo: Path, paths: tuple[str, ...], base: str | None, head: str | None) -> bool:
    manifest = "tools/formal/mise.toml"
    if manifest not in paths:
        return False
    # A path-only query cannot rule out an edit to the shared solver.
    if not base or not head:
        return True

    def pin(revision: str):
        if not _git("-C", str(repo), "ls-tree", revision, "--", manifest):
            return None
        config = tomllib.loads(_git("-C", str(repo), "show", f"{revision}:{manifest}"))
        return config.get("tools", {}).get("pypi:z3-solver")

    return pin(base) != pin(head)


def validate_queue_task_selection(
    selected_owners: list[str],
    requested_tasks: list[str],
    changed_paths: list[str] | tuple[str, ...] = (),
    *,
    base: str | None = None,
    head: str | None = None,
) -> None:
    """Fail closed on the *real* queue consumer's owner and source-task contract.

    The only source-only verification task is the existing formal:verify. It
    is never a fake Owner or a substitute for another Owner's queue gate.
    """
    # Queue admission consumes the entire event interval. A partial temporal
    # projection is useful for explanation but never for dropping queue tasks.
    repo = ROOT_TASKS_PATH.parent
    projects = affected_owners.verification_projects(repo)
    impact = None
    if base or head:
        impact = build_plan(base=base, head=head)
        if sorted(changed_paths) != sorted(impact["changedPaths"]):
            raise ValueError("queue paths do not match exact Git changes")
    elif changed_paths:
        impact = build_plan(
            changed_files=changed_paths, owners=projects,
            source=(repo, "HEAD") if (repo / ".git").exists() else None,
        )
    _validate_queue_impact(selected_owners, requested_tasks, projects, impact)


def _validate_queue_impact(
    selected_owners: list[str], requested_tasks: list[str],
    projects: tuple[affected_owners.VerificationProject, ...], impact: dict | None,
) -> None:
    canonical = {owner.name: owner.queue_task for owner in projects}
    changed_paths = impact["changedPaths"] if impact is not None else ()
    if impact is not None:
        if selected_owners != impact["verificationOwners"]:
            raise ValueError(
                "queue source impact must include the exact canonical "
                "changed-source verification consumer closure"
            )
        if requested_tasks != impact["queueVerifyTasks"]:
            raise ValueError(
                "queue source impact must include the exact canonical "
                "changed-source task closure"
            )
    if len(selected_owners) != len(set(selected_owners)):
        raise ValueError("selected verification owner identities are duplicated")
    if any(owner not in canonical for owner in selected_owners):
        raise ValueError("selected verification owner identity is unknown")
    formal_source_changed = affected_owners.requires_core_formal_verification(
        changed_paths
    )
    expected = [canonical[owner] for owner in selected_owners]
    if formal_source_changed:
        expected.append("formal:verify")
    if requested_tasks != expected:
        raise ValueError(
            "queue task selection must match canonical owner tasks plus "
            "the scoped Formal-source verification task"
        )

    if not requested_tasks:
        return
    repo = ROOT_TASKS_PATH.parent
    selected = {p.queue_task: p for p in projects if p.name in selected_owners}
    recheck, rows = _validate_task_bindings(requested_tasks, selected)
    direct = [repo / p.root for name, p in selected.items() if name.startswith("//")]

    # Native validation in the root alone never enters monorepo children.
    def validate(directory: Path) -> None:
        diagnostic = _mise_tasks(directory, "validate")
        if not isinstance(diagnostic, dict) or not isinstance(diagnostic.get("issues"), list):
            raise ValueError("selected queue tasks require structured native mise validation")
        empty: set[str] = set()
        for issue in diagnostic["issues"]:
            if not isinstance(issue, dict) or not isinstance(issue.get("task"), str) or not isinstance(issue.get("category"), str):
                raise ValueError("selected queue tasks have malformed native mise diagnostics")
            if issue["category"] == "empty-script":
                empty.add(issue["task"])
        if empty and not _independent_of_empty_tasks(rows, requested_tasks, empty):
            raise ValueError(f"{directory}: native mise empty-script warning")

    validate(repo)
    if len(direct) <= 1:
        for directory in direct:
            validate(directory)
    else:
        # Keep errors in selection order while independent Mise processes run.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            for _ in pool.map(validate, direct):
                pass
    if recheck is not None:
        recheck()


SelectionReason = Literal["cross_cutting", "direct", "migration", "test", "formal", "dependency"]
ProjectScope = Literal["core_service", "pilot", "study", "reference_catalog", "platform", "domain", "supporting", "unclassified"]


def _project_scope(root: str) -> ProjectScope:
    """Describe current source layout only. Never consumed by task selection."""
    if root in {"services/runtime/", "services/host/", "services/gateway/", "services/harness/"}:
        return "core_service"
    if root in {"apps/web/", "apps/chaoxing-autosign/"}:
        return "pilot"
    if root.startswith("studies/"):
        return "study"
    if root.startswith("catalogs/"):
        return "reference_catalog"
    if root.startswith("platform/"):
        return "platform"
    if root.startswith("domains/"):
        return "domain"
    if root.startswith(("packages/", "extensions/", "capabilities/")):
        return "supporting"
    return "unclassified"


class VerificationSelection(TypedDict):
    project: str
    root: str
    scope: ProjectScope
    reason: SelectionReason
    verifyTask: str
    queueTask: str


def reference_checks(paths: Iterable[str]) -> list[str]:
    """Verify edited reference material separately from executable project selection."""
    files = tuple(paths)
    checks = []
    if any(p.startswith("catalogs/authorities/") for p in files):
        checks.append("authority-catalog:verify")
    if any(p.startswith(("catalogs/capabilities/", "catalogs/knowledge/",
                         "profiles/research/", "tests/catalogs/")) for p in files):
        checks.append("capability-catalog:verify")
    return checks


def build_plan(
    *,
    base: str | None = None,
    head: str | None = None,
    changed_files: Iterable[str] = (),
    owners: tuple[affected_owners.VerificationProject, ...] | None = None,
    dependency_path: Path = DEPENDENCY_PATH,
    source: tuple[Path, str] | None = None,
) -> dict[str, object]:
    explicit_paths = tuple(path for path in changed_files if path)
    if explicit_paths and not base and not head:
        paths = explicit_paths
        base_revision = None
        head_revision = None
        head_tree = None
        # A consumer may know the exact tree for a caller-supplied subset.
        # It is still not a complete base/head Git range.
        repo, revision = source or (affected_owners.SOURCE_REPO_ROOT, None)
    else:
        if not base or not head:
            raise ValueError("base and head are required for a Git interval")
        # A read-only explanation may run outside the qualified repository.
        # Use the requested object namespace for both refs and every pin read.
        repo = source[0] if source else Path(_git("rev-parse", "--show-toplevel"))

        def resolve(spec: str) -> str:
            return _git("-C", str(repo), "rev-parse", "--verify", "--end-of-options", spec)

        base_revision = resolve(f"{base}^{{commit}}")
        head_revision = resolve(f"{head}^{{commit}}")
        if source and head_revision != source[1]:
            raise ValueError("source cut differs from the Git interval head")
        revision = head_revision
        head_tree = resolve(f"{head_revision}^{{tree}}")
        paths = affected_owners.changed_paths(
            base_revision, head_revision, source_repo_root=repo
        )
        if explicit_paths:
            if not set(explicit_paths).issubset(paths):
                raise ValueError("scoped paths contradict exact Git changes")
            paths = explicit_paths
    owners, direct = affected_owners.select_changes(
        paths, repo=repo, revision=revision, owners=owners,
    )
    # Preserve original changedPaths for provenance, but use the same
    # canonical representation for every selection rule.
    normalized_paths = tuple(affected_owners._normalize(path) for path in paths)
    direct_names = tuple(owner.name for owner in direct)
    cross_cutting = _is_cross_cutting(normalized_paths)
    test_only_consumers: list[_TestInput] = []
    migration_consumers: list[tuple[str, str, str, str]] = []
    graph = load_dependency_graph(
        owners=owners, path=dependency_path, test_only_consumers=test_only_consumers,
        migration_consumers=migration_consumers,
    )
    migration_owners = {
        owner
        for consumer, provider, source, migration in migration_consumers
        if source in normalized_paths or migration in normalized_paths
        for owner in (consumer, provider)
    }
    # A referenced test fixture can change without changing its reader's public API.
    # In a mixed edit, retain the full closure of every non-reference input.
    product_paths = tuple(p for p in normalized_paths if not p.startswith("catalogs/authorities/"))
    verification_seeds = set(direct_names) | migration_owners
    if product_paths != normalized_paths:
        _, products = affected_owners.select_changes(
            product_paths, repo=repo, revision=revision, owners=owners,
        )
        verification_seeds = {p.name for p in products} | migration_owners
    # A test-only edge is not a whole-owner product dependency. Select the
    # consumer only when its exact declared producer file (or declared
    # directory prefix) is changed, never for unrelated provider files.
    supplemental = tuple(
        sorted(
            {
                entry.consumer
                for entry in test_only_consumers
                if entry.provider in direct_names and any(entry.matches(path) for path in normalized_paths)
            }
        )
    )

    if cross_cutting:
        verification_names = tuple(sorted(owner.name for owner in owners))
        scope_ids = ("owner-component:ALL",)
        queue_class = "CROSS_CUTTING"
    elif direct_names:
        verification_names = tuple(sorted(set(connected_closure(verification_seeds, graph)) | set(supplemental) | set(direct_names)))
        scope_ids = tuple(
            sorted(
                {
                    component_id(connected_closure((name,), graph))
                    for name in verification_seeds | set(direct_names)
                }
            )
        )
        queue_class = "SCOPED"
    else:
        verification_names = ()
        scope_ids = ()
        queue_class = "REPOSITORY_ONLY"

    by_name = {owner.name: owner for owner in owners}
    gateway = gateway_observation_project(owners, paths)
    if gateway is not None and gateway.name not in verification_names:
        # A change to the shared TLC runner/pin selects its real Gateway consumer,
        # not a new business dependency between the entire Runtime and Gateway.
        verification_names = tuple(sorted((*verification_names, gateway.name)))

    # A solver pin changes one test dependency, not the Finance product.
    # Project identities come from the subject Git tree, never a runner alias.
    if _finance_z3_changed(repo, normalized_paths, base_revision, head_revision):
        finance = next((owner for owner in owners if owner.root == "domains/finance/"), None)
        if finance is not None and finance.name not in verification_names:
            verification_names = tuple(sorted((*verification_names, finance.name)))
            supplemental = tuple(sorted((*supplemental, finance.name)))

    # Formal proofs live in the existing repository Tool source region, not an
    # invented domain Owner. A changed proof/checker source must still route to
    # the already declared root mise formal:verify consumer task.
    formal_source_changed = affected_owners.requires_core_formal_verification(
        normalized_paths
    )
    formal_tasks = ("formal:verify",) if formal_source_changed else ()
    verify_tasks = (
        *(by_name[name].task for name in verification_names),
        *formal_tasks,
    )
    queue_verify_tasks = (
        *(by_name[name].queue_task for name in verification_names),
        *formal_tasks,
    )
    selections: list[VerificationSelection] = []
    for name in verification_names:
        project = by_name[name]
        reason: SelectionReason
        if cross_cutting:
            reason = "cross_cutting"
        elif name in direct_names:
            reason = "direct"
        elif name in migration_owners:
            reason = "migration"
        elif name in supplemental:
            reason = "test"
        elif project == gateway:
            reason = "formal"
        else:
            reason = "dependency"
        selections.append(VerificationSelection(
            project=name, root=project.root, scope=_project_scope(project.root),
            reason=reason, verifyTask=project.task, queueTask=project.queue_task,
        ))
    declared_edges = sorted(
        {
            tuple(sorted((left, right)))
            for left, neighbors in graph.items()
            for right in neighbors
            if left != right
        }
    )

    return {
        "schemaVersion": 1,
        "kind": "ordivon.repo-convergence-plan",
        "truthRole": "repository-convergence-projection-not-merge-or-domain-authority",
        "queueClass": queue_class,
        "baseRevision": base_revision,
        "headRevision": head_revision,
        "headTree": head_tree,
        "changedPaths": list(paths),
        "referenceChecks": reference_checks(normalized_paths),
        "directOwners": list(direct_names),
        "verificationOwners": list(verification_names),
        "verificationProjects": selections,
        "selectionEffect": "VERIFICATION_ONLY",
        "taskLocalTestConsumers": list(supplemental),
        "gatewayOwnerObservationFormal": gateway is not None,
        "verifyTasks": list(verify_tasks),
        "queueVerifyTasks": list(queue_verify_tasks),
        "scopeIds": list(scope_ids),
        "crossCutting": cross_cutting,
        "dependencyStanding": "PROVIDER_TO_CONSUMER_WITH_CONSERVATIVE_RECIPROCAL_FALLBACK",
        "independenceClaim": "NOT_ESTABLISHED_BY_THIS_PROJECTION",
        "ownerManifestDigest": _digest(affected_owners.MANIFEST_PATH),
        "dependencyContractDigest": _digest(dependency_path),
        "declaredInteractionEdges": [list(edge) for edge in declared_edges],
        "directedVerificationEdges": [
            [provider, consumer] for provider in sorted(graph)
            for consumer in sorted(graph[provider]) if provider not in graph[consumer]
        ],
    }


def _native_readbacks(
    repo: Path, indexed: dict, selected: list[str],
    projects: tuple[affected_owners.VerificationProject, ...],
) -> dict[str, list[dict]]:
    """Selected Owner declarations only. No Mise execution or receipt qualification."""
    from functools import partial
    from ci_mise_source_witness import PROJECT_MANIFESTS, load_git_blobs
    from selector_source_contract import _native

    routes: dict[str, list[dict]] = {name: [] for name in selected}
    ids: dict[tuple[affected_owners.VerificationProject, str], bytes] = {}
    for owner in projects:
        if owner.name not in routes:
            continue
        for filename in PROJECT_MANIFESTS:
            path = owner.root + filename
            if path not in indexed:
                continue
            identity = re.fullmatch(r"100(?:644|755):blob:([0-9a-f]{40}|[0-9a-f]{64})", indexed[path]["sourceIdentity"])
            if not identity:
                raise ValueError("nonregular native readback manifest: " + path)
            ids[owner, path] = identity[1].encode("ascii")

    # Read immutable objects once. Live task discovery can resolve local
    # overrides and template values absent from the requested Git source.
    blobs: dict[bytes, bytes] = {}
    load_git_blobs(partial(_native, repo), list(ids.values()), blobs)
    for (owner, path), oid in ids.items():
        source = blobs[oid]
        manifest = repo / path
        if manifest.resolve() != manifest or manifest.read_bytes() != source:
            raise ValueError("native readback manifest differs from Git source: " + path)
        for name, task in tomllib.loads(source.decode()).get("tasks", {}).items():
            if not isinstance(task, dict) or not task.get("run"):
                continue
            argv = ["mise", "--cd", owner.root.rstrip("/"), "run", name]
            if name == "readback":
                # The producer owns its argument schema. Never guess from shell text.
                routes[owner.name].append({
                    "standing": "ARGUMENTS_REQUIRED", "argvPrefix": [*argv, "--"],
                    "helpArgv": [*argv, "--", "--help"],
                })
            elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", name):
                aliases = task.get("alias", [])
                for alias in ([aliases] if isinstance(aliases, str) else aliases):
                    match = re.fullmatch(r"readback-no-args:([a-z0-9][a-z0-9_.-]*)", alias)
                    if match:
                        routes[owner.name].append({
                            "standing": "DECLARED_NOT_EXECUTED", "operation": match[1], "argv": argv,
                        })
    return routes


def explain_source_impacts(
    plan: dict[str, object], *, source_cut: str, repo: Path | None = None,
) -> dict[str, object]:
    """Compose EXISTING SourceCut, ProblemRefs, AST hints and real queue tasks.

    This is a bounded, on-demand agent-facing *read* interface, not a new
    authority, a full call graph or permission to skip/expand verification.
    """
    import exhaustive_coverage as source_tools

    if repo is None:
        repo = Path(__file__).resolve().parents[2]
    from selector_source_contract import qualify_selector_source

    repo = repo.resolve()
    if repo != Path(__file__).resolve().parents[2]:
        raise ValueError("verification contract outside active Git repository")
    for path in (affected_owners.MANIFEST_PATH, DEPENDENCY_PATH, ROOT_TASKS_PATH):
        if not path.resolve().is_relative_to(repo):
            raise ValueError("verification contract outside active Git repository")
    declared_head = plan.get("headRevision")
    if declared_head is not None and source_cut != declared_head:
        raise ValueError("SourceCut mismatch with change plan headRevision")
    cut = source_tools.exact_commit(repo, source_cut)
    verify_owners = plan.get("verificationOwners")
    queue_tasks = plan.get("queueVerifyTasks")
    if not isinstance(verify_owners, list) or not isinstance(queue_tasks, list):
        raise ValueError("missing verification-owner/task contract")
    projects = affected_owners.verification_projects(repo, cut)
    from ci_mise_source_witness import PROJECT_MANIFESTS

    manifests = tuple(sorted({
        path for o in projects if o.name in verify_owners
        for path in (o.task_source, o.queue_source, *(o.root + f for f in PROJECT_MANIFESTS))
    }))
    qualify_selector_source(repo, cut, scope="projection", manifests=manifests)
    changed = plan.get("changedPaths")
    if not isinstance(changed, list) or len(changed) > 32:
        raise ValueError("bounded source impact requires at most 32 changed paths")
    paths = [affected_owners._normalize(path) for path in changed]
    if len(paths) != len(set(paths)):
        raise ValueError("duplicate changed source path")
    # Queue allowlisting alone proves each *provided* task is legitimate,
    # not that every affected consumer was selected. Recompute the complete
    # existing native impact plan rather than trusting a caller's subset.
    # The empty set is an actual SourceCut change frontier, not an excuse
    # to omit producer/policy readset qualification. Reuse the same canonical
    # plan at the identical immutable cut instead of rejecting empty input.
    if plan.get("baseRevision") or declared_head:
        canonical = build_plan(
            base=plan.get("baseRevision"), head=declared_head, changed_files=paths,
            owners=projects, source=(repo, cut),
        )
        if not paths and canonical["changedPaths"]:
            raise ValueError("empty projection contradicts Git changes")
    else:
        canonical = (
            build_plan(changed_files=paths, owners=projects, source=(repo, cut)) if paths
            else build_plan(base=source_cut, head=source_cut, owners=projects, source=(repo, cut))
        )
    _validate_queue_impact(verify_owners, queue_tasks, projects, canonical)
    for name in (
        "queueClass", "directOwners", "verificationOwners", "verifyTasks",
        "queueVerifyTasks", "scopeIds", "crossCutting",
        "taskLocalTestConsumers", "dependencyStanding", "verificationProjects",
        "declaredInteractionEdges", "directedVerificationEdges", "selectionEffect",
        "ownerManifestDigest", "dependencyContractDigest",
    ):
        if plan.get(name) != canonical[name]:
            raise ValueError("noncanonical source impact: changed-path verification selection")
    # A false/missing flag (or integer 1 equal to True) can silently drop the
    # additional Gateway checker while every ordinary queue task still agrees.
    if plan.get("gatewayOwnerObservationFormal") is not canonical["gatewayOwnerObservationFormal"]:
        raise ValueError("noncanonical Gateway checker selection")
    inventory = source_tools.classification(repo, cut)
    problems = source_tools.derived_problem_legos(inventory, repo=repo)
    indexed = {row["path"]: row for row in inventory["sourcePaths"]}
    # Only a Python path in this exact tree can be an AST provider. An
    # empty intersection says nothing about other consumers or queue tasks.
    providers = {path for path in paths
                 if path in indexed and source_tools.is_python_source(indexed[path])}
    by_provider: dict[str, list[dict[str, object]]] = {}
    if providers:
        imports = source_tools.static_python_import_frontier(repo, cut)
        relations = source_tools.source_problem_relation_projection(problems, imports)
        for edge in relations["staticPythonImportCandidates"]:
            if edge["providerPath"] not in providers:
                continue
            by_provider.setdefault(edge["providerPath"], []).append({
                "relation": edge["relation"],
                "consumerPath": edge["consumerPath"],
                "consumerCellRef": edge["consumerCellRef"],
                "consumerProblemRef": edge["consumerProblemRef"],
                "line": edge["line"],
                "syntax": edge["syntax"],
                "runtimeCallStanding": "UNKNOWN",
            })
    issue_by_cell = {
        row["sourceCellRef"]: row["problemRef"]
        for row in problems["problemLegos"]
        if row["kind"] == "RECURSIVE_SOURCE_CELL_ISSUE"
    }
    source_items: list[dict[str, object]] = []
    missing: list[str] = []
    for path in paths:
        item = indexed.get(path)
        if item is None:
            missing.append(path)
        ref = problems["sourcePathCellIndex"].get(path)
        if item is not None and ref is None:
            raise ValueError("exact Git source lacks physical source cell identity")
        source_items.append({
            "path": path,
            "sourceStanding": (
                "EXACT_GIT_SOURCE_PRESENT" if item is not None
                else "NOT_IN_SOURCE_CUT_OR_DELETED"
            ),
            "gitSourceIdentity": item["sourceIdentity"] if item else None,
            "sourceCellRef": ref,
            "sourceProblemRef": issue_by_cell.get(ref),
            "candidateConsumers": by_provider.get(path, []),
            "consumerQualification": "STATIC_PYTHON_IMPORT_HINTS_NOT_RUNTIME_CALLS",
            "installedStanding": "UNKNOWN",
            "formalRefinementStanding": "UNKNOWN",
        })
    readbacks = _native_readbacks(repo, indexed, verify_owners, projects)
    qualify_selector_source(repo, cut, scope="projection", manifests=manifests)
    return {
        "schemaVersion": 1,
        "kind": "ordivon.self-bootstrap-source-impact-explanation",
        "sourceCut": cut,
        "sourceTree": inventory["sourceTree"],
        "sourcePathDigest": inventory["sourcePathDigest"],
        "queueClass": plan["queueClass"],
        "directOwners": plan["directOwners"],
        "verificationOwners": verify_owners,
        "verificationProjects": canonical["verificationProjects"],
        "selectionEffect": canonical["selectionEffect"],
        "queueVerifyTasks": queue_tasks,
        "nativeReadbacks": readbacks,
        "gatewayOwnerObservationFormal": canonical["gatewayOwnerObservationFormal"],
        # R2.1 nonvacuity: an empty scoped task set is not a required
        # unexecuted task. It still cannot certify globally absent consumers.
        "verificationStanding": (
            "REQUIRED_NOT_EXECUTED_BY_PROJECTION" if queue_tasks
            else "NO_NATIVE_QUEUE_TASK_SELECTED_IN_SCOPE"
        ),
        "changedSourceInputs": source_items,
        "unindexedChangedPaths": missing,
        "staticPythonCandidateCount": sum(
            len(row["candidateConsumers"]) for row in source_items
        ),
        "nonPythonConsumerStanding": "NOT_ANALYZED",
        "runtimeCallStanding": "UNKNOWN",
        "installedEffectStanding": "UNKNOWN",
        "proofReuseAdmissible": False,
        "impactClosureAdmissible": False,
        "truthBoundary": (
            "Exact Git source and canonical existing verification task selection; "
            "Python AST imports only suggest candidate consumers. No running "
            "invocation, model-to-implementation refinement, installed effect, "
            "or reusable proof is established by this read-only projection."
        ),
    }




def build_qualified_temporal_impact(
    *, base: str, head: str, prefixes: list[str],
) -> dict[str, object]:
    """Compose existing exact Git source delta with canonical verifier policy.

    Only SOURCE/membership truth and TASK_SELECTION are asserted. It is not an
    implementation proof, runtime call graph, installed-effect certification,
    or permission to reuse stale proofs.
    """
    import exhaustive_coverage as source
    from source_history_legos import compact_source_impact, source_membership_deltas

    if not prefixes or len(prefixes) > 8 or len(set(prefixes)) != len(prefixes):
        raise ValueError("temporal impact requires 1..8 distinct scoped Git prefixes")
    repo = Path(__file__).resolve().parents[2]
    current = source.exact_commit(repo, _git("-C", str(repo), "rev-parse", "HEAD"))
    if head != current:
        raise ValueError("temporal impact requires exact current HEAD SourceCut")
    from selector_source_contract import qualify_selector_source

    qualify_selector_source(repo, current, scope="projection")
    # Each selector has a distinct input contract; no caller-provided changed
    # path overrides these immutable Git membership observations.
    slices = []
    changed: set[str] = set()
    for delta in source_membership_deltas(repo, base, head, prefixes):
        slices.append(compact_source_impact(delta))
        changed.update(delta["addedPaths"])
        changed.update(delta["removedPaths"])
        changed.update(delta["changedValuePaths"])
    if len(changed) > 32:
        raise ValueError("temporal impact exceeds bounded canonical source frontier")
    # R2.1 scoped-operator contract: a subset of immutable source changes
    # cannot be mistaken for a complete consumer verification obligation.
    # Reuse the already qualified native no-renames Git delta; this is a
    # bounded two-SourceCut read, NOT a repository-wide LEGO census.
    full_cut_paths = set(affected_owners.changed_paths(base, head, source_repo_root=repo))
    if not changed.issubset(full_cut_paths):
        raise ValueError("scoped source delta contradicts canonical exact Git changed paths")
    unseen_paths = sorted(full_cut_paths - changed)
    paths = sorted(changed)
    plan = build_plan(changed_files=paths, base=base, head=head, source=(repo, head)) if paths else None
    if plan is not None:
        # Important: the trusted canonical producer itself verifies that all
        # executable analysis and policy readsets match this exact source cut.
        explained = explain_source_impacts(plan, source_cut=head, repo=repo)
    else:
        # Zero observed changes are still a consumer of the current selector
        # and task policy. Without this branch, a dirty policy or executable
        # producer could emit a falsely empty complete queue while declaring
        # itself equivalent to the immutable Git SourceCut.
        explained = explain_source_impacts(
            build_plan(base=head, head=head, source=(repo, head)), source_cut=head, repo=repo
        )
    return {
        "kind": "ordivon.phase2.temporal-source-verified-consumer-selection",
        "sourceCuts": {"previous": base, "current": head},
        "observedPrefixes": list(prefixes),
        "sourceSlices": slices,
        "selectedChangedPaths": paths,
        "plan": plan,
        "sourceConsumerEvidence": explained,
        "queueVerifyTasks": (plan["queueVerifyTasks"] if plan else []),
        "verifyTasks": (plan["verifyTasks"] if plan else []),
        "verificationStanding": (
            "SCOPE_INCOMPLETE_NO_COMPLETE_QUEUE_ADMISSION"
            if unseen_paths else "SELECTED_NOT_EXECUTED"
        ),
        "gitDeltaCoverage": {
            "observedChangedPathCount": len(paths),
            "exactChangedPathCount": len(full_cut_paths),
            "unobservedChangedPathCount": len(unseen_paths),
            "unobservedChangedPathWitness": unseen_paths[:8],
            "allTrackedGitChangesObserved": not unseen_paths,
            "standing": (
                "ONLY_NAMED_PREFIXES_UNOBSERVED_SOURCE_CHANGES"
                if unseen_paths else "EXACT_TRACKED_GIT_DELTA_OBSERVED"
            ),
        },
        "proofReuseAdmissible": False,
        "runtimeCallStanding": "UNKNOWN",
        "installedEffectStanding": "UNKNOWN",
        "completeness": "ONLY_DECLARED_PREFIXES_AND_STATIC_PYTHON_CANDIDATES",
    }




def assess_candidate_source_redundancy(
    *, candidate: str, main: str, repo: Path | None = None,
) -> dict[str, object]:
    """Read-only Git-object comparison for an OLD PR against an exact main cut.

    This is a source-value/ancestry *pre-filter*, NOT semantic equivalence,
    an installed-consumer census, proof-reuse permission, or deletion authority.
    In particular, changed Git modes and absent paths are part of the value.
    """
    if repo is None:
        repo = Path(__file__).resolve().parents[2]

    # Git location/object/config variables inherited from an Agent shell can
    # redirect git -C repo to another repository. Bind object inspection to
    # the explicit repo instead of ambient process Git state.
    git_env = {key: value for key, value in os.environ.items()
               if not key.startswith("GIT_")}
    git_env["GIT_GRAFT_FILE"] = os.devnull

    def native(*args: str) -> bytes:
        result = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), *args],
            env=git_env,
            check=True, capture_output=True,
        )
        return result.stdout

    def exact_cut(value: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{40}", value):
            raise ValueError("candidate/main SourceCut must be exact 40-hex Git IDs")
        resolved = native("rev-parse", "--verify", value + "^{commit}").decode().strip()
        if resolved != value:
            raise ValueError("candidate/main SourceCut is not the exact commit")
        return resolved

    candidate = exact_cut(candidate)
    main = exact_cut(main)
    bases = native("merge-base", "--all", candidate, main).decode().splitlines()
    if len(bases) != 1:
        raise ValueError("candidate/main require one unambiguous merge base")
    common_base = bases[0]
    # If candidate is itself contained in main history, merge-base returns
    # candidate and a naive diff would be empty. This is NOT evidence the
    # candidate contributed no behavior. Use a clearly disclosed one-commit
    # first-parent scope instead of claiming full PR-delta knowledge.
    if common_base == candidate:
        parents = native("rev-list", "--parents", "-n", "1", candidate).decode().split()
        if len(parents) < 2:
            raise ValueError("root ancestor has no bounded first-parent diff base")
        base = parents[1]
        comparison_basis = "FIRST_PARENT_ONLY_NOT_FULL_PR_DELTA"
    else:
        base = common_base
        comparison_basis = "FORK_TO_CANDIDATE_GIT_DELTA"
    # The candidate's OWN source change is compared against main. Diffing
    # current main against an old branch head would count unrelated newer main
    # changes as if they had originated in that old PR.
    paths_raw = native(
        # Compare literal tree membership, not the human's diff display.
        "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
        "--ignore-submodules=none", "--no-relative",
        "--name-only", "-z", base, candidate,
    ).split(b"\0")
    paths = [os.fsdecode(path) for path in paths_raw if path]
    if len(paths) > 256:
        raise ValueError("candidate source delta exceeds 256-path bounded review")
    if len(paths) != len(set(paths)):
        raise ValueError("duplicate candidate changed path")

    def tree_values(revision: str) -> dict[str, tuple[str, str, str]]:
        index: dict[str, tuple[str, str, str]] = {}
        if not paths:
            return index
        for entry in native(
            "--literal-pathspecs", "ls-tree", "-r", "-z", "--full-tree",
            revision, "--", *paths,
        ).split(b"\0"):
            if not entry:
                continue
            metadata, path = entry.split(b"\t", 1)
            mode, kind, sha = metadata.decode("ascii").split(" ")
            index[os.fsdecode(path)] = (mode, kind, sha)
        return index

    candidate_values = tree_values(candidate)
    main_values = tree_values(main)
    matching = [path for path in paths if candidate_values.get(path) == main_values.get(path)]
    differing = [path for path in paths if path not in matching]
    # Historical inclusion can coexist with later reverts/modifications.
    is_in_main_history = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repo),
         "merge-base", "--is-ancestor", candidate, main],
        env=git_env,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False,
    ).returncode == 0

    full_candidate_delta_qualified = common_base != candidate
    if not full_candidate_delta_qualified:
        # Only the tip's first-parent delta was inspected. Earlier commits
        # in a historical multi-commit PR may have been reverted in main.
        # Do not report whole-candidate source equality from this partial view.
        source_standing = (
            "HISTORICAL_FIRST_PARENT_ONLY_NO_FULL_PR_REDUNDANCY_JUDGMENT"
        )
    elif not paths:
        source_standing = "NO_CANDIDATE_SOURCE_DELTA"
    elif not differing:
        source_standing = "CANDIDATE_TOUCHED_BLOBS_EQUAL_MAIN"
    else:
        source_standing = "CANDIDATE_TOUCHED_BLOBS_DIFFER_FROM_MAIN"
    # A source-matching PR may be closed after independent checks, but
    # this projection must NEVER authorize branch/worktree/domain deletion.
    return {
        "schemaVersion": 1,
        "kind": "ordivon.repo-candidate-source-redundancy",
        "sourceCuts": {
            "candidate": candidate, "main": main,
            "commonMergeBase": common_base, "comparisonBase": base,
        },
        "comparisonBasis": comparison_basis,
        "fullCandidateDeltaQualified": full_candidate_delta_qualified,
        "candidateChangePaths": paths,
        "candidateChangedPathCount": len(paths),
        "mainMatchingPaths": matching,
        "mainDifferingPaths": differing,
        "candidateInMainHistory": is_in_main_history,
        "sourceStanding": source_standing,
        "consumerStanding": "UNKNOWN_NOT_EXHAUSTIVELY_TRACED",
        "installedStanding": "UNKNOWN",
        "formalRefinementStanding": "UNKNOWN",
        "retirementAdmissible": False,
        "proofReuseAdmissible": False,
        "truthBoundary": (
            "Exact immutable Git tree entries and bounded candidate-delta comparison "
            "only. No proof of runtime consumers, installed effects, semantic "
            "refinement, or permission to delete a PR, branch, Workspace or source."
        ),
    }



def assess_candidate_pair_confluence(
    *, left: str, right: str, repo: Path | None = None,
) -> dict[str, object]:
    """Bounded exact-Git preflight for two competing source candidates.

    Git textual merging, even with overlapping paths, is neither semantic
    confluence nor proof that independent consumer obligations survive.
    Return only a fail-closed review projection; never merge a working tree,
    mutate branches, or authorize PR integration/deletion/installed effects.
    """
    if repo is None:
        repo = Path(__file__).resolve().parents[2]
    # Object/revision identity is from the explicit repository, not ambient
    # GIT_DIR/GIT_CONFIG_* or a replace/graft ref controlled by the caller.
    git_env = {key: value for key, value in os.environ.items()
               if not key.startswith("GIT_")}
    git_env["GIT_GRAFT_FILE"] = os.devnull

    def native(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), *args],
            env=git_env, capture_output=True, check=False,
        )

    def exact_cut(raw: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{40}", raw):
            raise ValueError("confluence SourceCuts must be exact 40-hex Git IDs")
        result = native("rev-parse", "--verify", raw + "^{commit}")
        if result.returncode or result.stdout.decode().strip() != raw:
            raise ValueError("confluence SourceCut is not an exact local commit")
        return raw

    left, right = exact_cut(left), exact_cut(right)
    bases = native("merge-base", "--all", left, right)
    if bases.returncode:
        raise ValueError("confluence candidates have no common Git base")
    all_bases = bases.stdout.decode().splitlines()
    if not all_bases or len(all_bases) > 16:
        raise ValueError("confluence requires 1..16 native common merge bases")
    # git merge-tree handles criss-cross ancestry with recursive virtual
    # ancestor construction. Do not replace mature Git's algorithm by picking
    # one arbitrary merge base. For static owner hints, union changes against
    # all best bases; that is only a conservative over-approximation.
    def paths_for(candidate: str) -> set[str]:
        paths: set[str] = set()
        for base in all_bases:
            result = native(
                # A hidden gitlink is also a hidden cross-Agent write overlap.
                "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                "--ignore-submodules=none", "--no-relative",
                "--name-only", "-z", base, candidate,
            )
            if result.returncode:
                raise ValueError("candidate source delta unavailable")
            paths.update(
                os.fsdecode(path) for path in result.stdout.split(b"\0") if path
            )
            if len(paths) > 256:
                raise ValueError("candidate source delta exceeds 256-path review")
        return paths

    left_paths, right_paths = paths_for(left), paths_for(right)
    overlap = sorted(left_paths & right_paths)
    union = sorted(left_paths | right_paths)
    # --quiet returns only the real Git merge outcome, with no conflict-text
    # buffer or working-tree/index modification. It may write Git tree objects.
    preview = native("merge-tree", "--write-tree", "--quiet", left, right)
    if preview.returncode not in (0, 1):
        raise ValueError(f"native merge-tree could not inspect candidate pair (code={preview.returncode}, stderr={preview.stderr.decode(errors='replace')[:500]})")
    merged_textually = preview.returncode == 0
    owners = sorted(o.name for o in affected_owners.owners_for_paths(union))
    return {
        "schemaVersion": 1,
        "kind": "ordivon.repo-candidate-pair-confluence-preflight",
        "sourceCuts": {
            "left": left, "right": right,
            "commonMergeBase": all_bases[0] if len(all_bases) == 1 else None,
            "allBestMergeBases": all_bases,
        },
        "sourcePathStanding": (
            "SINGLE_MERGE_BASE_EXACT_DELTA" if len(all_bases) == 1 else
            "MULTIPLE_MERGE_BASES_CONSERVATIVE_UNION"
        ),
        "gitMergeStanding": "CLEAN" if merged_textually else "CONFLICT",
        "sharedChangedPaths": overlap,
        "sharedChangedPathCount": len(overlap),
        "leftChangedPathCount": len(left_paths),
        "rightChangedPathCount": len(right_paths),
        "candidateAffectedOwnerHints": owners,
        "coreFormalCheckHint": affected_owners.requires_core_formal_verification(union),
        "consumerCompatibilityStanding": "UNKNOWN_UNOBSERVED_CONSUMERS",
        "semanticConfluenceQualified": False,
        "integrationAdmissible": False,
        "installedStanding": "UNKNOWN",
        "requiredReview": (
            "Resolve Git conflict and separately verify affected consumers"
            if not merged_textually else
            "Git text clean; independently test shared consumers, unique evidence, "
            "external effects and current SourceCut before integration"
        ),
        "truthBoundary": (
            "Bounded exact Git candidate deltas and native text merge preflight; "
            "multi-base path unions are conservative owner hints, not a "
            "unique patch boundary. No proof of consumer semantics, task/Work "
            "deduplication, installed behavior, external effects or merge authority."
        ),
    }

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Project one Git candidate into conservative Ordivon convergence scopes."
    )
    parser.add_argument("--retirement-candidate", help="exact old candidate commit")
    parser.add_argument("--retirement-main", help="exact protected main commit")
    parser.add_argument("--confluence-left", help="first exact candidate commit")
    parser.add_argument("--confluence-right", help="second exact candidate commit")
    parser.add_argument("--base")
    parser.add_argument("--head")
    parser.add_argument("--changed-file", action="append", default=[])
    parser.add_argument("--impact-prefix", action="append", default=[],
                        help="opt-in immutable two-SourceCut membership frontier; no execution")
    parser.add_argument(
        "--explain-impacts", action="store_true",
        help="compose exact-Git source/ProblemRef and conservative verification tasks",
    )
    parser.add_argument(
        "--source-cut", help="exact 40-hex Git commit for read-only impact evidence"
    )
    parser.add_argument(
        "--format", choices=("json", "tasks", "queue-tasks", "scopes"), default="json"
    )
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.confluence_left or args.confluence_right:
            if (not args.confluence_left or not args.confluence_right
                    or args.retirement_candidate or args.retirement_main
                    or args.base or args.head or args.changed_file
                    or args.impact_prefix or args.explain_impacts
                    or args.source_cut or args.format != "json"):
                raise ValueError("confluence preflight requires only two exact Git cuts and JSON")
            receipt = assess_candidate_pair_confluence(
                left=args.confluence_left, right=args.confluence_right,
            )
            print(json.dumps(receipt, sort_keys=True))
            return 0
        if args.retirement_candidate or args.retirement_main:
            if (not args.retirement_candidate or not args.retirement_main
                    or args.base or args.head or args.changed_file
                    or args.impact_prefix or args.explain_impacts
                    or args.source_cut or args.format != "json"):
                raise ValueError("retirement source review requires only both exact Git cuts and JSON")
            receipt = assess_candidate_source_redundancy(
                candidate=args.retirement_candidate, main=args.retirement_main,
            )
            print(json.dumps(receipt, sort_keys=True))
            return 0
        if args.impact_prefix:
            if (args.changed_file or args.explain_impacts or args.source_cut
                    or not args.base or not args.head):
                raise ValueError("temporal impact requires --base/--head and no competing change/explanation flags")
            receipt = build_qualified_temporal_impact(
                base=args.base, head=args.head, prefixes=args.impact_prefix
            )
            # Machine-readable scoped proposals remain available in JSON,
            # but never print a partial task list as the complete queue.
            if args.format != "json" and not receipt["gitDeltaCoverage"]["allTrackedGitChangesObserved"]:
                raise ValueError(
                    "unobserved Git source changes block complete queue task selection"
                )
            if args.format == "json":
                print(json.dumps(receipt, sort_keys=True))
            elif args.format in ("tasks", "queue-tasks"):
                for task in receipt["verifyTasks" if args.format == "tasks" else "queueVerifyTasks"]:
                    print(task)
            else:
                for scope in receipt["plan"]["scopeIds"] if receipt["plan"] else []:
                    print(scope)
            return 0
        plan = build_plan(base=args.base, head=args.head, changed_files=args.changed_file)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if args.explain_impacts:
        if args.format != "json":
            raise SystemExit("--explain-impacts requires --format json")
        cut = args.source_cut or plan["headRevision"] or _git("rev-parse", "HEAD")
        try:
            evidence = explain_source_impacts(plan, source_cut=cut)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        print(json.dumps(evidence, sort_keys=True))
        return 0
    if args.source_cut is not None:
        raise SystemExit("--source-cut requires --explain-impacts")
    if args.format == "tasks":
        for task in plan["verifyTasks"]:
            print(task)
    elif args.format == "queue-tasks":
        for task in plan["queueVerifyTasks"]:
            print(task)
    elif args.format == "scopes":
        for scope in plan["scopeIds"]:
            print(scope)
    else:
        print(json.dumps(plan, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
