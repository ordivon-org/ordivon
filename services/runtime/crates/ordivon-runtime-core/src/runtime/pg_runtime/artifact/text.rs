//! Original bounded UTF-8 text Artifact paging by stable byte cursor.
use super::{
    artifact_utf8_window, ArtifactReadRequest, ArtifactReadResult, PgRuntime, RuntimeError,
    RuntimeErrorCode, RuntimeResult,
};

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
        let resource = self.read_registered_artifact(
            principal,
            &request.job_id,
            &request.artifact_id,
            expected_digest,
            None,
        )?;
        let text = std::str::from_utf8(&resource.bytes).map_err(|_| {
            RuntimeError::new(
                RuntimeErrorCode::ArtifactNotUtf8,
                "Artifact is not valid UTF-8; use artifact.content for verified binary bytes",
                Some("artifactId"),
                false,
            )
        })?;
        let (begin, end) = artifact_utf8_window(text, request.offset, request.max_bytes)?;
        Ok(ArtifactReadResult {
            job_id: resource.metadata.job_id,
            artifact_id: resource.metadata.artifact_id,
            content: text[begin..end].into(),
            offset: request.offset,
            next_offset: end as u64,
            eof: end == resource.bytes.len(),
            digest: resource.metadata.digest,
        })
    }
}
