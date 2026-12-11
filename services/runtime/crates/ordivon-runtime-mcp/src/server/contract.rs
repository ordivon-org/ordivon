/// Pinned MCP tool-input schema version. Omitted `schemaVersion` defaults to
/// the current pinned version so external clients (which do not read the
/// `const` pin) can call tools without carrying an internal version field;
/// explicit non-pinned values are still rejected by handlers.
fn default_schema_version() -> u32 {
    1
}

#[allow(dead_code)]
#[derive(JsonSchema)]
#[schemars(extend("pattern" = ENVIRONMENT_VARIABLE_NAME_PATTERN))]
struct EnvironmentVariableNameSchema(String);

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceOpenRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    // The caller must allocate this stable logical identity BEFORE the first
    // physical open request. Response loss is UNKNOWN; read back via
    // workspace.get on the SAME ID rather than retrying an unkeyed mutation.
    #[schemars(length(min = WORKSPACE_ID_MIN_LENGTH, max = WORKSPACE_ID_MAX_LENGTH), regex(pattern = WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    pub source_repo: String,
    pub source_revision: String,
}

impl WorkspaceOpenRequest {
    fn bind(self) -> GitWorkspaceCreateRequest {
        GitWorkspaceCreateRequest {
            schema_version: self.schema_version,
            workspace_id: self.workspace_id,
            source_repo: self.source_repo,
            source_revision: self.source_revision,
        }
    }
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum WorkspaceReadMode {
    Full,
    Slice,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceReadRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = WORKSPACE_ID_MIN_LENGTH, max = WORKSPACE_ID_MAX_LENGTH), regex(pattern = WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    pub relative_path: String,
    pub mode: WorkspaceReadMode,
    #[serde(default)]
    pub offset: u64,
    #[schemars(range(min = 1, max = MAX_WORKSPACE_IO_BYTES))]
    pub max_bytes: u64,
}

#[derive(Clone, Debug, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct WorkspaceReadResult {
    pub content: String,
    pub digest: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub file_byte_length: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub eof: Option<bool>,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceFileToolRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = WORKSPACE_ID_MIN_LENGTH, max = WORKSPACE_ID_MAX_LENGTH), regex(pattern = WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    pub relative_path: String,
    #[schemars(regex(pattern = r"^sha256:[0-9a-f]{64}$"))]
    pub expected_digest: String,
    #[schemars(range(min = 1, max = MAX_WORKSPACE_IO_BYTES))]
    pub max_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(length(min = 1, max = 256))]
    pub media_type: Option<String>,
}

#[derive(Clone, Debug, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct WorkspaceFileProjectionMetadata {
    pub workspace_id: String,
    pub relative_path: String,
    pub digest: String,
    pub byte_length: u64,
    pub media_type: String,
    pub media_type_standing: String,
    pub resource_uri: String,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceDiffRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = WORKSPACE_ID_MIN_LENGTH, max = WORKSPACE_ID_MAX_LENGTH), regex(pattern = WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    #[schemars(range(min = 1, max = MAX_WORKSPACE_IO_BYTES))]
    pub max_bytes: u64,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct JobGetRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    pub job_id: String,
    #[serde(default = "default_task_get_event_limit")]
    #[schemars(range(min = 1, max = MAX_INSPECTION_EVENT_LIMIT))]
    pub event_limit: u32,
}

fn default_task_get_event_limit() -> u32 {
    DEFAULT_INSPECTION_EVENT_LIMIT
}

#[derive(Clone, Debug, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ArtifactContentProjectionMetadata {
    pub job_id: String,
    pub artifact_id: String,
    pub digest: String,
    pub byte_length: u64,
    pub truncated: bool,
    pub registered_media_type: String,
    pub media_type: String,
    pub media_type_standing: String,
    pub resource_uri: String,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct RuntimeDescribeRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
}

#[derive(Clone, Debug, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct RuntimeDescribeResult {
    pub schema_version: u32,
    pub node: RuntimeNodeIdentity,
    pub global_execution_limit: u32,
    pub default_runtime_ms: u64,
    pub max_runtime_ms: u64,
    pub max_output_bytes: u64,
    pub allowed_executable_roots: Vec<String>,
    pub input_authorities: Vec<String>,
    pub credential_authorities: Vec<String>,
    pub credential_materialization_bindings: Vec<String>,
    pub input_ingress_authorities: Vec<String>,
    pub targets: Vec<RuntimeExecutionTargetCapability>,
    pub structured_release_configured: bool,
}

