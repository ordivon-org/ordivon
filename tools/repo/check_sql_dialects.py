#!/usr/bin/env python3
"""Read-only SQL dialect acceptance; PostgreSQL 18 minor updates are compatible."""
from __future__ import annotations

import argparse
import ast
import importlib.metadata
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = {
    "sqlite": "3.54.1",
    "osquery": "5.23.1",
    "postgresql": "18.6",
    "pglast": "8.6",
}
SQLITE_MIGRATION = "services/runtime/crates/ordivon-runtime-core/migrations/runtime/"
SQLITE_STORAGE = "services/runtime/crates/ordivon-runtime-core/src/runtime/"
OSQUERY_PREFIX = "platform/workstation/inventory/queries/"
POSTGRESQL_FILE = "studies/experimental-episodes/episode-store/sql/runtime_r5c_export.sql"
POSTGRESQL_RUNTIME_EPOCH = "services/runtime/crates/ordivon-runtime-core/sql/pg_fresh_epoch.sql"
POSTGRESQL_RUNTIME_ARTIFACT_INDEX = "services/runtime/crates/ordivon-runtime-core/sql/pg_artifact_job_lookup_r1.sql"
POSTGRESQL_RUNTIME_ACTIVITY_GENERATION = "services/runtime/crates/ordivon-runtime-core/sql/pg_workspace_activity_generation_r1.sql"
POSTGRESQL_RUNTIME_CLAIMS = "services/runtime/crates/ordivon-runtime-core/sql/pg_workspace_claim_r1.sql"
POSTGRESQL_RUNTIME_RESOURCE_SCHEDULER = "services/runtime/sql/pg_resource_scheduler_v1.sql"
POSTGRESQL_RUNTIME_WAKE = "services/runtime/sql/pg_wake_v1.sql"
POSTGRESQL_RUNTIME_WAKE_PILOT = "services/runtime/sql/pg_wake_pilot_v1.sql"
POSTGRESQL_RUNTIME_WAKE_V2 = "services/runtime/sql/pg_wake_v2.sql"
POSTGRESQL_RUNTIME_DDL = frozenset({
    POSTGRESQL_RUNTIME_EPOCH, POSTGRESQL_RUNTIME_ARTIFACT_INDEX,
    POSTGRESQL_RUNTIME_ACTIVITY_GENERATION, POSTGRESQL_RUNTIME_CLAIMS,
    POSTGRESQL_RUNTIME_RESOURCE_SCHEDULER, POSTGRESQL_RUNTIME_WAKE,
    POSTGRESQL_RUNTIME_WAKE_PILOT, POSTGRESQL_RUNTIME_WAKE_V2,
})
POSTGRESQL_ELE_STUDY_SCHEMA = "catalogs/capabilities/ele/schema.sql"

# Exact full-host inventories can traverse thousands of installed Python/npm
# packages on an ephemeral CI runner. Keep them executable and bounded, not
# replaced by a table-exists check or a mocked SQL parse.
OSQUERY_TIMEOUT_SECONDS = {
    "npm_packages.sql": 120,
    "python_packages.sql": 120,
}
OSQUERY_DEFAULT_TIMEOUT_SECONDS = 30


# Source-frozen migration debt, not permanent approval of these backends.
# The canonical SQL owner already lives here; reuse it rather than create a
# second database registry. Counts catch new direct SQLite use in old paths.
# PostgreSQL is preferred for new durable multi-worker stores. A retirement
# that changes these values must update its exact consumer proof here.
# This bounded AST/Rust lexical boundary is necessary but NOT proof that all indirect SQLite
# use has been discovered.
SQLITE_LEGACY_SOURCE_CALLS: dict[str, int] = {
    # Current TypeScript/JavaScript Node SQLite stores were previously invisible
    # to the source bound Python/Rust-only gate. These are actual imports,
    # unlike type-only dependencies or tests.
    'apps/web/src/store.ts': 1,
    'platform/security/labs/agent-admission-rs/src/grant-store.ts': 1,
    'platform/security/labs/agent-admission-rs/src/principal-store.ts': 1,
    # The Gateway's SQLite external-worker transport was retired after
    # natural-owner routing cutover. A new direct SQLite call in Gateway
    # must fail this exact source-frozen debt gate, not be grandfathered.
    # Finance public market capture only. PG research_flow_events, research_flow_labels
    # and the accounting ledger remain authoritative. Retire this reader/writer with
    # the tape and print cache when their public receipt ranges can be replayed from PG.
    'domains/finance/src/ordivon_capital/markets/usdm_cache.py': 1,
    # RW12 source-only immutable SQLite snapshot importer into a NON-AUTHORITATIVE PG stage.
    # Retire this one-shot reader after native Rust PostgreSQL consumer promotion.
    'services/runtime/scripts/postgres_registry_stage.py': 1,
    # Experimental stand-alone local sources, not admitted production PG state.
    'services/harness/research/experiments/browser-security-r4/cf07_metadata_snapshot.py': 1,
    'apps/chaoxing-autosign/chaoxing_mvp/ledger.py': 1,
    'services/harness/scripts/agent_automation_browserless.py': 1,
    'services/harness/scripts/agent_automation_ledger_reconcile.py': 1,
    'services/harness/scripts/agent_automation_release.py': 3,
    'services/harness/scripts/browser_security_witness_source.py': 1,
    'services/harness/scripts/campaign_materialization.py': 1,
    'services/harness/scripts/cft_human_session.py': 2,
    # Harness scale acceptance now uses disposable PostgreSQL schemas.
    'services/harness/scripts/materialization_reconciliation_archive.py': 1,
    'services/harness/scripts/playwright_browserless_turn_once.py': 1,
    'services/harness/scripts/sqlite_conversation_binding.py': 3,
    'services/harness/scripts/sqlite_conversation_materializer.py': 1,
    'services/harness/scripts/sqlite_wake_turn_map.py': 3,
    'services/runtime/crates/ordivon-runtime-core/src/runtime/doctor.rs': 1,
    # Runtime refactor: SQLite-only error conversion moved from common error.rs
    # to backend-specific error/sqlite.rs; call count and backend authority unchanged.
    'services/runtime/crates/ordivon-runtime-core/src/runtime/error/sqlite.rs': 1,
    'services/runtime/crates/ordivon-runtime-core/src/runtime/inspection.rs': 1,
    'services/runtime/crates/ordivon-runtime-core/src/runtime/inspection/operator.rs': 1,
    'services/runtime/crates/ordivon-runtime-core/src/runtime/registry.rs': 7,
    'services/runtime/crates/ordivon-runtime-core/src/runtime/registry/lifecycle.rs': 1,
    'services/runtime/crates/ordivon-runtime-core/src/runtime/registry/query.rs': 9,
    'services/runtime/crates/ordivon-runtime-core/src/runtime/registry_storage.rs': 9,
    'services/runtime/crates/ordivon-runtime-core/src/runtime/repair.rs': 1,
    'services/runtime/scripts/backup.py': 2,
    'services/runtime/scripts/mcp_e2e.py': 1,
    'services/runtime/scripts/restore.py': 1,
}


