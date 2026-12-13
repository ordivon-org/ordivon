//! Original bounded UTF-8 text Artifact paging by stable byte cursor.
use super::PathBuf;
use super::{
    artifact_utf8_window, io, require_pg_artifact_identity, require_pg_artifact_origin, universal,
    ArtifactReadRequest, ArtifactReadResult, PgRuntime, RuntimeError, RuntimeErrorCode,
    RuntimeResult,
};
use std::path::Path;

impl PgRuntime {
    pub fn read_artifact(
        &self,
        principal: &str,
        request: &ArtifactReadRequest,
    ) -> RuntimeResult<ArtifactReadResult> {
        self.read_artifact_if_digest(principal, request, None)
    }

    pub fn read_artifact_if_digest(
        &self,
        principal: &str,
        request: &ArtifactReadRequest,
        expected_digest: Option<&str>,
    ) -> RuntimeResult<ArtifactReadResult> {
        Self::validate_artifact_read_bounds(request.schema_version, request.max_bytes)?;
        if expected_digest.is_some_and(|d| !crate::runtime::types::is_sha256_digest(d)) {
            return Err(RuntimeError::invalid(
                "invalid SHA-256 digest",
                "expectedDigest",
            ));
        }
        let mut db = self.store()?;
        self.authorize(&mut db, &request.job_id, principal)?;
        let r=db.client.query_opt("SELECT a.bundle_path,r.relative_path,r.digest,r.byte_length,a.job_id FROM artifacts r JOIN attempts a ON a.attempt_id=r.attempt_id WHERE r.job_id=$1 AND r.artifact_id=$2", &[&request.job_id,&request.artifact_id]).map_err(super::pg_read_error)?.ok_or_else(|| RuntimeError::new(
            RuntimeErrorCode::ArtifactNotFound,
            "Artifact not found for this Job",
            Some("artifactId"),
            false,
        ))?;
        require_pg_artifact_origin(&request.job_id, &r.get::<_, String>(4))?;
        let digest: String = r.get(2);
        if expected_digest.is_some_and(|expected| expected != digest) {
            return Err(RuntimeError::new(
                RuntimeErrorCode::ArtifactIdentityConflict,
                "Artifact digest changed since selection",
                Some("expectedDigest"),
                false,
            ));
        }
        let bundle: PathBuf = r.get::<_, String>(0).into();
        let relative: String = r.get(1);
        universal::validate_relative_path(&relative, "artifactPath").map_err(io)?;
        let mut file = universal::open_regular_file_beneath(
            &universal::open_directory_nofollow(&bundle).map_err(io)?,
            Path::new(&relative),
            true,
        )
        .map_err(io)?;
        use std::io::Read;
        let mut bytes = vec![];
        file.by_ref()
            .take(
                self.config
                    .executor
                    .max_output_bytes
                    .max(Self::MAX_ARTIFACT_READ_BYTES)
                    + 1,
            )
            .read_to_end(&mut bytes)
            .map_err(io)?;
        require_pg_artifact_identity(&bytes, r.get::<_, i64>(3), &digest)?;
        let text = std::str::from_utf8(&bytes).map_err(|_| {
            RuntimeError::new(
                RuntimeErrorCode::ArtifactNotUtf8,
                "Artifact is not valid UTF-8; use artifact.content for verified binary bytes",
                Some("artifactId"),
                false,
            )
        })?;
        let (begin, end) = artifact_utf8_window(text, request.offset, request.max_bytes)?;
        Ok(ArtifactReadResult {
            job_id: request.job_id.clone(),
            artifact_id: request.artifact_id.clone(),
            content: text[begin..end].into(),
            offset: request.offset,
            next_offset: end as u64,
            eof: end == bytes.len(),
            digest,
        })
    }
}
