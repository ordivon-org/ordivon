CREATE TABLE IF NOT EXISTS message_tombstones (
    message_id TEXT PRIMARY KEY,
    guild_id TEXT,
    channel_id TEXT,
    observed_at_ms INTEGER NOT NULL,
    source_event_pk INTEGER NOT NULL,
    FOREIGN KEY (source_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE INDEX IF NOT EXISTS message_tombstones_channel_ix
    ON message_tombstones(channel_id, observed_at_ms, message_id);