impl RuntimeDescribeResult {
    fn from_capabilities(
        capabilities: RuntimeCapabilities,
        global_execution_limit: u32,
        structured_release_configured: bool,
        input_ingress_authorities: Vec<String>,
        credential_materialization_bindings: Vec<String>,
    ) -> Self {
        Self {
            schema_version: capabilities.schema_version,
            node: capabilities.node,
            global_execution_limit,
            default_runtime_ms: capabilities.default_runtime_ms,
            max_runtime_ms: capabilities.max_runtime_ms,
            max_output_bytes: capabilities.max_output_bytes,
            allowed_executable_roots: capabilities.allowed_executable_roots,
            input_authorities: capabilities.input_authorities,
            credential_authorities: capabilities.credential_authorities,
            credential_materialization_bindings,
            input_ingress_authorities,
            targets: capabilities.targets,
            structured_release_configured,
        }
    }
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct CredentialMaterializationToolRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = CLIENT_REQUEST_ID_MIN_LENGTH, max = CLIENT_REQUEST_ID_MAX_LENGTH), extend("pattern" = CLIENT_REQUEST_ID_PATTERN))]
    pub client_request_id: String,
    #[schemars(length(min = 1, max = 128), regex(pattern = "^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"))]
    pub binding: String,
}

#[derive(Clone, Debug, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct CredentialMaterializationToolResult {
    pub schema_version: u32,
    pub kind: String,
    pub binding: String,
    pub disposition: String,
    pub endpoint_count: u32,
    pub bytes: u64,
    pub secret_values_returned: bool,
    pub secret_digests_returned: bool,
    pub non_claims: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct CredentialMaterializationExecutionConfig {
    pub bindings: BTreeMap<String, Vec<String>>,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct RuntimeReleaseApplyToolRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = CLIENT_REQUEST_ID_MIN_LENGTH, max = CLIENT_REQUEST_ID_MAX_LENGTH), extend("pattern" = CLIENT_REQUEST_ID_PATTERN))]
    pub client_request_id: String,
    #[schemars(length(min = WORKSPACE_ID_MIN_LENGTH, max = WORKSPACE_ID_MAX_LENGTH), regex(pattern = WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    pub commit: String,
    pub candidate_manifest_digest: String,
    #[schemars(range(min = 1))]
    pub expected_tool_count: u32,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct RuntimeReleaseGetToolRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = CLIENT_REQUEST_ID_MIN_LENGTH, max = CLIENT_REQUEST_ID_MAX_LENGTH), extend("pattern" = CLIENT_REQUEST_ID_PATTERN))]
    pub client_request_id: String,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct InputIngressFilePayload {
    #[serde(rename = "download_url")]
    #[schemars(rename = "download_url")]
    pub download_url: String,
    #[serde(rename = "file_id")]
    #[schemars(rename = "file_id")]
    pub file_id: String,
    #[serde(default, rename = "file_name", skip_serializing_if = "Option::is_none")]
    #[schemars(rename = "file_name")]
    pub file_name: Option<String>,
    #[serde(default, rename = "mime_type", skip_serializing_if = "Option::is_none")]
    #[schemars(rename = "mime_type")]
    pub mime_type: Option<String>,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct InputIngressToolRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = CLIENT_REQUEST_ID_MIN_LENGTH, max = CLIENT_REQUEST_ID_MAX_LENGTH), extend("pattern" = CLIENT_REQUEST_ID_PATTERN))]
    pub client_request_id: String,
    pub authority: String,
    pub relative_object: String,
    pub expected_sha256: String,
    #[schemars(range(min = 1))]
    pub expected_size_bytes: u64,
    pub file: InputIngressFilePayload,
}

