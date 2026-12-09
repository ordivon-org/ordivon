"""Persistent activity witness against the existing disposable PG schema."""
from pathlib import Path
import os
import unittest
import uuid


@unittest.skipUnless(os.environ.get("ORDIVON_PG_RECLAIM_TEST_DSN"),
                     "requires explicit disposable socket-only PostgreSQL fixture")
class NativeWorkspaceActivityGenerationTests(unittest.TestCase):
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
            finally:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
