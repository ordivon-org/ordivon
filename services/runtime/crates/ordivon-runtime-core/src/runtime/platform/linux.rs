//! Linux-native systemd/cgroup launch, identity, and process-tree helpers for Runtime.
//!
//! This module is the Linux platform realization boundary. Shared Runtime Engine code should
//! consume these helpers through `runtime::platform`, not invoke systemd/cgroup tools directly.

use std::collections::BTreeMap;
use std::fs;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use super::super::supervisor::{SupervisorIdentity, SupervisorObservation, SupervisorUnitState};
use super::super::{AttemptRecord, RuntimeError, RuntimeErrorCode, RuntimeResult};
use crate::universal::UniversalExecutorConfig;

const SYSTEMCTL_OBSERVATION_TIMEOUT: Duration = Duration::from_secs(1);
const OBSERVATION_COMMAND_POLL: Duration = Duration::from_millis(10);

#[cfg(unix)]
fn is_executable_file(metadata: &fs::Metadata) -> bool {
    metadata.is_file() && metadata.permissions().mode() & 0o111 != 0
}

#[cfg(not(unix))]
fn is_executable_file(metadata: &fs::Metadata) -> bool {
    // Windows has no POSIX executable mode bit. CreateProcess admission still requires
    // a regular file plus the exact configured-root and digest checks below.
    metadata.is_file()
}

pub(crate) fn validate_executable(
    config: &UniversalExecutorConfig,
    value: &str,
    field: &str,
) -> RuntimeResult<PathBuf> {
    let path = Path::new(value);
    if !path.is_absolute() {
        return Err(RuntimeError::invalid(
            "executable must be an absolute path",
            field,
        ));
    }
    let canonical = fs::canonicalize(path).map_err(|error| {
        RuntimeError::new(
            RuntimeErrorCode::IoError,
            format!("canonicalize executable: {error}"),
            Some(field),
            false,
        )
    })?;
    let metadata = fs::metadata(&canonical).map_err(|error| {
        RuntimeError::new(
            RuntimeErrorCode::IoError,
            format!("inspect executable: {error}"),
            Some(field),
            false,
        )
    })?;
    if !is_executable_file(&metadata) {
        return Err(RuntimeError::invalid(
            "executable must resolve to an executable file",
            field,
        ));
    }
    let canonical_roots = config
        .allowed_executable_roots
        .iter()
        .map(|root| {
            fs::canonicalize(root).map_err(|error| io_error("canonicalize executable root", error))
        })
        .collect::<RuntimeResult<Vec<_>>>()?;
    let invocation_parent = path
        .parent()
        .ok_or_else(|| RuntimeError::invalid("executable must have an absolute parent", field))?;
    let canonical_invocation_parent = fs::canonicalize(invocation_parent).map_err(|error| {
        RuntimeError::new(
            RuntimeErrorCode::IoError,
            format!("canonicalize executable invocation parent: {error}"),
            Some(field),
            false,
        )
    })?;
    let invocation_allowed = canonical_roots
        .iter()
        .any(|root| canonical_invocation_parent.starts_with(root));
    let target_allowed = canonical_roots
        .iter()
        .any(|root| canonical.starts_with(root));
    if !invocation_allowed || !target_allowed {
        return Err(RuntimeError::new(
            RuntimeErrorCode::InvalidRequest,
            "executable invocation and target must both remain inside configured roots",
            Some(field),
            false,
        ));
    }
    // Preserve the caller-visible invocation path. The canonical target above owns
    // authority and digest validation; Runner executes that target with this path
    // restored as argv[0] so multicall/proxy executables retain their semantics.
    Ok(path.to_path_buf())
}

pub(crate) fn validate_runner(path: &Path) -> RuntimeResult<PathBuf> {
    let metadata = fs::symlink_metadata(path).map_err(|error| io_error("inspect Runner", error))?;
    if metadata.file_type().is_symlink() || !is_executable_file(&metadata) {
        return Err(RuntimeError::invalid(
            "Runner must be a non-symlink executable file",
            "runnerPath",
        ));
    }
    fs::canonicalize(path).map_err(|error| io_error("canonicalize Runner", error))
}

pub(crate) const CONTAINED_INPUT_ROOT: &str = "/run/ordivon/inputs";

pub(crate) struct SystemdRunSpec<'a> {
    pub(crate) unit_name: &'a str,
    pub(crate) runner: &'a Path,
    pub(crate) bundle_path: &'a Path,
    pub(crate) workspace_path: &'a Path,
    pub(crate) workspace_git_common_dir: Option<&'a Path>,
    pub(crate) cargo_target_mount: Option<&'a Path>,
    pub(crate) input_set_path: Option<&'a Path>,
    pub(crate) credential_source_root: Option<&'a Path>,
    pub(crate) credential_names: &'a [String],
    pub(crate) runtime_ceiling_ms: u64,
    pub(crate) budget: &'a super::super::ExecutionBudget,
    pub(crate) execution_profile: super::super::ExecutionProfile,
    pub(crate) environment: &'a BTreeMap<String, String>,
}

pub(crate) fn build_systemd_run_command(spec: &SystemdRunSpec<'_>) -> RuntimeResult<Command> {
    let unit_name = spec.unit_name;
    let runner = spec.runner;
    let bundle_path = spec.bundle_path;
    let workspace_path = spec.workspace_path;
    let workspace_git_common_dir = spec.workspace_git_common_dir;
    let input_set_path = spec.input_set_path;
    let credential_source_root = spec.credential_source_root;
    let credential_names = spec.credential_names;
    let runtime_ceiling_ms = spec.runtime_ceiling_ms;
    let budget = spec.budget;
    let execution_profile = spec.execution_profile;
    let environment = spec.environment;
    let mut command = Command::new("systemd-run");
    command
        .arg(format!("--unit={unit_name}"))
        // Matches NodeResources measurement of system.slice and its ancestors.
        // Make the target explicit instead of relying on systemd-run defaults.
        .arg("--slice=system.slice")
        .arg("--no-block")
        .args([
            "--property=Type=exec",
            "--property=CollectMode=inactive",
            "--property=KillMode=control-group",
            "--property=TimeoutStopSec=2s",
            "--property=SendSIGKILL=yes",
            "--property=StandardOutput=journal",
            "--property=StandardError=journal",
        ])
        .arg(format!("--property=RuntimeMaxSec={runtime_ceiling_ms}ms"));
    if let Some(memory_max_bytes) = budget.memory_max_bytes {
        command.arg(format!("--property=MemoryMax={memory_max_bytes}"));
    }
    if let Some(tasks_max) = budget.tasks_max {
        command.arg(format!("--property=TasksMax={tasks_max}"));
    }
    if let Some(cpu_quota_percent) = budget.cpu_quota_percent {
        command.arg(format!("--property=CPUQuota={cpu_quota_percent}%"));
    }

    if let Some(schedule) = &budget.scheduling {
        command.arg(format!(
            "--property=CPUWeight={}",
            (schedule.resources.cpu_millis / 10).clamp(1, 10000)
        ));
        if let Some(high) = schedule.memory_high_bytes {
            command.arg(format!("--property=MemoryHigh={high}"));
        }
        if let Some(weight) = schedule.io_weight {
            command.arg(format!("--property=IOWeight={weight}"));
        }
        let access = &schedule.workspace_access;
        if access.read_only || !access.write_paths.is_empty() {
            let mut readonly = vec![systemd_path_value(workspace_path)?];
            if let Some(common) = workspace_git_common_dir {
                readonly.push(systemd_path_value(common)?);
            }
            command.arg(format!("--property=ReadOnlyPaths={}", readonly.join(" ")));
            let mut writes = Vec::new();
            for relative in &access.write_paths {
                let path = fs::canonicalize(workspace_path.join(relative))
                    .map_err(|e| io_error("resolve scoped write directory", e))?;
                if !path.starts_with(workspace_path) {
                    return Err(RuntimeError::invalid(
                        "write path escaped Workspace",
                        "execution.budget.scheduling.workspaceAccess",
                    ));
                }
                writes.push(systemd_path_value(&path)?);
            }
            if !writes.is_empty() {
                command.arg(format!("--property=ReadWritePaths={}", writes.join(" ")));
            }
        }
    }
    match execution_profile {
        crate::runtime::ExecutionProfile::TrustedLocal => {
            append_trusted_environment(&mut command);
            if spec.environment.get("CARGO_TARGET_DIR").map(String::as_str)
                == Some(super::super::build_target_contract::TRUSTED_BUILD_TARGET_PRESENTATION)
                && spec.cargo_target_mount.is_none()
            {
                return Err(RuntimeError::invalid(
                    "trusted Cargo target requires its Workspace-private native mount",
                    "execution.environment.CARGO_TARGET_DIR",
                ));
            }
            if let Some(backing) = spec.cargo_target_mount {
                let backing = fs::canonicalize(backing)
                    .map_err(|error| io_error("resolve private Cargo target", error))?;
                if !backing.is_dir() {
                    return Err(RuntimeError::invalid(
                        "private Cargo target backing is not a directory",
                        "execution.environment.CARGO_TARGET_DIR",
                    ));
                }
                let source = systemd_path_value(&backing)?;
                command.arg(format!(
                    "--property=BindPaths={source}:{}",
                    super::super::build_target_contract::TRUSTED_BUILD_TARGET_PRESENTATION
                ));
            }
            if let Some(input_set_path) = input_set_path {
                let source = systemd_path_value(input_set_path)?;
                command.arg(format!(
                    "--property=BindReadOnlyPaths={source}:{CONTAINED_INPUT_ROOT}"
                ));
            }
            if !credential_names.is_empty() {
                let root = credential_source_root.ok_or_else(|| {
                    RuntimeError::invalid(
                        "credential bindings require a Job-owned credential source root",
                        "execution.credentials",
                    )
                })?;
                for credential_name in credential_names {
                    let source = root.join(credential_name);
                    let source = systemd_path_value(&source)?;
                    command.arg(format!(
                        "--property=LoadCredentialEncrypted={credential_name}:{source}"
                    ));
                }
            }
        }
        super::super::ExecutionProfile::ContainedLocal => {
            if spec.cargo_target_mount.is_some() {
                return Err(RuntimeError::invalid(
                    "private Cargo target unit binding is only for trusted_local",
                    "execution.executionProfile",
                ));
            }
            if !credential_names.is_empty() || credential_source_root.is_some() {
                return Err(RuntimeError::invalid(
                    "credential delivery is not admitted for contained_local",
                    "execution.executionProfile",
                ));
            }
            append_contained_properties(
                &mut command,
                runner,
                workspace_path,
                workspace_git_common_dir,
                input_set_path,
                bundle_path,
                environment,
            )?;
        }
    }

    command.arg(runner).arg("--task-dir").arg(bundle_path);
    Ok(command)
}