#[derive(Clone, Debug, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct InputIngressToolResult {
    pub schema_version: u32,
    pub kind: String,
    pub authority: String,
    pub relative_object: String,
    pub expected_sha256: String,
    pub expected_size_bytes: u64,
    pub host_file_reference_digest: String,
    pub source_identity_standing: String,
    pub workstation_receipt: serde_json::Value,
    pub non_claims: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct InputIngressExecutionConfig {
    pub staging_root: PathBuf,
    pub workstation_tool: PathBuf,
    pub workstation_config: PathBuf,
    pub workstation_carrier: String,
    pub authorities: Vec<String>,
    pub download_hosts: Vec<String>,
    pub max_bytes: u64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum RuntimeReleaseExecutionPlatform {
    LocalLinux,
    WindowsNative,
}

impl RuntimeReleaseExecutionPlatform {
    pub fn current_host() -> Self {
        if cfg!(windows) {
            Self::WindowsNative
        } else {
            Self::LocalLinux
        }
    }

    fn candidate_deployer_name(self) -> &'static str {
        match self {
            Self::LocalLinux => "ordivon-runtime-deploy",
            Self::WindowsNative => "ordivon-runtime-windows-deploy.exe",
        }
    }

    fn execution_target(self) -> ExecutionTarget {
        match self {
            Self::LocalLinux => ExecutionTarget::LocalLinux,
            Self::WindowsNative => ExecutionTarget::WindowsNative,
        }
    }

    fn windows_authority(self) -> WindowsAuthority {
        match self {
            Self::LocalLinux => WindowsAuthority::Limited,
            Self::WindowsNative => WindowsAuthority::Elevated,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
struct RuntimeReleaseSourceIdentity {
    owner_root: PathBuf,
    git_root: PathBuf,
    owner_prefix: PathBuf,
}

fn runtime_release_git_text(source_repo: &std::path::Path, args: &[&str]) -> Result<String, String> {
    let output = std::process::Command::new("git")
        .arg("-C")
        .arg(source_repo)
        .args(args)
        .output()
        .map_err(|error| format!("cannot execute Git for Runtime release source: {error}"))?;
    if !output.status.success() {
        return Err(format!(
            "Git Runtime release source query failed: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

fn runtime_release_source_identity(
    source_repo: &std::path::Path,
) -> Result<RuntimeReleaseSourceIdentity, String> {
    let owner_root = std::fs::canonicalize(source_repo)
        .map_err(|error| format!("cannot canonicalize Runtime release owner: {error}"))?;
    let git_root = PathBuf::from(runtime_release_git_text(
        &owner_root,
        &["rev-parse", "--show-toplevel"],
    )?);
    let git_root = std::fs::canonicalize(&git_root)
        .map_err(|error| format!("cannot canonicalize Runtime release Git root: {error}"))?;
    let prefix = runtime_release_git_text(&owner_root, &["rev-parse", "--show-prefix"])?;
    let owner_prefix = PathBuf::from(prefix.trim_end_matches('/'));
    let expected_owner = std::fs::canonicalize(git_root.join(&owner_prefix))
        .map_err(|error| format!("cannot resolve Runtime release owner prefix: {error}"))?;
    if expected_owner != owner_root {
        return Err("Runtime release owner does not match its Git prefix".to_string());
    }
    Ok(RuntimeReleaseSourceIdentity {
        owner_root,
        git_root,
        owner_prefix,
    })
}

fn runtime_release_owner_commit(
    source_repo: &std::path::Path,
    revision: &str,
) -> Result<String, String> {
    let identity = runtime_release_source_identity(source_repo)?;
    let exact = runtime_release_git_text(
        &identity.owner_root,
        &["rev-parse", "--verify", &format!("{revision}^{{commit}}")],
    )?;
    if identity.owner_prefix.as_os_str().is_empty() {
        return Ok(exact);
    }
    let owner = runtime_release_git_text(
        &identity.owner_root,
        &["log", "-1", "--format=%H", &exact, "--", "."],
    )?;
    if owner.len() != 40 || !owner.bytes().all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase()) {
        return Err("Runtime release revision has no exact owner commit".to_string());
    }
    Ok(owner)
}

#[derive(Clone, Debug)]
pub struct RuntimeReleaseExecutionConfig {
    pub platform: RuntimeReleaseExecutionPlatform,
    pub source_repo: PathBuf,
    pub install_dir: PathBuf,
    pub database: PathBuf,
    pub env_file: PathBuf,
    pub receipt_root: PathBuf,
    pub service_name: String,
    pub broker_service_name: Option<String>,
    pub required_ref: String,
    pub timeout_ms: u64,
}

impl RuntimeReleaseExecutionConfig {
    fn candidate_dir(&self, commit: &str) -> PathBuf {
        self.source_repo
            .join("target")
            .join("ordivon-release-candidates")
            .join(commit)
            .join("release")
    }

    fn candidate_deployer(&self, commit: &str) -> PathBuf {
        self.candidate_dir(commit)
            .join(self.platform.candidate_deployer_name())
    }

    fn execution_target(&self) -> ExecutionTarget {
        self.platform.execution_target()
    }

    fn windows_authority(&self) -> WindowsAuthority {
        self.platform.windows_authority()
    }
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceChangesRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = WORKSPACE_ID_MIN_LENGTH, max = WORKSPACE_ID_MAX_LENGTH), regex(pattern = WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    #[serde(default = "default_change_page_limit")]
    #[schemars(range(min = 1, max = MAX_WORKSPACE_CHANGE_PAGE_ENTRIES))]
    pub limit: u32,
    #[serde(default = "default_change_page_bytes")]
    #[schemars(range(min = 1, max = MAX_WORKSPACE_IO_BYTES))]
    pub max_bytes: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cursor: Option<WorkspaceChangeCursor>,
}

fn default_change_page_limit() -> u32 {
    64
}

fn default_change_page_bytes() -> u64 {
    256 * 1024
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceExecRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = CLIENT_REQUEST_ID_MIN_LENGTH, max = CLIENT_REQUEST_ID_MAX_LENGTH), extend("pattern" = CLIENT_REQUEST_ID_PATTERN))]
    pub client_request_id: String,
    pub execution: ExecutionProposal,
    /// Maximum time this MCP call waits for observation before returning. This does not
    /// change the Job execution timeout; use `execution.timeoutMs` for that limit.
    #[serde(default = "default_exec_wait_ms")]
    #[schemars(range(max = MAX_TASK_WAIT_MS))]
    pub wait_ms: u64,
    /// Maximum retained stdout bytes included in this MCP response tail (0..=65536).
    /// This does not change Job output retention; use `execution.stdoutLimitBytes` for that.
    #[serde(default = "default_exec_tail_bytes")]
    #[schemars(range(max = MAX_TASK_TAIL_BYTES))]
    pub stdout_tail_bytes: u64,
    /// Maximum retained stderr bytes included in this MCP response tail (0..=65536).
    /// This does not change Job output retention; use `execution.stderrLimitBytes` for that.
    #[serde(default = "default_exec_tail_bytes")]
    #[schemars(range(max = MAX_TASK_TAIL_BYTES))]
    pub stderr_tail_bytes: u64,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceExecBoundExecution {
    #[schemars(length(min = WORKSPACE_ID_MIN_LENGTH, max = WORKSPACE_ID_MAX_LENGTH), regex(pattern = WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    /// Absolute host path to the executable; PATH lookup is intentionally not performed.
    pub executable: String,
    #[serde(default)]
    pub args: Vec<String>,
    /// Working directory relative to the Workspace root.
    pub cwd_relative: String,
    #[serde(default)]
    #[schemars(with = "BTreeMap<EnvironmentVariableNameSchema, String>")]
    pub env: BTreeMap<String, String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(range(min = 1))]
    pub timeout_ms: Option<u64>,
    /// Maximum stdout bytes Runtime retains for the Job/Attempt. This is durable output
    /// capture, not the response tail returned by the admitting MCP call; callers tune that
    /// separately with top-level `stdoutTailBytes`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(range(min = 1))]
    pub stdout_limit_bytes: Option<u64>,
    /// Maximum stderr bytes Runtime retains for the Job/Attempt. This is durable output
    /// capture, not the response tail returned by the admitting MCP call; callers tune that
    /// separately with top-level `stderrTailBytes`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(range(min = 1))]
    pub stderr_limit_bytes: Option<u64>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub steps: Vec<ExecutionStepProposal>,
    #[serde(default, skip_serializing_if = "ExecutionBudgetProposal::is_empty")]
    pub budget: ExecutionBudgetProposal,
    #[serde(default)]
    pub execution_target: ExecutionTarget,
    #[serde(default)]
    pub windows_authority: WindowsAuthority,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub foreign_references: Vec<ForeignReference>,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceExecBoundRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = CLIENT_REQUEST_ID_MIN_LENGTH, max = CLIENT_REQUEST_ID_MAX_LENGTH), extend("pattern" = CLIENT_REQUEST_ID_PATTERN))]
    pub client_request_id: String,
    pub execution: WorkspaceExecBoundExecution,
    #[schemars(length(min = 1))]
    pub inputs: Vec<InputBindingRequest>,
    /// Maximum time this MCP call waits for observation before returning. This does not
    /// change the Job execution timeout; use `execution.timeoutMs` for that limit.
    #[serde(default = "default_exec_wait_ms")]
    #[schemars(range(max = MAX_TASK_WAIT_MS))]
    pub wait_ms: u64,
    /// Maximum retained stdout bytes included in this MCP response tail (0..=65536).
    /// This does not change Job output retention; use `execution.stdoutLimitBytes` for that.
    #[serde(default = "default_exec_tail_bytes")]
    #[schemars(range(max = MAX_TASK_TAIL_BYTES))]
    pub stdout_tail_bytes: u64,
    /// Maximum retained stderr bytes included in this MCP response tail (0..=65536).
    /// This does not change Job output retention; use `execution.stderrLimitBytes` for that.
    #[serde(default = "default_exec_tail_bytes")]
    #[schemars(range(max = MAX_TASK_TAIL_BYTES))]
    pub stderr_tail_bytes: u64,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceExecCredentialBoundRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = CLIENT_REQUEST_ID_MIN_LENGTH, max = CLIENT_REQUEST_ID_MAX_LENGTH), extend("pattern" = CLIENT_REQUEST_ID_PATTERN))]
    pub client_request_id: String,
    pub execution: WorkspaceExecBoundExecution,
    #[schemars(length(min = 1))]
    pub credentials: Vec<CredentialBindingRequest>,
    #[serde(default = "default_exec_wait_ms")]
    #[schemars(range(max = MAX_TASK_WAIT_MS))]
    pub wait_ms: u64,
    #[serde(default = "default_exec_tail_bytes")]
    #[schemars(range(max = MAX_TASK_TAIL_BYTES))]
    pub stdout_tail_bytes: u64,
    #[serde(default = "default_exec_tail_bytes")]
    #[schemars(range(max = MAX_TASK_TAIL_BYTES))]
    pub stderr_tail_bytes: u64,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceExecPlanInput {
    #[schemars(length(min = WORKSPACE_ID_MIN_LENGTH, max = WORKSPACE_ID_MAX_LENGTH), regex(pattern = WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    #[schemars(length(min = 1))]
    pub steps: Vec<ExecutionStepProposal>,
    /// Optional Job-wide deadline. The fully explicit legacy request shape preserves its
    /// historical step-sum identity; every proposal-shaped omission delegates to Runtime.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(range(min = 1))]
    pub timeout_ms: Option<u64>,
    /// Maximum stdout bytes Runtime retains for the Job/Attempt. This is durable output
    /// capture, not the response tail returned by the admitting MCP call; callers tune that
    /// separately with top-level `stdoutTailBytes`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(range(min = 1))]
    pub stdout_limit_bytes: Option<u64>,
    /// Maximum stderr bytes Runtime retains for the Job/Attempt. This is durable output
    /// capture, not the response tail returned by the admitting MCP call; callers tune that
    /// separately with top-level `stderrTailBytes`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[schemars(range(min = 1))]
    pub stderr_limit_bytes: Option<u64>,
    #[serde(default, skip_serializing_if = "ExecutionBudgetProposal::is_empty")]
    pub budget: ExecutionBudgetProposal,
    #[serde(default)]
    pub execution_profile: ExecutionProfile,
    #[serde(default)]
    pub execution_target: ExecutionTarget,
    #[serde(default)]
    pub windows_authority: WindowsAuthority,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub windows_context: Option<WindowsExecutionContextRequest>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub foreign_references: Vec<ForeignReference>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub host_dependencies: Vec<HostDependencyBinding>,
}

