"""Deliberate counterexamples to the SQL source/dialect gate."""
import ast
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tools.repo.check_sql_dialects import (
    OSQUERY_DEFAULT_TIMEOUT_SECONDS,
    OSQUERY_TIMEOUT_SECONDS,
    POSTGRESQL_RUNTIME_EPOCH,
    POSTGRESQL_RUNTIME_ACTIVITY_GENERATION,
    POSTGRESQL_RUNTIME_ARTIFACT_INDEX,
    POSTGRESQL_RUNTIME_CLAIMS,
    POSTGRESQL_RUNTIME_RESOURCE_SCHEDULER,
    ROOT,
    SQLITE_LEGACY_SOURCE_CALLS,
    classify,
    host_postgres_only_sources,
    pg_runtime_ddl_structure_issues,
    sqlite_debt_issues,
    sqlite_direct_calls,
    tracked_owner_sqlite_calls,
    tracked_sql,
    tracked_unsafe_sqlite_file_uris,
    unsafe_sqlite_file_uri_interpolations,
)


def _sqlite_transaction_only_lines(text: str) -> list[int]:
    """Find direct sqlite3.connect used as a context: transactions != close."""
    root = ast.parse(text)
    return [
        node.lineno
        for node in ast.walk(root)
        if isinstance(node, (ast.With, ast.AsyncWith))
        for item in node.items
        if isinstance(item.context_expr, ast.Call)
        and isinstance(item.context_expr.func, ast.Attribute)
        and isinstance(item.context_expr.func.value, ast.Name)
        and item.context_expr.func.value.id == "sqlite3"
        and item.context_expr.func.attr == "connect"
    ]


