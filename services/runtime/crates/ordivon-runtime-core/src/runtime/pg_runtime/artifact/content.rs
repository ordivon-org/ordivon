//! Exact byte resource read for MCP, backed by a PostgreSQL registration.
//! No SQLite Registry, no new permission engine and no unsealed output.
use super::{
    ArtifactContentReadResult, ArtifactContentRequest, PgAdmissionStore, PgRuntime, RuntimeResult,
};

impl PgRuntime {
    pub fn read_artifact_content(
        &self,
        principal: &str,
        request: &ArtifactContentRequest,
    ) -> RuntimeResult<ArtifactContentReadResult> {
        Self::validate_artifact_read_bounds(request.schema_version, request.max_bytes)?;
        self.read_registered_artifact(
            principal,
            &request.job_id,
            &request.artifact_id,
            None,
            Some(request.max_bytes),
        )
    }

    pub(in crate::runtime::pg_runtime) fn read_artifact_content_in_store(
        &self,
        db: &mut PgAdmissionStore,
        principal: &str,
        request: &ArtifactContentRequest,
    ) -> RuntimeResult<ArtifactContentReadResult> {
        Self::validate_artifact_read_bounds(request.schema_version, request.max_bytes)?;
        self.read_registered_artifact_in_store(
            db,
            principal,
            &request.job_id,
            &request.artifact_id,
            None,
            Some(request.max_bytes),
        )
    }
}
