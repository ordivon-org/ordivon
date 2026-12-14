//! Original Universal Runtime wire contracts, decomposed by independently observable capability.
//! All original type names, serialization, shape validation and consumer imports remain stable.
use super::{
    invalid, parse_sha256_digest, validate_id, validate_relative_path, UniversalExecError,
    MAX_WORKSPACE_IO_BYTES, UNIVERSAL_EXEC_SCHEMA_VERSION, WORKSPACE_ID_MAX_LENGTH,
    WORKSPACE_ID_MIN_LENGTH, WORKSPACE_ID_PATTERN,
};

mod workspace_identity;
pub use workspace_identity::GitWorkspaceCreateRequest;

mod workspace_lifecycle;
pub(crate) use workspace_lifecycle::WorkspaceRecord;
pub use workspace_lifecycle::{
    CompactWorkspaceOpenResult, WorkspaceAge24Fence, WorkspaceCloseRequest, WorkspaceCloseResult,
    WorkspaceClosureDisposition,
};

mod workspace_content;
pub use workspace_content::{
    CompactWorkspaceReadResult, CompactWorkspaceSliceResult, WorkspaceContentMetadata,
    WorkspaceContentReadResult, WorkspaceContentRequest, WorkspaceFileMetadata,
    WorkspaceFileReadResult, WorkspaceFileRequest, WorkspaceImageHeaderEvidence,
    WorkspaceImageMediaType, WorkspaceReadRequest, WorkspaceReadSliceRequest,
};
pub(crate) use workspace_content::{
    WorkspaceReadResult, WorkspaceReadSliceResult, WorkspaceWriteRequest, WorkspaceWriteResult,
};

mod workspace_change;
pub(crate) use workspace_change::WorkspaceDiffResult;
pub use workspace_change::{
    CompactWorkspaceDiffResult, WorkspaceChangeCursor, WorkspaceChangeEntry, WorkspaceChangeKind,
    WorkspaceChangePageRequest, WorkspaceChangePageResult, WorkspaceDiffRequest,
    WorkspaceRenamedPath, MAX_WORKSPACE_CHANGE_PAGE_ENTRIES,
};

mod workspace_mutation;
pub use workspace_mutation::{
    WorkspaceMutateRequest, WorkspaceMutateResult, WorkspaceMutation, WorkspaceMutationMode,
    WorkspaceMutationResult,
};

mod runner_protocol;
pub(crate) use runner_protocol::{
    CapturedOutput, RunnerExecutionStep, RunnerHostDependencyCommitment, RunnerInputCommitment,
    RunnerIssuerSpawnFence, RunnerPayloadConfig, RunnerProgress, RunnerRequest, RunnerResult,
    RunnerStartEvidence, RunnerStepResult, RunnerTerminalStatus,
};

fn is_false(value: &bool) -> bool {
    !*value
}

fn default_schema_version() -> u32 {
    UNIVERSAL_EXEC_SCHEMA_VERSION
}

fn require_schema(version: u32) -> Result<(), UniversalExecError> {
    if version != UNIVERSAL_EXEC_SCHEMA_VERSION {
        return Err(invalid(
            "unsupported universal executor schema version",
            "schemaVersion",
        ));
    }
    Ok(())
}

fn require_workspace_max_bytes(max_bytes: u64) -> Result<(), UniversalExecError> {
    if !(1..=MAX_WORKSPACE_IO_BYTES).contains(&max_bytes) {
        return Err(invalid(
            format!("maxBytes must be in 1..={MAX_WORKSPACE_IO_BYTES}"),
            "maxBytes",
        ));
    }
    Ok(())
}

fn valid_digest(value: &str) -> bool {
    parse_sha256_digest(value).is_some()
}

#[test]
fn workspace_max_bytes_matches_the_inclusive_wire_range() {
    use serde_json::{json, Value};

    fn check<T: serde::de::DeserializeOwned>(
        mut input: Value,
        validate: fn(&T) -> Result<(), UniversalExecError>,
    ) {
        for (n, accepted) in [
            (0, false),
            (1, true),
            (MAX_WORKSPACE_IO_BYTES, true),
            (MAX_WORKSPACE_IO_BYTES + 1, false),
            (u64::MAX, false),
        ] {
            input["maxBytes"] = json!(n);
            let request: T = serde_json::from_value(input.clone()).unwrap();
            let result = validate(&request);
            if accepted {
                result.unwrap();
            } else {
                assert_eq!(result.unwrap_err().field.as_deref(), Some("maxBytes"));
            }
        }
    }

    let mut input = json!({"schemaVersion": 1, "workspaceId": "ws-read"});
    check(input.clone(), WorkspaceDiffRequest::validate_shape);
    let mut page = input.clone();
    page["limit"] = json!(1);
    check(page, WorkspaceChangePageRequest::validate_shape);

    input["relativePath"] = json!("src/lib.rs");
    check(input.clone(), WorkspaceReadRequest::validate_shape);
    check(input.clone(), WorkspaceReadSliceRequest::validate_shape);
    input["expectedDigest"] = json!(format!("sha256:{}", "0".repeat(64)));
    check(input.clone(), WorkspaceContentRequest::validate_shape);
    check(input, WorkspaceFileRequest::validate_shape);
}
