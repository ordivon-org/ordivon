//! Original workspace lifecycle behavior and native data contract.
use super::{
    default_schema_version, invalid, require_schema, valid_digest, validate_id, UniversalExecError,
    WORKSPACE_ID_MAX_LENGTH, WORKSPACE_ID_MIN_LENGTH, WORKSPACE_ID_PATTERN,
};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct WorkspaceRecord {
    pub(crate) schema_version: u32,
    /// Legacy read-compatibility only. New open records omit workspaceId;
    /// Runtime binds it from the record filename/request identity.
    #[serde(default, skip_serializing)]
    pub(crate) workspace_id: String,
    pub(crate) source_repo: String,
    pub(crate) source_revision: String,
    /// Legacy read-compatibility only. New records omit workspacePath; Runtime
    /// reconstructs the physical path from workspaces_root/workspaceId.
    #[serde(default, skip_serializing)]
    pub(crate) workspace_path: String,
    pub(crate) created_unix_ms: u128,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, JsonSchema, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct CompactWorkspaceOpenResult {
    pub workspace_id: String,
    pub source_revision: String,
    /// PG Runtime opens warn the Agent of operator-owned ephemeral Workspace retention.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub retention_notice: Option<String>,
}

/// Exact age qualification witness for a PG-native retirement. Count plus
/// latest identity is a generation witness only while the Job ledger is
/// append-only. This is not an authorization or a consumer release.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, JsonSchema, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceAge24Fence {
    pub created_ms: u128,
    pub job_count: i64,
    pub latest_job: Option<(i64, String)>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, JsonSchema, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceCloseRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = WORKSPACE_ID_MIN_LENGTH, max = WORKSPACE_ID_MAX_LENGTH), regex(pattern = WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    #[serde(default)]
    pub force: bool,
    /// Explicit caller assertion that the task consumer has relinquished
    /// this Workspace. This is not an identity/authorization proof.
    #[serde(default)]
    pub consumer_released: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub expected_source_state_digest: Option<String>,
    /// Optional PG-native automated retirement; ordinary close is unchanged.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub age24_fence: Option<WorkspaceAge24Fence>,
}

impl WorkspaceCloseRequest {
    pub fn validate_shape(&self) -> Result<(), UniversalExecError> {
        require_schema(self.schema_version)?;
        validate_id(&self.workspace_id, "workspaceId")?;
        if self
            .expected_source_state_digest
            .as_ref()
            .is_some_and(|digest| !valid_digest(digest))
        {
            return Err(invalid(
                "expectedSourceStateDigest must be SHA-256",
                "expectedSourceStateDigest",
            ));
        }
        if let Some(age) = &self.age24_fence {
            if self.consumer_released || self.expected_source_state_digest.is_none() {
                return Err(invalid(
                    "age24Fence requires source CAS without a consumer release assertion",
                    "age24Fence",
                ));
            }
            if age.job_count < 0 || (age.job_count == 0) != age.latest_job.is_none()
                || age.latest_job.as_ref().is_some_and(|(t, id)| *t < 0 || id.is_empty())
            {
                return Err(invalid("invalid age24Fence generation witness", "age24Fence"));
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, JsonSchema, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkspaceClosureDisposition {
    /// This call physically removed the Workspace and committed its closed tombstone.
    Removed,
    /// A closed tombstone already proved the Workspace was closed.
    AlreadyClosed,
    /// Neither Workspace identity record nor directory existed; no exact source state was proven.
    AlreadyAbsent,
    /// The identity record existed but the directory was already missing; Runtime repaired closure metadata.
    RecoveredMissing,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, JsonSchema, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceCloseResult {
    pub workspace_id: String,
    /// Compatibility flag: true only when this call physically removed the Workspace.
    pub removed: bool,
    /// How Runtime proved or completed the closed state.
    pub closure_disposition: WorkspaceClosureDisposition,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source_state_digest: Option<String>,
}