def sqlite_direct_calls(path: str, source: str) -> int:
    """Bounded static evidence: Python direct/aliased connect and Rust rusqlite."""
    if path.endswith(".py"):
        tree = ast.parse(source, filename=path)
        module_names = {"sqlite3"}  # fail closed even for externally injected symbol
        imported_connects: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                module_names.update(
                    entry.asname or entry.name
                    for entry in node.names
                    if entry.name == "sqlite3"
                )
            elif isinstance(node, ast.ImportFrom) and node.module == "sqlite3":
                imported_connects.update(
                    entry.asname or entry.name
                    for entry in node.names
                    if entry.name == "connect"
                )
        return sum(
            isinstance(node, ast.Call)
            and (
                (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "connect"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in module_names
                )
                or (
                    isinstance(node.func, ast.Name)
                    and node.func.id in imported_connects
                )
            )
            for node in ast.walk(tree)
        )
    if path.endswith(".rs"):
        return len(re.findall(r"\brusqlite::", source))
    if path.endswith((".ts", ".tsx", ".js", ".mjs")):
        # This is a deliberately bounded import census, not full JavaScript
        # execution or AST analysis. Type-only imports are NOT active DB users.
        sqlite_modules = r"(?:node:sqlite|bun:sqlite|better-sqlite3|sqlite3|@libsql/client)"
        import_from = re.compile(
            r"^\s*import\s+(?!type\b)[^\n;]*?\bfrom\s*['\"]"
            + sqlite_modules + r"['\"]"
        )
        side_effect_import = re.compile(
            r"^\s*import\s*['\"]" + sqlite_modules + r"['\"]"
        )
        dynamic_import = re.compile(
            r"\b(?:require|import)\s*\(\s*['\"]"
            + sqlite_modules + r"['\"]\s*\)"
        )
        return sum(
            bool(import_from.search(line))
            or bool(side_effect_import.search(line))
            or len(dynamic_import.findall(line))
            for line in source.splitlines()
            if not line.lstrip().startswith(("//", "*", "/*"))
        )
    return 0



def unsafe_sqlite_file_uri_interpolations(path: str, source: str) -> list[int]:
    """Reject interpolating unescaped OS file paths into SQLite file: URIs.

    This is a syntactic fail-closed boundary for the known dangerous idiom,
    not proof of every possible dynamically constructed URI or filesystem race.
    """
    tree = ast.parse(source, filename=path)
    lines: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        if not node.values or not isinstance(node.values[0], ast.Constant):
            continue
        first = node.values[0].value
        if (
            isinstance(first, str)
            and first.startswith("file:")
            and any(isinstance(part, ast.FormattedValue) for part in node.values)
        ):
            lines.append(node.lineno)
    return sorted(set(lines))


def tracked_unsafe_sqlite_file_uris(root: Path, legacy_sources: dict[str, int]) -> list[str]:
    """Reuse the actual tracked and source-checked SQLite owner inventory."""
    issues = []
    for rel in sorted(legacy_sources):
        if not rel.endswith(".py"):
            continue
        source = root / rel
        if not source.is_file() or source.is_symlink():
            raise ValueError(f"unsafe SQLite URI source missing or redirected: {rel}")
        for line in unsafe_sqlite_file_uri_interpolations(
            rel, source.read_text(encoding="utf-8")
        ):
            issues.append(
                f"unescaped SQLite file URI path: {rel}:{line}; "
                "use Path.absolute().as_uri() and add a physical-filename test"
            )
    return issues

def sqlite_debt_issues(
    observed: dict[str, int],
    expected: dict[str, int] = SQLITE_LEGACY_SOURCE_CALLS,
) -> list[str]:
    """Explicit new source/retirement/drift review, never a blanket PG cutover claim."""
    issues = []
    for path in sorted(observed.keys() | expected.keys()):
        actual = observed.get(path, 0)
        approved = expected.get(path, 0)
        if actual != approved:
            issues.append(
                f"unqualified SQLite owner backend drift: {path}: "
                f"observed={actual}, source-frozen={approved}; "
                "record owner/consumer and PostgreSQL replacement before accepting"
            )
    return issues


