-- Opt-in additive migration for one selected private Runtime schema.
-- No grant, listener, live callback or change to Runtime terminal writers.
-- Only the trusted operator may project Host readbacks or bind a Job.
BEGIN;
DO $$
BEGIN
    IF current_schema() IS NULL OR current_schema() IN ('public','information_schema')
       OR current_schema() LIKE 'pg_%' THEN
        RAISE EXCEPTION 'explicit private Runtime schema required';
    END IF;
    PERFORM set_config('search_path', quote_ident(current_schema()) || ', pg_temp', true);
END $$;

-- Monotone readback fence, not a new authority over Host. The consumer
-- must reread Host and apply its own CAS there before recording a receipt.
CREATE TABLE wake_topics (
    topic_id text PRIMARY KEY CHECK (topic_id ~ '^[A-Za-z0-9_.:-]{1,240}$'),
    revision bigint NOT NULL CHECK (revision BETWEEN 1 AND 9007199254740991),
    closed boolean NOT NULL
);
CREATE TABLE wake_watch (
    job_id text PRIMARY KEY REFERENCES jobs CHECK (job_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
    runtime_id text NOT NULL CHECK (runtime_id ~ '^[A-Za-z0-9_.:-]{1,128}$'),
    topic_id text NOT NULL REFERENCES wake_topics,
    revision bigint NOT NULL CHECK (revision BETWEEN 1 AND 9007199254740991)
);
CREATE INDEX wake_watch_topic ON wake_watch(topic_id, revision);
CREATE TABLE wake_delivery (
    event_id text PRIMARY KEY,
    job_id text NOT NULL UNIQUE REFERENCES wake_watch,
    event_sequence bigint NOT NULL,
    lease_token uuid NOT NULL,
    lease_until timestamptz NOT NULL,
    accepted_at timestamptz,
    pause_reason text CHECK (pause_reason ~ '^(http_[1-5][0-9]{2}|timeout|network|denied|conflict|expired|no_subscription)$'),
    CHECK (accepted_at IS NULL OR pause_reason IS NULL),
    FOREIGN KEY (job_id,event_sequence) REFERENCES job_events(job_id,event_sequence)
);
CREATE TABLE wake_receipts (
    event_id text PRIMARY KEY,
    job_id text NOT NULL UNIQUE REFERENCES wake_watch,
    event_sequence bigint NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('applied','stale')),
    receipt_ref text NOT NULL CHECK (receipt_ref ~ '^[A-Za-z0-9_.:/-]{1,240}$'),
    settled_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (job_id,event_sequence) REFERENCES job_events(job_id,event_sequence)
);

CREATE FUNCTION wake_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'wake identity and receipts are immutable';
END $$;
CREATE TRIGGER wake_watch_immutable BEFORE UPDATE OR DELETE ON wake_watch
FOR EACH ROW EXECUTE FUNCTION wake_immutable();
CREATE TRIGGER wake_receipt_immutable BEFORE UPDATE OR DELETE ON wake_receipts
FOR EACH ROW EXECUTE FUNCTION wake_immutable();

CREATE FUNCTION wake_observe(p_topic text,p_revision bigint,p_closed boolean)
RETURNS boolean LANGUAGE plpgsql STRICT SET search_path FROM CURRENT AS $$
BEGIN
    INSERT INTO wake_topics VALUES(p_topic,p_revision,p_closed)
    ON CONFLICT (topic_id) DO UPDATE SET revision=excluded.revision, closed=excluded.closed
    WHERE excluded.revision > wake_topics.revision OR
          (excluded.revision = wake_topics.revision AND (excluded.closed OR NOT wake_topics.closed));
    RETURN FOUND;
END $$;

CREATE FUNCTION wake_bind(p_runtime text,p_job text,p_topic text,p_revision bigint)
RETURNS boolean LANGUAGE plpgsql STRICT SET search_path FROM CURRENT AS $$
BEGIN
    PERFORM 1 FROM wake_topics
    WHERE topic_id=p_topic AND revision=p_revision AND NOT closed FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    INSERT INTO wake_watch(job_id,runtime_id,topic_id,revision)
    VALUES(p_job,p_runtime,p_topic,p_revision) ON CONFLICT DO NOTHING;
    RETURN EXISTS(SELECT FROM wake_watch WHERE job_id=p_job AND runtime_id=p_runtime
                  AND topic_id=p_topic AND revision=p_revision);
END $$;

