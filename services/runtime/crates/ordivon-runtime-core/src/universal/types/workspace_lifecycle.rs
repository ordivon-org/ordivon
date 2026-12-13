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

/// Persistent PG admission generation, not the mutable Job ledger count.
/// A witness does not authorize release or substitute for source CAS.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, JsonSchema, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
#[schemars(extend("oneOf" = [
    {"properties":{"activityGeneration":{"const":0},"lastCreatedMs":{"type":"null"}}},
    {"required":["lastCreatedMs"],"properties":{
        "activityGeneration":{"minimum":1,"maximum":i64::MAX},
        "lastCreatedMs":{"type":"integer","minimum":0,"maximum":i64::MAX}
    }}
]))]
pub struct WorkspaceAge24Fence {
    pub created_ms: u128,
    pub activity_generation: i64,
    pub last_created_ms: Option<i64>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, JsonSchema, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
#[schemars(extend("if" = {
    "required":["age24Fence"],
    "properties":{"age24Fence":{"not":{"type":"null"}}}
}))]
#[schemars(extend("then" = {
    "required":["expectedSourceStateDigest"],
    "properties":{"expectedSourceStateDigest":{"type":"string"}}
}))]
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
    #[schemars(length(min = 71, max = 71), regex(pattern = r"^sha256:[0-9a-f]{64}$"))]
    pub expected_source_state_digest: Option<String>,
    /// Optional PG-native admission-generation CAS. With explicit consumer release,
    /// only the age threshold is retired; source and generation CAS still apply.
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
            if self.expected_source_state_digest.is_none() {
                return Err(invalid("age24Fence requires source CAS", "age24Fence"));
            }
            if age.activity_generation < 0
                || (age.activity_generation == 0) != age.last_created_ms.is_none()
                || age.last_created_ms.is_some_and(|t| t < 0)
            {
                return Err(invalid(
                    "invalid age24Fence generation witness",
                    "age24Fence",
                ));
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
#[schemars(extend("oneOf" = [
    {"properties":{"closureDisposition":{"const":"removed"},"removed":{"const":true},
                   "sourceStateDigest":{"type":"string"}},"required":["sourceStateDigest"]},
    {"properties":{"closureDisposition":{"const":"already_closed"},"removed":{"const":false}}},
    {"properties":{"closureDisposition":{"const":"already_absent"},"removed":{"const":false}},
     "not":{"required":["sourceStateDigest"]}},
    {"properties":{"closureDisposition":{"const":"recovered_missing"}}}
]))]
pub struct WorkspaceCloseResult {
    pub workspace_id: String,
    /// Compatibility flag: true only when this call physically removed the Workspace.
    pub removed: bool,
    /// How Runtime proved or completed the closed state.
    pub closure_disposition: WorkspaceClosureDisposition,
    #[serde(skip_serializing_if = "Option::is_none")]
    #[schemars(length(min = 71, max = 71), regex(pattern = r"^sha256:[0-9a-f]{64}$"))]
    pub source_state_digest: Option<String>,
}