def tracked_owner_sqlite_calls(root: Path) -> dict[str, int]:
    """All tracked Python/Rust/TS/JS source: verify index and regular bytes."""
    tracked = subprocess.check_output(
        # All tracked Python/Rust source: owner-specific paths can otherwise
        # introduce new durable SQLite unnoticed outside Runtime/Harness.
        ["git", "-C", str(root), "ls-files", "--stage", "-z",
         "--", "*.py", "*.rs", "*.ts", "*.tsx", "*.js", "*.mjs"]
    )
    result: dict[str, int] = {}
    base = root.resolve()
    for record in tracked.split(b"\0"):
        if not record:
            continue
        metadata, sep, name = record.partition(b"\t")
        if not sep:
            raise ValueError("invalid staged SQLite source record")
        mode, _, stage = metadata.split()
        path = name.decode("utf-8", errors="surrogateescape")
        if not path.endswith((".py", ".rs", ".ts", ".tsx", ".js", ".mjs")) or "/tests/" in path or "/test/" in path or "/__tests__/" in path or "/test_" in path:
            continue
        if path.endswith(("/tests.rs", "/integration_tests.rs", "/summary_query_tests.rs",
                          ".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx",
                          ".test.js", ".spec.js", ".test.mjs", ".spec.mjs")):
            continue
        if mode not in (b"100644", b"100755") or stage != b"0":
            raise ValueError(f"SQLite core source not regular stage-0: {path}")
        source = root
        for part in Path(path).parts:
            source = source / part
            if source.is_symlink():
                raise ValueError(f"SQLite core source symlink: {path}")
        if not source.is_file() or not source.resolve().is_relative_to(base):
            raise ValueError(f"SQLite core source unavailable/outside checkout: {path}")
        count = sqlite_direct_calls(path, source.read_text(encoding="utf-8"))
        if count:
            result[path] = count
    return result


def classify(path: str) -> str | None:
    if path.startswith(OSQUERY_PREFIX) and path.endswith(".sql"):
        return "osquery"
    if path.startswith(SQLITE_MIGRATION) and path.endswith(".sql"):
        return "sqlite"
    if path.startswith(SQLITE_STORAGE) and path.endswith("_storage.sql"):
        return "sqlite"
    if path in POSTGRESQL_RUNTIME_DDL or path in {POSTGRESQL_FILE, POSTGRESQL_ELE_STUDY_SCHEMA}:
        return "postgresql"
    return None


def tracked_sql(root: Path) -> list[str]:
    # Git path, index file type and resolved checkout source must agree.
    # A local replacement must not mask a symlink committed in the index.
    tracked = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "--stage", "-z", "--", "*.sql"],
    )
    repository = root.resolve()
    accepted: list[str] = []
    for record in tracked.split(b"\0"):
        if not record:
            continue
        metadata, separator, name = record.partition(b"\t")
        mode, _, stage = metadata.split()
        path = name.decode("utf-8", errors="surrogateescape")
        if not separator or mode not in (b"100644", b"100755") or stage != b"0":
            raise ValueError(f"tracked SQL symlink or nonregular index type: {path}")
        source = root
        for component in Path(path).parts:
            source = source / component
            if source.is_symlink():
                raise ValueError(f"tracked SQL symlink or external source: {path}")
        if not source.is_file() or not source.resolve().is_relative_to(repository):
            raise ValueError(f"tracked SQL missing or external source: {path}")
        accepted.append(path)
    return accepted


def run_bounded(
    argv: list[str],
    *,
    cwd: Path,
    stdin: str | None = None,
    timeout: int = 20,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=cwd,
        input=stdin,
        text=True,
        capture_output=True,
        check=False,
        timeout=timeout,
    )


def host_postgres_only_sources(root: Path) -> list[str]:
    """Fail closed when Host authority introduces a second embedded SQL engine.

    Runtime's node-local Registry and Harness's durable Run store are separate
    consumers with different crash/replay contracts; this is not their cutover.
    """
    issues: list[str] = []
    has_postgres_client = False
    forbidden = ("sqlite3", "pysqlite3", "aiosqlite")
    for base in ("services/host/src", "services/host/migrations"):
        directory = root / base
        if not directory.is_dir() or directory.is_symlink():
            issues.append(f"Host PostgreSQL source directory unavailable: {base}")
            continue
        for source in sorted(directory.rglob("*.py")):
            rel = source.relative_to(root).as_posix()
            if source.is_symlink() or not source.is_file():
                issues.append(f"Host PostgreSQL source redirected: {rel}")
                continue
            try:
                tree = ast.parse(source.read_text(encoding="utf-8"), filename=rel)
            except (SyntaxError, UnicodeError, OSError) as exc:
                issues.append(f"Host PostgreSQL source unreadable: {rel}: {type(exc).__name__}")
                continue
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "psycopg"
                        and node.func.attr == "connect"):
                    has_postgres_client = True
                imports: list[str] = []
                if isinstance(node, ast.Import):
                    imports = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    imports = [node.module or ""] + [
                        f"{node.module}.{alias.name}" for alias in node.names
                    ]
                if any(
                    name == item or name.startswith(item + ".")
                    for name in imports
                    for item in forbidden
                ) or any("sqlalchemy.dialects.sqlite" in name for name in imports):
                    issues.append(f"Host PostgreSQL authority forbids embedded SQL import: {rel}")
                if (isinstance(node, ast.Constant)
                        and isinstance(node.value, str)
                        and "sqlite:" in node.value.lower()):
                    issues.append(f"Host PostgreSQL authority forbids SQLite DSN: {rel}")
                if isinstance(node, ast.Call) and node.args:
                    target = node.func
                    dynamic = (
                        isinstance(target, ast.Name) and target.id in {"__import__", "import_module"}
                    ) or (
                        isinstance(target, ast.Attribute)
                        and target.attr == "import_module"
                    )
                    literal = node.args[0]
                    if (dynamic and isinstance(literal, ast.Constant)
                            and isinstance(literal.value, str)
                            and any(literal.value == name or literal.value.startswith(name + ".")
                                    for name in forbidden)):
                        issues.append(f"Host PostgreSQL authority forbids dynamic SQL import: {rel}")
    if not has_postgres_client:
        issues.append("Host PostgreSQL authority has no active psycopg.connect consumer")
    return sorted(set(issues))


