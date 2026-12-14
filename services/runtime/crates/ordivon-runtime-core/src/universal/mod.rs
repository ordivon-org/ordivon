mod config;
mod error;
mod fsutil;
mod mutation;
mod projection;
mod resource_receipt;
#[cfg(unix)]
mod runner;
mod types;
mod workspace;
#[cfg(windows)]
pub(crate) use workspace::git_cli_path;

pub use config::{UniversalExecutorConfig, MAX_WORKSPACE_IO_BYTES, UNIVERSAL_EXEC_SCHEMA_VERSION};
pub use error::{UniversalExecError, UniversalExecErrorCode};
#[cfg(unix)]
pub(crate) use fsutil::lock_attempt_spawn_fence;
pub use fsutil::{
    ENVIRONMENT_VARIABLE_NAME_PATTERN, WORKSPACE_ID_MAX_LENGTH, WORKSPACE_ID_MIN_LENGTH,
    WORKSPACE_ID_PATTERN,
};
pub(crate) use mutation::ensure_workspace_mutation_quiescent;
pub use mutation::mutate_workspace;
pub(crate) use mutation::read_workspace_slice;
pub(crate) use projection::create_git_workspace;
pub use projection::{
    read_workspace_slice_compact, read_workspace_text_compact, workspace_diff_compact,
};
#[cfg(unix)]
pub use runner::run_job_runner;
pub use types::{
    CompactWorkspaceDiffResult, CompactWorkspaceOpenResult, CompactWorkspaceReadResult,
    CompactWorkspaceSliceResult, GitWorkspaceCreateRequest, WorkspaceAge24Fence,
    WorkspaceChangeCursor, WorkspaceChangeEntry, WorkspaceChangeKind, WorkspaceChangePageRequest,
    WorkspaceChangePageResult, WorkspaceCloseRequest, WorkspaceCloseResult,
    WorkspaceClosureDisposition, WorkspaceContentMetadata, WorkspaceContentReadResult,
    WorkspaceContentRequest, WorkspaceDiffRequest, WorkspaceFileMetadata, WorkspaceFileReadResult,
    WorkspaceFileRequest, WorkspaceImageHeaderEvidence, WorkspaceImageMediaType,
    WorkspaceMutateRequest, WorkspaceMutateResult, WorkspaceMutation, WorkspaceMutationMode,
    WorkspaceMutationResult, WorkspaceReadRequest, WorkspaceReadSliceRequest, WorkspaceRenamedPath,
    MAX_WORKSPACE_CHANGE_PAGE_ENTRIES,
};
pub(crate) use types::{
    WorkspaceDiffResult, WorkspaceReadResult, WorkspaceReadSliceResult, WorkspaceRecord,
    WorkspaceWriteRequest, WorkspaceWriteResult,
};
#[cfg(any(feature = "runtime-contract", test))]
pub use workspace::workspace_source_state_digest;
pub(crate) use workspace::{
    create_git_workspace_record, load_workspace_record, prepare_git_workspace_record,
    publish_prepared_git_workspace, read_workspace_text, workspace_diff,
};
pub use workspace::{read_workspace_content, read_workspace_file, workspace_changes_page};
pub(crate) use workspace::{
    remove_git_workspace, remove_git_workspace_checked, write_workspace_text,
};

pub(crate) use config::canonical_directory;
pub(crate) use fsutil::{
    invalid, io_error, now_unix_ms, open_active_preview_beneath, open_directory_nofollow,
    open_regular_file_beneath, parse_sha256_digest, rename_path_durable, sha256_bytes, sha256_file,
    sync_directory, validate_env, validate_exec_payload, validate_id, validate_relative_path,
    write_bytes_atomic, write_bytes_atomic_if_absent, write_json_atomic,
};
#[cfg(test)]
pub(crate) use fsutil::{
    linux_exec_payload_limit_bytes, linux_exec_string_limit_bytes, validate_args,
};
#[cfg(test)]
pub(crate) use resource_receipt::{
    parse_cgroup_cpu_stat, parse_cgroup_io_stat, parse_cgroup_memory_events, CgroupCpuUsage,
    CgroupIoUsage, CgroupMemoryEvents, CgroupMemoryUsage,
};
pub(crate) use resource_receipt::{
    write_resource_receipt_from_cgroup_root, RunnerResourceReceipt, RESOURCE_RECEIPT_FILE,
    RESOURCE_RECEIPT_PROVIDER_LINUX_CGROUP_V2, RESOURCE_RECEIPT_SCHEMA_VERSION,
    RESOURCE_RECEIPT_SCOPE_ATTEMPT_CGROUP,
};
#[cfg(unix)]
pub(crate) use types::RunnerStepResult;
pub(crate) use types::{
    CapturedOutput, RunnerExecutionStep, RunnerHostDependencyCommitment, RunnerInputCommitment,
    RunnerIssuerSpawnFence, RunnerPayloadConfig, RunnerProgress, RunnerRequest, RunnerResult,
    RunnerStartEvidence, RunnerTerminalStatus,
};
#[cfg(feature = "runtime-contract")]
pub(crate) use workspace::resolve_workspace_cwd;
#[cfg(feature = "postgres-registry-admission")]
pub(crate) use workspace::MAX_DIRTY_PATHS;
pub(crate) use workspace::{
    list_open_workspace_record_inventory, preflight_workspace_write_path, remove_workspace_file,
    resolve_existing_workspace_path, workspace_cleanup_dependents, workspace_dirty_paths,
    workspace_git_common_dir_at, workspace_head_and_dirty_at, WorkspaceHeadMode,
};
#[cfg(feature = "operator-tools")]
pub(crate) use workspace::{workspace_change_projection_at, workspace_head_revision_at};
// Scoped read-set hashing uses portable Git/filesystem logic. The Windows
// consumer must not silently lose the original source-continuity commitment.
pub(crate) use workspace::workspace_source_readset_digest_at;
#[cfg(unix)]
pub(crate) use workspace::workspace_source_state_digest_at;

// These fixtures execute the Linux systemd/cgroup Runner and Unix file
// permissions; they cannot be compiled as Windows-native unit tests.
// Keep all existing Linux verification unchanged.
#[cfg(all(test, unix))]
mod tests;
