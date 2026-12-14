-- Operator-approved additive Runtime PG upgrade. Not a second Job authority.
-- Install in the same private, qualified Runtime schema under the existing
-- admission fence. A new witness version is required at cutover; pre-upgrade
-- count/latest observations are not interchangeable with persistent generation.
-- The schema owner must bind the existing qualified writer in the same
-- session with set_config('ordivon.activity_writer_role', role, false).
-- Grant projection DML atomically with the backfill and trigger installation.
-- Do not create a role, qualify a writer, or grant DELETE/TRUNCATE here.
BEGIN;
DO $$ BEGIN
 IF current_schema() IS NULL OR current_schema() IN ('public','information_schema')
    OR current_schema() LIKE 'pg_%' THEN
   RAISE EXCEPTION 'Refusing unscoped Runtime activity generation upgrade';
 END IF;
END $$;
SELECT pg_advisory_xact_lock(79245017);
LOCK TABLE jobs IN SHARE ROW EXCLUSIVE MODE;
-- Validate the explicit existing writer before publishing any schema changes.
DO $$
DECLARE
 writer_name text := current_setting('ordivon.activity_writer_role', true);
 writer_oid oid;
BEGIN
 SELECT oid INTO writer_oid FROM pg_roles WHERE rolname::text = writer_name;
 IF writer_oid IS NULL
    OR NOT has_schema_privilege(writer_oid,current_schema(),'USAGE')
    OR NOT has_table_privilege(writer_oid,'jobs'::regclass,'SELECT')
    OR NOT has_table_privilege(writer_oid,'jobs'::regclass,'INSERT') THEN
   RAISE EXCEPTION 'Existing Runtime activity writer role must be explicitly bound';
 END IF;
END $$;
CREATE TABLE workspace_job_activity(
 workspace_id text PRIMARY KEY,
 generation bigint NOT NULL CHECK(generation > 0),
 last_created_at_ms bigint NOT NULL CHECK(last_created_at_ms >= 0)
);
INSERT INTO workspace_job_activity(workspace_id,generation,last_created_at_ms)
 SELECT workspace_id,COUNT(*),MAX(created_at_ms) FROM jobs GROUP BY workspace_id;
CREATE INDEX idx_workspace_job_activity_expiry
 ON workspace_job_activity(last_created_at_ms,workspace_id);
-- Preserve the monotone witness even if a legacy Runtime writer has broad DML
-- privileges. Schema owner/superuser DDL remains an operator trust boundary.
CREATE FUNCTION runtime_workspace_activity_monotone() RETURNS trigger
 LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP <> 'UPDATE' THEN
   RAISE EXCEPTION 'Runtime Workspace activity cannot be discarded';
 END IF;
 IF NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
    OR NEW.generation < OLD.generation
    OR NEW.last_created_at_ms < OLD.last_created_at_ms THEN
   RAISE EXCEPTION 'Runtime Workspace activity cannot move backwards';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER runtime_workspace_activity_monotone
 BEFORE UPDATE OR DELETE ON workspace_job_activity
 FOR EACH ROW EXECUTE FUNCTION runtime_workspace_activity_monotone();
CREATE TRIGGER runtime_workspace_activity_no_truncate
 BEFORE TRUNCATE ON workspace_job_activity
 FOR EACH STATEMENT EXECUTE FUNCTION runtime_workspace_activity_monotone();

-- INSERT only: exact replay and rollback cannot advance the projection.
-- A retired Workspace's row persists across ledger pruning and ID reuse.
CREATE FUNCTION runtime_workspace_job_activity_insert() RETURNS trigger
 LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
 INSERT INTO workspace_job_activity(workspace_id,generation,last_created_at_ms)
 VALUES(NEW.workspace_id,1,NEW.created_at_ms)
 ON CONFLICT(workspace_id) DO UPDATE
 SET generation=workspace_job_activity.generation+1,
     last_created_at_ms=GREATEST(workspace_job_activity.last_created_at_ms,
                                EXCLUDED.last_created_at_ms);
 RETURN NEW;
END $$;
CREATE TRIGGER runtime_workspace_job_activity_insert
 AFTER INSERT ON jobs FOR EACH ROW
 EXECUTE FUNCTION runtime_workspace_job_activity_insert();
-- The projection's meaning assumes birth identity is immutable. Terminal and
-- delivery updates remain unaffected, and historical rows may be pruned.
CREATE FUNCTION runtime_job_birth_immutable() RETURNS trigger
 LANGUAGE plpgsql AS $$
BEGIN
 IF (NEW.job_id,NEW.workspace_id,NEW.created_at_ms)
    IS DISTINCT FROM (OLD.job_id,OLD.workspace_id,OLD.created_at_ms) THEN
   RAISE EXCEPTION 'Runtime Job birth identity is immutable';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER runtime_job_birth_immutable
 BEFORE UPDATE OF job_id,workspace_id,created_at_ms ON jobs
 FOR EACH ROW EXECUTE FUNCTION runtime_job_birth_immutable();
-- Grant only the projection privileges needed by the existing Job trigger.
-- The operator retains role selection and physical writer qualification.
DO $$ BEGIN
 EXECUTE format('GRANT SELECT,INSERT,UPDATE ON TABLE %I.workspace_job_activity TO %I',
                current_schema(),current_setting('ordivon.activity_writer_role'));
END $$;
COMMIT;