def _pg_wake_v2_structure_issues(name: str, parsed: tuple) -> list[str]:
    """Bound the existing migration's DDL/ACL surface, not its runtime semantics."""
    nodes = tuple(row.stmt for row in parsed)
    shape = (
        "TransactionStmt", "DoStmt", "AlterTableStmt", "AlterTableStmt",
        "CreateEnumStmt", "CreateEnumStmt", "ViewStmt", "RenameStmt",
        "CreateFunctionStmt", "GrantStmt", "CreateFunctionStmt", "DropStmt",
        "CreateFunctionStmt", "CreateFunctionStmt", "CreateFunctionStmt",
        "GrantStmt", "TransactionStmt",
    )
    if tuple(type(node).__name__ for node in nodes) != shape:
        return [f"PostgreSQL Wake v2 migration statement shape changed: {name}"]

    def strings(items):
        return tuple(item.sval for item in items or ())

    def relation(node):
        return (node.catalogname, node.schemaname, node.relname)

    def signature(obj):
        return strings(obj.objname), tuple(strings(arg.names) for arg in obj.objargs or ())

    def public_revoke(node, targets):
        return (
            not node.is_grant and not node.grant_option and node.privileges is None
            and node.grantor is None and node.behavior.name == "DROP_RESTRICT"
            and node.objtype.name == "OBJECT_FUNCTION" and node.targtype.name == "ACL_TARGET_OBJECT"
            and tuple(grantee.roletype.name for grantee in node.grantees) == ("ROLESPEC_PUBLIC",)
            and all(not item.args_unspecified for item in node.objects)
            and tuple(map(signature, node.objects)) == targets
        )

    private_scope = (
        "BEGIN IF current_schema() IS NULL OR current_schema() IN ('public','information_schema') "
        "OR current_schema() LIKE 'pg_%' THEN RAISE EXCEPTION 'explicit private Runtime schema required'; "
        "END IF; PERFORM set_config('search_path',quote_ident(current_schema()) || ', pg_temp',true); END"
    )
    guard = nodes[1].args
    if (
        nodes[0].kind != 0 or nodes[-1].kind != 2
        or nodes[0].options or nodes[-1].options or nodes[-1].chain
        or len(guard) != 1 or guard[0].defname != "as"
        or " ".join(guard[0].arg.sval.split()) != private_scope
    ):
        return [f"PostgreSQL Wake v2 private schema guard or transaction changed: {name}"]

    for node in nodes[2:4]:
        if relation(node.relation) != (None, None, "wake_delivery") or len(node.cmds) != 1:
            return [f"PostgreSQL Wake v2 fence mutation target changed: {name}"]
    added, default = nodes[2].cmds[0], nodes[3].cmds[0]
    if (
        added.subtype.name != "AT_AddColumn" or added.missing_ok
        or default.subtype.name != "AT_ColumnDefault" or default.name != "send_fence"
        or type(default.def_).__name__ != "A_Const"
        or getattr(default.def_.val, "sval", None) != "not_started"
        or type(added.def_).__name__ != "ColumnDef" or added.def_.colname != "send_fence"
        or strings(added.def_.typeName.names) != ("text",)
        or tuple(c.contype.name for c in added.def_.constraints or ())
        != ("CONSTR_NOTNULL", "CONSTR_DEFAULT", "CONSTR_CHECK")
    ):
        return [f"PostgreSQL Wake v2 durable fence states changed: {name}"]
    _, initial, constraint = added.def_.constraints
    expression = constraint.raw_expr
    if (
        type(initial.raw_expr).__name__ != "A_Const"
        or getattr(initial.raw_expr.val, "sval", None) != "legacy_unknown"
        or type(expression).__name__ != "A_Expr" or expression.kind.name != "AEXPR_IN"
        or strings(expression.name) != ("=",)
        or type(expression.lexpr).__name__ != "ColumnRef"
        or strings(expression.lexpr.fields) != ("send_fence",)
        or not isinstance(expression.rexpr, tuple)
        or tuple(getattr(getattr(x, "val", None), "sval", None) for x in expression.rexpr)
        != ("legacy_unknown", "not_started", "may_have_sent")
    ):
        return [f"PostgreSQL Wake v2 durable fence states changed: {name}"]

    view, rename = nodes[6:8]
    if (
        tuple((strings(node.typeName), strings(node.vals)) for node in nodes[4:6]) != (
            (("wake_delivery_gate",), (
                "eligible", "projected_generation_changed", "projected_topic_closed", "receipt_mirrored",
            )),
            (("wake_recovery_disposition",), (
                "none", "transport_acknowledged", "delivery_unreconciled",
                "recovery_evidence_missing", "receipt_mirror_only",
            )),
        )
        or not view.replace or relation(view.view) != (None, None, "wake_outbox")
        or tuple(x.name for x in view.query.targetList or ()) != (
            None, None, None, None, None, None, "status", "timestamp", None, None, None,
            "business_status", "projected_topic_revision", "receipt_mirror_outcome",
            "delivery_gate", "recovery_disposition",
        )
        or relation(rename.relation) != (None, None, "wake_outbox")
        or rename.renameType.name != "OBJECT_COLUMN" or rename.relationType.name != "OBJECT_VIEW"
        or rename.subname != "business_status" or rename.newname != "legacy_receipt_hint"
    ):
        return [f"PostgreSQL Wake v2 typed projection boundary changed: {name}"]

    text, integer, bigint, uuid = ("text",), ("pg_catalog", "int4"), ("pg_catalog", "int8"), ("uuid",)
    table_columns = (
        ("event_id", text), ("runtime_id", text), ("job_id", text), ("event_sequence", bigint),
        ("topic_id", text), ("revision", bigint), ("status", text),
        ("timestamp", ("timestamptz",)), ("lease_token", uuid),
    )
    shapes = (
        (8, "wake_projection_current", (text, text, uuid), False, False, "sql", ()),
        (10, "wake_pilot_current", (text, uuid), True, True, "sql", ()),
        (12, "wake_claim", (text, integer), True, False, "plpgsql", table_columns),
        (13, "wake_pilot_claim", (integer,), False, True, "plpgsql", table_columns),
        (14, "wake_pilot_finish", (text, uuid, text), True, True, "plpgsql", ()),
    )
    for index, function, inputs, replace, definer, language, outputs in shapes:
        node = nodes[index]
        rules = {item.defname: item.arg for item in node.options or ()}
        params = node.parameters or ()
        modes = tuple(x.mode.name for x in params)
        has_as = node.sql_body is None
        expected_options = {"language", "strict", "set"} | ({"security"} if definer else set())
        expected_options |= {"as"} if has_as else set()
        if (
            strings(node.funcname) != (function,) or node.is_procedure or node.replace != replace
            or len(rules) != len(node.options or ()) or set(rules) != expected_options
            or getattr(rules.get("strict"), "boolval", None) is not True
            or (definer and getattr(rules.get("security"), "boolval", None) is not True)
            or getattr(rules.get("language"), "sval", None) != language
            or getattr(rules.get("set"), "name", None) != "search_path"
            or rules["set"].kind.name != "VAR_SET_CURRENT"
            or modes != ("FUNC_PARAM_DEFAULT",) * len(inputs) + ("FUNC_PARAM_TABLE",) * len(outputs)
            or tuple(strings(p.argType.names) for p in params[:len(inputs)]) != inputs
            or tuple((p.name, strings(p.argType.names)) for p in params[len(inputs):]) != outputs
            or any(p.defexpr is not None for p in params)
            or strings(node.returnType.names) != ("pg_catalog", "record" if outputs else "bool")
            or node.returnType.setof != bool(outputs)
        ):
            return [f"PostgreSQL Wake v2 native function authority changed: {name} ({function})"]

    drop = nodes[11]
    if (
        drop.removeType.name != "OBJECT_FUNCTION" or drop.behavior.name != "DROP_RESTRICT"
        or drop.missing_ok or any(item.args_unspecified for item in drop.objects)
        or tuple(map(signature, drop.objects)) != ((("wake_pilot_claim",), ()),)
        or not public_revoke(nodes[9], ((("wake_projection_current",), (text, text, uuid)),))
        or not public_revoke(nodes[15], (
            (("wake_pilot_claim",), (integer,)),
            (("wake_pilot_finish",), (text, uuid, text)),
        ))
    ):
        return [f"PostgreSQL Wake v2 exact legacy drop or PUBLIC revocation changed: {name}"]
    return []