-- The durable outbox IS the JOB_TERMINAL row committed by terminal.rs.
-- No dispatch-intent signal or second write. Binding before or after a
-- terminal commit yields the same row. Never re-emit success/cancellation.
CREATE VIEW wake_outbox AS
SELECT k.event_id, w.runtime_id, w.job_id, e.event_sequence, w.topic_id, w.revision,
       e.new_state AS status, to_timestamp(e.observed_at_ms / 1000.0) AS "timestamp",
       d.lease_until, d.accepted_at, d.pause_reason,
       COALESCE(r.outcome, CASE WHEN t.closed OR t.revision <> w.revision
                               THEN 'stale' ELSE 'pending' END) AS business_status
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

-- One scoped transport worker per logical event. A lost HTTP result may
-- lead to another delivery with the SAME id after expiry, never another Job.
CREATE FUNCTION wake_claim(p_topic text,p_lease_ms integer)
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
    WHERE o.topic_id=p_topic AND o.business_status='pending' AND o.accepted_at IS NULL
      AND o.pause_reason IS NULL AND (o.lease_until IS NULL OR o.lease_until <= clock_timestamp())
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
      AND wake_delivery.accepted_at IS NULL AND wake_delivery.pause_reason IS NULL;
    IF FOUND THEN
        RETURN QUERY SELECT candidate.event_id,candidate.runtime_id,candidate.job_id,
            candidate.event_sequence,candidate.topic_id,candidate.revision,candidate.status,
            candidate."timestamp",token;
    END IF;
END $$;

CREATE FUNCTION wake_accept(p_event text,p_token uuid)
RETURNS boolean LANGUAGE plpgsql STRICT SET search_path FROM CURRENT AS $$
BEGIN
    -- UPDATE can evaluate its predicate *before* waiting on a row lock.
    -- Acquire the fence first, then sample the database clock.
    PERFORM 1 FROM wake_delivery WHERE event_id=p_event FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE wake_delivery SET accepted_at=clock_timestamp()
    WHERE event_id=p_event AND lease_token=p_token AND lease_until > clock_timestamp()
       AND accepted_at IS NULL AND pause_reason IS NULL;
    RETURN FOUND;
END $$;
CREATE FUNCTION wake_pause(p_event text,p_token uuid,p_reason text)
RETURNS boolean LANGUAGE plpgsql STRICT SET search_path FROM CURRENT AS $$
BEGIN
    PERFORM 1 FROM wake_delivery WHERE event_id=p_event FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE wake_delivery SET pause_reason=p_reason
    WHERE event_id=p_event AND lease_token=p_token AND lease_until > clock_timestamp()
       AND accepted_at IS NULL AND pause_reason IS NULL;
    RETURN FOUND;
END $$;

-- Store evidence only after an independent business readback, never
-- because a transport succeeded. Every channel shares this same key.
CREATE FUNCTION wake_settle(p_event text,p_topic text,p_revision bigint,p_ref text)
RETURNS text LANGUAGE plpgsql STRICT SET search_path FROM CURRENT AS $$
DECLARE
    candidate wake_outbox%ROWTYPE;
    decision text;
BEGIN
    SELECT CASE WHEN t.closed OR t.revision<>p_revision THEN 'stale' ELSE 'applied' END
    INTO decision FROM wake_topics t WHERE t.topic_id=p_topic FOR SHARE;
    IF NOT FOUND THEN RETURN 'rejected'; END IF;
    SELECT o.* INTO candidate FROM wake_outbox o JOIN wake_watch w ON w.job_id=o.job_id
    WHERE o.event_id=p_event AND o.topic_id=p_topic AND o.revision=p_revision FOR UPDATE OF w;
    IF NOT FOUND THEN RETURN 'rejected'; END IF;
    INSERT INTO wake_receipts(event_id,job_id,event_sequence,outcome,receipt_ref)
    VALUES(p_event,candidate.job_id,candidate.event_sequence,decision,p_ref)
    ON CONFLICT (event_id) DO NOTHING;
    IF FOUND THEN RETURN decision; END IF;
    IF EXISTS(SELECT FROM wake_receipts WHERE event_id=p_event AND receipt_ref=p_ref)
        THEN RETURN 'duplicate'; END IF;
    RETURN 'rejected';
END $$;
REVOKE EXECUTE ON FUNCTION wake_immutable(),wake_observe(text,bigint,boolean),
    wake_bind(text,text,text,bigint),wake_claim(text,integer),wake_accept(text,uuid),
    wake_pause(text,uuid,text),wake_settle(text,text,bigint,text) FROM PUBLIC;
COMMIT;
