-- Private wake transport upgrade. Apply only while all v1 workers are stopped.
-- Legacy leases had no durable send fence. Never infer unsent from their age,
-- a missing ACK, or an 'expired' pause. Existing receipts remain immutable.
BEGIN;
DO $$
BEGIN
    IF current_schema() IS NULL OR current_schema() IN ('public','information_schema')
       OR current_schema() LIKE 'pg_%' THEN
        RAISE EXCEPTION 'explicit private Runtime schema required';
    END IF;
    PERFORM set_config('search_path',quote_ident(current_schema()) || ', pg_temp',true);
END $$;

ALTER TABLE wake_delivery ADD COLUMN send_fence text NOT NULL DEFAULT 'legacy_unknown'
    CHECK (send_fence IN ('legacy_unknown','not_started','may_have_sent'));
ALTER TABLE wake_delivery ALTER COLUMN send_fence SET DEFAULT 'not_started';

-- These are local projection facts. Host owns the current epoch and the
-- authoritative receipt; transport accepts never claim business completion.
CREATE TYPE wake_delivery_gate AS ENUM (
    'eligible', 'projected_generation_changed', 'projected_topic_closed', 'receipt_mirrored'
);
CREATE TYPE wake_recovery_disposition AS ENUM (
    'none', 'transport_acknowledged', 'delivery_unreconciled',
    'recovery_evidence_missing', 'receipt_mirror_only'
);
CREATE OR REPLACE VIEW wake_outbox AS
SELECT k.event_id, w.runtime_id, w.job_id, e.event_sequence, w.topic_id, w.revision,
       e.new_state AS status, to_timestamp(e.observed_at_ms / 1000.0) AS "timestamp",
       d.lease_until, d.accepted_at, d.pause_reason,
       COALESCE(r.outcome, CASE WHEN t.closed OR t.revision <> w.revision
                               THEN 'stale' ELSE 'pending' END) AS business_status,
       t.revision AS projected_topic_revision,
       r.outcome AS receipt_mirror_outcome,
       (CASE WHEN t.revision <> w.revision THEN 'projected_generation_changed'
             WHEN t.closed THEN 'projected_topic_closed'
             WHEN r.event_id IS NOT NULL THEN 'receipt_mirrored'
             ELSE 'eligible' END)::wake_delivery_gate AS delivery_gate,
       (CASE WHEN r.event_id IS NOT NULL THEN 'receipt_mirror_only'
             WHEN d.accepted_at IS NOT NULL THEN 'transport_acknowledged'
             WHEN d.send_fence='may_have_sent' THEN 'delivery_unreconciled'
             WHEN d.send_fence='legacy_unknown' THEN 'recovery_evidence_missing'
             ELSE 'none' END)::wake_recovery_disposition AS recovery_disposition
FROM wake_watch w
JOIN wake_topics t USING (topic_id)
JOIN jobs j USING (job_id)
JOIN job_events e ON e.job_id=w.job_id AND e.event_type='JOB_TERMINAL'
JOIN attempts a ON a.attempt_id=e.attempt_id AND a.job_id=w.job_id
CROSS JOIN LATERAL (VALUES ('runtime/' || w.runtime_id || '/' || w.job_id || '/' || e.event_sequence)) k(event_id)
LEFT JOIN wake_delivery d ON d.event_id=k.event_id
LEFT JOIN wake_receipts r ON r.event_id=k.event_id
WHERE e.origin='SYSTEM_DERIVED' AND e.event_sequence BETWEEN 1 AND 9007199254740991
  AND j.current_attempt_id IS NULL AND e.new_state=j.resolution AND a.state=e.new_state
  AND a.finished_at_ms=e.observed_at_ms AND a.result_digest IS NOT NULL
  AND e.new_state IN ('failed','timed_out','lost','orphaned')
  AND e.detail_json='{"resolution":"' || e.new_state || '"}'
  AND e.detail_digest='sha256:' || encode(sha256(convert_to(e.detail_json,'UTF8')),'hex')
  AND NOT EXISTS(SELECT FROM job_events x WHERE x.job_id=e.job_id
                 AND x.event_type='JOB_TERMINAL' AND x.event_sequence<>e.event_sequence);

ALTER VIEW wake_outbox RENAME COLUMN business_status TO legacy_receipt_hint;

-- Keep the predicate private to the Runtime schema. Moving only the
-- three public-facing definer endpoints must not break finish lookup.
CREATE FUNCTION wake_projection_current(p_topic text,p_event text,p_token uuid)
RETURNS boolean LANGUAGE sql STRICT SET search_path FROM CURRENT
BEGIN ATOMIC
    SELECT EXISTS(
        SELECT FROM wake_outbox o JOIN wake_delivery d USING (event_id)
        WHERE o.event_id=p_event AND o.topic_id=p_topic
          AND o.delivery_gate='eligible' AND o.accepted_at IS NULL AND o.pause_reason IS NULL
          AND d.lease_token=p_token AND d.lease_until > clock_timestamp());