def pg_runtime_ddl_structure_issues(name: str, parsed: object) -> list[str]:
    """Check the full PG Runtime schema AST, including named side effects.

    The normal SQL gate parses source bytes with pinned pglast 8.6; this pure
    helper also permits deterministic mutation tests without a second parser.
    """
    issues: list[str] = []
    if name == POSTGRESQL_RUNTIME_EPOCH:
        # Parse the exact complete fresh-epoch DDL, including the
        # resource scheduler allocation table + index. Do not silently
        # admit additional DROP/GRANT or unmanaged tables.
        observed = tuple(type(statement.stmt).__name__ for statement in parsed)
        expected = (
            "TransactionStmt", "DoStmt",
            "CreateStmt", "CreateStmt", "CreateStmt", "CreateStmt",
            "CreateStmt", "IndexStmt", "CreateStmt", "IndexStmt",
            "CreateStmt", "CreateStmt", "IndexStmt", "CreateStmt", "IndexStmt", "CreateStmt", "TransactionStmt",
        )
        named = [
            (type(statement.stmt).__name__,
             statement.stmt.relation.relname,
             getattr(statement.stmt, "idxname", None))
            for statement in parsed
            if type(statement.stmt).__name__ in ("CreateStmt", "IndexStmt")
        ]
        expected_named = [
            ("CreateStmt", name, None)
            for name in ("jobs", "attempts", "idempotency_keys",
                         "concurrency_reservations", "job_allocations")
        ] + [
            ("IndexStmt", "job_allocations", "idx_job_allocations_active"),
            ("CreateStmt", "workspace_consumer_claims", None),
            ("IndexStmt", "workspace_consumer_claims", "idx_workspace_consumer_claims_held"),
            ("CreateStmt", "job_events", None),
            ("CreateStmt", "job_runtime_release_effects", None),
            ("IndexStmt", "job_runtime_release_effects",
             "idx_runtime_release_effect_request"),
            ("CreateStmt", "artifacts", None),
            ("IndexStmt", "artifacts", "idx_artifacts_job"),
            ("CreateStmt", "_stage_control", None),
        ]
        if (
            observed != expected
            or named != expected_named
            or parsed[0].stmt.kind != 0
            or parsed[-1].stmt.kind != 2
        ):
            issues.append(
                f"PostgreSQL fresh-epoch DDL statement structure changed: {name}"
            )
    elif name == POSTGRESQL_RUNTIME_ARTIFACT_INDEX:
        # Pure server SQL: native AST, no psql meta-command parser.
        observed = tuple(type(statement.stmt).__name__ for statement in parsed)
        if observed != ("DoStmt", "IndexStmt", "DoStmt", "DoStmt"):
            issues.append(f"PostgreSQL Runtime Artifact online index structure changed: {name}")
        else:
            index = parsed[1].stmt
            if (
                index.relation.relname != "artifacts"
                or index.idxname != "idx_artifacts_job"
                or not index.concurrent or not index.if_not_exists
                or index.unique or index.whereClause is not None
                or index.accessMethod != "btree"
                or index.indexIncludingParams
                or len(index.indexParams) != 1
                or index.indexParams[0].name != "job_id"
                or index.indexParams[0].expr is not None
                or index.indexParams[0].opclass
                or index.indexParams[0].collation
            ):
                issues.append(f"PostgreSQL Runtime Artifact online index shape changed: {name}")
    elif name == POSTGRESQL_RUNTIME_ACTIVITY_GENERATION:
        # Versioned PG migration: classify real operations, not source spellings.
        # The native generation tests own trigger behavior and transaction races.
        nodes = [statement.stmt for statement in parsed]
        kinds = tuple(type(node).__name__ for node in nodes)
        expected = (
            "TransactionStmt", "DoStmt", "SelectStmt", "LockStmt", "DoStmt", "CreateStmt",
            "InsertStmt", "IndexStmt", "CreateFunctionStmt", "CreateTrigStmt",
            "CreateTrigStmt", "CreateFunctionStmt", "CreateTrigStmt",
            "CreateFunctionStmt", "CreateTrigStmt", "DoStmt", "TransactionStmt",
        )
        if kinds != expected:
            return [f"PostgreSQL Workspace activity migration operation shape changed: {name}"]
        triggers = {(node.relation.relname, node.trigname, tuple(n.sval for n in node.funcname))
                    for node in nodes if type(node).__name__ == "CreateTrigStmt"}
        lock = next(node for node in nodes if type(node).__name__ == "LockStmt")
        index = next(node for node in nodes if type(node).__name__ == "IndexStmt")
        if (nodes[0].kind != 0 or nodes[-1].kind != 2
                or [rel.relname for rel in lock.relations] != ["jobs"]
                or any(node.relation.relname != "workspace_job_activity" for node in nodes
                       if type(node).__name__ in {"CreateStmt", "InsertStmt", "IndexStmt"})
                or index.idxname != "idx_workspace_job_activity_expiry"
                or triggers != {
                    ("workspace_job_activity", "runtime_workspace_activity_monotone", ("runtime_workspace_activity_monotone",)),
                    ("workspace_job_activity", "runtime_workspace_activity_no_truncate", ("runtime_workspace_activity_monotone",)),
                    ("jobs", "runtime_workspace_job_activity_insert", ("runtime_workspace_job_activity_insert",)),
                    ("jobs", "runtime_job_birth_immutable", ("runtime_job_birth_immutable",)),
                }):
            issues.append(f"PostgreSQL Workspace activity migration owner or transaction changed: {name}")
    elif name == POSTGRESQL_RUNTIME_CLAIMS:
        # The additive migration is operator-scoped to exactly the Runtime PG
        # owner schema. One guarded DO, one new table, one partial held-claim
        # index: no DROP/GRANT/COPY, no unmanaged schema or second registry.
        observed = tuple(type(statement.stmt).__name__ for statement in parsed)
        named = [
            (type(statement.stmt).__name__, statement.stmt.relation.relname,
             getattr(statement.stmt, "idxname", None))
            for statement in parsed
            if type(statement.stmt).__name__ in ("CreateStmt", "IndexStmt")
        ]
        if (
            observed != ("TransactionStmt", "DoStmt", "CreateStmt",
                         "IndexStmt", "TransactionStmt")
            or named != [
                ("CreateStmt", "workspace_consumer_claims", None),
                ("IndexStmt", "workspace_consumer_claims", "idx_workspace_consumer_claims_held"),
            ]
            or parsed[0].stmt.kind != 0
            or parsed[-1].stmt.kind != 2
        ):
            issues.append(
                f"PostgreSQL Runtime Claim additive DDL statement structure changed: {name}"
            )
    elif name == POSTGRESQL_RUNTIME_WAKE_V2:
        issues.extend(_pg_wake_v2_structure_issues(name, parsed))
    elif name in (POSTGRESQL_RUNTIME_WAKE, POSTGRESQL_RUNTIME_WAKE_PILOT):
        # PostgreSQL represents both GRANT and REVOKE with GrantStmt. Only
        # revoking PUBLIC access to the functions just created is intended.
        nodes = [row.stmt for row in parsed]
        pilot = name == POSTGRESQL_RUNTIME_WAKE_PILOT
        functions = (
            ("wake_pilot_claim", "wake_pilot_current", "wake_pilot_finish", "wake_pilot_register")
            if pilot else
            ("wake_immutable", "wake_observe", "wake_bind", "wake_claim",
             "wake_accept", "wake_pause", "wake_settle")
        )
        body = (
            ("CreateFunctionStmt",) * 3 + ("GrantStmt", "CreateFunctionStmt", "GrantStmt")
            if pilot else
            ("CreateStmt", "CreateStmt", "IndexStmt", "CreateStmt", "CreateStmt",
             "CreateFunctionStmt", "CreateTrigStmt", "CreateTrigStmt",
             "CreateFunctionStmt", "CreateFunctionStmt", "ViewStmt")
            + ("CreateFunctionStmt",) * 4 + ("GrantStmt",)
        )
        expected = ("TransactionStmt", "DoStmt", *body, "TransactionStmt")
        if tuple(type(node).__name__ for node in nodes) != expected:
            return [f"PostgreSQL Runtime wake operation shape changed: {name}"]
        created = [node for node in nodes if type(node).__name__ == "CreateFunctionStmt"]
        revokes = [node for node in nodes if type(node).__name__ == "GrantStmt"]
        names = [(fn,) for fn in functions]
        if (
            nodes[0].kind != 0 or nodes[-1].kind != 2
            or any(fn.replace or fn.is_procedure for fn in created)
            or [tuple(n.sval for n in fn.funcname) for fn in created] != names
            or any(r.is_grant or r.objtype.name != "OBJECT_FUNCTION" or r.grant_option
                   or r.targtype.name != "ACL_TARGET_OBJECT"
                   or [g.roletype.name for g in r.grantees] != ["ROLESPEC_PUBLIC"]
                   or (r.privileges and [p.priv_name for p in r.privileges] != ["execute"])
                   for r in revokes)
            or [tuple(n.sval for n in obj.objname) for r in revokes for obj in r.objects] != names
        ):
            issues.append(f"PostgreSQL Runtime wake function or transaction changed: {name}")
        if not pilot and (
            [(n.relation.schemaname, n.relation.relname) for n in nodes if hasattr(n, "relation")]
            != [(None, rel) for rel in ("wake_topics", "wake_watch", "wake_watch",
                                       "wake_delivery", "wake_receipts", "wake_watch", "wake_receipts")]
            or nodes[12].view.schemaname or nodes[12].view.relname != "wake_outbox"
            or nodes[12].replace
        ):
            issues.append(f"PostgreSQL Runtime wake relation changed: {name}")
    elif name == POSTGRESQL_RUNTIME_RESOURCE_SCHEDULER:
        # Resource allocation schema is a schema-owner migration,
        # never a GRANT/DROP or unscoped public-table side effect.
        # Keep a full-file AST gate instead of blanket extension approval.
        observed = tuple(type(statement.stmt).__name__ for statement in parsed)
        if (
            observed != (
                "TransactionStmt", "DoStmt", "CreateStmt",
                "IndexStmt", "TransactionStmt",
            )
            or parsed[0].stmt.kind != 0
            or parsed[-1].stmt.kind != 2
            or parsed[2].stmt.relation.relname != "job_allocations"
            or parsed[3].stmt.idxname != "idx_job_allocations_active"
            or parsed[3].stmt.relation.relname != "job_allocations"
        ):
            issues.append(
                f"PostgreSQL resource scheduler DDL structure changed: {name}"
            )
    return issues