// Existing queued plans also reach this native boundary after recovery.
// Do not let a writable Workspace cache symlink turn systemd BindPaths into a
// host-private mount even if the environment string was Runtime-generated.
// Inspect every component, not just the final leaf. The operator still owns
// the trusted source roots; this is a physical no-symlink dispatch fence.
pub(crate) fn validate_contained_bind_source(path: &Path) -> RuntimeResult<()> {
    if !path.is_absolute() {
        return Err(RuntimeError::invalid(
            "contained bind source must be an absolute directory",
            "executionProfile",
        ));
    }
    let mut prefix = PathBuf::new();
    for component in path.components() {
        match component {
            Component::RootDir => prefix.push(component.as_os_str()),
            Component::Normal(name) => {
                prefix.push(name);
                let metadata = fs::symlink_metadata(&prefix).map_err(|_| {
                    RuntimeError::new(
                        RuntimeErrorCode::WorkspaceStateMismatch,
                        "contained bind source is absent or cannot be inspected",
                        Some("executionProfile"),
                        false,
                    )
                })?;
                if metadata.file_type().is_symlink() || !metadata.is_dir() {
                    return Err(RuntimeError::new(
                        RuntimeErrorCode::WorkspaceStateMismatch,
                        "contained bind source contains a symlink or non-directory",
                        Some("executionProfile"),
                        false,
                    ));
                }
            }
            _ => {
                return Err(RuntimeError::invalid(
                    "contained bind source cannot contain parent or prefix traversal",
                    "executionProfile",
                ))
            }
        }
    }
    Ok(())
}

pub(crate) fn append_contained_properties(
    command: &mut Command,
    runner: &Path,
    workspace_path: &Path,
    workspace_git_common_dir: Option<&Path>,
    input_set_path: Option<&Path>,
    bundle_path: &Path,
    environment: &BTreeMap<String, String>,
) -> RuntimeResult<()> {
    command.args([
        "--property=ProtectSystem=strict",
        "--property=ProtectHome=tmpfs",
        // The contained task still has UID 0; ro filesystem alone cannot
        // keep same-UID 0600 control-plane credentials from it. Let systemd
        // ignore this binding on hosts that do not install /etc/ordivon.
        "--property=InaccessiblePaths=-/etc/ordivon",
        "--property=PrivateTmp=yes",
        "--property=PrivateDevices=yes",
        "--property=PrivateNetwork=yes",
        "--property=NoNewPrivileges=yes",
        // Trusted Runner (not target Command) needs only native capability
        // to drop each child to the already qualified Workspace owner.
        // The trusted Runner must re-read original source bytes created by
        // the unprivileged payload (often 0600) when verifying the next
        // PG-bound attempt. CAP_DAC_READ_SEARCH grants only read/traverse,
        // not arbitrary file modification. The child is still setuid()
        // nonroot with NO_NEW_PRIVS and no ambient capabilities.
        "--property=CapabilityBoundingSet=CAP_SETUID CAP_SETGID CAP_DAC_READ_SEARCH",
        "--property=AmbientCapabilities=",
        "--property=RestrictSUIDSGID=yes",
        "--property=RestrictNamespaces=yes",
        "--property=LockPersonality=yes",
        "--property=ProtectHostname=yes",
        "--property=ProtectClock=yes",
        "--property=ProtectKernelTunables=yes",
        "--property=ProtectKernelModules=yes",
        "--property=ProtectKernelLogs=yes",
        "--property=ProtectControlGroups=yes",
        "--property=ProtectProc=invisible",
        // File-system mount isolation by itself is not process isolation.
        // Two contained tasks with the same nonroot UID can otherwise open
        // each other's mount view via /proc/<peer-pid>/root despite a denied
        // direct path. Scope /proc and PIDs to this native systemd Unit.
        "--property=PrivatePIDs=yes",
        "--property=ProcSubset=pid",
        "--property=KeyringMode=private",
        "--property=RestrictAddressFamilies=AF_UNIX",
        "--property=TemporaryFileSystem=/run:ro",
        "--property=TemporaryFileSystem=/var:ro",
        "--property=SystemCallFilter=~@mount @raw-io @reboot @swap @module @obsolete",
        "--property=UMask=0077",
    ]);

    let runner_value = systemd_path_value(runner)?;
    command.arg(format!(
        "--property=BindReadOnlyPaths={runner_value}:{runner_value}"
    ));
    if let Some(common_dir) = workspace_git_common_dir {
        let value = systemd_path_value(common_dir)?;
        command.arg(format!("--property=BindReadOnlyPaths={value}:{value}"));
    }
    if let Some(input_set_path) = input_set_path {
        let source = systemd_path_value(input_set_path)?;
        command.arg(format!(
            "--property=BindReadOnlyPaths={source}:{CONTAINED_INPUT_ROOT}"
        ));
    }
    for name in ["PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "XDG_CACHE_HOME"] {
        if let Some(value) = environment.get(name) {
            command.arg(format!("--setenv={name}={value}"));
        }
    }
    command.arg("--setenv=GIT_OPTIONAL_LOCKS=0");

    let mut writable_paths = std::collections::BTreeSet::new();
    writable_paths.insert(workspace_path.to_path_buf());
    writable_paths.insert(bundle_path.to_path_buf());
    for name in [
        "HOME",
        "TMPDIR",
        "XDG_CACHE_HOME",
        "CARGO_TARGET_DIR",
        "UV_CACHE_DIR",
        "PIP_CACHE_DIR",
        "npm_config_cache",
        "PNPM_HOME",
        "COREPACK_HOME",
        "BUN_INSTALL_CACHE_DIR",
        "GOMODCACHE",
        "GOCACHE",
    ] {
        if let Some(value) = environment.get(name) {
            writable_paths.insert(PathBuf::from(value));
        }
    }
    for path in writable_paths {
        validate_contained_bind_source(&path)?;
        let value = systemd_path_value(&path)?;
        command.arg(format!("--property=BindPaths={value}:{value}"));
    }
    Ok(())
}

pub(crate) fn systemd_path_value(path: &Path) -> RuntimeResult<String> {
    if !path.is_absolute() {
        return Err(RuntimeError::invalid(
            "contained write paths must be absolute",
            "executionProfile",
        ));
    }
    let value = path.to_string_lossy();
    if value.is_empty() || value.as_bytes().contains(&0) || value.chars().any(char::is_whitespace) {
        return Err(RuntimeError::invalid(
            "contained write paths must be non-empty and whitespace-free",
            "executionProfile",
        ));
    }
    Ok(value.into_owned())
}

pub(crate) fn append_trusted_environment(command: &mut Command) {
    for (name, value) in std::env::vars_os() {
        let Some(name) = name.to_str() else {
            continue;
        };
        if !valid_environment_name(name)
            || name.starts_with("ORDIVON_")
            || matches!(
                name,
                "INVOCATION_ID"
                    | "JOURNAL_STREAM"
                    | "LISTEN_FDS"
                    | "LISTEN_FDNAMES"
                    | "LISTEN_PID"
                    | "NOTIFY_SOCKET"
                    | "WATCHDOG_PID"
                    | "WATCHDOG_USEC"
            )
        {
            continue;
        }
        command.arg(format!("--setenv={name}={}", value.to_string_lossy()));
    }
}

pub(crate) fn valid_environment_name(name: &str) -> bool {
    let mut bytes = name.bytes();
    let Some(first) = bytes.next() else {
        return false;
    };
    (first == b'_' || first.is_ascii_alphabetic())
        && bytes.all(|byte| byte == b'_' || byte.is_ascii_alphanumeric())
}

pub(crate) fn systemd_run(spec: &SystemdRunSpec<'_>) -> RuntimeResult<std::process::Output> {
    build_systemd_run_command(spec)?
        .output()
        .map_err(|error| tool_error("cannot execute systemd-run", error))
}

