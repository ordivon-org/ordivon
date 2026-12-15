-- Entry points for a private transport-only login. Install in the same
-- operator-owned private schema as pg_wake_v1. No role, grant, migration
-- trigger or public endpoint is created here. Neither job nor receipt
-- access is required by the caller.
BEGIN;
DO $$
BEGIN
    IF current_schema() IS NULL OR current_schema() IN ('public','information_schema')
       OR current_schema() LIKE 'pg_%' THEN
        RAISE EXCEPTION 'explicit private Runtime schema required';
    END IF;
    PERFORM set_config('search_path',quote_ident(current_schema()) || ', pg_temp',true);
END $$;

CREATE FUNCTION wake_pilot_claim()
RETURNS TABLE(event_id text,runtime_id text,job_id text,event_sequence bigint,
              topic_id text,revision bigint,status text,"timestamp" timestamptz,lease_token uuid)
LANGUAGE sql SECURITY DEFINER SET search_path FROM CURRENT
BEGIN ATOMIC
    SELECT * FROM wake_claim('topic:gateway:attention',60000);
END;

CREATE FUNCTION wake_pilot_current(p_event text,p_token uuid)
RETURNS boolean LANGUAGE sql SECURITY DEFINER STRICT SET search_path FROM CURRENT
BEGIN ATOMIC
    SELECT EXISTS(
        SELECT FROM wake_outbox o JOIN wake_delivery d USING (event_id)
        WHERE o.event_id=p_event AND o.topic_id='topic:gateway:attention'
          AND o.business_status='pending' AND o.accepted_at IS NULL AND o.pause_reason IS NULL
          AND d.lease_token=p_token AND d.lease_until > clock_timestamp());
END;

CREATE FUNCTION wake_pilot_finish(p_event text,p_token uuid,p_outcome text)
RETURNS boolean LANGUAGE sql SECURITY DEFINER STRICT SET search_path FROM CURRENT
BEGIN ATOMIC
    SELECT CASE
        WHEN NOT EXISTS(
            SELECT FROM wake_watch w JOIN wake_delivery d USING (job_id)
            WHERE d.event_id=p_event AND d.lease_token=p_token
              AND w.topic_id='topic:gateway:attention') THEN false
        WHEN p_outcome IN ('accepted','duplicate') THEN wake_accept(p_event,p_token)
        ELSE wake_pause(p_event,p_token,p_outcome)
    END;
END;

REVOKE ALL ON FUNCTION wake_pilot_claim(),wake_pilot_current(text,uuid),
    wake_pilot_finish(text,uuid,text) FROM PUBLIC;
-- Only an already trusted operator may couple a previously scoped request
-- to an independent Host observation. This is NOT an RPC or a grant. Never
-- populate these arguments from a callback, scheduling labels or user text.
-- A closed/reopened Host Topic must fence old deliveries even on recovery.
CREATE FUNCTION wake_pilot_register(
    p_principal text, p_workspace text, p_request text, p_issued_revision bigint,
    p_job text, p_operation_digest text, p_topic text,
    p_observed_revision bigint, p_state text
) RETURNS text LANGUAGE plpgsql SECURITY INVOKER STRICT SET search_path FROM CURRENT AS $$
BEGIN
    IF p_topic <> 'topic:gateway:attention'
       OR p_state NOT IN ('open','closed','archived')
       OR p_issued_revision NOT BETWEEN 1 AND 9007199254740991
       OR p_observed_revision NOT BETWEEN p_issued_revision AND 9007199254740991 THEN
        RETURN 'rejected';
    END IF;

    -- The exact Job and original request must agree independently in both
    -- Runtime records. No lock is held across a network or Host call.
    PERFORM 1 FROM jobs j
    JOIN idempotency_keys k USING (principal,client_request_id,job_id,operation_digest)
    WHERE j.principal=p_principal AND j.workspace_id=p_workspace
      AND j.client_request_id=p_request AND j.job_id=p_job
      AND j.operation_digest=p_operation_digest FOR SHARE OF j,k;
    IF NOT FOUND THEN RETURN 'rejected'; END IF;

    -- The topic upsert serializes replays through the end of this transaction.
    IF NOT wake_observe(p_topic,p_observed_revision,p_state <> 'open') THEN
        RETURN 'fenced';
    END IF;
    IF p_issued_revision <> p_observed_revision OR p_state <> 'open' THEN
        RETURN 'fenced';
    END IF;
    IF EXISTS (SELECT FROM wake_watch WHERE job_id=p_job AND runtime_id='linux-pg'
               AND topic_id=p_topic AND revision=p_issued_revision) THEN
        RETURN 'duplicate';
    END IF;
    IF wake_bind('linux-pg',p_job,p_topic,p_issued_revision) THEN RETURN 'bound'; END IF;
    RETURN 'conflict';
END $$;
REVOKE ALL ON FUNCTION wake_pilot_register(text,text,text,bigint,text,text,text,bigint,text)
    FROM PUBLIC;

COMMIT;