def supported_postgres_client_version(version: str) -> bool:
    """Accept same-major PostgreSQL minor maintenance releases at/above baseline.

    The native SQL AST parser independently verifies every tracked PostgreSQL
    source. A patch update to the PostgreSQL 18 client is not a dialect migration;
    an older minor, new major, malformed version, or missing CLI remains UNKNOWN.
    """
    observed = re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version)
    if observed is None:
        return False
    baseline_major, baseline_minor = map(int, EXPECTED["postgresql"].split("."))
    major, minor = map(int, observed.groups())
    return major == baseline_major and minor >= baseline_minor


def check(root: Path, *, sqlite_executable: str = "sqlite3") -> tuple[list[str], list[str]]:
    issues: list[str] = []
    facts: list[str] = []
    issues.extend(host_postgres_only_sources(root))
    if not issues:
        facts.append("Host PostgreSQL-only active source authority PASS")
    files = tracked_sql(root)
    legacy_sources = tracked_owner_sqlite_calls(root)
    issues.extend(sqlite_debt_issues(legacy_sources))
    issues.extend(tracked_unsafe_sqlite_file_uris(root, legacy_sources))
    facts.append(
        f"multi-owner SQLite direct API callsites={sum(legacy_sources.values())}, "
        f"source paths={len(legacy_sources)}; "
        "PostgreSQL durable-owner migration standing=NOT_CUT_OVER"
    )
    grouped: dict[str, list[str]] = {"sqlite": [], "osquery": [], "postgresql": []}
    for path in files:
        dialect = classify(path)
        if dialect is None:
            issues.append(f"unmapped tracked SQL dialect: {path}")
        else:
            grouped[dialect].append(path)
    facts.append(f"tracked .sql files={len(files)}; mapped={sum(map(len,grouped.values()))}; dialects=" +
                 ", ".join(f"{key}:{len(rows)}" for key, rows in grouped.items()))
    if not all(grouped.values()):
        issues.append("one or more expected SQL dialect groups absent; mapping changed")
    # In-memory SQLite only: NEVER point at the live Registry.
    try:
        sqlite = run_bounded([sqlite_executable, "--version"], cwd=root)
        version = sqlite.stdout.split()[0] if sqlite.returncode == 0 and sqlite.stdout else "UNAVAILABLE"
        if version != EXPECTED["sqlite"]:
            issues.append(f"SQLite CLI {version} != latest {EXPECTED['sqlite']}")
        migrations = [p for p in grouped["sqlite"] if p.startswith(SQLITE_MIGRATION)]
        storage = [p for p in grouped["sqlite"] if p.startswith(SQLITE_STORAGE)]
        if len(migrations) != 6 or len(storage) != 4:
            issues.append(f"SQLite migration/storage map changed: {len(migrations)}+{len(storage)}")
        else:
            sql = "PRAGMA foreign_keys=ON;\n" + "\n".join(
                (root / name).read_text(encoding="utf-8") for name in sorted(migrations) + sorted(storage)
            ) + "\nPRAGMA integrity_check;\nSELECT COUNT(*) FROM sqlite_schema WHERE type='table';\n"
            result = run_bounded([sqlite_executable, "-batch", "-bail", ":memory:"], cwd=root, stdin=sql)
            if result.returncode != 0 or result.stdout.splitlines()[:1] != ["ok"]:
                issues.append("SQLite latest in-memory DDL/integrity failure: " +
                              (result.stderr or result.stdout)[-250:])
            else:
                facts.append(f"SQLite {version}: 6 migrations + 4 storage DDL in-memory and integrity_check PASS")
    except (OSError, subprocess.SubprocessError, IndexError) as exc:
        issues.append(f"SQLite native SQL evidence unavailable: {type(exc).__name__}")
    # osquery SELECT providers: query against current host, never mutate.
    try:
        p = run_bounded(["osqueryi", "--version"], cwd=root)
        observed = re.search(r"([0-9]+\.[0-9]+\.[0-9]+)", p.stdout + p.stderr)
        current = observed.group(1) if p.returncode == 0 and observed else "UNAVAILABLE"
        if current != EXPECTED["osquery"]:
            issues.append(f"osqueryi {current} != latest {EXPECTED['osquery']}")
        passed = 0
        for name in grouped["osquery"]:
            query = (root / name).read_text(encoding="utf-8")
            if not re.match(r"^\s*SELECT\b", query, re.IGNORECASE):
                issues.append(f"osqueryi query is not bounded read-only SELECT: {name}")
                continue
            seconds = OSQUERY_TIMEOUT_SECONDS.get(Path(name).name, OSQUERY_DEFAULT_TIMEOUT_SECONDS)
            print(f"osquery native query: {name} (budget={seconds}s)", flush=True)
            try:
                result = run_bounded(
                    ["osqueryi", "--json", query],
                    cwd=root,
                    timeout=seconds,
                )
            except subprocess.TimeoutExpired:
                issues.append(f"osqueryi timed out after {seconds}s: {name}")
                continue
            if result.returncode != 0:
                issues.append(f"osqueryi execution failed: {name}: {result.stderr[-180:]}")
                continue
            try:
                rows = json.loads(result.stdout)
                if not isinstance(rows, list):
                    raise TypeError("not a JSON result list")
            except (json.JSONDecodeError, TypeError):
                issues.append(f"osqueryi non-JSON result: {name}")
                continue
            passed += 1
            print(f"osquery native query passed: {name}; rows={len(rows)}", flush=True)
        if passed == len(grouped["osquery"]):
            facts.append(f"osquery {current}: all {passed} native read-only query executions PASS")
        else:
            facts.append(f"osquery {current}: {passed}/{len(grouped['osquery'])} native query executions PASS")
    except (OSError, subprocess.SubprocessError) as exc:
        issues.append(f"osquery native SQL evidence unavailable: {type(exc).__name__}")
    # Parsing a schema-dependent projection without executing against live DB.
    try:
        p = run_bounded(["psql", "--version"], cwd=root)
        observed = re.search(r"([0-9]+\.[0-9]+)", p.stdout + p.stderr)
        current = observed.group(1) if p.returncode == 0 and observed else "UNAVAILABLE"
        if not supported_postgres_client_version(current):
            issues.append(
                f"psql {current} is outside supported PostgreSQL "
                f"{EXPECTED['postgresql']}+ maintenance versions of the same major"
            )
        from pglast import parse_sql  # Explicit CLI dependency: uv --with pglast==8.6
        if importlib.metadata.version("pglast") != EXPECTED["pglast"]:
            issues.append("PostgreSQL AST parser version is not pinned to exact 8.6")
        for name in grouped["postgresql"]:
            parsed = parse_sql((root / name).read_text(encoding="utf-8"))
            if name in POSTGRESQL_RUNTIME_DDL:
                issues.extend(pg_runtime_ddl_structure_issues(name, parsed))
            elif name == POSTGRESQL_ELE_STUDY_SCHEMA:
                # This PG-only Catalog read model is a schema, four
                # source/section/head/reference tables, two native indexes,
                # and one read view. No DROP, GRANT or cross-Owner schema
                # mutation belongs in this source.
                observed = tuple(type(statement.stmt).__name__ for statement in parsed)
                if observed != (
                    "CreateSchemaStmt", "CreateStmt", "CreateStmt", "CreateStmt",
                    "CreateStmt", "IndexStmt", "IndexStmt", "ViewStmt",
                ):
                    issues.append(f"ELE PostgreSQL schema structure changed: {name}")
            elif len(parsed) != 1:
                issues.append(f"PostgreSQL statement count changed unexpectedly: {name}")
        facts.append(f"PostgreSQL {current}: {len(grouped['postgresql'])} SQL source AST parsed with pglast")
    except (ImportError, OSError, subprocess.SubprocessError, ValueError) as exc:
        issues.append(f"PostgreSQL source parse evidence unavailable: {type(exc).__name__}: {str(exc)[:120]}")
    return issues, facts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--sqlite-executable", default="sqlite3",
                        help="Native SQLite executable selected by the caller")
    args = parser.parse_args()
    try:
        issues, facts = check(ROOT, sqlite_executable=args.sqlite_executable)
    except (ValueError, SyntaxError) as exc:
        print(f"SQL dialect acceptance: NONCOMPLIANT ({exc})")
        return 2
    for fact in facts:
        print(fact)
    for issue in issues:
        print("NONCOMPLIANT " + issue)
    print(f"SQL dialect acceptance: {'PASS' if not issues else 'NONCOMPLIANT'} ({len(issues)} issues)")
    return 0 if args.audit or not issues else 1


if __name__ == "__main__":
    sys.exit(main())