/// Request asynchronous stop of one exact Linux supervisor unit. The caller remains responsible
/// for identity-bound observation/reconciliation; a successful systemctl submission is not
/// terminal execution evidence.
pub(crate) fn stop_unit_no_block(unit_name: &str) -> RuntimeResult<Output> {
    Command::new("systemctl")
        .args(["--no-block", "stop", unit_name])
        .output()
        .map_err(|error| tool_error("cannot execute systemctl stop", error))
}

pub(crate) fn observe_linux_process_owner(
    attempt: &AttemptRecord,
) -> RuntimeResult<(SupervisorIdentity, SupervisorObservation)> {
    let expected = supervisor_identity(attempt)?;
    let properties = systemctl_show(&attempt.unit_name)?;
    let current_boot_id = read_trimmed("/proc/sys/kernel/random/boot_id")?;
    let unit_state = if unit_is_active(&properties) {
        SupervisorUnitState::Running
    } else if properties
        .get("LoadState")
        .is_some_and(|state| state == "not-found")
    {
        SupervisorUnitState::NotFound
    } else {
        SupervisorUnitState::Terminal
    };
    let recorded_pid_alive = attempt.main_pid.is_some_and(|pid| {
        process_identity(pid)
            .as_deref()
            .zip(attempt.process_start_identity.as_deref())
            .is_some_and(|(observed, expected)| observed == expected)
    });
    let observation = SupervisorObservation {
        boot_id: current_boot_id,
        unit_state,
        invocation_id: nonempty_property(&properties, "InvocationID"),
        control_group: nonempty_property(&properties, "ControlGroup"),
        main_pid: properties
            .get("MainPID")
            .and_then(|value| value.parse::<u32>().ok())
            .filter(|pid| *pid > 0),
        main_process_start_identity: properties
            .get("MainPID")
            .and_then(|value| value.parse::<u32>().ok())
            .and_then(process_identity),
        recorded_pid_alive,
        recorded_pid_start_identity: attempt.main_pid.and_then(process_identity),
        result: nonempty_property(&properties, "Result"),
        exec_main_code: properties
            .get("ExecMainCode")
            .and_then(|value| value.parse().ok()),
        exec_main_status: properties
            .get("ExecMainStatus")
            .and_then(|value| value.parse().ok()),
    };
    Ok((expected, observation))
}

pub(crate) fn release_terminal_unit(unit_name: &str) {
    // Failed transient units retain the supervisor evidence needed by recovery.
    // Only after Registry terminal commit is durable do we reset the failed state,
    // allowing systemd to unload the unit without an unbounded failed-unit leak.
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        let Ok(properties) = systemctl_show(unit_name) else {
            return;
        };
        if properties
            .get("LoadState")
            .is_some_and(|state| state == "not-found")
        {
            return;
        }
        if !unit_is_active(&properties) {
            let mut command = Command::new("systemctl");
            command.args(["reset-failed", unit_name]);
            let _ = bounded_observation_output(
                &mut command,
                SYSTEMCTL_OBSERVATION_TIMEOUT,
                "systemctl reset-failed",
            );
            return;
        }
        if Instant::now() >= deadline {
            return;
        }
        thread::sleep(Duration::from_millis(20));
    }
}

fn bounded_observation_output(
    command: &mut Command,
    timeout: Duration,
    context: &str,
) -> RuntimeResult<Output> {
    command.stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = command
        .spawn()
        .map_err(|error| tool_error(&format!("cannot execute {context}"), error))?;
    let deadline = Instant::now() + timeout;
    loop {
        match child
            .try_wait()
            .map_err(|error| tool_error(&format!("cannot observe {context}"), error))?
        {
            Some(_) => {
                return child
                    .wait_with_output()
                    .map_err(|error| tool_error(&format!("cannot collect {context}"), error));
            }
            None if Instant::now() >= deadline => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(RuntimeError::new(
                    RuntimeErrorCode::ToolFailed,
                    format!("{context} timed out after {} ms", timeout.as_millis()),
                    None,
                    true,
                ));
            }
            None => thread::sleep(OBSERVATION_COMMAND_POLL.min(timeout)),
        }
    }
}

pub(crate) fn systemctl_show(unit_name: &str) -> RuntimeResult<BTreeMap<String, String>> {
    let mut command = Command::new("systemctl");
    command.args([
        "show",
        unit_name,
        "--property=LoadState,ActiveState,SubState,Job,InvocationID,ControlGroup,MainPID,Result,ExecMainCode,ExecMainStatus",
    ]);
    let output = bounded_observation_output(
        &mut command,
        SYSTEMCTL_OBSERVATION_TIMEOUT,
        "systemctl show",
    )?;
    parse_systemctl_show_output(output)
}

const RELEASE_DISPATCH_TIMER: &str = "ordivon-runtime-pg-release-dispatch.timer";
const RELEASE_DISPATCH_SERVICE: &str = "ordivon-runtime-pg-release-dispatch.service";

fn observe_release_dispatcher_unit(unit: &str) -> RuntimeResult<BTreeMap<String, String>> {
    let mut command = Command::new("/usr/bin/systemctl");
    command.args([
            "--system", "show", unit,
            "--property=Id,LoadState,ActiveState,SubState,Job,UnitFileState,MainPID,ControlGroup,Result,Triggers,TriggeredBy,NeedDaemonReload,Type,ExecStart,FragmentPath,DropInPaths",
        ]);
    let output = bounded_observation_output(
        &mut command,
        SYSTEMCTL_OBSERVATION_TIMEOUT,
        "release dispatcher systemctl show",
    )?;
    parse_systemctl_properties(output)
}