END;
REVOKE ALL ON FUNCTION wake_projection_current(text,text,uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION wake_pilot_current(p_event text,p_token uuid)
RETURNS boolean LANGUAGE sql SECURITY DEFINER STRICT SET search_path FROM CURRENT
BEGIN ATOMIC
    SELECT wake_projection_current('topic:gateway:attention',p_event,p_token);
END;

-- Do not leave a v1 claim method with which an older worker can bypass the
-- mark-before-POST contract. An operator must explicitly grant the new entry.
DROP FUNCTION wake_pilot_claim();

CREATE OR REPLACE FUNCTION wake_claim(p_topic text,p_lease_ms integer)
RETURNS TABLE(event_id text,runtime_id text,job_id text,event_sequence bigint,
              topic_id text,revision bigint,status text,"timestamp" timestamptz,lease_token uuid)
LANGUAGE plpgsql STRICT SET search_path FROM CURRENT AS $$
DECLARE
    candidate wake_outbox%ROWTYPE;
    token uuid := gen_random_uuid();
BEGIN
    IF p_lease_ms NOT BETWEEN 1 AND 3600000 THEN
        RAISE EXCEPTION 'invalid transport lease';
    END IF;
    PERFORM 1 FROM wake_topics t WHERE t.topic_id=p_topic AND NOT t.closed FOR SHARE;
    IF NOT FOUND THEN RETURN; END IF;
    SELECT o.* INTO candidate FROM wake_outbox o JOIN wake_watch w ON w.job_id=o.job_id
    LEFT JOIN wake_delivery d ON d.event_id=o.event_id
    WHERE o.topic_id=p_topic AND o.delivery_gate='eligible' AND o.accepted_at IS NULL
      AND o.pause_reason IS NULL AND (o.lease_until IS NULL OR o.lease_until <= clock_timestamp())
      AND COALESCE(d.send_fence,'not_started')='not_started'
    ORDER BY o."timestamp",o.event_id LIMIT 1 FOR UPDATE OF w SKIP LOCKED;
    IF NOT FOUND THEN RETURN; END IF;
    -- A receipt might have committed between the snapshot and watch lock.
    IF EXISTS(SELECT FROM wake_receipts r WHERE r.event_id=candidate.event_id)
        THEN RETURN; END IF;
    INSERT INTO wake_delivery(event_id,job_id,event_sequence,lease_token,lease_until)
    VALUES(candidate.event_id,candidate.job_id,candidate.event_sequence,token,
           clock_timestamp() + p_lease_ms * interval '1 millisecond')
    ON CONFLICT ON CONSTRAINT wake_delivery_pkey DO UPDATE
       SET lease_token = excluded.lease_token,
           lease_until = excluded.lease_until
    WHERE wake_delivery.lease_until <= clock_timestamp()
      AND wake_delivery.accepted_at IS NULL AND wake_delivery.pause_reason IS NULL
      AND wake_delivery.send_fence='not_started';
    IF FOUND THEN
        RETURN QUERY SELECT candidate.event_id,candidate.runtime_id,candidate.job_id,
            candidate.event_sequence,candidate.topic_id,candidate.revision,candidate.status,
            candidate."timestamp",token;
    END IF;
END $$;

CREATE FUNCTION wake_pilot_claim(p_version integer)
RETURNS TABLE(event_id text,runtime_id text,job_id text,event_sequence bigint,
              topic_id text,revision bigint,status text,"timestamp" timestamptz,lease_token uuid)
LANGUAGE plpgsql SECURITY DEFINER STRICT SET search_path FROM CURRENT AS $$
BEGIN
    IF p_version <> 2 THEN RETURN; END IF;
    RETURN QUERY SELECT * FROM wake_claim('topic:gateway:attention',60000);
END $$;

CREATE OR REPLACE FUNCTION wake_pilot_finish(p_event text,p_token uuid,p_outcome text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER STRICT SET search_path FROM CURRENT AS $$
DECLARE
    phase text;
BEGIN
    -- Same lock order as claim and business settlement: scope, then watch,
    -- then lease. The final predicates and clock are checked UNDER the locks.
    PERFORM 1 FROM wake_topics WHERE topic_id='topic:gateway:attention' AND NOT closed FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM 1 FROM wake_watch w JOIN wake_delivery d USING (job_id)
    WHERE d.event_id=p_event AND w.topic_id='topic:gateway:attention'
    FOR UPDATE OF w;
    IF NOT FOUND THEN RETURN false; END IF;
    SELECT d.send_fence INTO phase FROM wake_delivery d WHERE d.event_id=p_event FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    IF NOT wake_projection_current('topic:gateway:attention',p_event,p_token) THEN RETURN false; END IF;

    IF p_outcome='send_started' THEN
        IF phase<>'not_started' THEN RETURN false; END IF;
        UPDATE wake_delivery SET send_fence='may_have_sent' WHERE event_id=p_event;
        RETURN true;
    ELSIF p_outcome='accepted' THEN
        IF phase<>'may_have_sent' THEN RETURN false; END IF;
        RETURN wake_accept(p_event,p_token);
    ELSIF p_outcome='duplicate' THEN
        -- The trusted bridge checked a previously persisted matching digest.
        -- No wire request or domain receipt is implied in this claim.
        RETURN wake_accept(p_event,p_token);
    ELSIF p_outcome IN ('expired','no_subscription') AND phase='not_started' THEN
        -- This token has not crossed the send fence. Only expire its lease;
        -- never erase history or mint a new event. Claim rotates the token.
        UPDATE wake_delivery SET lease_until=clock_timestamp() WHERE event_id=p_event;
        RETURN true;
    END IF;
    RETURN wake_pause(p_event,p_token,p_outcome);
END $$;

REVOKE ALL ON FUNCTION wake_pilot_claim(integer),wake_pilot_finish(text,uuid,text) FROM PUBLIC;
COMMIT;
