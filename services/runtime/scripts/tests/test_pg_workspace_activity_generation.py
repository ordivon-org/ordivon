"""Persistent activity witness against the existing disposable PG schema."""
from pathlib import Path
import os
import unittest
import uuid


@unittest.skipUnless(os.environ.get("ORDIVON_PG_RECLAIM_TEST_DSN"),
                     "requires explicit disposable socket-only PostgreSQL fixture")
class NativeWorkspaceActivityGenerationTests(unittest.TestCase):
    def test_migration_atomically_binds_existing_writer(self):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict
        dsn = os.environ["ORDIVON_PG_RECLAIM_TEST_DSN"]
        self.assertTrue(Path(conninfo_to_dict(dsn)["host"]).is_absolute())
        schema = "test_activity_" + uuid.uuid4().hex
        role = "activity_writer_" + uuid.uuid4().hex
        ddl = Path(__file__).resolve().parents[2] / "crates/ordivon-runtime-core/sql"
        migration = (ddl / "pg_workspace_activity_generation_r1.sql").read_text()
        with psycopg.connect(dsn, autocommit=True) as db:
            self.assertEqual(db.info.dbname, "ordivon_reclaim_test")
            self.assertEqual(db.execute("SHOW listen_addresses").fetchone()[0], "")
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            db.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
            try:
                db.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                db.execute((ddl / "pg_fresh_epoch.sql").read_text())
                db.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role)))
                def reject_migration():
                    try:
                        with self.assertRaises(psycopg.Error):
                            db.execute(migration)
                    finally:
                        db.execute("ROLLBACK")
                    self.assertIsNone(db.execute(
                        "SELECT to_regclass('workspace_job_activity')").fetchone()[0])
                    self.assertEqual(db.execute(
                        "SELECT count(*) FROM pg_trigger WHERE tgrelid='jobs'::regclass "
                        "AND NOT tgisinternal").fetchone()[0], 0)
                # A missing role must not publish half-installed DDL.
                db.execute("SELECT set_config('ordivon.activity_writer_role','',false)")
                reject_migration()
                db.execute("SELECT set_config('ordivon.activity_writer_role',%s,false)", (role,))
                reject_migration()  # real role, but not already a jobs writer
                db.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE ON jobs TO {}").format(
                    sql.Identifier(role)))
                db.execute(migration)
                self.assertEqual(db.execute(
                    "SELECT has_table_privilege(%s,'workspace_job_activity','SELECT'),"
                    "has_table_privilege(%s,'workspace_job_activity','INSERT'),"
                    "has_table_privilege(%s,'workspace_job_activity','UPDATE'),"
                    "has_table_privilege(%s,'workspace_job_activity','DELETE'),"
                    "has_table_privilege(%s,'workspace_job_activity','TRUNCATE')",
                    (role,)*5).fetchone(), (True,True,True,False,False))
                db.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
                try:
                    db.execute(
                        "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,"
                        "operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,"
                        "execution_plan_digest,created_at_ms,desired_state,resolution) "
                        "VALUES('native','p','r','req','op','w','{}','{}','plan',123,'run','succeeded')")
                    self.assertEqual(db.execute(
                        "SELECT generation,last_created_at_ms FROM workspace_job_activity"
                    ).fetchone(), (1,123))
                finally:
                    db.execute("RESET ROLE")
            finally:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
                db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

    def test_generation_survives_replay_rollback_and_pruning(self):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict
        dsn = os.environ["ORDIVON_PG_RECLAIM_TEST_DSN"]
        self.assertTrue(Path(conninfo_to_dict(dsn)["host"]).is_absolute())
        schema = "test_activity_" + uuid.uuid4().hex
        ddl = Path(__file__).resolve().parents[2] / "crates/ordivon-runtime-core/sql"
        with psycopg.connect(dsn, autocommit=True) as db:
            self.assertEqual(db.info.dbname, "ordivon_reclaim_test")
            self.assertEqual(db.execute("SHOW listen_addresses").fetchone()[0], "")
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                db.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                db.execute((ddl / "pg_fresh_epoch.sql").read_text())
                def admit(conn, j, born, ws="w"):
                    conn.execute(
                        "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,"
                        "operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,"
                        "execution_plan_digest,created_at_ms,desired_state,resolution) "
                        "VALUES(%s,'p',%s,'req','op',%s,'{}','{}','plan',%s,'run','succeeded') "
                        "ON CONFLICT(job_id) DO NOTHING", (j,j,ws,born))
                def witness(conn, ws="w"):
                    return conn.execute(
                        "SELECT generation,last_created_at_ms FROM workspace_job_activity "
                        "WHERE workspace_id=%s",(ws,)).fetchone()
                admit(db,"old",1)
                admit(db,"latest",3)
                db.execute("SELECT set_config('ordivon.activity_writer_role',current_user,false)")
                db.execute((ddl / "pg_workspace_activity_generation_r1.sql").read_text())
                self.assertEqual(witness(db),(2,3))
                self.assertIsNone(witness(db,"never"))
                admit(db,"latest",3)
                self.assertEqual(witness(db),(2,3))
                admit(db,"same-time",3)
                self.assertEqual(witness(db),(3,3))
                admit(db,"out-of-order",2)
                self.assertEqual(witness(db),(4,3))
                db.execute("UPDATE jobs SET resolution='failed' WHERE job_id='old'")
                self.assertEqual(witness(db),(4,3))
                with self.assertRaises(psycopg.Error):
                    db.execute("UPDATE jobs SET created_at_ms=9 WHERE job_id='old'")
                self.assertEqual(witness(db),(4,3))
                with psycopg.connect(dsn) as aborted:
                    aborted.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                    admit(aborted,"rollback",99)
                    self.assertEqual(witness(aborted),(5,99))
                    aborted.rollback()
                self.assertEqual(witness(db),(4,3))
                db.execute("DELETE FROM jobs WHERE job_id='old'")
                admit(db,"replacement",1)
                self.assertEqual(witness(db),(5,3))
                # Original max is not lost if ledger retention removes it.
                db.execute("DELETE FROM jobs WHERE workspace_id='w'")
                self.assertEqual(witness(db),(5,3))
                admit(db,"reused",2)
                self.assertEqual(witness(db),(6,3))
                admit(db,"foreign",50,"other")
                self.assertEqual(witness(db),(6,3))
                self.assertEqual(witness(db,"other"),(1,50))
                # A legacy ordinary writer's DML cannot roll back the witness.
                role = "activity_fixture_" + uuid.uuid4().hex
                db.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
                try:
                    db.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                        sql.Identifier(schema), sql.Identifier(role)))
                    db.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE,DELETE,TRUNCATE ON ALL TABLES IN SCHEMA {} TO {}").format(
                        sql.Identifier(schema), sql.Identifier(role)))
                    db.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
                    try:
                        for mutation in (
                            "UPDATE workspace_job_activity SET generation=1 WHERE workspace_id='w'",
                            "UPDATE workspace_job_activity SET last_created_at_ms=0 WHERE workspace_id='w'",
                            "UPDATE workspace_job_activity SET workspace_id='changed' WHERE workspace_id='w'",
                            "DELETE FROM workspace_job_activity WHERE workspace_id='w'",
                            "TRUNCATE workspace_job_activity",
                        ):
                            with self.subTest(mutation=mutation), self.assertRaises(psycopg.Error):
                                db.execute(mutation)
                        self.assertEqual(witness(db),(6,3))
                        admit(db,"role-normal",4)
                        self.assertEqual(witness(db),(7,4))
                        db.execute("UPDATE jobs SET resolution='failed' WHERE job_id='role-normal'")
                        self.assertEqual(witness(db),(7,4))
                    finally:
                        db.execute("RESET ROLE")
                finally:
                    db.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                    db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

            finally:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