/// Native readback for the existing release dispatcher.
#[cfg(target_os = "linux")]
pub(crate) fn release_dispatcher_quiescent() -> RuntimeResult<bool> {
    let state = release_dispatcher_drain_state()?;
    Ok(state.unit == DispatcherUnitIdentity::Candidate
        && state.step == DispatcherDrainStep::Quiescent)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub(crate) enum DispatcherUnitIdentity {
    Legacy,
    Candidate,
}

const DISPATCHER_LEGACY_SHA256: &str =
    "sha256:a4d9ef120bd4bcb66dff6321cf218dc83c8ec51f6010aec4bb3d50c9be2171a2";
const DISPATCHER_CANDIDATE: &[u8] =
    include_bytes!("../../../../../packaging/systemd/ordivon-runtime-pg-release-dispatch.service");

fn dispatcher_unit_identity(bytes: &[u8]) -> Option<DispatcherUnitIdentity> {
    if bytes == DISPATCHER_CANDIDATE {
        Some(DispatcherUnitIdentity::Candidate)
    } else if crate::universal::sha256_bytes(bytes) == DISPATCHER_LEGACY_SHA256 {
        Some(DispatcherUnitIdentity::Legacy)
    } else {
        None
    }
}

fn release_dispatcher_exact_exec(
    service: &BTreeMap<String, String>,
    unit: DispatcherUnitIdentity,
) -> bool {
    // The active manager's effective command must consume the exact root
    // bundle, including -B so a first import cannot pollute its sealed
    // namespace. Do not compare process-specific execution timestamps.
    const EXPECTED_EXEC: &str = "{ path=/opt/ordivon/runtime-pg-operator/.venv/bin/python ; argv[]=/opt/ordivon/runtime-pg-operator/.venv/bin/python -B /usr/local/libexec/ordivon/pg-release-operator/ordivon-runtime-pg-release-dispatch --config /etc/ordivon/ordivon-runtime-pg-release-operator.json ; ignore_errors=no ; ";
    let legacy = EXPECTED_EXEC.replace("python -B ", "python ");
    let expected = match unit {
        DispatcherUnitIdentity::Candidate => EXPECTED_EXEC,
        DispatcherUnitIdentity::Legacy => &legacy,
    };
    service
        .get("ExecStart")
        .and_then(|value| value.strip_prefix(expected))
        .and_then(|value| value.strip_suffix(" }"))
        .is_some_and(|tail| !tail.is_empty() && !tail.contains(['{', '}']))
}

fn release_dispatcher_snapshot_quiescent(
    timer: &BTreeMap<String, String>,
    service: &BTreeMap<String, String>,
    timer_after: &BTreeMap<String, String>,
    unit: DispatcherUnitIdentity,
) -> bool {
    let matches = |p: &BTreeMap<String, String>, pairs: &[(&str, &str)]| {
        pairs
            .iter()
            .all(|(k, v)| p.get(*k).is_some_and(|value| value == v))
    };
    // Only a persistently disabled timer qualifies, never enabled-runtime
    // or merely stopped. Require positive natural drain evidence, not a
    // missing unit, failed process or pending manager job. The existing
    // PG upgrade fence and exclusive dispatcher lock remain independent.
    release_dispatcher_exact_exec(service, unit)
        && timer == timer_after
        && matches(
            timer,
            &[
                ("Id", "ordivon-runtime-pg-release-dispatch.timer"),
                ("LoadState", "loaded"),
                ("ActiveState", "inactive"),
                ("SubState", "dead"),
                ("Job", ""),
                ("UnitFileState", "disabled"),
                ("NeedDaemonReload", "no"),
                ("Triggers", "ordivon-runtime-pg-release-dispatch.service"),
                ("TriggeredBy", ""),
                ("Result", "success"),
            ],
        )
        && matches(
            service,
            &[
                ("Id", "ordivon-runtime-pg-release-dispatch.service"),
                ("LoadState", "loaded"),
                ("ActiveState", "inactive"),
                ("SubState", "dead"),
                ("Job", ""),
                ("UnitFileState", "static"),
                ("NeedDaemonReload", "no"),
                ("Type", "oneshot"),
                ("TriggeredBy", "ordivon-runtime-pg-release-dispatch.timer"),
                ("Triggers", ""),
                ("MainPID", "0"),
                ("ControlGroup", ""),
                ("Result", "success"),
            ],
        )
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum DispatcherDrainStep {
    DisableTimer,
    StopTimer,
    AwaitService,
    Quiescent,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct DispatcherDrainState {
    pub unit: DispatcherUnitIdentity,
    pub timer_enabled: bool,
    pub timer_active: bool,
    pub step: DispatcherDrainStep,
}

fn dispatcher_drain_state(
    timer: &BTreeMap<String, String>,
    service: &BTreeMap<String, String>,
    after: &BTreeMap<String, String>,
    unit: DispatcherUnitIdentity,
) -> Option<DispatcherDrainState> {
    let exact = |p: &BTreeMap<String, String>, pairs: &[(&str, &str)]| {
        pairs
            .iter()
            .all(|(k, v)| p.get(*k).is_some_and(|value| value == v))
    };
    if timer != after
        || !release_dispatcher_exact_exec(service, unit)
        || !exact(
            timer,
            &[
                ("Id", RELEASE_DISPATCH_TIMER),
                ("LoadState", "loaded"),
                ("NeedDaemonReload", "no"),
                ("Triggers", RELEASE_DISPATCH_SERVICE),
                ("TriggeredBy", ""),
                ("Result", "success"),
                ("Job", ""),
            ],
        )
        || !exact(
            service,
            &[
                ("Id", RELEASE_DISPATCH_SERVICE),
                ("LoadState", "loaded"),
                ("NeedDaemonReload", "no"),
                ("Type", "oneshot"),
                ("TriggeredBy", RELEASE_DISPATCH_TIMER),
                ("Triggers", ""),
                ("UnitFileState", "static"),
                ("Result", "success"),
            ],
        )
    {
        return None;
    }
    let timer_enabled = match timer.get("UnitFileState")?.as_str() {
        "enabled" => true,
        "disabled" => false,
        _ => return None,
    };
    let timer_active = match (
        timer.get("ActiveState")?.as_str(),
        timer.get("SubState")?.as_str(),
    ) {
        ("active", "waiting" | "running" | "elapsed") => true,
        ("inactive", "dead") => false,
        _ => return None,
    };
    let service_idle = exact(
        service,
        &[
            ("ActiveState", "inactive"),
            ("SubState", "dead"),
            ("MainPID", "0"),
            ("ControlGroup", ""),
            ("Job", ""),
        ],
    );
    // A running oneshot may complete naturally. Never infer that a failed,
    // missing, or unobserved service is drained.
    if !service_idle
        && !matches!(
            service.get("ActiveState")?.as_str(),
            "activating" | "active"
        )
    {
        return None;
    }
    let step = if timer_enabled {
        DispatcherDrainStep::DisableTimer
    } else if timer_active {
        DispatcherDrainStep::StopTimer
    } else if release_dispatcher_snapshot_quiescent(timer, service, after, unit) {
        DispatcherDrainStep::Quiescent
    } else {
        DispatcherDrainStep::AwaitService
    };
    Some(DispatcherDrainState {
        unit,
        timer_enabled,
        timer_active,
        step,
    })
}

/// Inspect exactly the two packaged units before any persistent systemd
/// operation. In particular, disabling a modified timer with an [Install]
/// Also= entry could affect unrelated units. Reject any such drift.
#[cfg(target_os = "linux")]
pub(crate) fn release_dispatcher_drain_state() -> RuntimeResult<DispatcherDrainState> {
    use std::os::unix::fs::MetadataExt;
    let timer = observe_release_dispatcher_unit(RELEASE_DISPATCH_TIMER)?;
    let service = observe_release_dispatcher_unit(RELEASE_DISPATCH_SERVICE)?;
    let after = observe_release_dispatcher_unit(RELEASE_DISPATCH_TIMER)?;
    let invalid = || {
        RuntimeError::new(
            RuntimeErrorCode::ToolFailed,
            "release dispatcher state or installed unit identity is unqualified",
            None,
            false,
        )
    };
    let mut identity = None;
    for (unit, observed) in [
        (RELEASE_DISPATCH_TIMER, &timer),
        (RELEASE_DISPATCH_SERVICE, &service),
    ] {
        let file = Path::new("/etc/systemd/system").join(unit);
        let metadata = fs::symlink_metadata(&file).map_err(|_| invalid())?;
        if !metadata.is_file()
            || metadata.uid() != 0
            || metadata.mode() & 0o022 != 0
            || observed.get("FragmentPath").map(String::as_str) != file.to_str()
            || observed.get("DropInPaths").map(String::as_str) != Some("")
        {
            return Err(invalid());
        }
        let bytes = fs::read(&file).map_err(|_| invalid())?;
        if unit == RELEASE_DISPATCH_TIMER {
            if bytes
                != include_bytes!(
                    "../../../../../packaging/systemd/ordivon-runtime-pg-release-dispatch.timer"
                )
            {
                return Err(invalid());
            }
        } else {
            identity = dispatcher_unit_identity(&bytes);
        }
    }
    dispatcher_drain_state(&timer, &service, &after, identity.ok_or_else(invalid)?)
        .ok_or_else(invalid)
}

/// Perform at most one fixed timer operation. No service stop/kill, no
/// arbitrary unit or command, and no long wait while a PG admission lock
/// is held. Readback, rather than exit status, qualifies the result.
#[cfg(target_os = "linux")]
pub(crate) fn release_dispatcher_drain_step(
    expected: DispatcherDrainState,
) -> RuntimeResult<DispatcherDrainState> {
    if release_dispatcher_drain_state()? != expected {
        return Err(RuntimeError::new(
            RuntimeErrorCode::ToolFailed,
            "release dispatcher changed before timer operation",
            None,
            true,
        ));
    }
    let verb = match expected.step {
        DispatcherDrainStep::DisableTimer => "disable",
        DispatcherDrainStep::StopTimer => "stop",
        DispatcherDrainStep::AwaitService | DispatcherDrainStep::Quiescent => return Ok(expected),
    };
    let mut command = Command::new("/usr/bin/systemctl");
    command.args([
        "--system",
        "--no-ask-password",
        "--no-pager",
        verb,
        RELEASE_DISPATCH_TIMER,
    ]);
    let output = bounded_observation_output(
        &mut command,
        Duration::from_secs(5),
        "release dispatcher timer operation",
    )?;
    if !output.status.success() {
        return Err(RuntimeError::new(
            RuntimeErrorCode::ToolFailed,
            "release dispatcher timer operation unconfirmed; reconcile installed state",
            None,
            true,
        ));
    }
    let observed = release_dispatcher_drain_state()?;
    if observed.unit != expected.unit
        || observed.timer_enabled
        || (verb == "stop" && observed.timer_active)
    {
        return Err(RuntimeError::new(
            RuntimeErrorCode::ToolFailed,
            "release dispatcher timer effect not independently observed",
            None,
            true,
        ));
    }
    Ok(observed)
}

/// Strict native observation parses systemctl's completed output; the OS
/// command's status is an observation, never an execution/disposition fact.
fn parse_systemctl_properties(output: Output) -> RuntimeResult<BTreeMap<String, String>> {
    // A nonzero exit is not an authoritative partial snapshot, even when
    // systemctl emitted some properties before losing its manager connection.
    // No NativeStop/Runner recovery caller may infer negative Unit truth.
    if !output.status.success() {
        return Err(RuntimeError::new(
            RuntimeErrorCode::ToolFailed,
            format!(
                "systemctl show did not complete successfully: {}",
                String::from_utf8_lossy(&output.stderr)
                    .trim()
                    .chars()
                    .take(512)
                    .collect::<String>()
            ),
            None,
            true,
        ));
    }
    let text = std::str::from_utf8(&output.stdout).map_err(|_| {
        RuntimeError::new(
            RuntimeErrorCode::ToolFailed,
            "systemctl show emitted non-UTF8 properties",
            None,
            true,
        )
    })?;
    let mut properties = BTreeMap::new();
    for line in text.lines() {
        let (key, value) = line.split_once('=').ok_or_else(|| {
            RuntimeError::new(
                RuntimeErrorCode::ToolFailed,
                "systemctl show emitted a malformed property",
                None,
                true,
            )
        })?;
        if key.is_empty()
            || properties
                .insert(key.to_string(), value.to_string())
                .is_some()
        {
            return Err(RuntimeError::new(
                RuntimeErrorCode::ToolFailed,
                "systemctl show emitted a duplicate or unnamed property",
                None,
                true,
            ));
        }
    }
    Ok(properties)
}

fn parse_systemctl_show_output(output: Output) -> RuntimeResult<BTreeMap<String, String>> {
    let properties = parse_systemctl_properties(output)?;
    // LoadState=not-found and ActiveState=inactive are POSITIVE observations
    // of absence. Missing values must never be synthesized as that state.
    // The absence of a Unit.Job is equally important: it gates irreversible
    // LOST decisions after the cgroup is checked. systemctl explicitly emits
    // "Job=" when there is no queued manager Job.
    for required in [
        "LoadState",
        "ActiveState",
        "SubState",
        "Job",
        "InvocationID",
        "ControlGroup",
        "MainPID",
        "Result",
        "ExecMainCode",
        "ExecMainStatus",
    ] {
        if !properties.contains_key(required) {
            return Err(RuntimeError::new(
                RuntimeErrorCode::ToolFailed,
                format!("systemctl show omitted required {required}"),
                Some(required),
                true,
            ));
        }
    }
    if !matches!(
        properties["LoadState"].as_str(),
        "loaded" | "not-found" | "masked" | "error" | "bad-setting" | "merged" | "stub"
    ) || !matches!(
        properties["ActiveState"].as_str(),
        "active"
            | "activating"
            | "deactivating"
            | "inactive"
            | "failed"
            | "reloading"
            | "refreshing"
            | "maintenance"
    ) {
        return Err(RuntimeError::new(
            RuntimeErrorCode::ToolFailed,
            "systemctl show returned an unknown Unit state",
            None,
            true,
        ));
    }
    Ok(properties)
}

pub(crate) fn unit_is_active(properties: &BTreeMap<String, String>) -> bool {
    properties
        .get("ActiveState")
        .is_some_and(|state| matches!(state.as_str(), "active" | "activating" | "reloading"))
}

/// A non-empty Unit.Job means systemd still owns an in-flight manager job for this
/// exact transient unit. With `systemd-run --no-block`, enqueueing is the physical
/// dispatch boundary; absence of Runner start evidence while this job exists is not
/// evidence that dispatch was lost.
pub(crate) fn unit_has_pending_job(properties: &BTreeMap<String, String>) -> bool {
    properties.get("Job").is_some_and(|job| !job.is_empty())
}

pub(crate) fn nonempty_property(
    properties: &BTreeMap<String, String>,
    key: &str,
) -> Option<String> {
    properties
        .get(key)
        .filter(|value| !value.is_empty())
        .cloned()
}

pub(crate) fn require_property(
    properties: &BTreeMap<String, String>,
    key: &str,
    expected: &str,
) -> RuntimeResult<()> {
    if properties.get(key).map(String::as_str) != Some(expected) {
        return Err(RuntimeError::new(
            RuntimeErrorCode::LaunchIdentityMismatch,
            format!("systemd {key} does not match runner-start evidence"),
            Some(key),
            false,
        ));
    }
    Ok(())
}

pub(crate) fn missing_systemd_property(key: &str) -> RuntimeError {
    RuntimeError::new(
        RuntimeErrorCode::LaunchIdentityMismatch,
        format!("systemd omitted {key}"),
        Some(key),
        false,
    )
}

pub(crate) fn supervisor_identity(attempt: &AttemptRecord) -> RuntimeResult<SupervisorIdentity> {
    Ok(SupervisorIdentity {
        boot_id: attempt.boot_id.clone().ok_or_else(|| {
            RuntimeError::new(
                RuntimeErrorCode::RegistryCorrupt,
                "bound Attempt has no bootId",
                Some("bootId"),
                false,
            )
        })?,
        unit_name: attempt.unit_name.clone(),
        invocation_id: attempt.invocation_id.clone().ok_or_else(|| {
            RuntimeError::new(
                RuntimeErrorCode::RegistryCorrupt,
                "bound Attempt has no invocationId",
                Some("invocationId"),
                false,
            )
        })?,
        control_group: attempt.control_group.clone().ok_or_else(|| {
            RuntimeError::new(
                RuntimeErrorCode::RegistryCorrupt,
                "bound Attempt has no controlGroup",
                Some("controlGroup"),
                false,
            )
        })?,
        main_pid: attempt.main_pid.ok_or_else(|| {
            RuntimeError::new(
                RuntimeErrorCode::RegistryCorrupt,
                "bound Attempt has no mainPid",
                Some("mainPid"),
                false,
            )
        })?,
        main_process_start_identity: attempt.process_start_identity.clone().ok_or_else(|| {
            RuntimeError::new(
                RuntimeErrorCode::RegistryCorrupt,
                "bound Attempt has no process start identity",
                Some("processStartIdentity"),
                false,
            )
        })?,
    })
}

/// cgroup v2 native observation. A removed cgroup is different from an
/// existing one whose population could not be read. Systemd unloads completed
/// transient services; Linux cannot remove a cgroup containing processes.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum CgroupPopulation {
    Populated,
    Unpopulated,
    Removed,
    Unknown,
}

impl CgroupPopulation {
    pub(crate) const fn as_str(self) -> &'static str {
        match self {
            Self::Populated => "populated",
            Self::Unpopulated => "unpopulated",
            Self::Removed => "removed",
            Self::Unknown => "unknown",
        }
    }
    pub(crate) const fn observed_population(self) -> Option<bool> {
        match self {
            Self::Populated => Some(true),
            Self::Unpopulated => Some(false),
            Self::Removed | Self::Unknown => None,
        }
    }
}

/// Report only the kernel's actual population facts. In particular, an
/// existing cgroup with an unreadable or missing cgroup.events is UNKNOWN.
/// Reading an empty cgroup.procs is insufficient to prove all descendants
/// are empty, whereas cgroup.events is recursive.
/// Only Linux may promote this filesystem observation to a kernel cgroup witness.
#[cfg(target_os = "linux")]
pub(crate) fn cgroup_population(control_group: &str) -> RuntimeResult<CgroupPopulation> {
    if !control_group.starts_with('/')
        || control_group
            .split('/')
            .any(|part| part == ".." || part.contains('\0'))
    {
        return Err(RuntimeError::new(
            RuntimeErrorCode::RegistryCorrupt,
            "recorded cgroup path is invalid",
            Some("controlGroup"),
            false,
        ));
    }
    let root = Path::new("/sys/fs/cgroup").join(control_group.trim_start_matches('/'));
    match fs::metadata(&root) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            return Ok(if cgroup_removed(control_group)? {
                CgroupPopulation::Removed
            } else {
                CgroupPopulation::Unknown
            });
        }
        Err(error) => return Err(io_error("inspect cgroup", error)),
        Ok(metadata) if !metadata.is_dir() => {
            return Err(RuntimeError::invalid(
                "cgroup root is not a directory",
                "controlGroup",
            ));
        }
        Ok(_) => {}
    }
    let events_path = root.join("cgroup.events");
    match fs::read_to_string(events_path) {
        Ok(content) => Ok(if parse_cgroup_populated(&content)? {
            CgroupPopulation::Populated
        } else {
            CgroupPopulation::Unpopulated
        }),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            // A positive direct process membership observation remains useful,
            // but zero direct PIDs cannot prove all descendant groups empty.
            let processes_path = root.join("cgroup.procs");
            match fs::read_to_string(processes_path) {
                Ok(content)
                    if content
                        .lines()
                        .any(|line| line.trim().parse::<u32>().is_ok()) =>
                {
                    Ok(CgroupPopulation::Populated)
                }
                Ok(_) => Ok(CgroupPopulation::Unknown),
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                    Ok(CgroupPopulation::Unknown)
                }
                Err(error) => Err(io_error("read cgroup process membership", error)),
            }
        }
        Err(error) => Err(io_error("read cgroup population", error)),
    }
}

