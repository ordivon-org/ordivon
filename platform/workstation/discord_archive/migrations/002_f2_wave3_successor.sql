ALTER TABLE attachments ADD COLUMN is_current INTEGER NOT NULL DEFAULT 1;

ALTER TABLE coverage ADD COLUMN current_proof_digest TEXT;

CREATE TABLE IF NOT EXISTS coverage_proofs (
    proof_digest TEXT PRIMARY KEY,
    coverage_manifest_digest TEXT NOT NULL,
    source_digest TEXT NOT NULL,
    scope_type TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    ingest_run_id TEXT NOT NULL,
    observed_at_ms INTEGER NOT NULL,
    manifest_json TEXT NOT NULL,
    FOREIGN KEY (ingest_run_id) REFERENCES ingest_runs(ingest_run_id)
);

CREATE INDEX IF NOT EXISTS coverage_proofs_scope_ix
    ON coverage_proofs(scope_type, scope_id, observed_at_ms, proof_digest);

CREATE INDEX IF NOT EXISTS attachments_message_current_ix
    ON attachments(message_pk, is_current, attachment_id);
