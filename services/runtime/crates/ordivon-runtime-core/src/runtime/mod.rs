mod admission_validation;
mod artifact_release_state;
mod build_target_contract;
#[cfg(target_os = "linux")]
mod storage_incremental;
mod storage_pressure;
#[cfg(target_os = "linux")]
pub use storage_incremental::inspect_incremental_cache;
mod workspace_headroom;
pub(crate) use artifact_release_state::ReleaseStateContract;
mod authority_contract;
mod control_primitives;
#[cfg(feature = "operator-tools")]
mod doctor;
#[cfg(feature = "transactional-runtime")]
mod engine;
mod error;
mod evidence;
#[allow(dead_code)]
mod execution_provider;
mod host_dependency;
#[cfg(feature = "transactional-runtime")]
mod inspection;
mod inspection_contract;
mod job_attempt_state;
#[cfg(feature = "runtime-contract")]
pub mod release_dispatch;
pub(crate) use job_attempt_state::AttemptLifecycleContract;
#[cfg(feature = "transactional-runtime")]
mod lifecycle_locks;
mod operation_circuit;
mod platform;
#[cfg(feature = "transactional-runtime")]
mod registry;
#[cfg(feature = "transactional-runtime")]
mod registry_storage;
#[cfg(feature = "operator-tools")]
mod repair;
mod reservation_state;
#[cfg(feature = "postgres-registry-admission")]
pub(crate) use reservation_state::ReservationContract;
mod supervisor;
mod types;
mod windows;
mod windows_authorization;
mod windows_broker;
mod workspace_state;

