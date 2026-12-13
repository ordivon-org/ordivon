//! PostgreSQL Artifact identity and resource/text read capability composition.
mod content;
mod identity;
mod pagination;
mod text;

use super::*;
use identity::{require_pg_artifact_identity, require_pg_artifact_origin};
use pagination::artifact_utf8_window;

impl PgRuntime {
    pub const MAX_ARTIFACT_READ_BYTES: u64 = 4 * 1024 * 1024;

    fn validate_artifact_read_bounds(version: u32, max_bytes: u64) -> RuntimeResult<()> {
        if version != 1 {
            return Err(RuntimeError::invalid(
                "schemaVersion must be 1",
                "schemaVersion",
            ));
        }
        if !(1..=Self::MAX_ARTIFACT_READ_BYTES).contains(&max_bytes) {
            return Err(RuntimeError::invalid(
                "invalid artifact read bounds",
                "maxBytes",
            ));
        }
        Ok(())
    }
}

#[cfg(test)]
mod utf8_artifact_progress_tests;