/// A Windows or other non-Linux filesystem cannot certify cgroup v2 population.
/// In particular, ordinary files named cgroup.events never prove full-tree quiescence.
#[cfg(not(target_os = "linux"))]
pub(crate) fn cgroup_population(_control_group: &str) -> RuntimeResult<CgroupPopulation> {
    Err(RuntimeError::new(
        RuntimeErrorCode::ToolUnavailable,
        "Linux cgroup v2 population is not observable on this platform",
        Some("controlGroup"),
        false,
    ))
}

#[cfg(all(test, not(target_os = "linux")))]
mod non_linux_cgroup_witness_tests {
    use super::*;

    #[test]
    fn ordinary_cgroup_events_can_never_certify_non_linux_tree_quiescence() {
        assert!(matches!(
            cgroup_population("/fake-cgroup"),
            Err(error) if error.code == RuntimeErrorCode::ToolUnavailable
        ));
        assert!(cgroup_has_processes("/fake-cgroup").is_err());
    }
}

/// A vanished path is positive evidence only if cgroup2 is mounted.
/// This kernel-specific observation cannot be made on other operating systems.
#[cfg(target_os = "linux")]
pub(crate) fn cgroup_removed(control_group: &str) -> RuntimeResult<bool> {
    let root = std::ffi::CString::new("/sys/fs/cgroup").expect("static cgroup root");
    let mut info = std::mem::MaybeUninit::<libc::statfs>::uninit();
    // SAFETY: NUL-terminated root and initialized output only on success.
    if unsafe { libc::statfs(root.as_ptr(), info.as_mut_ptr()) } != 0 {
        return Ok(false);
    }
    // SAFETY: statfs initialized info on successful return.
    if unsafe { info.assume_init() }.f_type != libc::CGROUP2_SUPER_MAGIC {
        return Ok(false);
    }
    let path = Path::new("/sys/fs/cgroup").join(control_group.trim_start_matches('/'));
    match fs::symlink_metadata(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(true),
        Ok(_) => Ok(false),
        Err(error) => Err(io_error("observe cgroup disappearance", error)),
    }
}

