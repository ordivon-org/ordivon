PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS archive_state (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    archive_high_sequence INTEGER NOT NULL DEFAULT 0,
    index_high_sequence INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO archive_state(singleton) VALUES (1);

CREATE TABLE IF NOT EXISTS guilds (
    guild_id TEXT PRIMARY KEY,
    name TEXT,
    first_seen_at_ms INTEGER NOT NULL,
    last_seen_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    username TEXT,
    display_name TEXT,
    discriminator TEXT,
    avatar_url TEXT,
    is_bot INTEGER,
    first_seen_at_ms INTEGER NOT NULL,
    last_seen_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    guild_id TEXT,
    parent_container_id TEXT,
    kind INTEGER,
    name TEXT,
    topic TEXT,
    position INTEGER,
    nsfw INTEGER,
    first_seen_at_ms INTEGER NOT NULL,
    last_seen_at_ms INTEGER NOT NULL,
    FOREIGN KEY (guild_id) REFERENCES guilds(guild_id)
);

CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    parent_channel_id TEXT NOT NULL,
    archived INTEGER,
    locked INTEGER,
    archive_timestamp_ms INTEGER,
    auto_archive_duration INTEGER,
    discovered_at_ms INTEGER NOT NULL,
    FOREIGN KEY (thread_id) REFERENCES channels(channel_id)
);

CREATE TABLE IF NOT EXISTS ingest_runs (
    ingest_run_id TEXT PRIMARY KEY,
    source_kind TEXT NOT NULL,
    source_identity TEXT NOT NULL,
    source_version TEXT,
    source_digest TEXT NOT NULL UNIQUE,
    started_at_ms INTEGER NOT NULL,
    finished_at_ms INTEGER,
    status TEXT NOT NULL,
    coverage_manifest_json TEXT,
    filter_applied INTEGER NOT NULL DEFAULT 0,
    filter_spec TEXT,
    content_representation TEXT NOT NULL DEFAULT 'UNKNOWN',
    evidence_fidelity TEXT NOT NULL DEFAULT 'UNKNOWN'
);

