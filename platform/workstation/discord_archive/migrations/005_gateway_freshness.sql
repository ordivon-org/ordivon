CREATE TABLE IF NOT EXISTS gateway_stream_state (
    source_identity TEXT PRIMARY KEY,
    observed_at_ms INTEGER NOT NULL,
    dropped_event_count INTEGER NOT NULL,
    last_gateway_sequence INTEGER,
    session_digest TEXT,
    last_event_id TEXT,
    last_event_type TEXT,
    last_event_at_ms INTEGER,
    ready INTEGER,
    gap_standing TEXT NOT NULL,
    checkpoint_json TEXT NOT NULL,
    source_event_pk INTEGER NOT NULL,
    FOREIGN KEY (source_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE INDEX IF NOT EXISTS gateway_stream_state_observed_ix
    ON gateway_stream_state(observed_at_ms DESC, source_identity);