#[cfg(feature = "operator-tools")]
pub use doctor::{
    inspect_runtime, RuntimeDoctorAttemptState, RuntimeDoctorCapacityHolder, RuntimeDoctorCase,
    RuntimeDoctorConfig, RuntimeDoctorJobState, RuntimeDoctorProposal, RuntimeDoctorReport,
    RuntimeDoctorReservationState, RuntimeDoctorSummary, RUNTIME_DOCTOR_SCHEMA_VERSION,
};
#[cfg(feature = "transactional-runtime")]
pub use engine::{ReconciliationFailure, ReconciliationReport, Runtime, RuntimeConfig};
pub use error::{RuntimeCapacity, RuntimeError, RuntimeErrorCode, RuntimeResult};
#[cfg(feature = "transactional-runtime")]
pub const RUNTIME_MAX_MIGRATION_VERSION: i64 = registry::MAX_MIGRATION_VERSION;
#[cfg(feature = "transactional-runtime")]
pub use inspection::{inspect_job, RuntimeInspectionConfig};
#[cfg(feature = "operator-tools")]
pub use inspection::{
    inspect_registry, inspect_registry_activity, inspect_registry_archive,
    inspect_registry_markers, inspect_registry_status, inspect_registry_workspace_activity,
    inspect_runtime_release_effect, inspect_runtime_release_effect_owner, inspect_workspace,
    summarize_experience, RuntimeExperienceArtifactSummary, RuntimeExperienceCancellationSummary,
    RuntimeExperienceDispatchSummary, RuntimeExperienceDurationSummary,
    RuntimeExperienceJobSummary, RuntimeExperienceMechanicalLatencySummary,
    RuntimeExperienceRecoverySummary, RuntimeExperienceSummary, RuntimeOperatorActiveWorkspace,
    RuntimeOperatorArchiveClassification, RuntimeOperatorArchiveClosure,
    RuntimeOperatorArchiveInspection, RuntimeOperatorArchiveSample,
    RuntimeOperatorAttemptSupervisorOwner, RuntimeOperatorDashboardJob,
    RuntimeOperatorDashboardJobs, RuntimeOperatorRegistryActivityInspection,
    RuntimeOperatorRegistryInspection, RuntimeOperatorRegistryMarkersInspection,
    RuntimeOperatorRegistryStatusInspection, RuntimeOperatorReleaseEffectInspection,
    RuntimeOperatorWorkspaceActivity, RuntimeOperatorWorkspaceActivityInspection,
    RuntimeOperatorWorkspaceLastActivity, RuntimeOperatorWorkspaceMarker,
    RuntimeWorkspaceInspection, RuntimeWorkspaceInspectionConfig, RuntimeWorkspaceInspectionJob,
    DEFAULT_ARCHIVE_SAMPLE_LIMIT, DEFAULT_WORKSPACE_INSPECTION_JOB_LIMIT, MAX_ARCHIVE_SAMPLE_LIMIT,
    MAX_WORKSPACE_INSPECTION_JOB_LIMIT,
};
pub use inspection_contract::{
    RuntimeInspectionArtifactSummary, RuntimeInspectionAttempt, RuntimeInspectionCondition,
    RuntimeInspectionEpisodes, RuntimeInspectionEvent, RuntimeInspectionJob, RuntimeJobInspection,
    DEFAULT_INSPECTION_EVENT_LIMIT, MAX_INSPECTION_EVENT_LIMIT,
};
#[cfg(feature = "transactional-runtime")]
pub(crate) use registry::Registry;
#[cfg(feature = "transactional-runtime")]
pub use registry::RegistryConfig;
#[cfg(all(test, feature = "transactional-runtime"))]
pub(crate) use registry::{
    RUNTIME_CONDITION_RETIREMENT_MIGRATION_CHECKSUM, RUNTIME_MIGRATION_CHECKSUM,
    RUNTIME_ORPHAN_RECLAIM_MIGRATION_CHECKSUM, RUNTIME_ORPHAN_RECOVERY_MIGRATION_CHECKSUM,
    RUNTIME_TERMINAL_REPAIR_MIGRATION_CHECKSUM,
    RUNTIME_WORKSPACE_PATCH_RETIREMENT_MIGRATION_CHECKSUM,
};
#[cfg(feature = "operator-tools")]
pub use repair::{
    apply_runtime_repair, cancel_stale_recovery_required_attempt, recover_orphaned_runner_result,
    RuntimeOrphanResultRecoveryDisposition, RuntimeOrphanResultRecoveryReport,
    RuntimeOrphanResultRecoveryRequest, RuntimeRepairAction, RuntimeRepairActionKind,
    RuntimeRepairConfig, RuntimeRepairReport, RuntimeRepairRequest, RuntimeStaleCancelReport,
    RuntimeStaleCancelRequest, RUNTIME_REPAIR_SCHEMA_VERSION,
};
#[cfg(test)]
pub(crate) use types::operation_request_identity_digest;
pub(crate) use types::{
    credential_bound_proposal_request_identity_digest,
    input_bound_proposal_request_identity_digest, legacy_request_identity_digest_from_proposal,
    operation_request_identity_digest_from_plan, proposal_request_identity_digest,
    validate_client_request_id, validate_logical_id, AdmissionOutcome, AttemptRecord,
    CreatedAdmission, EffectiveInputBinding, InputAccessMode, JobProjection, JobRunRequest,
    ReservationRecord, RunnerIdentity, RuntimeArtifactRecord, RuntimeExecutionPlan,
    RuntimeExecutionStep, RuntimeJobRecord, RuntimeReleaseEffectBinding, SubmitRequest,
    UniversalExecutionRequest, UniversalExecutionStep, WindowsExecutionContext, WindowsTokenClass,
    CREDENTIAL_BOUND_PROPOSAL_IDENTITY_PREFIX, INPUT_BOUND_IDENTITY_PREFIX,
    INPUT_BOUND_PROPOSAL_IDENTITY_PREFIX, MAX_ARTIFACT_READ_BYTES, MAX_RUNTIME_LIST_LIMIT,
    PROPOSAL_IDENTITY_PREFIX, REQUEST_IDENTITY_PREFIX, RUNTIME_RELEASE_IDENTITY_PREFIX,
};
pub use types::{
    runtime_release_effect_id, runtime_release_request_identity_digest, ArtifactContentMetadata,
    ArtifactContentReadResult, ArtifactContentRequest, ArtifactDescriptor, ArtifactReadRequest,
    ArtifactReadResult, AttemptState, AttemptTerminationIntent, CredentialAuthority,
    CredentialBindingRequest, EffectiveExecutionLimits, EffectiveStepTimeout, ExecutionBudget,
    ExecutionBudgetProposal, ExecutionProfile, ExecutionProposal, ExecutionProviderContract,
    ExecutionProviderSnapshot, ExecutionStepProposal, ExecutionTarget, ForeignReference,
    HostDependencyBinding, InputAuthority, InputBindingRequest, JobCancelRequest, JobDesiredState,
    JobObservation, JobObserveRequest, JobObserveWaitUntil, JobResolution, JobRunProposal,
    ReservationState, RuntimeCapabilities, RuntimeDeliveryDisposition,
    RuntimeExecutionTargetCapability, RuntimeJobListCursor, RuntimeJobListRequest,
    RuntimeJobListResult, RuntimeJobSummary, RuntimeNodeIdentity, RuntimeNodePlatform,
    RuntimeReleaseAdmission, RuntimeReleaseContract, RuntimeReleaseDisposition,
    RuntimeReleaseGetRequest, RuntimeReleaseProjection, RuntimeReleaseRequest,
    RuntimeWorkspaceGetRequest, RuntimeWorkspaceIssue, RuntimeWorkspaceIssueStage,
    RuntimeWorkspaceListCursor, RuntimeWorkspaceListRequest, RuntimeWorkspaceListResult,
    RuntimeWorkspaceSummary, WindowsAuthority, WindowsExecutionContextRequest,
    WindowsExecutionIdentity, WindowsPayloadPrivilege, CLIENT_REQUEST_ID_MAX_LENGTH,
    CLIENT_REQUEST_ID_MIN_LENGTH, CLIENT_REQUEST_ID_PATTERN, LOGICAL_ID_MAX_LENGTH,
    LOGICAL_ID_MIN_LENGTH, LOGICAL_ID_PATTERN, MAX_TASK_TAIL_BYTES, MAX_TASK_WAIT_MS,
    RUNTIME_SCHEMA_VERSION,
};
#[cfg(not(any(test, feature = "operator-tools")))]
pub(crate) use types::{ArtifactRegistration, TerminalCommit};

#[cfg(any(test, feature = "operator-tools"))]
pub use types::{ArtifactRegistration, RuntimeInvariantViolation, TerminalCommit};
pub use windows::{
    materialize_windows_credential_binding, WindowsCredentialMaterializationObservation,
    WindowsExecutionConfig,
};
pub use windows_authorization::{WindowsElevatedCommandProfile, WindowsElevatedExecutionProfile};
pub use windows_broker::WindowsPrivilegedBrokerConfig;

#[cfg(all(test, feature = "transactional-runtime"))]
mod integration_tests;
#[cfg(all(test, feature = "transactional-runtime"))]
mod tests;

#[cfg(all(
    feature = "postgres-registry-admission",
    any(target_os = "linux", windows)
))]
pub mod pg_runtime;

pub use storage_pressure::observe_storage_pressure;
pub use workspace_headroom::WorkspaceHeadroomConfig;
