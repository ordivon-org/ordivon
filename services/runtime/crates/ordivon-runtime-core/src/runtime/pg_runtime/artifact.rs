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

    // The two public projections consume exactly the same registered byte
    // witness. Only a complete resource has a caller-specified whole-file
    // limit; text paging retains the native output ceiling and its cursor.
    fn read_registered_artifact(
        &self,
        principal: &str,
        job_id: &str,
        artifact_id: &str,
        expected_digest: Option<&str>,
        whole_resource_limit: Option<u64>,
    ) -> RuntimeResult<ArtifactContentReadResult> {
        if expected_digest.is_some_and(|d| !crate::runtime::types::is_sha256_digest(d)) {
            return Err(RuntimeError::invalid(
                "invalid SHA-256 digest",
                "expectedDigest",
            ));
        }
        let mut db = self.store()?;
        self.read_registered_artifact_in_store(
            &mut db,
            principal,
            job_id,
            artifact_id,
            expected_digest,
            whole_resource_limit,
        )
    }

    // Reuse an existing owner connection without changing authorization,
    // registration lookup, identity verification, or physical read bounds.
    fn read_registered_artifact_in_store(
        &self,
        db: &mut PgAdmissionStore,
        principal: &str,
        job_id: &str,
        artifact_id: &str,
        expected_digest: Option<&str>,
        whole_resource_limit: Option<u64>,
    ) -> RuntimeResult<ArtifactContentReadResult> {
        self.authorize(db, job_id, principal)?;
        let row = db.client.query_opt(
            "SELECT a.bundle_path,r.relative_path,r.digest,r.byte_length,r.media_type,r.truncated,a.job_id
             FROM artifacts r JOIN attempts a ON a.attempt_id=r.attempt_id
             WHERE r.job_id=$1 AND r.artifact_id=$2",
            &[&job_id, &artifact_id],
        ).map_err(pg_read_error)?.ok_or_else(|| RuntimeError::new(
            RuntimeErrorCode::ArtifactNotFound,
            "Artifact not found for this Job",
            Some("artifactId"),
            false,
        ))?;
        require_pg_artifact_origin(job_id, &row.get::<_, String>(6))?;
        let digest: String = row.get(2);
        if expected_digest.is_some_and(|expected| expected != digest) {
            return Err(RuntimeError::new(
                RuntimeErrorCode::ArtifactIdentityConflict,
                "Artifact digest changed since selection",
                Some("expectedDigest"),
                false,
            ));
        }
        let base = PathBuf::from(row.get::<_, String>(0));
        let relative: String = row.get(1);
        universal::validate_relative_path(&relative, "artifactPath").map_err(io)?;
        let dir = universal::open_directory_nofollow(&base).map_err(io)?;
        let mut file =
            universal::open_regular_file_beneath(&dir, std::path::Path::new(&relative), true)
                .map_err(io)?;
        let limit = whole_resource_limit.unwrap_or_else(|| {
            self.config
                .executor
                .max_output_bytes
                .max(Self::MAX_ARTIFACT_READ_BYTES)
        });
        use std::io::Read;
        let mut bytes = Vec::new();
        file.by_ref()
            .take(limit + 1)
            .read_to_end(&mut bytes)
            .map_err(io)?;
        if whole_resource_limit.is_some_and(|max| bytes.len() as u64 > max) {
            return Err(RuntimeError::invalid(
                "Artifact exceeds maxBytes",
                "maxBytes",
            ));
        }
        let len: i64 = row.get(3);
        require_pg_artifact_identity(&bytes, len, &digest)?;
        Ok(ArtifactContentReadResult {
            metadata: ArtifactContentMetadata {
                job_id: job_id.to_owned(),
                artifact_id: artifact_id.to_owned(),
                digest,
                media_type: row.get(4),
                byte_length: len as u64,
                truncated: row.get(5),
            },
            bytes,
        })
    }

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