#[cfg(not(target_os = "linux"))]
pub(crate) fn cgroup_removed(_control_group: &str) -> RuntimeResult<bool> {
    Err(RuntimeError::new(
        RuntimeErrorCode::ToolFailed,
        "Linux cgroup v2 owner evidence is unavailable on this platform",
        Some("controlGroup"),
        true,
    ))
}

/// Existing Runner-terminal validation gets an explicit error when the
/// descendant population is unknown, not a fabricated 'no processes' result.
pub(crate) fn cgroup_has_processes(control_group: &str) -> RuntimeResult<bool> {
    match cgroup_population(control_group)? {
        CgroupPopulation::Populated => Ok(true),
        CgroupPopulation::Unpopulated | CgroupPopulation::Removed => Ok(false),
        CgroupPopulation::Unknown => Err(RuntimeError::new(
            RuntimeErrorCode::ToolFailed,
            "native cgroup population is unknown",
            Some("controlGroup"),
            true,
        )),
    }
}

pub(crate) fn parse_cgroup_populated(content: &str) -> RuntimeResult<bool> {
    for line in content.lines() {
        let mut fields = line.split_whitespace();
        if fields.next() == Some("populated") {
            return match fields.next() {
                Some("0") if fields.next().is_none() => Ok(false),
                Some("1") if fields.next().is_none() => Ok(true),
                _ => Err(RuntimeError::new(
                    RuntimeErrorCode::RegistryCorrupt,
                    "cgroup.events has an invalid populated value",
                    Some("controlGroup"),
                    false,
                )),
            };
        }
    }
    Err(RuntimeError::new(
        RuntimeErrorCode::RegistryCorrupt,
        "cgroup.events omitted populated state",
        Some("controlGroup"),
        false,
    ))
}

pub(crate) fn process_identity(pid: u32) -> Option<String> {
    if pid == 0 {
        return None;
    }
    let stat = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let close = stat.rfind(')')?;
    stat[close + 1..]
        .split_whitespace()
        .nth(19)
        .map(ToString::to_string)
}

pub(crate) fn read_trimmed(path: &str) -> RuntimeResult<String> {
    fs::read_to_string(path)
        .map(|value| value.trim().to_string())
        .map_err(|error| io_error(&format!("read {path}"), error))
}

fn io_error(context: &str, error: std::io::Error) -> RuntimeError {
    RuntimeError::new(
        RuntimeErrorCode::IoError,
        format!("{context}: {error}"),
        None,
        error.kind() == std::io::ErrorKind::Interrupted,
    )
}

fn tool_error(context: &str, error: std::io::Error) -> RuntimeError {
    RuntimeError::new(
        RuntimeErrorCode::ToolFailed,
        format!("{context}: {error}"),
        None,
        true,
    )
}

/// Kernel notifications are wake-up hints only; callers re-read durable state.
/// Inotify covers Result publication and output growth; cgroup.events covers
/// process-tree population. A bounded fallback handles watch setup races.
#[cfg(all(feature = "postgres-registry-admission", target_os = "linux"))]
pub(crate) fn wait_for_attempt_change(bundle: &Path, control_group: Option<&str>, wait: Duration) {
    use std::io::Read;
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
    let wait = wait.min(Duration::from_secs(1));
    if wait.is_zero() {
        return;
    }
    // SAFETY: no pointers; a successful descriptor is transferred to OwnedFd.
    let raw = unsafe { libc::inotify_init1(libc::IN_CLOEXEC | libc::IN_NONBLOCK) };
    let inotify = if raw >= 0 {
        Some(unsafe { OwnedFd::from_raw_fd(raw) })
    } else {
        None
    };
    let mut descriptors = Vec::new();
    if let (Some(fd), Some(path)) = (
        &inotify,
        bundle.to_str().and_then(|p| std::ffi::CString::new(p).ok()),
    ) {
        // SAFETY: fd is live, path NUL terminated and the mask is valid.
        if unsafe {
            libc::inotify_add_watch(
                fd.as_raw_fd(),
                path.as_ptr(),
                libc::IN_MODIFY | libc::IN_MOVED_TO | libc::IN_CREATE | libc::IN_DELETE,
            )
        } >= 0
        {
            descriptors.push(libc::pollfd {
                fd: fd.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            });
        }
    }
    let mut events = control_group
        .filter(|path| cgroup_population(path).is_ok())
        .and_then(|path| {
            fs::File::open(
                Path::new("/sys/fs/cgroup")
                    .join(path.trim_start_matches('/'))
                    .join("cgroup.events"),
            )
            .ok()
        });
    if let Some(file) = events.as_mut() {
        let mut initial = String::new();
        if file.read_to_string(&mut initial).is_ok() {
            descriptors.push(libc::pollfd {
                fd: file.as_raw_fd(),
                events: libc::POLLPRI | libc::POLLERR,
                revents: 0,
            });
        }
    }
    if descriptors.is_empty() {
        thread::sleep(wait.min(Duration::from_millis(250)));
        return;
    }
    // SAFETY: descriptors and their backing Files stay alive through poll.
    let _ = unsafe {
        libc::poll(
            descriptors.as_mut_ptr(),
            descriptors.len() as libc::nfds_t,
            wait.as_millis().min(i32::MAX as u128) as i32,
        )
    };
}