CREATE TABLE IF NOT EXISTS raw_events (
    raw_event_pk INTEGER PRIMARY KEY,
    ingest_run_id TEXT NOT NULL,
    parent_event_pk INTEGER,
    event_kind TEXT NOT NULL,
    evidence_kind TEXT NOT NULL,
    guild_id TEXT,
    channel_id TEXT,
    message_id TEXT,
    observed_at_ms INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    dedupe_key TEXT NOT NULL UNIQUE,
    FOREIGN KEY (ingest_run_id) REFERENCES ingest_runs(ingest_run_id),
    FOREIGN KEY (parent_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE TABLE IF NOT EXISTS messages (
    message_pk INTEGER PRIMARY KEY,
    message_id TEXT NOT NULL UNIQUE,
    message_order_key TEXT NOT NULL,
    guild_id TEXT,
    channel_id TEXT NOT NULL,
    author_id TEXT,
    message_type INTEGER,
    flags INTEGER,
    created_at_ms INTEGER NOT NULL,
    current_version_pk INTEGER,
    current_observed_at_ms INTEGER,
    first_seen_at_ms INTEGER NOT NULL,
    last_seen_at_ms INTEGER NOT NULL,
    deleted_at_ms INTEGER,
    tombstone_event_pk INTEGER,
    state TEXT NOT NULL DEFAULT 'PRESENT',
    FOREIGN KEY (guild_id) REFERENCES guilds(guild_id),
    FOREIGN KEY (channel_id) REFERENCES channels(channel_id),
    FOREIGN KEY (author_id) REFERENCES users(user_id),
    FOREIGN KEY (current_version_pk) REFERENCES message_versions(version_pk),
    FOREIGN KEY (tombstone_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE TABLE IF NOT EXISTS message_versions (
    version_pk INTEGER PRIMARY KEY,
    version_ref TEXT NOT NULL UNIQUE,
    message_pk INTEGER NOT NULL,
    observed_at_ms INTEGER NOT NULL,
    edited_at_ms INTEGER,
    is_pinned INTEGER NOT NULL DEFAULT 0,
    content TEXT NOT NULL DEFAULT '',
    state_hash TEXT NOT NULL,
    normalized_json TEXT NOT NULL,
    source_event_pk INTEGER NOT NULL,
    UNIQUE (message_pk, state_hash),
    FOREIGN KEY (message_pk) REFERENCES messages(message_pk),
    FOREIGN KEY (source_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE TABLE IF NOT EXISTS message_version_observations (
    version_pk INTEGER NOT NULL,
    source_event_pk INTEGER NOT NULL,
    observed_at_ms INTEGER NOT NULL,
    PRIMARY KEY (version_pk, source_event_pk),
    FOREIGN KEY (version_pk) REFERENCES message_versions(version_pk),
    FOREIGN KEY (source_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE TABLE IF NOT EXISTS blobs (
    sha256 TEXT PRIMARY KEY,
    byte_size INTEGER NOT NULL,
    detected_mime TEXT,
    storage_relpath TEXT NOT NULL UNIQUE,
    verified_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS attachments (
    attachment_pk INTEGER PRIMARY KEY,
    attachment_id TEXT NOT NULL,
    message_pk INTEGER NOT NULL,
    filename TEXT,
    expected_size INTEGER,
    reported_mime TEXT,
    width INTEGER,
    height INTEGER,
    blob_sha256 TEXT,
    content_standing TEXT NOT NULL DEFAULT 'METADATA_ONLY',
    remote_locator_redacted TEXT,
    remote_locator_standing TEXT NOT NULL DEFAULT 'UNKNOWN',
    source_event_pk INTEGER NOT NULL,
    last_error TEXT,
    UNIQUE (message_pk, attachment_id),
    FOREIGN KEY (message_pk) REFERENCES messages(message_pk),
    FOREIGN KEY (blob_sha256) REFERENCES blobs(sha256),
    FOREIGN KEY (source_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE TABLE IF NOT EXISTS reactions (
    message_pk INTEGER NOT NULL,
    emoji_key TEXT NOT NULL,
    emoji_id TEXT,
    emoji_name TEXT,
    reaction_count INTEGER NOT NULL,
    source_event_pk INTEGER NOT NULL,
    PRIMARY KEY (message_pk, emoji_key),
    FOREIGN KEY (message_pk) REFERENCES messages(message_pk),
    FOREIGN KEY (source_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE TABLE IF NOT EXISTS mentions (
    message_pk INTEGER NOT NULL,
    mention_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    source_event_pk INTEGER NOT NULL,
    PRIMARY KEY (message_pk, mention_type, target_id, ordinal),
    FOREIGN KEY (message_pk) REFERENCES messages(message_pk),
    FOREIGN KEY (source_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE TABLE IF NOT EXISTS reply_edges (
    source_message_pk INTEGER PRIMARY KEY,
    target_message_id TEXT,
    target_channel_id TEXT,
    target_guild_id TEXT,
    reference_type TEXT,
    resolved_target_pk INTEGER,
    source_event_pk INTEGER NOT NULL,
    FOREIGN KEY (source_message_pk) REFERENCES messages(message_pk),
    FOREIGN KEY (resolved_target_pk) REFERENCES messages(message_pk),
    FOREIGN KEY (source_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE TABLE IF NOT EXISTS checkpoints (
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    stream_kind TEXT NOT NULL,
    oldest_seen_message_id TEXT,
    oldest_seen_order_key TEXT,
    newest_seen_message_id TEXT,
    newest_seen_order_key TEXT,
    next_cursor_json TEXT,
    reached_boundary INTEGER NOT NULL DEFAULT 0,
    last_success_at_ms INTEGER,
    ingest_run_id TEXT,
    PRIMARY KEY (scope_type, scope_id, stream_kind),
    FOREIGN KEY (ingest_run_id) REFERENCES ingest_runs(ingest_run_id)
);

CREATE TABLE IF NOT EXISTS coverage (
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    guild_id TEXT,
    channel_id TEXT,
    thread_id TEXT,
    standing TEXT NOT NULL,
    scope_discovery_complete INTEGER NOT NULL DEFAULT 0,
    requested_lower_message_id TEXT,
    requested_upper_message_id TEXT,
    oldest_observed_message_id TEXT,
    newest_observed_message_id TEXT,
    observed_message_count INTEGER NOT NULL DEFAULT 0,
    fetched_page_count INTEGER NOT NULL DEFAULT 0,
    discovered_threads INTEGER NOT NULL DEFAULT 0,
    completed_threads INTEGER NOT NULL DEFAULT 0,
    skipped_containers INTEGER NOT NULL DEFAULT 0,
    denied_containers INTEGER NOT NULL DEFAULT 0,
    failed_containers INTEGER NOT NULL DEFAULT 0,
    lower_terminal_proven INTEGER NOT NULL DEFAULT 0,
    upper_fence_proven INTEGER NOT NULL DEFAULT 0,
    pagination_terminal_proven INTEGER NOT NULL DEFAULT 0,
    filter_applied INTEGER NOT NULL DEFAULT 0,
    content_representation TEXT NOT NULL DEFAULT 'UNKNOWN',
    message_fidelity_standing TEXT NOT NULL DEFAULT 'UNKNOWN',
    raw_evidence_kind TEXT NOT NULL DEFAULT 'UNKNOWN',
    version_observation_standing TEXT NOT NULL DEFAULT 'OBSERVED_ONLY',
    attachment_expected INTEGER NOT NULL DEFAULT 0,
    attachment_stored INTEGER NOT NULL DEFAULT 0,
    continuity_start_ms INTEGER,
    continuity_end_ms INTEGER,
    continuity_proven INTEGER NOT NULL DEFAULT 0,
    last_backfill_at_ms INTEGER,
    last_incremental_at_ms INTEGER,
    last_reconciliation_at_ms INTEGER,
    source_api_version TEXT,
    ingest_impl_version TEXT,
    archive_high_sequence INTEGER NOT NULL DEFAULT 0,
    index_high_sequence INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (scope_type, scope_id)
);

CREATE TABLE IF NOT EXISTS coverage_gaps (
    gap_pk INTEGER PRIMARY KEY,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    gap_kind TEXT NOT NULL,
    lower_message_id TEXT,
    upper_message_id TEXT,
    affected_predicate TEXT,
    bounded INTEGER NOT NULL DEFAULT 0,
    discovered_at_ms INTEGER NOT NULL,
    resolved_at_ms INTEGER,
    reason TEXT,
    evidence_run_id TEXT,
    FOREIGN KEY (evidence_run_id) REFERENCES ingest_runs(ingest_run_id)
);

CREATE TABLE IF NOT EXISTS ingest_pages (
    page_pk INTEGER PRIMARY KEY,
    ingest_run_id TEXT NOT NULL,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    request_cursor TEXT,
    first_message_id TEXT,
    last_message_id TEXT,
    response_count INTEGER NOT NULL,
    observed_at_ms INTEGER NOT NULL,
    raw_event_pk INTEGER,
    FOREIGN KEY (ingest_run_id) REFERENCES ingest_runs(ingest_run_id),
    FOREIGN KEY (raw_event_pk) REFERENCES raw_events(raw_event_pk)
);

CREATE INDEX IF NOT EXISTS messages_channel_time_ix
    ON messages(channel_id, created_at_ms, message_order_key);
CREATE INDEX IF NOT EXISTS messages_author_time_ix
    ON messages(author_id, created_at_ms, message_order_key);
CREATE INDEX IF NOT EXISTS messages_guild_time_ix
    ON messages(guild_id, created_at_ms, message_order_key);
CREATE INDEX IF NOT EXISTS messages_deleted_ix
    ON messages(deleted_at_ms) WHERE deleted_at_ms IS NOT NULL;
CREATE INDEX IF NOT EXISTS channels_guild_parent_ix
    ON channels(guild_id, parent_container_id);
CREATE INDEX IF NOT EXISTS versions_message_ix
    ON message_versions(message_pk, observed_at_ms, version_pk);
CREATE INDEX IF NOT EXISTS observations_event_ix
    ON message_version_observations(source_event_pk);
CREATE INDEX IF NOT EXISTS raw_events_message_time_ix
    ON raw_events(message_id, observed_at_ms);
CREATE INDEX IF NOT EXISTS raw_events_run_ix
    ON raw_events(ingest_run_id, raw_event_pk);
CREATE INDEX IF NOT EXISTS attachments_message_ix
    ON attachments(message_pk);
CREATE INDEX IF NOT EXISTS attachments_blob_ix
    ON attachments(blob_sha256);
CREATE INDEX IF NOT EXISTS attachments_incomplete_ix
    ON attachments(content_standing) WHERE content_standing <> 'ARCHIVED';
CREATE INDEX IF NOT EXISTS mentions_target_ix
    ON mentions(target_id, message_pk);
CREATE INDEX IF NOT EXISTS replies_target_ix
    ON reply_edges(target_message_id);
CREATE INDEX IF NOT EXISTS gaps_scope_ix
    ON coverage_gaps(scope_type, scope_id, resolved_at_ms);

CREATE VIRTUAL TABLE IF NOT EXISTS message_versions_fts USING fts5(
    content,
    content='message_versions',
    content_rowid='version_pk',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS message_versions_fts_ai
AFTER INSERT ON message_versions BEGIN
    INSERT INTO message_versions_fts(rowid, content)
    VALUES (new.version_pk, new.content);
END;

CREATE TRIGGER IF NOT EXISTS message_versions_fts_ad
AFTER DELETE ON message_versions BEGIN
    INSERT INTO message_versions_fts(message_versions_fts, rowid, content)
    VALUES ('delete', old.version_pk, old.content);
END;
