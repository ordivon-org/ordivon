-- Operator-approved additive Runtime PG upgrade. Not a second Job authority.
-- Install in the same private, qualified Runtime schema under the existing
-- admission fence. A new witness version is required at cutover; pre-upgrade
-- count/latest observations are not interchangeable with persistent generation.
-- Grant the qualified writer SELECT/INSERT/UPDATE on this projection before
-- admitting new Jobs. Do not grant DELETE/TRUNCATE on the projection.
BEGIN;
DO $$ BEGIN
 IF current_schema() IS NULL OR current_schema() IN ('public','information_schema')
    OR current_schema() LIKE 'pg_%' THEN
   RAISE EXCEPTION 'Refusing unscoped Runtime activity generation upgrade';
 END IF;
END $$;
SELECT pg_advisory_xact_lock(79245017);
LOCK TABLE jobs IN SHARE ROW EXCLUSIVE MODE;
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
COMMIT;