/// A timer is only a wake-up hint; it cannot establish Linux process truth on Windows.
/// The caller always re-reads the durable Attempt after this bounded delay.
#[cfg(all(feature = "postgres-registry-admission", not(target_os = "linux")))]
pub(crate) fn wait_for_attempt_change(
    _bundle: &Path,
    _control_group: Option<&str>,
    wait: Duration,
) {
    thread::sleep(wait.min(Duration::from_millis(250)));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(unix)]
    #[test]
    fn contained_native_bind_source_rejects_symlink_leaf_ancestor_and_traversal() {
        let root = std::env::temp_dir().join(format!(
            "ordivon-contained-bind-{}-{}",
            std::process::id(),
            uuid::Uuid::now_v7()
        ));
        let trusted = root.join("trusted");
        let workspace = trusted.join("workspace");
        let bundle = trusted.join("bundle");
        let private = root.join("synthetic-private");
        for dir in [&workspace, &bundle, &private] {
            fs::create_dir_all(dir).unwrap();
        }
        fs::create_dir_all(private.join("nested")).unwrap();
        validate_contained_bind_source(&workspace).unwrap();
        validate_contained_bind_source(&bundle).unwrap();

        let leaf = trusted.join("home-symlink");
        std::os::unix::fs::symlink(&private, &leaf).unwrap();
        let parent = trusted.join("cache-symlink");
        std::os::unix::fs::symlink(&private, &parent).unwrap();
        for source in [&leaf, &parent.join("nested")] {
            let error = validate_contained_bind_source(source).unwrap_err();
            assert_eq!(error.code, RuntimeErrorCode::WorkspaceStateMismatch);
            assert!(!error.retryable);
        }
        let traversal = workspace.join("..").join("bundle");
        assert_eq!(
            validate_contained_bind_source(&traversal).unwrap_err().code,
            RuntimeErrorCode::InvalidRequest
        );
        assert_eq!(
            validate_contained_bind_source(&trusted.join("missing"))
                .unwrap_err()
                .code,
            RuntimeErrorCode::WorkspaceStateMismatch
        );

        let environment =
            BTreeMap::from([("HOME".to_string(), leaf.to_string_lossy().into_owned())]);
        let build = build_systemd_run_command(&SystemdRunSpec {
            unit_name: "ordivon-contained-bind-negative.service",
            runner: Path::new("/usr/bin/true"),
            bundle_path: &bundle,
            workspace_path: &workspace,
            workspace_git_common_dir: None,
            cargo_target_mount: None,
            input_set_path: None,
            credential_source_root: None,
            credential_names: &[],
            runtime_ceiling_ms: 1000,
            budget: &super::super::super::ExecutionBudget::default(),
            execution_profile: super::super::super::ExecutionProfile::ContainedLocal,
            environment: &environment,
        });
        assert_eq!(
            build
                .expect_err("symlink must be denied before native dispatch")
                .code,
            RuntimeErrorCode::WorkspaceStateMismatch
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn executable_validation_preserves_absolute_proxy_invocation_path() {
        let root =
            std::env::temp_dir().join(format!("ordivon-executable-proxy-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        let proxy = root.join("true-proxy");
        std::os::unix::fs::symlink("/usr/bin/true", &proxy).unwrap();
        let config = UniversalExecutorConfig {
            store_root: root.join("store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some(PathBuf::from("/usr/bin/true")),
            allowed_executable_roots: vec![root.clone(), PathBuf::from("/usr/bin")],
            max_runtime_ms: 60_000,
            max_output_bytes: 1_048_576,
        };
        assert_eq!(
            validate_executable(&config, proxy.to_str().unwrap(), "execution.executable").unwrap(),
            proxy
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn executable_validation_rejects_proxy_invocation_outside_allowed_roots() {
        let root = std::env::temp_dir().join(format!(
            "ordivon-executable-proxy-outside-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        let proxy = root.join("true-proxy");
        std::os::unix::fs::symlink("/usr/bin/true", &proxy).unwrap();
        let config = UniversalExecutorConfig {
            store_root: root.join("store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some(PathBuf::from("/usr/bin/true")),
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 60_000,
            max_output_bytes: 1_048_576,
        };
        let error = validate_executable(&config, proxy.to_str().unwrap(), "execution.executable")
            .unwrap_err();
        assert_eq!(error.code, RuntimeErrorCode::InvalidRequest);
        assert_eq!(error.field.as_deref(), Some("execution.executable"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn executable_validation_rejects_relative_paths_before_resolution() {
        let config = UniversalExecutorConfig {
            store_root: PathBuf::from("/tmp/ordivon-relative-executable-test"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some(PathBuf::from("/usr/bin/true")),
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 60_000,
            max_output_bytes: 1_048_576,
        };
        let error = validate_executable(&config, "true", "execution.executable").unwrap_err();
        assert_eq!(error.code, RuntimeErrorCode::InvalidRequest);
        assert_eq!(error.field.as_deref(), Some("execution.executable"));
    }

    #[test]
    fn executable_validation_preserves_exact_step_field_on_physical_failure() {
        let config = UniversalExecutorConfig {
            store_root: PathBuf::from("/tmp/ordivon-missing-executable-test"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some(PathBuf::from("/usr/bin/true")),
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 60_000,
            max_output_bytes: 1_048_576,
        };
        let error = validate_executable(
            &config,
            "/definitely/not/an/ordivon/executable",
            "execution.steps[3].executable",
        )
        .unwrap_err();
        assert_eq!(error.code, RuntimeErrorCode::IoError);
        assert_eq!(
            error.field.as_deref(),
            Some("execution.steps[3].executable")
        );
    }

    #[test]
    fn systemd_run_command_submits_without_waiting_for_start_job_completion() {
        let budget = super::super::super::ExecutionBudget::default();
        let environment = BTreeMap::new();
        let command = build_systemd_run_command(&SystemdRunSpec {
            unit_name: "ordivon-test.service",
            runner: Path::new("/usr/bin/true"),
            bundle_path: Path::new("/tmp/ordivon-test-bundle"),
            workspace_path: Path::new("/tmp/ordivon-test-workspace"),
            workspace_git_common_dir: None,
            cargo_target_mount: None,
            input_set_path: None,
            credential_source_root: None,
            credential_names: &[],
            runtime_ceiling_ms: 5_000,
            budget: &budget,
            execution_profile: super::super::super::ExecutionProfile::TrustedLocal,
            environment: &environment,
        })
        .unwrap();
        assert!(command.get_args().any(|arg| arg == "--no-block"));
        assert!(command.get_args().any(|arg| arg == "--slice=system.slice"));
    }

    #[test]
    fn trusted_workspace_cargo_target_requires_native_unit_mount() {
        let budget = super::super::super::ExecutionBudget::default();
        let environment = BTreeMap::from([(
            "CARGO_TARGET_DIR".to_owned(),
            "/run/ordivon/cargo-target".to_owned(),
        )]);
        let command = build_systemd_run_command(&SystemdRunSpec {
            unit_name: "ordivon-cargo-mount-contract.service",
            runner: Path::new("/usr/bin/true"),
            bundle_path: Path::new("/tmp/ordivon-cargo-mount-bundle"),
            workspace_path: Path::new("/tmp/ordivon-cargo-mount-workspace"),
            workspace_git_common_dir: None,
            cargo_target_mount: Some(Path::new("/tmp")),
            input_set_path: None,
            credential_source_root: None,
            credential_names: &[],
            runtime_ceiling_ms: 5_000,
            budget: &budget,
            execution_profile: super::super::super::ExecutionProfile::TrustedLocal,
            environment: &environment,
        })
        .unwrap();
        let args = command
            .get_args()
            .map(|arg| arg.to_string_lossy().into_owned())
            .collect::<Vec<_>>();
        assert!(
            args.iter().any(|arg| arg == "--property=BindPaths=/tmp:/run/ordivon/cargo-target"),
            "trusted Workspace-private Cargo target requires a stable native systemd path binding: {args:?}"
        );
    }

    // All these samples are subprocess output, not mocked PG outcomes. Native
    // systemd consumers must never learn "not-found" from missing output.
    #[test]
    fn dispatcher_quiescence_requires_persistent_disable_and_exact_natural_drain() {
        fn fields(entries: &[(&str, &str)]) -> BTreeMap<String, String> {
            entries
                .iter()
                .map(|(k, v)| (k.to_string(), v.to_string()))
                .collect()
        }
        let timer = fields(&[
            ("Id", "ordivon-runtime-pg-release-dispatch.timer"),
            ("LoadState", "loaded"),
            ("ActiveState", "inactive"),
            ("SubState", "dead"),
            ("Job", ""),
            ("UnitFileState", "disabled"),
            ("NeedDaemonReload", "no"),
            ("Triggers", "ordivon-runtime-pg-release-dispatch.service"),
            ("TriggeredBy", ""),
            ("Result", "success"),
        ]);
        let service = fields(&[
            ("Id", "ordivon-runtime-pg-release-dispatch.service"),
            ("LoadState", "loaded"),
            ("ActiveState", "inactive"),
            ("SubState", "dead"),
            ("Job", ""),
            ("UnitFileState", "static"),
            ("NeedDaemonReload", "no"),
            ("Type", "oneshot"),
            ("ExecStart", "{ path=/opt/ordivon/runtime-pg-operator/.venv/bin/python ; argv[]=/opt/ordivon/runtime-pg-operator/.venv/bin/python -B /usr/local/libexec/ordivon/pg-release-operator/ordivon-runtime-pg-release-dispatch --config /etc/ordivon/ordivon-runtime-pg-release-operator.json ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }"),
            ("TriggeredBy", "ordivon-runtime-pg-release-dispatch.timer"),
            ("Triggers", ""),
            ("MainPID", "0"),
            ("ControlGroup", ""),
            ("Result", "success"),
        ]);
        assert!(release_dispatcher_snapshot_quiescent(
            &timer,
            &service,
            &timer,
            DispatcherUnitIdentity::Candidate
        ));
        assert_eq!(
            dispatcher_drain_state(&timer, &service, &timer, DispatcherUnitIdentity::Candidate)
                .unwrap()
                .step,
            DispatcherDrainStep::Quiescent
        );
        let mut running_timer = timer.clone();
        running_timer.insert("UnitFileState".into(), "enabled".into());
        running_timer.insert("ActiveState".into(), "active".into());
        running_timer.insert("SubState".into(), "waiting".into());
        assert_eq!(
            dispatcher_drain_state(
                &running_timer,
                &service,
                &running_timer,
                DispatcherUnitIdentity::Candidate
            )
            .unwrap()
            .step,
            DispatcherDrainStep::DisableTimer
        );
        running_timer.insert("UnitFileState".into(), "disabled".into());
        assert_eq!(
            dispatcher_drain_state(
                &running_timer,
                &service,
                &running_timer,
                DispatcherUnitIdentity::Candidate
            )
            .unwrap()
            .step,
            DispatcherDrainStep::StopTimer
        );
        let mut running_service = service.clone();
        running_service.insert("ActiveState".into(), "activating".into());
        running_service.insert("MainPID".into(), "1234".into());
        assert_eq!(
            dispatcher_drain_state(
                &timer,
                &running_service,
                &timer,
                DispatcherUnitIdentity::Candidate
            )
            .unwrap()
            .step,
            DispatcherDrainStep::AwaitService
        );
        assert!(dispatcher_drain_state(
            &timer,
            &service,
            &running_timer,
            DispatcherUnitIdentity::Candidate
        )
        .is_none());

        for (key, value) in [
            ("UnitFileState", "enabled"),
            ("UnitFileState", "enabled-runtime"),
            ("NeedDaemonReload", "yes"),
            ("ActiveState", "active"),
            ("Job", "101"),
            ("LoadState", "not-found"),
            ("Triggers", "unrelated.service"),
        ] {
            let mut bad = timer.clone();
            bad.insert(key.into(), value.into());
            assert!(
                !release_dispatcher_snapshot_quiescent(
                    &bad,
                    &service,
                    &bad,
                    DispatcherUnitIdentity::Candidate
                ),
                "{key}"
            );
            assert!(
                !release_dispatcher_snapshot_quiescent(
                    &timer,
                    &service,
                    &bad,
                    DispatcherUnitIdentity::Candidate
                ),
                "timer raced"
            );
        }
        for (key, value) in [
            ("MainPID", "1"),
            ("NeedDaemonReload", "yes"),
            ("Type", "simple"),
            ("ControlGroup", "/system.slice/fixture.service"),
            ("Job", "101"),
            ("Result", "exit-code"),
            ("ActiveState", "activating"),
            ("TriggeredBy", "unrelated.timer"),
        ] {
            let mut bad = service.clone();
            bad.insert(key.into(), value.into());
            assert!(
                !release_dispatcher_snapshot_quiescent(
                    &timer,
                    &bad,
                    &timer,
                    DispatcherUnitIdentity::Candidate
                ),
                "{key}"
            );
        }
        let mut legacy = service.clone();
        legacy.insert(
            "ExecStart".into(),
            service["ExecStart"].replace("python -B ", "python "),
        );
        assert!(
            dispatcher_drain_state(&timer, &legacy, &timer, DispatcherUnitIdentity::Legacy)
                .is_some()
        );
        assert!(
            dispatcher_drain_state(&timer, &legacy, &timer, DispatcherUnitIdentity::Candidate)
                .is_none()
        );
        assert!(
            dispatcher_drain_state(&timer, &service, &timer, DispatcherUnitIdentity::Legacy)
                .is_none()
        );
        assert_eq!(
            dispatcher_unit_identity(DISPATCHER_CANDIDATE),
            Some(DispatcherUnitIdentity::Candidate)
        );
        let old = std::str::from_utf8(DISPATCHER_CANDIDATE).unwrap()
            .replace("# A Root bundle switch must not create an unqualified __pycache__ after\n# the stage was sealed; -B preserves byte-closed rollback/recovery readback.\n", "")
            .replace("python -B ", "python ");
        assert_eq!(
            dispatcher_unit_identity(old.as_bytes()),
            Some(DispatcherUnitIdentity::Legacy)
        );
        assert_eq!(
            dispatcher_unit_identity(format!("{old}# drift\n").as_bytes()),
            None
        );
        let effective = service.get("ExecStart").unwrap();
        for drifted in [
            effective.replace(" -B ", " "),
            effective.replace("/pg-release-operator/", "/wrong-bundle/"),
            effective.replace("ignore_errors=no", "ignore_errors=yes"),
            format!("{effective} {effective}"),
        ] {
            let mut bad = service.clone();
            bad.insert("ExecStart".into(), drifted);
            assert!(!release_dispatcher_snapshot_quiescent(
                &timer,
                &bad,
                &timer,
                DispatcherUnitIdentity::Candidate
            ));
        }
        let mut missing_exec = service.clone();
        missing_exec.remove("ExecStart");
        assert!(!release_dispatcher_snapshot_quiescent(
            &timer,
            &missing_exec,
            &timer,
            DispatcherUnitIdentity::Candidate
        ));
        let mut missing = service.clone();
        missing.remove("ControlGroup");
        assert!(!release_dispatcher_snapshot_quiescent(
            &timer,
            &missing,
            &timer,
            DispatcherUnitIdentity::Candidate
        ));
    }

    #[test]
    fn incomplete_systemctl_show_cannot_invent_not_found_or_inactive() {
        let output = Command::new("/usr/bin/sh")
            .args(["-c", "printf 'ControlGroup=/system.slice/demo.service\\n'"])
            .output()
            .unwrap();
        let error = parse_systemctl_show_output(output).unwrap_err();
        assert_eq!(error.code, RuntimeErrorCode::ToolFailed);
        assert!(error.retryable);
    }

    #[test]
    fn failed_systemctl_show_with_partial_stdout_is_not_native_truth() {
        let output = Command::new("/usr/bin/sh")
            .args([
                "-c",
                "printf 'LoadState=not-found\\nActiveState=inactive\\nJob=\\n'; exit 3",
            ])
            .output()
            .unwrap();
        let error = parse_systemctl_show_output(output).unwrap_err();
        assert_eq!(error.code, RuntimeErrorCode::ToolFailed);
    }

    #[test]
    fn systemctl_show_without_manager_job_state_is_not_terminal_evidence() {
        let output = Command::new("/usr/bin/sh")
            .args([
                "-c",
                "printf 'LoadState=not-found\\nActiveState=inactive\\n'",
            ])
            .output()
            .unwrap();
        assert!(parse_systemctl_show_output(output).is_err());
    }

    #[test]
    fn duplicate_systemctl_state_cannot_silently_override_first_observation() {
        let output = Command::new("/usr/bin/sh")
            .args([
                "-c",
                "printf 'LoadState=loaded\\nActiveState=active\\nActiveState=inactive\\nJob=\\n'",
            ])
            .output()
            .unwrap();
        assert!(parse_systemctl_show_output(output).is_err());
    }

    #[test]
    fn unrecognized_systemctl_active_state_is_unknown_not_inactive() {
        let output = Command::new("/usr/bin/sh")
            .args([
                "-c",
                "printf 'LoadState=loaded\\nActiveState=indeterminate\\nJob=\\n'",
            ])
            .output()
            .unwrap();
        assert!(parse_systemctl_show_output(output).is_err());
    }

    #[test]
    fn explicit_systemctl_not_found_is_native_negative_evidence() {
        let output = Command::new("/usr/bin/sh")
            .args([
                "-c",
                "printf 'LoadState=not-found\\nActiveState=inactive\\nSubState=dead\\nJob=\\nInvocationID=\\nControlGroup=\\nMainPID=0\\nResult=success\\nExecMainCode=0\\nExecMainStatus=0\\n'",
            ])
            .output()
            .unwrap();
        let properties = parse_systemctl_show_output(output).unwrap();
        assert_eq!(
            properties.get("LoadState").map(String::as_str),
            Some("not-found")
        );
        assert_eq!(
            properties.get("ActiveState").map(String::as_str),
            Some("inactive")
        );
        assert!(!unit_has_pending_job(&properties));
    }

    #[test]
    fn three_fields_without_full_systemd_witness_are_inconclusive() {
        let output = Command::new("/usr/bin/sh")
            .args([
                "-c",
                "printf 'LoadState=loaded\nActiveState=inactive\nJob=\n'",
            ])
            .output()
            .unwrap();
        assert!(parse_systemctl_show_output(output).is_err());
    }

    #[test]
    fn unrecognized_systemctl_load_state_is_unknown_not_false() {
        let output = Command::new("/usr/bin/sh")
            .args(["-c", "printf 'LoadState=BROKEN\nActiveState=inactive\nSubState=dead\nJob=\nInvocationID=\nControlGroup=\nMainPID=0\nResult=success\nExecMainCode=0\nExecMainStatus=0\n'"])
            .output().unwrap();
        assert!(parse_systemctl_show_output(output).is_err());
    }

    #[test]
    #[ignore = "requires a running native Linux systemd manager"]
    fn native_systemctl_missing_unit_is_explicit_negative_evidence() {
        let properties = systemctl_show("ordivon-r9-unknown-unit-20261111.service").unwrap();
        assert_eq!(properties["LoadState"], "not-found");
        assert_eq!(properties["ActiveState"], "inactive");
        assert_eq!(properties["Job"], "");
        assert!(!unit_is_active(&properties));
        assert!(!unit_has_pending_job(&properties));
    }

    #[test]
    fn pending_manager_job_is_distinguished_from_settled_inactive_unit() {
        let pending = BTreeMap::from([
            ("ActiveState".to_string(), "inactive".to_string()),
            ("Job".to_string(), "4242".to_string()),
        ]);
        assert!(!unit_is_active(&pending));
        assert!(unit_has_pending_job(&pending));

        let settled = BTreeMap::from([
            ("ActiveState".to_string(), "inactive".to_string()),
            ("Job".to_string(), String::new()),
        ]);
        assert!(!unit_is_active(&settled));
        assert!(!unit_has_pending_job(&settled));
    }

    #[test]
    fn bounded_observation_output_fails_fast_for_hung_cli() {
        let mut command = Command::new("/usr/bin/sh");
        command.args(["-c", "sleep 5"]);
        let started = Instant::now();
        let error =
            bounded_observation_output(&mut command, Duration::from_millis(50), "test observation")
                .unwrap_err();
        assert_eq!(error.code, RuntimeErrorCode::ToolFailed);
        assert!(error.retryable);
        assert!(error.message.contains("timed out"));
        assert!(started.elapsed() < Duration::from_secs(1));
    }

    #[test]
    fn bounded_observation_output_preserves_success_output() {
        let mut command = Command::new("/usr/bin/printf");
        command.arg("ok");
        let output =
            bounded_observation_output(&mut command, Duration::from_secs(1), "test observation")
                .unwrap();
        assert!(output.status.success());
        assert_eq!(output.stdout, b"ok");
    }

    #[test]
    fn systemd_run_command_uses_native_encrypted_credential_for_job_snapshot() {
        let budget = super::super::super::ExecutionBudget::default();
        let environment = BTreeMap::new();
        let credential_names = vec!["api_key".to_string()];
        let command = build_systemd_run_command(&SystemdRunSpec {
            unit_name: "ordivon-credential-test.service",
            runner: Path::new("/usr/bin/true"),
            bundle_path: Path::new("/tmp/ordivon-credential-bundle"),
            workspace_path: Path::new("/tmp/ordivon-credential-workspace"),
            workspace_git_common_dir: None,
            cargo_target_mount: None,
            input_set_path: None,
            credential_source_root: Some(Path::new("/tmp/job-credentials/job-test")),
            credential_names: &credential_names,
            runtime_ceiling_ms: 5_000,
            budget: &budget,
            execution_profile: super::super::super::ExecutionProfile::TrustedLocal,
            environment: &environment,
        })
        .unwrap();
        let args = command
            .get_args()
            .map(|arg| arg.to_string_lossy().into_owned())
            .collect::<Vec<_>>();
        assert!(args.iter().any(|arg| {
            arg == "--property=LoadCredentialEncrypted=api_key:/tmp/job-credentials/job-test/api_key"
        }));
        assert!(!args.iter().any(|arg| arg.contains("sha256:")));
    }
}