#[derive(Clone, Debug, Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkspaceExecPlanRequest {
    #[schemars(range(min = 1, max = 1), extend("const" = 1))]
    #[serde(default = "default_schema_version")]
    pub schema_version: u32,
    #[schemars(length(min = CLIENT_REQUEST_ID_MIN_LENGTH, max = CLIENT_REQUEST_ID_MAX_LENGTH), extend("pattern" = CLIENT_REQUEST_ID_PATTERN))]
    pub client_request_id: String,
    pub execution: WorkspaceExecPlanInput,
    /// Maximum time this MCP call waits for observation before returning. This does not
    /// change the Job execution timeout; use `execution.timeoutMs` for that limit.
    #[serde(default = "default_exec_wait_ms")]
    #[schemars(range(max = MAX_TASK_WAIT_MS))]
    pub wait_ms: u64,
    /// Maximum retained stdout bytes included in this MCP response tail (0..=65536).
    /// This does not change Job output retention; use `execution.stdoutLimitBytes` for that.
    #[serde(default = "default_exec_tail_bytes")]
    #[schemars(range(max = MAX_TASK_TAIL_BYTES))]
    pub stdout_tail_bytes: u64,
    /// Maximum retained stderr bytes included in this MCP response tail (0..=65536).
    /// This does not change Job output retention; use `execution.stderrLimitBytes` for that.
    #[serde(default = "default_exec_tail_bytes")]
    #[schemars(range(max = MAX_TASK_TAIL_BYTES))]
    pub stderr_tail_bytes: u64,
}