class SQLDialectBoundaryTests(unittest.TestCase):
    def test_direct_sqlite_transaction_context_requires_native_close(self):
        """Owner test code may not mistake transaction commit for fd lifecycle."""
        tracked = subprocess.check_output(
            ["git", "ls-files", "-z", "--", "*.py"], cwd=ROOT
        ).decode("utf-8").split("\0")
        offenders = []
        for filename in tracked:
            # Harness independently owns this exact gate in its native tests.
            if not filename or filename.startswith("services/harness/"):
                continue
            content = (ROOT / filename).read_text(encoding="utf-8")
            if "sqlite3.connect" not in content:
                continue
            for line in _sqlite_transaction_only_lines(content):
                offenders.append(f"{filename}:{line}")
        self.assertFalse(offenders, "SQLite contexts do not close handles: " + ", ".join(offenders))

    def test_direct_sqlite_context_guard_is_nonvacuous(self):
        self.assertEqual(
            _sqlite_transaction_only_lines("with sqlite3.connect('x') as db:\n    pass\n"), [1]
        )
        self.assertEqual(
            _sqlite_transaction_only_lines(
                "with closing(sqlite3.connect('x')) as db, db:\n    pass\n"
            ), []
        )

    def test_checkout_sqlite_debt_matches_policy_and_retired_consumers(self):
        observed = tracked_owner_sqlite_calls(ROOT)
        self.assertEqual(observed, SQLITE_LEGACY_SOURCE_CALLS)
        self.assertFalse(sqlite_debt_issues(observed))
        self.assertEqual(tracked_unsafe_sqlite_file_uris(ROOT, observed), [])

        # Product retirement is a negative obligation, not a minimum debt count.
        ledger = "capabilities/media/src/ordivon_studio/research/trial_ledger.py"
        importer = "capabilities/media/scripts/migrate-r6-trials.py"
        self.assertTrue((ROOT / ledger).is_file())
        self.assertFalse((ROOT / importer).exists())
        for path in (
            ledger, importer,
            "domains/finance/src/ordivon_capital/accounting/postgres_ledger.py",
            "domains/finance/src/ordivon_capital/accounting/sqlite_ledger.py",
            "services/gateway/src/ordivon_gateway/external_worker.py",
        ):
            with self.subTest(path=path):
                self.assertNotIn(path, observed)

    def test_raw_sqlite_file_uri_interpolation_is_rejected_before_pg_cutover(self):
        self.assertEqual(
            unsafe_sqlite_file_uri_interpolations(
                "services/harness/reader.py",
                'sqlite3.connect(f"file:{path}?mode=ro", uri=True)\n',
            ),
            [1],
        )
        self.assertEqual(
            unsafe_sqlite_file_uri_interpolations(
                "services/harness/reader.py",
                'sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)\n',
            ),
            [1],
        )
        self.assertEqual(
            unsafe_sqlite_file_uri_interpolations(
                "services/harness/reader.py",
                'sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)\n',
            ),
            [],
        )
        self.assertEqual(
            unsafe_sqlite_file_uri_interpolations(
                "services/harness/reader.py",
                '# f"file:{path}?mode=ro"\n',
            ),
            [],
        )

    def test_tracked_sqlite_debt_can_grow_drift_and_retire(self):
        cases = {
            "apps/demo/store.py": "import sqlite3\nsqlite3.connect('fixture')\n",
            "services/demo/store.rs": "use rusqlite::Connection;\n",
            "capabilities/demo/store.ts": 'import { DatabaseSync } from "node:sqlite";\n',
            "capabilities/demo/component.tsx": 'import "node:sqlite";\n',
            "capabilities/demo/store.js": 'require("node:sqlite");\n',
            "capabilities/demo/store.mjs": 'import("node:sqlite");\n',
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            for path, source in cases.items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source, encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            declared = dict.fromkeys(cases, 1)
            observed = tracked_owner_sqlite_calls(root)
            self.assertEqual(observed, declared)
            self.assertEqual(sqlite_debt_issues(observed, declared), [])
            findings = sqlite_debt_issues(observed, {})
            self.assertEqual(len(findings), len(cases))
            for path in cases:
                with self.subTest(path=path):
                    self.assertEqual(sum(path in issue for issue in findings), 1)

            python_path = "apps/demo/store.py"
            (root / python_path).write_text(cases[python_path] * 2, encoding="utf-8")
            grown = tracked_owner_sqlite_calls(root)
            self.assertEqual(grown, declared | {python_path: 2})
            self.assertEqual(len(sqlite_debt_issues(grown, declared)), 1)
            # The CLI omits expected; check that default even when actual debt is zero.
            drift = SQLITE_LEGACY_SOURCE_CALLS | {
                python_path: SQLITE_LEGACY_SOURCE_CALLS.get(python_path, 0) + 1
            }
            default_findings = sqlite_debt_issues(drift)
            self.assertEqual(len(default_findings), 1)
            self.assertIn(python_path, default_findings[0])

            for path in cases:
                (root / path).write_text("", encoding="utf-8")
            retired = tracked_owner_sqlite_calls(root)
            self.assertEqual(retired, {})
            self.assertEqual(len(sqlite_debt_issues(retired, declared)), len(cases))
            self.assertEqual(sqlite_debt_issues(retired, {}), [])

    def test_ts_node_sqlite_lexical_import_nonvacuity_and_type_only_exclusion(self):
        src = 'import { DatabaseSync } from "node:sqlite";\n'
        self.assertEqual(sqlite_direct_calls("apps/web/src/store.ts", src), 1)
        self.assertEqual(
            sqlite_direct_calls("apps/web/src/stub.ts", 'import type { DatabaseSync } from "node:sqlite";\n'),
            0,
        )
        self.assertEqual(
            sqlite_direct_calls("apps/web/src/nope.ts", '// import { DatabaseSync } from "node:sqlite";\n'),
            0,
        )
        self.assertEqual(
            sqlite_direct_calls("apps/web/src/import.mjs", 'const mod = require("node:sqlite");\n'),
            1,
        )
        self.assertEqual(
            sqlite_direct_calls("apps/web/src/pg.ts", 'import { Client } from "pg";\n'),
            0,
        )

    def test_core_sqlite_writer_detection_does_not_classify_pg(self):
        self.assertEqual(
            sqlite_direct_calls("services/harness/store.py", "sqlite3.connect(path)"),
            1,
        )
        self.assertEqual(
            sqlite_direct_calls("services/runtime/storage.rs", "rusqlite::Connection"),
            1,
        )
        self.assertEqual(
            sqlite_direct_calls("services/harness/pg.py", "psycopg.connect(dsn)"),
            0,
        )

    def test_py_sqlite_alias_and_direct_import_cannot_bypass_source_fence(self):
        self.assertEqual(
            sqlite_direct_calls(
                "services/runtime/alias.py",
                "import sqlite3 as sql\nsql.connect('/tmp/ledger.db')\n",
            ),
            1,
        )
        self.assertEqual(
            sqlite_direct_calls(
                "services/harness/alias.py",
                "from sqlite3 import connect as open_db\nopen_db('ledger.db')\n",
            ),
            1,
        )

    def test_python_sqlite_comments_do_not_create_false_backend_calls(self):
        self.assertEqual(
            sqlite_direct_calls(
                "services/harness/no_db.py",
                "# sqlite3.connect('/ignored')\nimport psycopg\npsycopg.connect(dsn)\n",
            ),
            0,
        )

    def test_core_sqlite_source_symlink_replacement_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            target = repo / "services/runtime/rogue.py"
            target.parent.mkdir(parents=True)
            target.write_text("import sqlite3\nsqlite3.connect('fake')\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            outside = root / "outside.py"
            outside.write_text("import sqlite3\nsqlite3.connect('other')\n", encoding="utf-8")
            target.unlink()
            target.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "symlink"):
                tracked_owner_sqlite_calls(repo)

    def test_known_sql_are_classified(self):
        self.assertEqual(classify("services/runtime/crates/ordivon-runtime-core/migrations/runtime/0001_runtime.sql"), "sqlite")
        self.assertEqual(classify("services/runtime/crates/ordivon-runtime-core/src/runtime/attempt_supervisor_owner_storage.sql"), "sqlite")
        self.assertEqual(classify("platform/workstation/inventory/queries/uptime.sql"), "osquery")
        self.assertEqual(classify("studies/experimental-episodes/episode-store/sql/runtime_r5c_export.sql"), "postgresql")
        self.assertEqual(classify("services/runtime/crates/ordivon-runtime-core/sql/pg_fresh_epoch.sql"), "postgresql")
        self.assertEqual(classify(POSTGRESQL_RUNTIME_ARTIFACT_INDEX), "postgresql")
        self.assertEqual(classify("services/runtime/crates/ordivon-runtime-core/sql/pg_workspace_claim_r1.sql"), "postgresql")
        self.assertEqual(classify("services/runtime/sql/pg_resource_scheduler_v1.sql"), "postgresql")
        self.assertEqual(classify("services/runtime/sql/pg_wake_v1.sql"), "postgresql")
        self.assertEqual(classify("services/runtime/sql/pg_wake_pilot_v1.sql"), "postgresql")
        self.assertIsNone(classify("services/runtime/sql/pg_wake_unreviewed.sql"))
        self.assertEqual(classify("catalogs/capabilities/ele/schema.sql"), "postgresql")

    @staticmethod
    def _pg_ast_statement(kind: str, relation: str | None = None,
                          index: str | None = None,
                          transaction_kind: int | None = None):
        """Small typed AST doubles: native pglast parse remains in the SQL gate."""
        stmt = type(kind, (), {})()
        if relation is not None:
            stmt.relation = SimpleNamespace(relname=relation)
        if index is not None:
            stmt.idxname = index
        if transaction_kind is not None:
            stmt.kind = transaction_kind
        return SimpleNamespace(stmt=stmt)

    def test_pg_runtime_epoch_full_ast_rejects_semantic_mutations(self):
        row = self._pg_ast_statement
        epoch = [
            row("TransactionStmt", transaction_kind=0),
            row("DoStmt"),
            *[row("CreateStmt", name) for name in
              ("jobs", "attempts", "idempotency_keys",
               "concurrency_reservations", "job_allocations")],
            row("IndexStmt", "job_allocations", "idx_job_allocations_active"),
            row("CreateStmt", "workspace_consumer_claims"),
            row("IndexStmt", "workspace_consumer_claims", "idx_workspace_consumer_claims_held"),
            row("CreateStmt", "job_events"),
            row("CreateStmt", "job_runtime_release_effects"),
            row("IndexStmt", "job_runtime_release_effects",
                "idx_runtime_release_effect_request"),
            row("CreateStmt", "artifacts"),
            row("IndexStmt", "artifacts", "idx_artifacts_job"),
            row("CreateStmt", "_stage_control"),
            row("TransactionStmt", transaction_kind=2),
        ]
        self.assertEqual(pg_runtime_ddl_structure_issues(
            POSTGRESQL_RUNTIME_EPOCH, epoch), [])
        from copy import deepcopy
        for mutant in ("bad_table", "drop", "begin", "commit", "empty", "extra"):
            statements = deepcopy(epoch)
            if mutant == "bad_table":
                statements[2].stmt.relation.relname = "unapproved_table"
            elif mutant == "drop":
                statements[3] = row("DropStmt")
            elif mutant == "begin":
                statements[0].stmt.kind = 1
            elif mutant == "commit":
                statements[-1].stmt.kind = 1
            elif mutant == "empty":
                statements = []
            elif mutant == "extra":
                statements.insert(-1, row("GrantStmt"))
            with self.subTest(mutant=mutant):
                self.assertTrue(pg_runtime_ddl_structure_issues(
                    POSTGRESQL_RUNTIME_EPOCH, statements))

    def test_pg_activity_generation_actual_ast(self):
        try:
            from pglast import parse_sql
        except ImportError:
            self.skipTest("pinned PostgreSQL parser is exercised by repo:sql:verify")
        name = POSTGRESQL_RUNTIME_ACTIVITY_GENERATION
        self.assertEqual(classify(name), "postgresql")
        parsed = parse_sql((ROOT / name).read_text(encoding="utf-8"))
        self.assertEqual(pg_runtime_ddl_structure_issues(name, parsed), [])
        for case, mutant in {
            "missing commit": parsed[:-1],
            "missing writer validation": parsed[:4] + parsed[5:],
            "missing atomic grant": parsed[:-2] + parsed[-1:],
            "grant before projection": parsed[:4] + parsed[-2:-1] + parsed[4:-2] + parsed[-1:],
            "missing trigger": tuple(x for x in parsed if type(x.stmt).__name__ != "CreateTrigStmt"),
            "unrelated statement": parsed + parse_sql("SELECT 1"),
        }.items():
            with self.subTest(case=case):
                self.assertTrue(pg_runtime_ddl_structure_issues(name, mutant))

    def test_pg_wake_native_ast(self):
        try:
            from pglast import parse_sql
        except ImportError:
            self.skipTest("pinned PostgreSQL parser is exercised by repo:sql:verify")
        for suffix in ("v1", "pilot_v1"):
            path = f"services/runtime/sql/pg_wake_{suffix}.sql"
            sql = (ROOT / path).read_text(encoding="utf-8")
            parsed = parse_sql(sql)
            self.assertEqual(pg_runtime_ddl_structure_issues(path, parsed), [])
            for case, changed in {
                "incomplete": parsed[:-1],
                "rollback": parsed[:-1] + parse_sql("ROLLBACK"),
                "extra": parsed[:-1] + parse_sql("SELECT 1") + parsed[-1:],
                "grant": parse_sql(sql.replace("REVOKE ", "GRANT ").replace(" FROM PUBLIC", " TO PUBLIC")),
                "wrong grantee": parse_sql(sql.replace("FROM PUBLIC", "FROM CURRENT_USER")),
                "schema wide": parsed[:-2] + parse_sql(
                    "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC"
                ) + parsed[-1:],
                "different function": parse_sql(sql.replace("wake_claim(", "another(")
                                                 if suffix == "v1" else sql.replace("wake_pilot_claim(", "another(")),
                "replace": parse_sql(sql.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)),
            }.items():
                with self.subTest(path=path, case=case):
                    self.assertTrue(pg_runtime_ddl_structure_issues(path, changed))

    def test_pg_wake_v2_native_migration_authority(self):
        try:
            from pglast import parse_sql
        except ImportError:
            self.skipTest("pinned PostgreSQL parser is exercised by repo:sql:verify")
        path = "services/runtime/sql/pg_wake_v2.sql"
        sql = (ROOT / path).read_text(encoding="utf-8")
        self.assertEqual(classify(path), "postgresql")
        self.assertIsNone(classify("services/runtime/sql/pg_wake_v3.sql"))
        self.assertEqual(pg_runtime_ddl_structure_issues(path, parse_sql(sql)), [])
        for label, mutant in {
            "missing transaction": sql.rsplit("COMMIT;", 1)[0],
            "remove other function": sql.replace("DROP FUNCTION wake_pilot_claim();", "DROP FUNCTION wake_pilot_current(text,uuid);"),
            "cascade legacy drop": sql.replace("DROP FUNCTION wake_pilot_claim();", "DROP FUNCTION wake_pilot_claim() CASCADE;"),
            "revive v1 default argument": sql.replace("wake_pilot_claim(p_version integer)", "wake_pilot_claim(p_version integer DEFAULT 2)"),
            "scope via caller search_path": sql.replace("SECURITY DEFINER STRICT SET search_path FROM CURRENT", "SECURITY DEFINER STRICT SET search_path TO public"),
            "public widening": sql.replace("REVOKE ALL ON FUNCTION", "GRANT EXECUTE ON FUNCTION").replace(" FROM PUBLIC", " TO PUBLIC"),
            "restore a default retry for unknown legacy lease": sql.replace("DEFAULT 'legacy_unknown'", "DEFAULT 'not_started'"),
            "change fence write relation": sql.replace("ALTER TABLE wake_delivery ADD", "ALTER TABLE public.wake_delivery ADD"),
            "move typed operator disposition": sql.replace("'delivery_unreconciled',", "'delivery_replayable',", 1),
            "forge authoritative business receipt": sql.replace("TO legacy_receipt_hint", "TO authoritative_receipt"),
            "revoke different overload": sql.replace("FUNCTION wake_pilot_claim(integer),", "FUNCTION wake_pilot_claim(bigint),"),
        }.items():
            with self.subTest(label=label):
                self.assertNotEqual(mutant, sql)
                self.assertTrue(pg_runtime_ddl_structure_issues(path, parse_sql(mutant)))

    def test_pg_runtime_artifact_index_online_ast_rejects_mutations(self):
        row = self._pg_ast_statement
        online = [row("DoStmt"), row("IndexStmt", "artifacts", "idx_artifacts_job"),
                  row("DoStmt"), row("DoStmt")]
        index = online[1].stmt
        index.concurrent = True
        index.if_not_exists = True
        index.unique = False
        index.whereClause = None
        index.accessMethod = "btree"
        index.indexIncludingParams = None
        index.indexParams = [SimpleNamespace(name="job_id", expr=None, opclass=None, collation=None)]
        self.assertEqual(pg_runtime_ddl_structure_issues(POSTGRESQL_RUNTIME_ARTIFACT_INDEX, online), [])
        from copy import deepcopy
        for mutant in ("missing_postflight", "blocking", "wrong_column", "wrong_table",
                       "partial", "included", "unique", "extra_drop"):
            rows = deepcopy(online)
            item = rows[1].stmt
            if mutant == "missing_postflight":
                rows.pop(2)
            elif mutant == "blocking":
                item.concurrent = False
            elif mutant == "wrong_column":
                item.indexParams[0].name = "kind"
            elif mutant == "wrong_table":
                item.relation.relname = "jobs"
            elif mutant == "partial":
                item.whereClause = object()
            elif mutant == "included":
                item.indexIncludingParams = [object()]
            elif mutant == "unique":
                item.unique = True
            elif mutant == "extra_drop":
                rows.append(row("DropStmt"))
            with self.subTest(mutant=mutant):
                self.assertTrue(pg_runtime_ddl_structure_issues(POSTGRESQL_RUNTIME_ARTIFACT_INDEX, rows))

    def test_pg_runtime_claim_additive_migration_ast_rejects_mutations(self):
        row = self._pg_ast_statement
        migration = [
            row("TransactionStmt", transaction_kind=0),
            row("DoStmt"),
            row("CreateStmt", "workspace_consumer_claims"),
            row("IndexStmt", "workspace_consumer_claims",
                "idx_workspace_consumer_claims_held"),
            row("TransactionStmt", transaction_kind=2),
        ]
        self.assertEqual(
            pg_runtime_ddl_structure_issues(POSTGRESQL_RUNTIME_CLAIMS, migration), []
        )
        from copy import deepcopy
        for mutant in ("rename_table", "wrong_index", "drop", "extra",
                       "missing_guard", "wrong_commit", "empty"):
            statements = deepcopy(migration)
            if mutant == "rename_table":
                statements[2].stmt.relation.relname = "unowned_claims"
            elif mutant == "wrong_index":
                statements[3].stmt.idxname = "unapproved_index"
            elif mutant == "drop":
                statements[2] = row("DropStmt")
            elif mutant == "extra":
                statements.insert(-1, row("GrantStmt"))
            elif mutant == "missing_guard":
                statements.pop(1)
            elif mutant == "wrong_commit":
                statements[-1].stmt.kind = 1
            elif mutant == "empty":
                statements.clear()
            with self.subTest(mutant=mutant):
                self.assertTrue(pg_runtime_ddl_structure_issues(
                    POSTGRESQL_RUNTIME_CLAIMS, statements))

    def test_pg_resource_scheduler_full_ast_rejects_mutations(self):
        row = self._pg_ast_statement
        scheduler = [
            row("TransactionStmt", transaction_kind=0),
            row("DoStmt"),
            row("CreateStmt", "job_allocations"),
            row("IndexStmt", "job_allocations", "idx_job_allocations_active"),
            row("TransactionStmt", transaction_kind=2),
        ]
        self.assertEqual(pg_runtime_ddl_structure_issues(
            POSTGRESQL_RUNTIME_RESOURCE_SCHEDULER, scheduler), [])
        from copy import deepcopy
        for mutant in ("bad_table", "bad_index", "drop", "commit", "empty"):
            statements = deepcopy(scheduler)
            if mutant == "bad_table":
                statements[2].stmt.relation.relname = "unapproved_table"
            elif mutant == "bad_index":
                statements[3].stmt.idxname = "unapproved_index"
            elif mutant == "drop":
                statements[2] = row("DropStmt")
            elif mutant == "commit":
                statements[-1].stmt.kind = 1
            elif mutant == "empty":
                statements = []
            with self.subTest(mutant=mutant):
                self.assertTrue(pg_runtime_ddl_structure_issues(
                    POSTGRESQL_RUNTIME_RESOURCE_SCHEDULER, statements))

    def test_full_host_package_queries_are_bounded_and_not_downgraded(self):
        self.assertEqual(OSQUERY_TIMEOUT_SECONDS["python_packages.sql"], 120)
        self.assertEqual(OSQUERY_TIMEOUT_SECONDS["npm_packages.sql"], 120)
        self.assertEqual(OSQUERY_DEFAULT_TIMEOUT_SECONDS, 30)
        self.assertLessEqual(max(OSQUERY_TIMEOUT_SECONDS.values()), 120)

    def test_tracked_sql_symlink_cannot_certify_external_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / "external-query"
            outside.write_text("SELECT 1;", encoding="utf-8")
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "query.sql").symlink_to(outside)
            subprocess.run(["git", "-C", str(repo), "add", "query.sql"], check=True)
            with self.assertRaisesRegex(ValueError, "symlink"):
                tracked_sql(repo)

    def test_tracked_sql_rejects_parent_directory_symlink_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            (repo / "queries").mkdir(parents=True)
            (repo / "queries" / "sample.sql").write_text("SELECT 1;", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "queries/sample.sql"], check=True)
            self.assertEqual(tracked_sql(repo), ["queries/sample.sql"])

            (repo / "queries" / "sample.sql").unlink()
            (repo / "queries").rmdir()
            outside = root / "elsewhere"
            outside.mkdir()
            (outside / "sample.sql").write_text("SELECT 2;", encoding="utf-8")
            (repo / "queries").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "external source"):
                tracked_sql(repo)

    def test_git_index_symlink_cannot_be_masked_by_local_regular_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            outside = root / "external.sql"
            outside.write_text("SELECT 1;", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            tracked = repo / "query.sql"
            tracked.symlink_to(outside)
            subprocess.run(["git", "-C", str(repo), "add", "query.sql"], check=True)
            tracked.unlink()
            tracked.write_text("SELECT 1;", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "symlink|index"):
                tracked_sql(repo)

    def test_git_tracked_sql_parent_symlink_inside_checkout_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            (repo / "queries").mkdir(parents=True)
            (repo / "queries" / "sample.sql").write_text("SELECT 1;", encoding="utf-8")
            (repo / "other").mkdir()
            (repo / "other" / "sample.sql").write_text("SELECT 2;", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "queries/sample.sql"], check=True)
            (repo / "queries" / "sample.sql").unlink()
            (repo / "queries").rmdir()
            (repo / "queries").symlink_to(repo / "other", target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "symlink"):
                tracked_sql(repo)

    def test_host_postgres_authority_rejects_new_embedded_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            host = root / "services/host/src/ordivon_host_v2"
            host.mkdir(parents=True)
            (root / "services/host/migrations").mkdir(parents=True)
            (host / "social_store.py").write_text(
                "import psycopg\npsycopg.connect('postgresql://example')\n",
                encoding="utf-8",
            )
            self.assertEqual(host_postgres_only_sources(root), [])
            for source in (
                "import sqlite3 as pg\n",
                "__import__('sqlite3')\n",
                "from importlib import import_module\nimport_module('aiosqlite')\n",
                "from sqlite3 import connect\n",
                "import aiosqlite\n",
                "dsn = 'sqlite:///tmp/host.db'\n",
                "from sqlalchemy.dialects import sqlite\n",
            ):
                (host / "rogue.py").write_text(source, encoding="utf-8")
                with self.subTest(source=source):
                    issues = host_postgres_only_sources(root)
                    self.assertEqual(len(issues), 1, issues)
                    self.assertIn("rogue.py", issues[0])

    def test_host_postgres_authority_rejects_vacuous_empty_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "services/host/src").mkdir(parents=True)
            (root / "services/host/migrations").mkdir(parents=True)
            self.assertTrue(host_postgres_only_sources(root))

    def test_host_postgres_authority_rejects_symlinked_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            host = root / "services/host/src/ordivon_host_v2"
            host.mkdir(parents=True)
            outside = root / "external.py"
            outside.write_text("import sqlite3\n", encoding="utf-8")
            (host / "rogue.py").symlink_to(outside)
            self.assertTrue(
                any("rogue.py" in issue for issue in host_postgres_only_sources(root))
            )

    def test_unknown_sql_is_not_certified(self):
        for name in ("domains/game/later.sql", "services/runtime/crates/ordivon-runtime-core/src/runtime/bad.sql"):
            with self.subTest(name=name):
                self.assertIsNone(classify(name))


    def test_pg_minor_maintenance_versions_without_major_downgrade(self):
        """A supported minor update is not a new SQL dialect authority."""
        from tools.repo.check_sql_dialects import supported_postgres_client_version

        for version, supported in (
            ("18.5", False),
            ("18.6", True),
            ("18.7", True),
            ("18.99", True),
            ("19.0", False),
            ("17.12", False),
            ("UNAVAILABLE", False),
            ("18.7.1", False),
            ("18.7oops", False),
            ("18.07", False),
            ("18.-1", False),
            ("", False),
        ):
            with self.subTest(version=version):
                self.assertIs(supported_postgres_client_version(version), supported)


if __name__ == "__main__":
    unittest.main()
