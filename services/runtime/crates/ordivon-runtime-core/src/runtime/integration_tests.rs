use super::{AdmissionOutcome, CreatedAdmission, RuntimeExecutionPlan, SubmitRequest};
use super::{JobRunRequest, UniversalExecutionRequest};
use crate::universal::{
    create_git_workspace, remove_git_workspace, write_workspace_text, WorkspaceWriteRequest,
};
use crate::{
    ArtifactContentRequest, ArtifactReadRequest, AttemptState, ExecutionBudget, ExecutionProposal,
    ExecutionStepProposal, ForeignReference, GitWorkspaceCreateRequest, HostDependencyBinding,
    InputAuthority, InputBindingRequest, JobCancelRequest, JobObservation, JobObserveRequest,
    JobObserveWaitUntil, JobRunProposal, RegistryConfig, Runtime, RuntimeConfig,
    RuntimeJobListRequest, RuntimeResult, UniversalExecutorConfig, WorkspaceCloseRequest,
    WorkspaceMutateRequest, WorkspaceMutation, WorkspaceMutationMode, RUNTIME_SCHEMA_VERSION,
    UNIVERSAL_EXEC_SCHEMA_VERSION,
};
use rusqlite::Connection;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Barrier};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use uuid::Uuid;

fn proposal_from_concrete_request(request: &JobRunRequest) -> JobRunProposal {
    JobRunProposal {
        schema_version: request.schema_version,
        client_request_id: request.client_request_id.clone(),
        principal: request.principal.clone(),
        global_limit: request.global_limit,
        execution: ExecutionProposal {
            workspace_id: request.execution.workspace_id.clone(),
            executable: request.execution.executable.clone(),
            args: request.execution.args.clone(),
            cwd_relative: request.execution.cwd_relative.clone(),
            env: request.execution.env.clone(),
            timeout_ms: Some(request.execution.timeout_ms),
            stdout_limit_bytes: Some(request.execution.stdout_limit_bytes),
            stderr_limit_bytes: Some(request.execution.stderr_limit_bytes),
            steps: request
                .execution
                .steps
                .iter()
                .map(|step| ExecutionStepProposal {
                    id: step.id.clone(),
                    executable: step.executable.clone(),
                    args: step.args.clone(),
                    cwd_relative: step.cwd_relative.clone(),
                    env: step.env.clone(),
                    timeout_ms: Some(step.timeout_ms),
                    continue_on_error: step.continue_on_error,
                })
                .collect(),
            budget: request.execution.budget.clone().into(),
            execution_profile: request.execution.execution_profile,
            execution_target: request.execution.execution_target,
            windows_authority: request.execution.windows_authority,
            windows_context: None,
            foreign_references: request.execution.foreign_references.clone(),
            host_dependencies: request.execution.host_dependencies.clone(),
        },
        wait_ms: request.wait_ms,
        stdout_tail_bytes: request.stdout_tail_bytes,
        stderr_tail_bytes: request.stderr_tail_bytes,
    }
}

trait RunJobWithInputsViaProposalTestExt {
    fn run_job_with_inputs_via_proposal(
        &self,
        request: &JobRunRequest,
        inputs: &[InputBindingRequest],
    ) -> RuntimeResult<JobObservation>;
}

impl RunJobWithInputsViaProposalTestExt for Runtime {
    fn run_job_with_inputs_via_proposal(
        &self,
        request: &JobRunRequest,
        inputs: &[InputBindingRequest],
    ) -> RuntimeResult<JobObservation> {
        self.run_job_proposal_with_inputs(&proposal_from_concrete_request(request), inputs)
    }
}

fn digest(value: &[u8]) -> String {
    format!("sha256:{}", hex::encode(Sha256::digest(value)))
}

fn wall_clock_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_millis() as u64
}

fn file_digest(path: &Path) -> String {
    digest(&fs::read(path).unwrap())
}

fn command_output(program: &str, args: &[&str], cwd: &Path) -> String {
    let output = Command::new(program)
        .args(args)
        .current_dir(cwd)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    String::from_utf8(output.stdout).unwrap().trim().to_string()
}

fn wait_for_file(path: &Path) {
    let deadline = Instant::now() + Duration::from_secs(10);
    while !path.is_file() && Instant::now() < deadline {
        thread::sleep(Duration::from_millis(25));
    }
    assert!(path.is_file(), "{} was not written in time", path.display());
}

fn integration_source_repo(root: &Path) -> (PathBuf, String) {
    let repo = root.join("source");
    fs::create_dir_all(&repo).unwrap();
    command_output("git", &["init", "-q"], &repo);
    command_output(
        "git",
        &[
            "config",
            "user.email",
            "runtime-integration@ordivon.invalid",
        ],
        &repo,
    );
    command_output(
        "git",
        &["config", "user.name", "Ordivon Runtime Integration"],
        &repo,
    );
    fs::write(repo.join("README.md"), "integration source\n").unwrap();
    command_output("git", &["add", "README.md"], &repo);
    command_output("git", &["commit", "-qm", "integration source"], &repo);
    let repo = fs::canonicalize(repo).unwrap();
    let revision = command_output("git", &["rev-parse", "HEAD"], &repo);
    (repo, revision)
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_transactional_runtime_executes_replays_and_releases_capacity() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let runner_path =
        PathBuf::from(std::env::var("ORDIVON_RUNNER_PATH").expect("ORDIVON_RUNNER_PATH"));
    let root =
        PathBuf::from("/root/.local/share/ordivon-integration").join(Uuid::now_v7().to_string());
    let (repo, revision) = integration_source_repo(&root);
    let store = root.join("store");
    let executor = UniversalExecutorConfig {
        store_root: store.clone(),
        workspace_root: None,
        workspace_uid: None,
        workspace_gid: None,
        runner_path: Some(runner_path),
        allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
        max_runtime_ms: 24 * 60 * 60 * 1000,
        max_output_bytes: 64 * 1024 * 1024,
    };
    executor.ensure_store().unwrap();
    let workspace_id = format!("runtime-it-{}", Uuid::now_v7());
    create_git_workspace(
        &executor,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.clone(),
            source_repo: repo.to_string_lossy().into_owned(),
            source_revision: revision,
        },
    )
    .unwrap();

    write_workspace_text(
        &executor,
        &WorkspaceWriteRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.clone(),
            relative_path: "runtime_it.py".to_string(),
            content: "import os\nfrom pathlib import Path\ntarget=os.environ['CARGO_TARGET_DIR']\nroot=Path(target)\nroot.mkdir(parents=True, exist_ok=True)\n(root/'p5-runtime-marker.txt').write_text('PRIVATE_TARGET')\nprint('RUNTIME_OK', flush=True)\nprint('P5_CARGO_TARGET='+target, flush=True)\nprint('P5_CARGO_REAL='+str(root.resolve()), flush=True)\n".to_string(),
            expected_digest: None,
        },
    )
    .unwrap();
    let runtime = Runtime::new(RuntimeConfig {
        node_id: "test-node".to_string(),
        registry: crate::RegistryConfig {
            db_path: root.join("registry/registry.sqlite3"),
            store_root: root.join("registry"),
            busy_timeout_ms: 5000,
        },
        executor: executor.clone(),
        startup_grace_ms: 2000,
        windows: None,
    })
    .unwrap();
    let request = JobRunRequest {
        schema_version: RUNTIME_SCHEMA_VERSION,
        client_request_id: format!("request:it:{}", Uuid::now_v7()),
        principal: "principal:integration".to_string(),
        global_limit: 2,
        execution: UniversalExecutionRequest {
            workspace_id: workspace_id.clone(),
            executable: "/usr/bin/python3.14".to_string(),
            args: vec!["runtime_it.py".to_string()],
            cwd_relative: ".".to_string(),
            env: Default::default(),
            timeout_ms: 10_000,
            stdout_limit_bytes: 65_536,
            stderr_limit_bytes: 65_536,
            steps: Vec::new(),
            budget: crate::ExecutionBudget::default(),
            execution_profile: crate::ExecutionProfile::TrustedLocal,
            execution_target: crate::ExecutionTarget::LocalLinux,
            windows_authority: crate::WindowsAuthority::Limited,
            windows_context: None,
            foreign_references: Vec::new(),
            host_dependencies: Vec::new(),
        },
        wait_ms: 30_000,
        stdout_tail_bytes: 4096,
        stderr_tail_bytes: 4096,
    };
    let first = runtime.run_job(&request).unwrap();
    assert_eq!(first.status, "succeeded");
    assert!(first.stdout_tail.contains("RUNTIME_OK"));
    assert!(first
        .stdout_tail
        .contains("P5_CARGO_TARGET=/run/ordivon/cargo-target"));
    let private_target = executor
        .build_caches_root()
        .join(&workspace_id)
        .join("cargo");
    assert_eq!(
        fs::read_to_string(private_target.join("p5-runtime-marker.txt")).unwrap(),
        "PRIVATE_TARGET"
    );
    assert!(first
        .stdout_tail
        .contains(&format!("P5_CARGO_REAL={}", private_target.display())));
    let stdout_descriptor = first
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "stdout")
        .unwrap();
    assert_eq!(
        stdout_descriptor.artifact_id,
        format!("{}.stdout", first.attempt_id.as_deref().unwrap())
    );
    assert_eq!(stdout_descriptor.dropped_bytes, Some(0));
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);

    let replay = runtime.run_job(&request).unwrap();
    assert_eq!(replay.job_id, first.job_id);
    assert_eq!(replay.status, "succeeded");

    let listed = runtime
        .list_jobs(&RuntimeJobListRequest {
            limit: 10,
            cursor: None,
            client_request_id: None,
            workspace_id: None,
        })
        .unwrap();
    assert_eq!(listed.jobs.len(), 1);
    assert_eq!(listed.jobs[0].job_id, first.job_id);
    assert_eq!(listed.jobs[0].client_request_id, request.client_request_id);
    assert_eq!(listed.jobs[0].workspace_id, workspace_id);
    assert_eq!(listed.jobs[0].executable_name, "python3.14");
    assert_eq!(listed.jobs[0].artifact_count, 6);
    let artifacts = runtime.registry().list_artifacts(&first.job_id).unwrap();
    let artifact_kinds = artifacts
        .iter()
        .map(|artifact| artifact.kind.as_str())
        .collect::<std::collections::BTreeSet<_>>();
    assert_eq!(
        artifact_kinds,
        std::collections::BTreeSet::from([
            "execution_result",
            "resource_receipt",
            "stderr",
            "stdout",
            "terminal_evidence",
            "workspace_source_observation",
        ])
    );
    let resource_receipt = artifacts
        .iter()
        .find(|artifact| artifact.kind == "resource_receipt")
        .unwrap();
    let receipt = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: first.job_id.clone(),
            artifact_id: resource_receipt.artifact_id.clone(),
            offset: 0,
            max_bytes: 65_536,
        })
        .unwrap();
    let receipt: serde_json::Value = serde_json::from_str(&receipt.content).unwrap();
    assert_eq!(receipt["schemaVersion"], 1);
    assert_eq!(receipt["jobId"], first.job_id);
    assert_eq!(receipt["attemptId"], first.attempt_id.as_deref().unwrap());
    assert_eq!(receipt["scope"], "attempt_cgroup_including_runner");
    assert_eq!(receipt["provider"], "linux_cgroup_v2");
    assert!(receipt["cpu"]["usageUsec"]
        .as_u64()
        .is_some_and(|value| value > 0));
    assert!(receipt["memory"]["peakBytes"]
        .as_u64()
        .is_some_and(|value| value > 0));
    assert!(receipt["io"]["readBytes"].as_u64().is_some());
    assert!(receipt["io"]["writeBytes"].as_u64().is_some());
    let stdout = artifacts
        .iter()
        .find(|artifact| artifact.kind == "stdout")
        .unwrap();
    let read = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: first.job_id.clone(),
            artifact_id: stdout.artifact_id.clone(),
            offset: 0,
            max_bytes: 4096,
        })
        .unwrap();
    assert!(read.content.contains("RUNTIME_OK"));
    assert!(read.eof);

    let binary_projection = runtime
        .read_artifact_content(&ArtifactContentRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: first.job_id.clone(),
            artifact_id: stdout.artifact_id.clone(),
            max_bytes: 65_536,
        })
        .unwrap();
    assert_eq!(binary_projection.metadata.digest, stdout.digest);
    assert_eq!(
        binary_projection.metadata.media_type,
        "text/plain; charset=utf-8"
    );
    assert_eq!(
        binary_projection.metadata.byte_length,
        binary_projection.bytes.len() as u64
    );
    assert!(binary_projection
        .bytes
        .windows(b"RUNTIME_OK".len())
        .any(|window| window == b"RUNTIME_OK"));

    let too_small = runtime
        .read_artifact_content(&ArtifactContentRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: first.job_id.clone(),
            artifact_id: stdout.artifact_id.clone(),
            max_bytes: 1,
        })
        .unwrap_err();
    assert_eq!(too_small.field.as_deref(), Some("maxBytes"));

    let custom_target = root.join("caller-custom-cargo-target");
    let mut custom_request = request.clone();
    custom_request.client_request_id = format!("request:it-custom:{}", Uuid::now_v7());
    custom_request.execution.env.insert(
        "CARGO_TARGET_DIR".to_string(),
        custom_target.to_string_lossy().into_owned(),
    );
    let custom = runtime.run_job(&custom_request).unwrap();
    assert_eq!(custom.status, "succeeded", "{}", custom.stderr_tail);
    assert!(custom
        .stdout_tail
        .contains(&format!("P5_CARGO_TARGET={}", custom_target.display())));
    assert_eq!(
        fs::read_to_string(custom_target.join("p5-runtime-marker.txt")).unwrap(),
        "PRIVATE_TARGET"
    );
    println!(
        "P5_STABLE_BUILD_PRESENTATION jobId={} stable=/run/ordivon/cargo-target privateBacking={} customOverrideJob={}",
        first.job_id,
        private_target.display(),
        custom.job_id
    );

    let attempt_id = first.attempt_id.unwrap();
    let unit = format!("ordivon-{attempt_id}.service");
    let _ = Command::new("systemctl").args(["stop", &unit]).output();
    let _ = Command::new("systemctl")
        .args(["reset-failed", &unit])
        .output();
    remove_git_workspace(
        &executor,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.clone(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    fs::remove_dir_all(&root).unwrap();
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_immutable_input_freezes_bytes_and_replays_without_source_authority() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("immutable-input-replay");
    context.write(
        "input_probe.py",
        r#"import json, os, time
from pathlib import Path
root = Path(os.environ["ORDIVON_INPUT_ROOT"])
path = root / "finance" / "data.txt"
write_result = "unexpected-success"
try:
    path.write_text("PAYLOAD-MUTATION\n")
except Exception as error:
    write_result = f"{type(error).__name__}:{error}"
time.sleep(1.2)
print(json.dumps({"input": path.read_text().strip(), "write": write_result}, sort_keys=True), flush=True)
"#,
    );

    let authority_root = context.root.join("finance-authority");
    fs::create_dir_all(&authority_root).unwrap();
    let source = authority_root.join("data.txt");
    fs::write(&source, b"S0\n").unwrap();
    let expected_digest = digest(b"S0\n");
    let inputs = vec![InputBindingRequest {
        authority: "finance".to_string(),
        relative_object: "data.txt".to_string(),
        expected_digest: expected_digest.clone(),
        presentation_relative_path: "finance/data.txt".to_string(),
    }];
    let authorities = vec![InputAuthority {
        name: "finance".to_string(),
        root: authority_root.clone(),
    }];

    let runtime = context.runtime_with_input_authorities(2_000, authorities);
    let mut request = context.request("input_probe.py", 0);
    request.client_request_id = format!("request:immutable-input:{}", Uuid::now_v7());
    request.execution.execution_profile = crate::ExecutionProfile::ContainedLocal;
    let submitted = runtime
        .run_job_with_inputs_via_proposal(&request, &inputs)
        .unwrap();
    fs::write(&source, b"S1\n").unwrap();

    let final_observation = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: submitted.job_id.clone(),
            wait_ms: 30_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 16_384,
            stderr_tail_bytes: 16_384,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(final_observation.status, "succeeded");
    let stdout: serde_json::Value =
        serde_json::from_str(final_observation.stdout_tail.trim()).unwrap();
    assert_eq!(stdout["input"], "S0");
    assert!(stdout["write"]
        .as_str()
        .unwrap()
        .contains("Read-only file system"));
    assert_eq!(fs::read_to_string(&source).unwrap(), "S1\n");

    let terminal = final_observation
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "terminal_evidence")
        .unwrap();
    let evidence = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: final_observation.job_id.clone(),
            artifact_id: terminal.artifact_id.clone(),
            offset: 0,
            max_bytes: 65_536,
        })
        .unwrap();
    let evidence_text = evidence.content.clone();
    let evidence: serde_json::Value = serde_json::from_str(&evidence_text).unwrap();
    assert!(evidence["inputSetId"].as_str().is_some());
    assert!(!evidence_text.contains(&authority_root.to_string_lossy().into_owned()));
    assert!(!evidence_text.contains("input-materializations/"));
    let bindings = evidence["effectiveInputs"].as_array().unwrap();
    assert_eq!(bindings.len(), 1);
    assert_eq!(bindings[0]["authority"], "finance");
    assert_eq!(bindings[0]["digest"], expected_digest);
    assert_eq!(bindings[0]["presentationRelativePath"], "finance/data.txt");
    assert_eq!(bindings[0]["access"], "read_only");

    let owned_root = context.executor.job_input_path(&final_observation.job_id);
    assert_eq!(
        fs::read(owned_root.join("finance/data.txt")).unwrap(),
        b"S0\n"
    );
    assert!(fs::read_dir(context.executor.input_materializations_root())
        .unwrap()
        .filter_map(Result::ok)
        .all(|entry| entry.file_name().to_string_lossy().starts_with('.')));

    drop(runtime);
    fs::remove_dir_all(&authority_root).unwrap();
    // Durable replay must not consult current authority or require it to be configured.
    let restarted = context.runtime(2_000);
    let replay = restarted
        .run_job_with_inputs_via_proposal(&request, &inputs)
        .unwrap();
    assert_eq!(replay.job_id, final_observation.job_id);
    assert_eq!(replay.status, "succeeded");

    let mut changed_inputs = inputs.clone();
    changed_inputs[0].expected_digest = digest(b"different-input\n");
    let conflict = restarted
        .run_job_with_inputs_via_proposal(&request, &changed_inputs)
        .unwrap_err();
    assert_eq!(conflict.code, crate::RuntimeErrorCode::IdempotencyConflict);
    assert_eq!(restarted.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_trusted_local_immutable_input_is_read_only_without_private_network() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("immutable-input-trusted-network");
    context.write(
        "trusted_input_probe.py",
        r#"import json, os
from pathlib import Path
path = Path(os.environ["ORDIVON_INPUT_ROOT"]) / "finance" / "config.toml"
write_result = "unexpected-success"
try:
    path.write_text("MUTATED\n")
except Exception as error:
    write_result = f"{type(error).__name__}:{error}"
print(json.dumps({
    "input": path.read_text().strip(),
    "write": write_result,
    "netns": os.readlink("/proc/self/ns/net"),
}, sort_keys=True), flush=True)
"#,
    );
    let authority_root = context.root.join("finance-observer-authority");
    fs::create_dir_all(&authority_root).unwrap();
    fs::write(authority_root.join("config.toml"), b"OPAQUE-CONFIG\n").unwrap();
    let runtime = context.runtime_with_input_authorities(
        2_000,
        vec![InputAuthority {
            name: "finance-provider-observer-materials".to_string(),
            root: authority_root,
        }],
    );
    let mut request = context.request("trusted_input_probe.py", 30_000);
    request.client_request_id = format!("request:immutable-input-trusted:{}", Uuid::now_v7());
    request.execution.execution_profile = crate::ExecutionProfile::TrustedLocal;
    let inputs = vec![InputBindingRequest {
        authority: "finance-provider-observer-materials".to_string(),
        relative_object: "config.toml".to_string(),
        expected_digest: digest(b"OPAQUE-CONFIG\n"),
        presentation_relative_path: "finance/config.toml".to_string(),
    }];
    let host_netns = fs::read_link("/proc/self/ns/net").unwrap();
    let terminal = runtime
        .run_job_with_inputs_via_proposal(&request, &inputs)
        .unwrap();
    assert_eq!(terminal.status, "succeeded", "{}", terminal.stderr_tail);
    let stdout: serde_json::Value = serde_json::from_str(terminal.stdout_tail.trim()).unwrap();
    assert_eq!(stdout["input"], "OPAQUE-CONFIG");
    assert!(stdout["write"]
        .as_str()
        .unwrap()
        .contains("Read-only file system"));
    assert_eq!(stdout["netns"], host_netns.to_string_lossy().as_ref());
    let plan = runtime.registry().execution_plan(&terminal.job_id).unwrap();
    assert_eq!(
        plan.execution_profile,
        crate::ExecutionProfile::TrustedLocal
    );
    assert_eq!(plan.effective_inputs.len(), 1);
    assert_eq!(
        plan.effective_inputs[0].authority,
        "finance-provider-observer-materials"
    );
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_failed_capacity_admission_discards_prepared_state_and_rechecks_current_authority() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("immutable-input-capacity-cleanup");
    let authority_root = context.root.join("authority");
    fs::create_dir_all(&authority_root).unwrap();
    let source = authority_root.join("input.bin");
    fs::write(&source, b"AUTHORIZED-S0").unwrap();
    let runtime = context.runtime_with_input_authorities(
        2_000,
        vec![InputAuthority {
            name: "finance-state".to_string(),
            root: authority_root.clone(),
        }],
    );
    let mut holder = context.request("input-capacity-holder", 0);
    holder.execution.executable = "/usr/bin/sleep".to_string();
    holder.execution.args = vec!["5".to_string()];
    let holder = runtime.run_job(&holder).unwrap();
    assert!(!holder.execution_terminal);
    let inputs = vec![InputBindingRequest {
        authority: "finance-state".to_string(),
        relative_object: "input.bin".to_string(),
        expected_digest: file_digest(&source),
        presentation_relative_path: "state/input.bin".to_string(),
    }];
    let mut blocked = context.request("input-capacity-blocked", 0);
    blocked.client_request_id = format!("request:input-capacity-blocked:{}", Uuid::now_v7());
    blocked.execution.execution_profile = crate::ExecutionProfile::ContainedLocal;
    blocked.execution.executable = "/usr/bin/true".to_string();
    blocked.execution.args.clear();
    let error = runtime
        .run_job_with_inputs_via_proposal(&blocked, &inputs)
        .unwrap_err();
    assert_eq!(error.code, crate::RuntimeErrorCode::ConcurrencyLimit);
    assert!(fs::read_dir(context.executor.input_materializations_root())
        .unwrap()
        .filter_map(Result::ok)
        .all(|entry| entry.file_name().to_string_lossy().starts_with('.')));
    fs::write(&source, b"AUTHORIZED-S1").unwrap();
    runtime
        .cancel_job(&JobCancelRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: holder.job_id.clone(),
        })
        .unwrap();
    runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: holder.job_id,
            wait_ms: 10_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 1024,
            stderr_tail_bytes: 1024,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    let drift = runtime
        .run_job_with_inputs_via_proposal(&blocked, &inputs)
        .unwrap_err();
    assert_eq!(drift.code, crate::RuntimeErrorCode::InvalidRequest);
    assert_eq!(drift.field.as_deref(), Some("inputs[0].expectedDigest"));
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_opened_input_authority_survives_configured_path_replacement() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("immutable-input-authority-capability");
    let authority_path = context.root.join("authority");
    let outside = context.root.join("outside");
    fs::create_dir_all(&authority_path).unwrap();
    fs::create_dir_all(&outside).unwrap();
    fs::write(authority_path.join("data.bin"), b"ALLOWED").unwrap();
    fs::write(outside.join("data.bin"), b"SECRET").unwrap();
    let runtime = context.runtime_with_input_authorities(
        2_000,
        vec![InputAuthority {
            name: "finance-state".to_string(),
            root: authority_path.clone(),
        }],
    );
    let original = context.root.join("authority-original");
    fs::rename(&authority_path, &original).unwrap();
    std::os::unix::fs::symlink(&outside, &authority_path).unwrap();
    let mut request = context.request("authority-capability", 30_000);
    request.client_request_id = format!("request:authority-capability:{}", Uuid::now_v7());
    request.execution.execution_profile = crate::ExecutionProfile::ContainedLocal;
    request.execution.executable = "/usr/bin/python3.14".to_string();
    request.execution.args = vec![
        "-c".to_string(),
        "from pathlib import Path; import os; print((Path(os.environ['ORDIVON_INPUT_ROOT'])/'data.bin').read_text())".to_string(),
    ];
    let inputs = vec![InputBindingRequest {
        authority: "finance-state".to_string(),
        relative_object: "data.bin".to_string(),
        expected_digest: digest(b"ALLOWED"),
        presentation_relative_path: "data.bin".to_string(),
    }];
    let terminal = runtime
        .run_job_with_inputs_via_proposal(&request, &inputs)
        .unwrap();
    assert_eq!(terminal.status, "succeeded", "{}", terminal.stderr_tail);
    assert_eq!(terminal.stdout_tail.trim(), "ALLOWED");
    assert_eq!(
        fs::read(
            context
                .executor
                .job_input_path(&terminal.job_id)
                .join("data.bin")
        )
        .unwrap(),
        b"ALLOWED"
    );
}

struct IntegrationContext {
    root: PathBuf,
    repo: PathBuf,
    revision: String,
    executor: UniversalExecutorConfig,
    registry: RegistryConfig,
    workspace_id: String,
}

impl IntegrationContext {
    fn new(label: &str) -> Self {
        let runner_path =
            PathBuf::from(std::env::var("ORDIVON_RUNNER_PATH").expect("ORDIVON_RUNNER_PATH"));
        let root = PathBuf::from("/root/.local/share/ordivon-integration")
            .join(format!("{label}-{}", Uuid::now_v7()));
        let (repo, revision) = integration_source_repo(&root);
        let executor = UniversalExecutorConfig {
            store_root: root.join("store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some(runner_path),
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 24 * 60 * 60 * 1000,
            max_output_bytes: 64 * 1024 * 1024,
        };
        executor.ensure_store().unwrap();
        let workspace_id = format!("runtime-{label}-{}", Uuid::now_v7());
        create_git_workspace(
            &executor,
            &GitWorkspaceCreateRequest {
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: workspace_id.clone(),
                source_repo: repo.to_string_lossy().into_owned(),
                source_revision: revision.clone(),
            },
        )
        .unwrap();
        Self {
            registry: RegistryConfig {
                db_path: root.join("registry/registry.sqlite3"),
                store_root: root.join("registry"),
                busy_timeout_ms: 5000,
            },
            root,
            repo,
            revision,
            executor,
            workspace_id,
        }
    }

    fn runtime(&self, startup_grace_ms: u64) -> Runtime {
        Runtime::new(RuntimeConfig {
            node_id: "test-node".to_string(),
            registry: self.registry.clone(),
            executor: self.executor.clone(),
            startup_grace_ms,
            windows: None,
        })
        .unwrap()
    }

    fn runtime_with_input_authorities(
        &self,
        startup_grace_ms: u64,
        authorities: Vec<InputAuthority>,
    ) -> Runtime {
        Runtime::new_with_input_authorities(
            RuntimeConfig {
                node_id: "test-node".to_string(),
                registry: self.registry.clone(),
                executor: self.executor.clone(),
                startup_grace_ms,
                windows: None,
            },
            authorities,
        )
        .unwrap()
    }

    fn write(&self, path: &str, content: &str) {
        write_workspace_text(
            &self.executor,
            &WorkspaceWriteRequest {
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: self.workspace_id.clone(),
                relative_path: path.to_string(),
                content: content.to_string(),
                expected_digest: None,
            },
        )
        .unwrap();
    }

    fn request(&self, script: &str, wait_ms: u64) -> JobRunRequest {
        JobRunRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            client_request_id: format!("request:{script}:{}", Uuid::now_v7()),
            principal: "principal:integration".to_string(),
            global_limit: 8,
            execution: UniversalExecutionRequest {
                workspace_id: self.workspace_id.clone(),
                executable: "/usr/bin/python3.14".to_string(),
                args: vec![script.to_string()],
                cwd_relative: ".".to_string(),
                env: Default::default(),
                timeout_ms: 60_000,
                stdout_limit_bytes: 1_048_576,
                stderr_limit_bytes: 1_048_576,
                steps: Vec::new(),
                budget: crate::ExecutionBudget::default(),
                execution_profile: crate::ExecutionProfile::TrustedLocal,
                execution_target: crate::ExecutionTarget::LocalLinux,
                windows_authority: crate::WindowsAuthority::Limited,
                windows_context: None,
                foreign_references: Vec::new(),
                host_dependencies: Vec::new(),
            },
            wait_ms,
            stdout_tail_bytes: 8192,
            stderr_tail_bytes: 8192,
        }
    }
}

impl Drop for IntegrationContext {
    fn drop(&mut self) {
        if let Ok(entries) = fs::read_dir(self.root.join("registry/attempts")) {
            for entry in entries.flatten() {
                if let Some(attempt_id) = entry.file_name().to_str() {
                    let unit = format!("ordivon-{attempt_id}.service");
                    let _ = Command::new("systemctl").args(["stop", &unit]).output();
                    let _ = Command::new("systemctl")
                        .args(["reset-failed", &unit])
                        .output();
                }
            }
        }
        let worktrees = command_output("git", &["worktree", "list", "--porcelain"], &self.repo);
        for line in worktrees
            .lines()
            .filter_map(|line| line.strip_prefix("worktree "))
        {
            let path = PathBuf::from(line);
            if path.starts_with(&self.root) {
                let _ = Command::new("git")
                    .args(["worktree", "remove", "--force"])
                    .arg(&path)
                    .current_dir(&self.repo)
                    .output();
            }
        }
        let _ = fs::remove_dir_all(&self.root);
    }
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_two_observers_do_not_race_dispatch_of_one_accepted_attempt() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("cross-runtime-observe-race");
    let seed = context.runtime(2_000);
    let created = created_admission(
        seed.registry()
            .submit(&context.direct_submit("request:cross-runtime-observe-race", 8))
            .unwrap(),
    );
    assert_eq!(created.attempt.state, AttemptState::Accepted);
    drop(seed);

    let runtime_a = context.runtime(2_000);
    let runtime_b = context.runtime(2_000);
    let barrier = Arc::new(Barrier::new(3));
    let request = JobObserveRequest {
        schema_version: RUNTIME_SCHEMA_VERSION,
        job_id: created.job.job_id.clone(),
        wait_ms: 0,
        wait_until: JobObserveWaitUntil::Terminal,
        stdout_tail_bytes: 4096,
        stderr_tail_bytes: 4096,
        stdout_offset: None,
        stderr_offset: None,
    };
    let spawn = |runtime: Runtime| {
        let barrier = Arc::clone(&barrier);
        let request = request.clone();
        thread::spawn(move || {
            barrier.wait();
            runtime.observe_job(&request)
        })
    };
    let observer_a = spawn(runtime_a);
    let observer_b = spawn(runtime_b);
    barrier.wait();
    let result_a = observer_a.join().unwrap();
    let result_b = observer_b.join().unwrap();

    assert!(result_a.is_ok(), "observer A failed: {result_a:?}");
    assert!(result_b.is_ok(), "observer B failed: {result_b:?}");
    let latest = context
        .runtime(2_000)
        .registry()
        .get_attempt(&created.attempt.attempt_id)
        .unwrap();
    assert!(matches!(
        latest.state,
        AttemptState::Starting | AttemptState::Running | AttemptState::Succeeded
    ));
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_timeout_preserves_result_when_descendants_hold_output_pipes() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("timeout-descendant-pipes");
    let runtime = context.runtime(2_000);
    let runtime_for_call = context.runtime(2_000);
    let marker = context.root.join("timeout-target-started");
    let mut request = context.request("timeout-descendant-pipes", 10_000);
    request.execution.executable = "/usr/bin/bash".to_string();
    request.execution.args = vec![
        "-lc".to_string(),
        format!("printf started > '{}'; sleep 30 & wait", marker.display()),
    ];
    request.execution.timeout_ms = 1_000;
    let call = thread::spawn(move || runtime_for_call.run_job(&request));
    let marker_deadline = Instant::now() + Duration::from_secs(20);
    while !marker.is_file() && Instant::now() < marker_deadline {
        thread::sleep(Duration::from_millis(10));
    }
    assert!(marker.is_file(), "target did not start in time");
    let target_started = Instant::now();
    let result = call.join().unwrap().unwrap();
    assert_eq!(result.status, "timed_out");
    assert!(target_started.elapsed() < Duration::from_secs(10));
    assert!(result
        .artifacts
        .iter()
        .any(|artifact| artifact.kind == "execution_result"));
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires isolated Git/SQLite fixture and explicit local opt-in; never launches systemd"]
fn contained_local_mount_environment_override_is_rejected_before_job_admission() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("contained-mount-proposal-negative");
    let runtime = context.runtime(2_000);
    let mut request = context.request("synthetic-mount-override", 0);
    request.execution.executable = "/usr/bin/true".to_string();
    request.execution.args.clear();
    request.execution.execution_profile = crate::ExecutionProfile::ContainedLocal;
    request.execution.env.insert(
        "HOME".to_string(),
        "/root/synthetic-private-source".to_string(),
    );
    let error = runtime.run_job(&request).unwrap_err();
    assert_eq!(error.code, crate::RuntimeErrorCode::InvalidRequest);
    assert_eq!(error.field.as_deref(), Some("execution.env.HOME"));
    assert!(!error.retryable);

    let mut step_request = context.request("synthetic-step-mount-override", 0);
    step_request.execution.executable = "/usr/bin/true".to_string();
    step_request.execution.args.clear();
    step_request.execution.execution_profile = crate::ExecutionProfile::ContainedLocal;
    step_request.execution.steps = vec![crate::runtime::UniversalExecutionStep {
        id: "step-one".to_string(),
        executable: "/usr/bin/true".to_string(),
        args: Vec::new(),
        cwd_relative: ".".to_string(),
        env: BTreeMap::from([(
            "UV_CACHE_DIR".to_string(),
            "/root/synthetic-private-source".to_string(),
        )]),
        timeout_ms: 1_000,
        continue_on_error: false,
    }];
    let error = runtime.run_job(&step_request).unwrap_err();
    assert_eq!(error.code, crate::RuntimeErrorCode::InvalidRequest);
    assert_eq!(
        error.field.as_deref(),
        Some("execution.steps[0].env.UV_CACHE_DIR")
    );
    assert!(!error.retryable);
    // The source-bound plan rejects the untrusted host mount BEFORE it can
    // admit an idempotent Job, dispatch systemd, or consume workspace capacity.
    let db = Connection::open(&context.registry.db_path).unwrap();
    let admitted: i64 = db
        .query_row("SELECT count(*) FROM jobs", [], |row| row.get(0))
        .unwrap();
    assert_eq!(admitted, 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn contained_local_hides_unmounted_state_blocks_egress_and_preserves_evidence() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let runner_path =
        PathBuf::from(std::env::var("ORDIVON_RUNNER_PATH").expect("ORDIVON_RUNNER_PATH"));
    let root =
        PathBuf::from("/var/lib/ordivon-contained-integration").join(Uuid::now_v7().to_string());
    fs::create_dir_all(&root).unwrap();
    let (repo, revision) = integration_source_repo(&root);
    let secret_path = root.join("unmounted-secret.txt");
    fs::write(&secret_path, "MUST_NOT_BE_VISIBLE").unwrap();
    let executor = UniversalExecutorConfig {
        store_root: root.join("store"),
        workspace_root: None,
        workspace_uid: None,
        workspace_gid: None,
        runner_path: Some(runner_path),
        allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
        max_runtime_ms: 24 * 60 * 60 * 1000,
        max_output_bytes: 64 * 1024 * 1024,
    };
    executor.ensure_store().unwrap();
    let workspace_id = format!("runtime-contained-{}", Uuid::now_v7());
    create_git_workspace(
        &executor,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.clone(),
            source_repo: repo.to_string_lossy().into_owned(),
            source_revision: revision,
        },
    )
    .unwrap();
    write_workspace_text(
        &executor,
        &WorkspaceWriteRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.clone(),
            relative_path: "contained_probe.py".to_string(),
            content: format!(
                r#"import os
import pathlib
import socket
secret = pathlib.Path({secret:?})
print("SECRET_VISIBLE=" + str(secret.exists()), flush=True)
network = "connected"
sock = None
try:
    sock = socket.socket()
    sock.settimeout(0.5)
    sock.connect(("1.1.1.1", 53))
except OSError:
    network = "blocked"
finally:
    if sock is not None:
        sock.close()
print("NETWORK=" + network, flush=True)
print("GITHUB_TOKEN=" + str(os.environ.get("GITHUB_TOKEN")), flush=True)
pathlib.Path("contained-output.txt").write_text("ok")
print("WRITE_OK=" + pathlib.Path("contained-output.txt").read_text(), flush=True)
"#,
                secret = secret_path.to_string_lossy()
            ),
            expected_digest: None,
        },
    )
    .unwrap();
    let runtime = Runtime::new(RuntimeConfig {
        node_id: "test-node".to_string(),
        registry: RegistryConfig {
            db_path: root.join("registry/registry.sqlite3"),
            store_root: root.join("registry"),
            busy_timeout_ms: 5000,
        },
        executor: executor.clone(),
        startup_grace_ms: 5000,
        windows: None,
    })
    .unwrap();
    let request = JobRunRequest {
        schema_version: RUNTIME_SCHEMA_VERSION,
        client_request_id: format!("request:contained:{}", Uuid::now_v7()),
        principal: "principal:integration".to_string(),
        global_limit: 2,
        execution: UniversalExecutionRequest {
            workspace_id: workspace_id.clone(),
            executable: "/usr/bin/python3.14".to_string(),
            args: vec!["contained_probe.py".to_string()],
            cwd_relative: ".".to_string(),
            env: Default::default(),
            timeout_ms: 10_000,
            stdout_limit_bytes: 65_536,
            stderr_limit_bytes: 65_536,
            steps: Vec::new(),
            budget: ExecutionBudget::default(),
            execution_profile: crate::ExecutionProfile::ContainedLocal,
            execution_target: crate::ExecutionTarget::LocalLinux,
            windows_authority: crate::WindowsAuthority::Limited,
            windows_context: None,
            foreign_references: vec![crate::ForeignReference {
                namespace: "ordivon.edge".to_string(),
                reference_type: "supervisor_generation".to_string(),
                id: "contained-integration-supervisor".to_string(),
                generation: Some("1".to_string()),
                digest: None,
            }],
            host_dependencies: Vec::new(),
        },
        wait_ms: 30_000,
        stdout_tail_bytes: 8192,
        stderr_tail_bytes: 8192,
    };
    let result = runtime.run_job(&request).unwrap();
    assert_eq!(result.status, "succeeded", "{}", result.stderr_tail);
    assert!(result.stdout_tail.contains("SECRET_VISIBLE=False"));
    assert!(result.stdout_tail.contains("NETWORK=blocked"));
    assert!(result.stdout_tail.contains("GITHUB_TOKEN=None"));
    assert!(result.stdout_tail.contains("WRITE_OK=ok"));
    let evidence = result
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "terminal_evidence")
        .unwrap();
    let evidence = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: result.job_id.clone(),
            artifact_id: evidence.artifact_id.clone(),
            offset: 0,
            max_bytes: 65_536,
        })
        .unwrap();
    let evidence: serde_json::Value = serde_json::from_str(&evidence.content).unwrap();
    assert_eq!(evidence["executionProfile"], "contained_local");
    assert_eq!(evidence["processTreeDisposition"], "terminal_clean");
    assert_eq!(
        evidence["foreignReferences"][0]["id"],
        "contained-integration-supervisor"
    );

    let attempt_id = result.attempt_id.unwrap();
    let unit = format!("ordivon-{attempt_id}.service");
    let _ = Command::new("systemctl").args(["stop", &unit]).output();
    let _ = Command::new("systemctl")
        .args(["reset-failed", &unit])
        .output();
    remove_git_workspace(
        &executor,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id,
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    fs::remove_dir_all(root).unwrap();
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_replays_same_request_after_effect_changes_or_workspace_closure() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("request-replay-world-change");
    context.write(
        "source_identity.py",
        "from pathlib import Path\nPath('self-effect.txt').write_text('changed by command')\nprint('FIRST_WORLD', flush=True)\n",
    );
    let runtime = context.runtime(2_000);
    let request = context.request("source_identity.py", 30_000);
    let first = runtime.run_job(&request).unwrap();
    assert_eq!(first.status, "succeeded");
    assert!(first.stdout_tail.contains("FIRST_WORLD"));
    let job = runtime.registry().get_job(&first.job_id).unwrap();
    assert!(job.request_digest.starts_with("runtime-request-v1:"));
    let plan: RuntimeExecutionPlan = serde_json::from_str(&job.execution_plan_json).unwrap();
    let committed_source = plan
        .workspace_source_digest
        .clone()
        .expect("new Jobs must commit Workspace source state");
    let attempt = runtime
        .registry()
        .get_latest_attempt(&first.job_id)
        .unwrap()
        .unwrap();
    let runner_request: serde_json::Value = serde_json::from_slice(
        &fs::read(Path::new(&attempt.bundle_path).join("request.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(
        runner_request
            .get("workspaceSourceDigest")
            .and_then(serde_json::Value::as_str),
        Some(committed_source.as_str())
    );

    let replay_after_self_effect = runtime.run_job(&request).unwrap();
    assert_eq!(replay_after_self_effect.job_id, first.job_id);
    assert!(replay_after_self_effect.stdout_tail.contains("FIRST_WORLD"));

    let script = context
        .executor
        .store_root
        .join("workspaces")
        .join(&context.workspace_id)
        .join("source_identity.py");
    let expected_digest = file_digest(&script);
    runtime
        .mutate_workspace(&WorkspaceMutateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: context.workspace_id.clone(),
            mutations: vec![WorkspaceMutation {
                relative_path: "source_identity.py".to_string(),
                mode: WorkspaceMutationMode::Write,
                content: "print('SECOND_WORLD', flush=True)\n".to_string(),
                expected_digest: Some(expected_digest),
                expected_text: None,
            }],
        })
        .unwrap();
    let replay_after_later_mutation = runtime.run_job(&request).unwrap();
    assert_eq!(replay_after_later_mutation.job_id, first.job_id);
    assert!(replay_after_later_mutation
        .stdout_tail
        .contains("FIRST_WORLD"));

    let mut changed_request = request.clone();
    changed_request
        .execution
        .args
        .push("different-request".to_string());
    let error = runtime.run_job(&changed_request).unwrap_err();
    assert_eq!(error.code, crate::RuntimeErrorCode::IdempotencyConflict);

    runtime
        .close_workspace(&WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: context.workspace_id.clone(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        })
        .unwrap();
    let replay_after_close = runtime.run_job(&request).unwrap();
    assert_eq!(replay_after_close.job_id, first.job_id);
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_blocks_workspace_mutation_while_source_state_is_committed_by_active_job() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("active-source-commitment");
    context.write(
        "active_source.py",
        "import time\nprint('SOURCE_COMMITTED', flush=True)\ntime.sleep(30)\n",
    );
    let runtime = context.runtime(2_000);
    let request = context.request("active_source.py", 0);
    let started = runtime.run_job(&request).unwrap();

    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        let attempt = runtime
            .registry()
            .get_latest_attempt(&started.job_id)
            .unwrap()
            .unwrap();
        if attempt.state == AttemptState::Running {
            break;
        }
        assert!(Instant::now() < deadline, "Attempt did not become running");
        thread::sleep(Duration::from_millis(25));
    }

    let error = runtime
        .mutate_workspace(&WorkspaceMutateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: context.workspace_id.clone(),
            mutations: vec![WorkspaceMutation {
                relative_path: "should-not-exist.txt".to_string(),
                mode: WorkspaceMutationMode::Write,
                content: "blocked".to_string(),
                expected_digest: None,
                expected_text: None,
            }],
        })
        .unwrap_err();
    assert_eq!(error.code, crate::RuntimeErrorCode::WorkspaceBusy);
    assert!(!context
        .executor
        .store_root
        .join("workspaces")
        .join(&context.workspace_id)
        .join("should-not-exist.txt")
        .exists());

    let cancelled = runtime
        .cancel_job(&JobCancelRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id,
        })
        .unwrap();
    assert_eq!(cancelled.status, "cancelled");
    runtime
        .mutate_workspace(&WorkspaceMutateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: context.workspace_id.clone(),
            mutations: vec![WorkspaceMutation {
                relative_path: "after-terminal.txt".to_string(),
                mode: WorkspaceMutationMode::Write,
                content: "allowed".to_string(),
                expected_digest: None,
                expected_text: None,
            }],
        })
        .unwrap();
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_systemd_path_rejects_source_drift_before_target_spawn() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("systemd-source-drift");
    context.write("source_drift.py", "print('BASELINE', flush=True)\n");
    let runtime = context.runtime(10_000);

    // Resolve one real current Runtime plan first so the falsifier inherits the exact
    // Workspace source commitment that normal admission would freeze. The earlier
    // wrapper-Runner apparatus became invalid once Runner image identity itself became
    // an execution-provider commitment: it was correctly rejected as provider drift
    // before the workspace-source boundary could be exercised.
    let baseline = runtime
        .run_job(&context.request("source_drift.py", 10_000))
        .unwrap();
    assert_eq!(baseline.status, "succeeded");
    let plan = runtime.registry().execution_plan(&baseline.job_id).unwrap();
    let committed_source = plan
        .workspace_source_digest
        .clone()
        .expect("normal Runtime admission must bind Workspace source state");
    let runner_digest = file_digest(
        context
            .executor
            .runner_path
            .as_deref()
            .expect("Linux integration context must configure runner_path"),
    );
    let created = created_admission(
        runtime
            .registry()
            .submit(&SubmitRequest {
                schema_version: RUNTIME_SCHEMA_VERSION,
                client_request_id: format!("request:systemd-source-drift:{}", Uuid::now_v7()),
                request_identity_digest: None,
                execution_provider: Some(crate::ExecutionProviderSnapshot {
                    contract: crate::ExecutionProviderContract::LocalLinuxRunnerV1,
                    executable_digest: runner_digest.clone(),
                    wsl_distribution: None,
                }),
                runtime_release_effect: None,
                host_dependencies: Vec::new(),
                plan,
                global_limit: 8,
            })
            .unwrap(),
    );
    assert_eq!(created.attempt.state, AttemptState::Accepted);

    // Simulate an out-of-band source mutation after durable admission but before the
    // accepted Attempt is observed/dispatched. This preserves the committed Runner
    // identity while creating exactly the source-currentness violation under test.
    let workspace = context
        .executor
        .store_root
        .join("workspaces")
        .join(&context.workspace_id);
    fs::write(
        workspace.join("source_drift.py"),
        "from pathlib import Path\nPath('effect-marker').write_text('spawned')\n",
    )
    .unwrap();

    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: created.job.job_id.clone(),
            wait_ms: 10_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 8_192,
            stderr_tail_bytes: 8_192,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "failed");
    assert_eq!(observed.exit_code, None);
    assert!(observed
        .error_summary
        .as_deref()
        .is_some_and(|message| message.contains("WorkspaceStateMismatch")));
    assert!(!workspace.join("effect-marker").exists());

    let attempt = runtime
        .registry()
        .get_latest_attempt(&observed.job_id)
        .unwrap()
        .unwrap();
    let runner_start: serde_json::Value = serde_json::from_slice(
        &fs::read(Path::new(&attempt.bundle_path).join("runner-start.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(
        runner_start
            .get("runnerExecutableDigest")
            .and_then(serde_json::Value::as_str),
        Some(runner_digest.as_str()),
        "the source-drift falsifier must not substitute the committed Runner provider"
    );
    assert!(
        runner_start.get("observedWorkspaceSourceDigest").is_none(),
        "Runner start is physical identity evidence and must not wait on source observation"
    );
    let source_observation_artifact = observed
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "workspace_source_observation")
        .expect("source-drift result must register exact source observation evidence");
    let source_observation_read = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: observed.job_id.clone(),
            artifact_id: source_observation_artifact.artifact_id.clone(),
            offset: 0,
            max_bytes: 65_536,
        })
        .unwrap();
    let source_observation: serde_json::Value =
        serde_json::from_str(&source_observation_read.content).unwrap();
    assert_eq!(
        source_observation["committedWorkspaceSourceDigest"],
        committed_source
    );
    let runner_observed_source = source_observation["observedWorkspaceSourceDigest"]
        .as_str()
        .expect("source observation must preserve the Runner-observed Workspace digest");
    assert_ne!(runner_observed_source, committed_source);
    assert_eq!(source_observation["matchesCommitment"], false);
    assert!(source_observation.get("observationErrorCode").is_none());

    let terminal_artifact = observed
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "terminal_evidence")
        .expect("source-drift result must retain terminal evidence");
    let terminal_evidence = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: observed.job_id.clone(),
            artifact_id: terminal_artifact.artifact_id.clone(),
            offset: 0,
            max_bytes: 65_536,
        })
        .unwrap();
    let terminal_evidence: serde_json::Value =
        serde_json::from_str(&terminal_evidence.content).unwrap();
    assert!(terminal_evidence["terminalArtifactIds"]
        .as_array()
        .is_some_and(|ids| ids
            .iter()
            .any(|id| id.as_str() == Some(source_observation_artifact.artifact_id.as_str()))));

    let connection = Connection::open(&context.registry.db_path).unwrap();
    let reason: String = connection
        .query_row(
            "SELECT reason_code FROM job_events WHERE job_id=?1 AND event_type='JOB_TERMINAL'",
            [&observed.job_id],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(reason, "WORKSPACE_SOURCE_PRECONDITION_DRIFT");
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_success_missing_source_observation_is_quarantined() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("missing-source-observation");
    let gate = context.root.join("missing-source-observation-gate");
    context.write(
        "missing_source_observation.py",
        &format!(
            "import pathlib,time\ngate=pathlib.Path({gate:?})\nfor _ in range(2000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('TARGET_COMPLETED', flush=True)\n",
            gate = gate.to_string_lossy(),
        ),
    );
    let runtime = context.runtime(10_000);
    let started = runtime
        .run_job(&context.request("missing_source_observation.py", 0))
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(15);
    let (attempt, observation_path) = loop {
        let attempt = runtime
            .registry()
            .get_latest_attempt(&started.job_id)
            .unwrap()
            .unwrap();
        let observation_path =
            Path::new(&attempt.bundle_path).join("workspace-source-observation.json");
        if observation_path.is_file() {
            break (attempt, observation_path);
        }
        assert!(
            Instant::now() < deadline,
            "Workspace source observation was not written before target completion"
        );
        thread::sleep(Duration::from_millis(10));
    };
    assert!(
        !Path::new(&attempt.bundle_path)
            .join("result.json")
            .is_file(),
        "gated target unexpectedly finished before the evidence removal"
    );
    fs::remove_file(&observation_path).unwrap();
    fs::write(&gate, b"go").unwrap();

    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
            wait_ms: 10_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 8_192,
            stderr_tail_bytes: 8_192,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "orphaned");
    assert!(!observed
        .artifacts
        .iter()
        .any(|artifact| artifact.kind == "workspace_source_observation"));
    let connection = Connection::open(&context.registry.db_path).unwrap();
    let reason: String = connection
        .query_row(
            "SELECT reason_code FROM job_events WHERE job_id=?1 AND event_type='JOB_TERMINAL'",
            [&started.job_id],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(reason, "RUNNER_RESULT_QUARANTINED");
    let dispatches: i64 = connection
        .query_row(
            "SELECT COUNT(*) FROM job_events WHERE job_id=?1 AND event_type='DISPATCH_ISSUED'",
            [&started.job_id],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(dispatches, 1);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_tampered_source_observation_is_quarantined() {
    run_tampered_source_observation_is_quarantined(false);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_self_consistent_source_drift_after_success_is_quarantined() {
    run_tampered_source_observation_is_quarantined(true);
}

fn run_tampered_source_observation_is_quarantined(coherent_drift: bool) {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("tampered-source-observation");
    let gate = context.root.join("tampered-source-observation-gate");
    context.write(
        "tampered_source_observation.py",
        &format!(
            "import pathlib,time\ngate=pathlib.Path({gate:?})\nfor _ in range(2000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('TARGET_COMPLETED', flush=True)\n",
            gate = gate.to_string_lossy(),
        ),
    );
    let runtime = context.runtime(10_000);
    let started = runtime
        .run_job(&context.request("tampered_source_observation.py", 0))
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(15);
    let observation_path = loop {
        let attempt = runtime
            .registry()
            .get_latest_attempt(&started.job_id)
            .unwrap()
            .unwrap();
        let observation_path =
            Path::new(&attempt.bundle_path).join("workspace-source-observation.json");
        if observation_path.is_file() {
            break observation_path;
        }
        assert!(
            Instant::now() < deadline,
            "Workspace source observation was not written before tamper test"
        );
        thread::sleep(Duration::from_millis(10));
    };
    let mut observation: serde_json::Value =
        serde_json::from_slice(&fs::read(&observation_path).unwrap()).unwrap();
    observation["observedWorkspaceSourceDigest"] =
        serde_json::Value::String(format!("sha256:{}", "0".repeat(64)));
    // The existing test changes only the digest (an internally inconsistent
    // receipt). This second physical case changes the matching flag too:
    // its self-consistent source-drift report must NEVER accompany success.
    if coherent_drift {
        observation["matchesCommitment"] = serde_json::Value::Bool(false);
    }
    fs::write(
        &observation_path,
        serde_json::to_vec_pretty(&observation).unwrap(),
    )
    .unwrap();
    fs::write(&gate, b"go").unwrap();

    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
            wait_ms: 10_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 8_192,
            stderr_tail_bytes: 8_192,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "orphaned");
    // A malformed receipt cannot be registered. A *self-consistent* but
    // negative source observation may be retained as counterevidence; what
    // MUST NOT happen is a successful Job or a committed execution result.
    let retained_negative = observed
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "workspace_source_observation");
    assert_eq!(retained_negative.is_some(), coherent_drift);
    assert!(!observed
        .artifacts
        .iter()
        .any(|artifact| artifact.kind == "execution_result"));
    if let Some(negative) = retained_negative {
        let actual = runtime
            .read_artifact(&ArtifactReadRequest {
                schema_version: RUNTIME_SCHEMA_VERSION,
                job_id: started.job_id.clone(),
                artifact_id: negative.artifact_id.clone(),
                offset: 0,
                max_bytes: 65_536,
            })
            .unwrap();
        let datum: serde_json::Value = serde_json::from_str(&actual.content).unwrap();
        assert_eq!(datum["matchesCommitment"], serde_json::Value::Bool(false));
    }
    let connection = Connection::open(&context.registry.db_path).unwrap();
    let reason: String = connection
        .query_row(
            "SELECT reason_code FROM job_events WHERE job_id=?1 AND event_type='JOB_TERMINAL'",
            [&started.job_id],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(reason, "RUNNER_RESULT_QUARANTINED");
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_tampered_request_source_commitment_cannot_retarget_observation() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("tampered-request-source-commitment");
    let gate = context.root.join("tampered-request-source-commitment-gate");
    context.write(
        "tampered_request_source_commitment.py",
        &format!(
            "import pathlib,time\ngate=pathlib.Path({gate:?})\nfor _ in range(2000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('TARGET_COMPLETED', flush=True)\n",
            gate = gate.to_string_lossy(),
        ),
    );
    let runtime = context.runtime(10_000);
    let started = runtime
        .run_job(&context.request("tampered_request_source_commitment.py", 0))
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(15);
    let attempt = loop {
        let attempt = runtime
            .registry()
            .get_latest_attempt(&started.job_id)
            .unwrap()
            .unwrap();
        let observation_path =
            Path::new(&attempt.bundle_path).join("workspace-source-observation.json");
        if observation_path.is_file() {
            break attempt;
        }
        assert!(
            Instant::now() < deadline,
            "Workspace source observation was not written before request tamper test"
        );
        thread::sleep(Duration::from_millis(10));
    };

    let request_path = Path::new(&attempt.bundle_path).join("request.json");
    let mut request: serde_json::Value =
        serde_json::from_slice(&fs::read(&request_path).unwrap()).unwrap();
    request["workspaceSourceDigest"] =
        serde_json::Value::String(format!("sha256:{}", "0".repeat(64)));
    fs::write(&request_path, serde_json::to_vec_pretty(&request).unwrap()).unwrap();
    fs::write(&gate, b"go").unwrap();

    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
            wait_ms: 10_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 8_192,
            stderr_tail_bytes: 8_192,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "orphaned");
    assert!(!observed
        .artifacts
        .iter()
        .any(|artifact| artifact.kind == "workspace_source_observation"));
    let connection = Connection::open(&context.registry.db_path).unwrap();
    let reason: String = connection
        .query_row(
            "SELECT reason_code FROM job_events WHERE job_id=?1 AND event_type='JOB_TERMINAL'",
            [&started.job_id],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(reason, "RUNNER_RESULT_QUARANTINED");
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_process_loss_after_source_observation_preserves_observation_artifact() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("source-observation-process-loss");
    context.write(
        "source_observation_process_loss.py",
        "import time\nprint('TARGET_STARTED', flush=True)\ntime.sleep(60)\n",
    );
    let runtime = context.runtime(10_000);
    let started = runtime
        .run_job(&context.request("source_observation_process_loss.py", 0))
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(15);
    let attempt = loop {
        let attempt = runtime
            .registry()
            .get_latest_attempt(&started.job_id)
            .unwrap()
            .unwrap();
        let observation_path =
            Path::new(&attempt.bundle_path).join("workspace-source-observation.json");
        if attempt.state == AttemptState::Running && observation_path.is_file() {
            break attempt;
        }
        assert!(
            Instant::now() < deadline,
            "Attempt did not bind Runner identity and source observation in time"
        );
        thread::sleep(Duration::from_millis(10));
    };
    assert!(attempt.runner_start_digest.is_some());
    assert!(
        !Path::new(&attempt.bundle_path)
            .join("result.json")
            .is_file(),
        "process-loss test requires no Runner result before kill"
    );
    let killed = Command::new("systemctl")
        .args([
            "kill",
            "--kill-who=all",
            "--signal=KILL",
            &attempt.unit_name,
        ])
        .output()
        .unwrap();
    assert!(
        killed.status.success(),
        "failed to kill exact Attempt unit: {}",
        String::from_utf8_lossy(&killed.stderr)
    );

    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
            wait_ms: 10_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 8_192,
            stderr_tail_bytes: 8_192,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_ne!(observed.status, "succeeded");
    assert!(
        !Path::new(&attempt.bundle_path)
            .join("result.json")
            .is_file(),
        "killed Runner unexpectedly produced result evidence"
    );
    let source_observation = observed
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "workspace_source_observation")
        .expect("control terminal must bind an existing exact source observation");
    let terminal_evidence_artifact = observed
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "terminal_evidence")
        .expect("control terminal must retain terminal evidence");
    let terminal_evidence = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
            artifact_id: terminal_evidence_artifact.artifact_id.clone(),
            offset: 0,
            max_bytes: 65_536,
        })
        .unwrap();
    let terminal_evidence: serde_json::Value =
        serde_json::from_str(&terminal_evidence.content).unwrap();
    assert!(terminal_evidence["terminalArtifactIds"]
        .as_array()
        .is_some_and(|ids| ids
            .iter()
            .any(|id| id.as_str() == Some(source_observation.artifact_id.as_str()))));
    let connection = Connection::open(&context.registry.db_path).unwrap();
    let dispatches: i64 = connection
        .query_row(
            "SELECT COUNT(*) FROM job_events WHERE job_id=?1 AND event_type='DISPATCH_ISSUED'",
            [&started.job_id],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(dispatches, 1);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_resource_budget_is_enforced_by_the_attempt_cgroup() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("resource-budget");
    context.write(
        "runtime_resource_budget.py",
        "import time\nprint('RESOURCE_BUDGET_READY', flush=True)\ntime.sleep(30)\n",
    );
    let runtime = context.runtime(2_000);
    let mut request = context.request("runtime_resource_budget.py", 0);
    request.execution.budget = ExecutionBudget {
        scheduling: None,
        memory_max_bytes: Some(128 * 1024 * 1024),
        tasks_max: Some(32),
        cpu_quota_percent: Some(200),
    };
    let started = runtime.run_job(&request).unwrap();
    assert!(matches!(started.status.as_str(), "queued" | "working"));

    let deadline = Instant::now() + Duration::from_secs(10);
    let attempt = loop {
        let attempt = runtime
            .registry()
            .get_latest_attempt(&started.job_id)
            .unwrap()
            .unwrap();
        if attempt.state == AttemptState::Running
            && attempt.control_group.is_some()
            && attempt.invocation_id.is_some()
        {
            break attempt;
        }
        assert!(
            Instant::now() < deadline,
            "Attempt did not bind to systemd in time"
        );
        thread::sleep(Duration::from_millis(25));
    };

    let properties = command_output(
        "systemctl",
        &[
            "show",
            &attempt.unit_name,
            "--property=MemoryMax,TasksMax,CPUQuotaPerSecUSec",
        ],
        &context.repo,
    );
    assert!(properties.contains("MemoryMax=134217728"), "{properties}");
    assert!(properties.contains("TasksMax=32"), "{properties}");
    assert!(
        properties
            .lines()
            .find(|line| line.starts_with("CPUQuotaPerSecUSec="))
            .is_some_and(|line| line != "CPUQuotaPerSecUSec=infinity"),
        "{properties}"
    );

    let cgroup = PathBuf::from("/sys/fs/cgroup").join(
        attempt
            .control_group
            .as_deref()
            .unwrap()
            .trim_start_matches('/'),
    );
    assert_eq!(
        fs::read_to_string(cgroup.join("memory.max"))
            .unwrap()
            .trim(),
        "134217728"
    );
    assert_eq!(
        fs::read_to_string(cgroup.join("pids.max")).unwrap().trim(),
        "32"
    );
    assert_eq!(
        fs::read_to_string(cgroup.join("cpu.max")).unwrap().trim(),
        "200000 100000"
    );

    let cancelled = runtime
        .cancel_job(&JobCancelRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id,
        })
        .unwrap();
    assert_eq!(cancelled.status, "cancelled");
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_incremental_observe_and_safe_close_preserve_active_work() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("incremental-safe-close");
    context.write(
        "runtime_incremental.py",
        "import time\nfor value in ['alpha','beta','gamma']:\n print(value, flush=True)\n time.sleep(0.25)\ntime.sleep(10)\n",
    );
    let runtime = context.runtime(2000);
    let started = runtime
        .run_job(&context.request("runtime_incremental.py", 0))
        .unwrap();
    assert!(matches!(started.status.as_str(), "queued" | "working"));

    let close_error = runtime
        .close_workspace(&WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: context.workspace_id.clone(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        })
        .unwrap_err();
    assert_eq!(close_error.code, crate::RuntimeErrorCode::WorkspaceBusy);

    let mut stdout_offset = 0;
    let mut stdout = String::new();
    for _ in 0..20 {
        let observed = runtime
            .observe_job(&JobObserveRequest {
                schema_version: RUNTIME_SCHEMA_VERSION,
                job_id: started.job_id.clone(),
                wait_ms: 200,
                wait_until: crate::JobObserveWaitUntil::Terminal,
                stdout_tail_bytes: 5,
                stderr_tail_bytes: 5,
                stdout_offset: Some(stdout_offset),
                stderr_offset: Some(0),
            })
            .unwrap();
        stdout.push_str(&observed.stdout_tail);
        let next = observed.stdout_next_offset.unwrap();
        assert!(next >= stdout_offset);
        stdout_offset = next;
        if stdout.contains("alpha\nbeta\ngamma\n") {
            break;
        }
    }
    assert_eq!(stdout, "alpha\nbeta\ngamma\n");

    let cancelled = runtime
        .cancel_job(&JobCancelRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id,
        })
        .unwrap();
    assert_eq!(cancelled.status, "cancelled");
    let closed = runtime
        .close_workspace(&WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: context.workspace_id.clone(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        })
        .unwrap();
    assert!(closed.removed);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_cancel_reconciles_a_completed_runner_result_before_stop_intent() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("cancel-completed-result");
    let gate = context.root.join("cancel-completed-gate");
    context.write(
        "runtime_cancel_completed.py",
        &format!(
            "import pathlib,time\ngate=pathlib.Path({gate:?})\nfor _ in range(1000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('RESULT_ALREADY_FINISHED', flush=True)\n",
            gate = gate.to_string_lossy(),
        ),
    );
    let runtime = context.runtime(2000);
    let started = runtime
        .run_job(&context.request("runtime_cancel_completed.py", 0))
        .unwrap();
    assert!(matches!(started.status.as_str(), "queued" | "working"));
    fs::write(&gate, b"go").unwrap();
    let attempt = runtime
        .registry()
        .get_latest_attempt(&started.job_id)
        .unwrap()
        .unwrap();
    let result_path = Path::new(&attempt.bundle_path).join("result.json");
    let deadline = Instant::now() + Duration::from_secs(10);
    while !result_path.is_file() && Instant::now() < deadline {
        thread::sleep(Duration::from_millis(25));
    }
    assert!(
        result_path.is_file(),
        "Runner result was not written in time"
    );
    assert_eq!(
        runtime
            .registry()
            .get_attempt(&attempt.attempt_id)
            .unwrap()
            .state,
        AttemptState::Running
    );

    let completed = runtime
        .cancel_job(&JobCancelRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id,
        })
        .unwrap();

    assert_eq!(completed.status, "succeeded");
    assert!(completed.stdout_tail.contains("RESULT_ALREADY_FINISHED"));
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_reconcile_all_isolates_one_broken_job_and_converges_another() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("reconcile-isolation");
    let bad_gate = context.root.join("reconcile-bad-gate");
    let good_gate = context.root.join("reconcile-good-gate");
    context.write(
        "runtime_isolation_bad.py",
        &format!(
            "import pathlib,time\ngate=pathlib.Path({gate:?})\nfor _ in range(1000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('BAD_JOB_RESULT', flush=True)\n",
            gate = bad_gate.to_string_lossy(),
        ),
    );
    let second_workspace = format!("runtime-reconcile-good-{}", Uuid::now_v7());
    create_git_workspace(
        &context.executor,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: second_workspace.clone(),
            source_repo: context.repo.to_string_lossy().into_owned(),
            source_revision: context.revision.clone(),
        },
    )
    .unwrap();
    write_workspace_text(
        &context.executor,
        &WorkspaceWriteRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: second_workspace.clone(),
            relative_path: "runtime_isolation_good.py".to_string(),
            content: format!(
                "import pathlib,time\ngate=pathlib.Path({gate:?})\nfor _ in range(1000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('GOOD_JOB_RESULT', flush=True)\n",
                gate = good_gate.to_string_lossy(),
            ),
            expected_digest: None,
        },
    )
    .unwrap();

    let runtime = context.runtime(2000);
    let bad = runtime
        .run_job(&context.request("runtime_isolation_bad.py", 0))
        .unwrap();
    let mut good_request = context.request("runtime_isolation_good.py", 0);
    good_request.execution.workspace_id = second_workspace;
    good_request.client_request_id = format!("request:isolation-good:{}", Uuid::now_v7());
    let good = runtime.run_job(&good_request).unwrap();
    assert!(matches!(bad.status.as_str(), "queued" | "working"));
    assert!(matches!(good.status.as_str(), "queued" | "working"));
    fs::write(&bad_gate, b"go").unwrap();
    fs::write(&good_gate, b"go").unwrap();
    let bad_attempt = runtime
        .registry()
        .get_latest_attempt(&bad.job_id)
        .unwrap()
        .unwrap();
    let good_attempt = runtime
        .registry()
        .get_latest_attempt(&good.job_id)
        .unwrap()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(10);
    while (!(Path::new(&bad_attempt.bundle_path)
        .join("result.json")
        .is_file()
        && Path::new(&good_attempt.bundle_path)
            .join("result.json")
            .is_file()))
        && Instant::now() < deadline
    {
        thread::sleep(Duration::from_millis(25));
    }
    assert!(Path::new(&bad_attempt.bundle_path)
        .join("result.json")
        .is_file());
    assert!(Path::new(&good_attempt.bundle_path)
        .join("result.json")
        .is_file());

    let connection = Connection::open(&context.registry.db_path).unwrap();
    connection
        .execute(
            "UPDATE jobs SET resolution='lost' WHERE job_id=?1",
            [&bad.job_id],
        )
        .unwrap();
    drop(connection);

    let report = runtime.reconcile_all().unwrap();
    assert_eq!(report.failed, 1);
    assert_eq!(report.failures.len(), 1);
    assert_eq!(
        report.failures[0].code,
        crate::RuntimeErrorCode::JobAlreadyResolved
    );
    assert_eq!(report.failures[0].job_id, bad.job_id);
    assert_eq!(
        runtime.registry().project_job(&good.job_id).unwrap().status,
        "succeeded"
    );

    let connection = Connection::open(&context.registry.db_path).unwrap();
    let recovery_required: bool = connection
        .query_row(
            "SELECT recovery_required FROM attempts WHERE attempt_id=?1",
            [&bad_attempt.attempt_id],
            |row| row.get(0),
        )
        .unwrap();
    assert!(recovery_required);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_interactive_close_blocks_until_exact_job_is_reconciled() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("interactive-close");
    let gate = context.root.join("interactive-close-gate");
    context.write(
        "runtime_interactive_close.py",
        &format!(
            "import pathlib,time\ngate=pathlib.Path({gate:?})\nfor _ in range(1000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('INTERACTIVE_CLOSE_DONE', flush=True)\n",
            gate = gate.to_string_lossy(),
        ),
    );
    let runtime = context.runtime(2000);
    let started = runtime
        .run_job(&context.request("runtime_interactive_close.py", 0))
        .unwrap();
    assert!(matches!(started.status.as_str(), "queued" | "working"));
    fs::write(&gate, b"go").unwrap();
    let attempt = runtime
        .registry()
        .get_latest_attempt(&started.job_id)
        .unwrap()
        .unwrap();
    wait_for_file(&Path::new(&attempt.bundle_path).join("result.json"));

    let blocked = runtime
        .close_workspace(&WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: context.workspace_id.clone(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        })
        .unwrap_err();
    assert_eq!(blocked.code, crate::RuntimeErrorCode::WorkspaceBusy);
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 1);
    assert!(
        !runtime
            .registry()
            .project_job(&started.job_id)
            .unwrap()
            .execution_terminal
    );

    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
            wait_ms: 0,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 4096,
            stderr_tail_bytes: 4096,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "succeeded");
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);

    let closed = runtime
        .close_workspace(&WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: context.workspace_id.clone(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        })
        .unwrap();
    assert!(closed.removed);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_interactive_admission_reconciles_previous_same_workspace_job() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("interactive-admission");
    context.write(
        "runtime_interactive_first.py",
        "import time\ntime.sleep(0.4)\nprint('FIRST_UNOBSERVED_DONE', flush=True)\n",
    );
    context.write(
        "runtime_interactive_second.py",
        "print('SECOND_ADMITTED', flush=True)\n",
    );
    let runtime = context.runtime(2000);
    let first = runtime
        .run_job(&context.request("runtime_interactive_first.py", 0))
        .unwrap();
    let first_attempt = runtime
        .registry()
        .get_latest_attempt(&first.job_id)
        .unwrap()
        .unwrap();
    wait_for_file(&Path::new(&first_attempt.bundle_path).join("result.json"));

    let second = runtime
        .run_job(&context.request("runtime_interactive_second.py", 30_000))
        .unwrap();

    assert_eq!(second.status, "succeeded");
    assert!(second.stdout_tail.contains("SECOND_ADMITTED"));
    assert_eq!(
        runtime
            .registry()
            .project_job(&first.job_id)
            .unwrap()
            .status,
        "succeeded"
    );
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_interactive_list_is_projection_only_and_observe_reconciles_exact_job() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("interactive-list");
    let gate = context.root.join("interactive-list-gate");
    context.write(
        "runtime_interactive_list.py",
        &format!(
            "import pathlib,time\ngate=pathlib.Path({gate:?})\nfor _ in range(1000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('INTERACTIVE_LIST_DONE', flush=True)\n",
            gate = gate.to_string_lossy(),
        ),
    );
    let runtime = context.runtime(2000);
    let started = runtime
        .run_job(&context.request("runtime_interactive_list.py", 0))
        .unwrap();
    assert!(matches!(started.status.as_str(), "queued" | "working"));
    fs::write(&gate, b"go").unwrap();
    let attempt = runtime
        .registry()
        .get_latest_attempt(&started.job_id)
        .unwrap()
        .unwrap();
    wait_for_file(&Path::new(&attempt.bundle_path).join("result.json"));

    let listed = runtime
        .list_jobs(&RuntimeJobListRequest {
            limit: 10,
            cursor: None,
            client_request_id: None,
            workspace_id: None,
        })
        .unwrap();
    let job = listed
        .jobs
        .iter()
        .find(|job| job.job_id == started.job_id)
        .unwrap();

    assert!(!job.execution_terminal);
    assert!(!job.result_available);
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 1);

    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
            wait_ms: 0,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 4096,
            stderr_tail_bytes: 4096,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "succeeded");
    assert!(observed.execution_terminal);
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_core_restart_recovers_running_attempt_and_terminal_result() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("recovery");
    context.write(
        "runtime_recover.py",
        "import time\nprint('RUNTIME_RECOVER_START', flush=True)\ntime.sleep(1.5)\nprint('RUNTIME_RECOVER_DONE', flush=True)\n",
    );
    let first_runtime = context.runtime(2000);
    let started = first_runtime
        .run_job(&context.request("runtime_recover.py", 0))
        .unwrap();
    assert!(matches!(started.status.as_str(), "queued" | "working"));
    let attempt = first_runtime
        .registry()
        .get_latest_attempt(&started.job_id)
        .unwrap()
        .unwrap();
    assert_eq!(attempt.state, AttemptState::Running);
    drop(first_runtime);

    let recovered_runtime = context.runtime(2000);
    let completed = recovered_runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id,
            wait_ms: 10_000,
            wait_until: crate::JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 8192,
            stderr_tail_bytes: 8192,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(completed.status, "succeeded");
    assert!(completed.stdout_tail.contains("RUNTIME_RECOVER_START"));
    assert!(completed.stdout_tail.contains("RUNTIME_RECOVER_DONE"));
    assert_eq!(
        recovered_runtime
            .registry()
            .active_reservation_count()
            .unwrap(),
        0
    );
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_cancel_intent_survives_runtime_reconstruction_and_cleans_cgroup() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("cancel");
    context.write(
        "runtime_cancel.py",
        "import signal,subprocess,sys,time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nchild=subprocess.Popen([sys.executable,'-c','import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)'])\nprint(f'RUNTIME_CANCEL_CHILD={child.pid}', flush=True)\ntime.sleep(30)\n",
    );
    let first_runtime = context.runtime(2000);
    let started = first_runtime
        .run_job(&context.request("runtime_cancel.py", 0))
        .unwrap();
    assert_eq!(started.status, "working");
    drop(first_runtime);

    let cancelling_runtime = context.runtime(2000);
    let cancelled = cancelling_runtime
        .cancel_job(&JobCancelRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
        })
        .unwrap();
    assert_eq!(cancelled.status, "cancelled");
    assert_eq!(
        cancelling_runtime
            .registry()
            .active_reservation_count()
            .unwrap(),
        0
    );
    let attempt = cancelling_runtime
        .registry()
        .get_latest_attempt(&started.job_id)
        .unwrap()
        .unwrap();
    let active = Command::new("systemctl")
        .args(["is-active", &attempt.unit_name])
        .output()
        .unwrap();
    assert!(!active.status.success());
}

impl IntegrationContext {
    fn direct_submit(&self, client_request_id: &str, global_limit: u32) -> SubmitRequest {
        let workspace = fs::canonicalize(
            self.executor
                .store_root
                .join("workspaces")
                .join(&self.workspace_id),
        )
        .unwrap();
        let executable = fs::canonicalize("/usr/bin/true").unwrap();
        SubmitRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            client_request_id: client_request_id.to_string(),
            request_identity_digest: None,
            execution_provider: None,
            runtime_release_effect: None,
            plan: RuntimeExecutionPlan {
                schema_version: RUNTIME_SCHEMA_VERSION,
                workspace_id: self.workspace_id.clone(),
                workspace_path: workspace.to_string_lossy().into_owned(),
                source_revision: self.revision.clone(),
                workspace_source_digest: None,
                workspace_git_common_dir: None,
                executable: executable.to_string_lossy().into_owned(),
                executable_digest: file_digest(&executable),
                args: Vec::new(),
                cwd: workspace.to_string_lossy().into_owned(),
                env: Default::default(),
                timeout_ms: 10_000,
                stdout_limit_bytes: 65_536,
                stderr_limit_bytes: 65_536,
                steps: Vec::new(),
                budget: crate::ExecutionBudget::default(),
                execution_profile: crate::ExecutionProfile::TrustedLocal,
                execution_target: crate::ExecutionTarget::LocalLinux,
                windows_authority: crate::WindowsAuthority::Limited,
                windows_context: None,
                windows_execution_context: None,
                foreign_references: Vec::new(),
                host_dependencies: Vec::new(),
                input_set_id: None,
                effective_inputs: Vec::new(),
                credential_set_id: None,
                principal: "principal:integration".to_string(),
            },
            global_limit,
            host_dependencies: Vec::new(),
        }
    }
}

fn created_admission(outcome: AdmissionOutcome) -> CreatedAdmission {
    match outcome {
        AdmissionOutcome::Created(created) => *created,
        AdmissionOutcome::Existing { .. } => {
            panic!("expected a new admission")
        }
    }
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_ambiguous_dispatch_is_lost_without_automatic_redispatch() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("ambiguous");
    let runtime = context.runtime(1);
    let created = created_admission(
        runtime
            .registry()
            .submit(&context.direct_submit("request:ambiguous", 1))
            .unwrap(),
    );
    let attempt = runtime
        .registry()
        .mark_bundle_ready(
            &created.attempt.attempt_id,
            created.attempt.row_version,
            &digest(b"simulated-bundle"),
            1,
        )
        .unwrap();
    let attempt = runtime
        .registry()
        .mark_dispatch_issued(&attempt.attempt_id, attempt.row_version, 2)
        .unwrap();
    std::thread::sleep(std::time::Duration::from_millis(5));
    runtime.reconcile_attempt(&attempt.attempt_id).unwrap();
    let projection = runtime.registry().project_job(&created.job.job_id).unwrap();
    assert_eq!(projection.status, "lost");
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
    let loaded = Command::new("systemctl")
        .args(["show", &attempt.unit_name, "--property=LoadState"])
        .output()
        .unwrap();
    assert!(!String::from_utf8_lossy(&loaded.stdout).contains("LoadState=loaded"));
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_pending_systemd_start_job_is_not_misclassified_as_lost() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("pending-systemd-start");
    let runtime = context.runtime(1);
    let created = created_admission(
        runtime
            .registry()
            .submit(&context.direct_submit("request:pending-systemd-start", 1))
            .unwrap(),
    );
    let attempt = runtime
        .registry()
        .mark_bundle_ready(
            &created.attempt.attempt_id,
            created.attempt.row_version,
            &digest(b"simulated-bundle"),
            1,
        )
        .unwrap();
    let attempt = runtime
        .registry()
        .mark_dispatch_issued(&attempt.attempt_id, attempt.row_version, 2)
        .unwrap();

    let blocker = format!("ordivon-pending-start-blocker-{}.service", Uuid::now_v7());
    let blocker_launch = Command::new("systemd-run")
        .arg(format!("--unit={blocker}"))
        .arg("--no-block")
        .arg("--property=Type=oneshot")
        .arg("/usr/bin/sleep")
        .arg("10")
        .output()
        .unwrap();
    assert!(blocker_launch.status.success());
    let dependent_launch = Command::new("systemd-run")
        .arg(format!("--unit={}", attempt.unit_name))
        .arg("--no-block")
        .arg("--property=Type=exec")
        .arg(format!("--property=After={blocker}"))
        .arg("/usr/bin/true")
        .output()
        .unwrap();
    assert!(dependent_launch.status.success());

    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        let observed = Command::new("systemctl")
            .args([
                "show",
                &attempt.unit_name,
                "--property=LoadState,ActiveState,Job",
            ])
            .output()
            .unwrap();
        let observed = String::from_utf8_lossy(&observed.stdout);
        let pending_job = observed
            .lines()
            .find_map(|line| line.strip_prefix("Job="))
            .is_some_and(|job| !job.is_empty());
        if observed.contains("LoadState=loaded")
            && observed.contains("ActiveState=inactive")
            && pending_job
        {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "dependent unit never exposed the waiting systemd Job: {observed}"
        );
        thread::sleep(Duration::from_millis(20));
    }

    thread::sleep(Duration::from_millis(5));
    runtime.reconcile_attempt(&attempt.attempt_id).unwrap();
    let current = runtime.registry().get_attempt(&attempt.attempt_id).unwrap();
    assert_eq!(current.state, AttemptState::Starting);
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 1);

    let _ = Command::new("systemctl")
        .args(["stop", &attempt.unit_name, &blocker])
        .output();
    let _ = Command::new("systemctl")
        .args(["reset-failed", &attempt.unit_name, &blocker])
        .output();
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_startup_grace_begins_at_dispatch_after_slow_bundle_preparation() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("dispatch-grace-after-slow-bundle");
    let runtime = context.runtime(2_000);
    let created = created_admission(
        runtime
            .registry()
            .submit(&context.direct_submit("request:dispatch-grace-slow-bundle", 1))
            .unwrap(),
    );
    let ready = runtime
        .registry()
        .mark_bundle_ready(
            &created.attempt.attempt_id,
            created.attempt.row_version,
            &digest(b"simulated-bundle"),
            wall_clock_ms(),
        )
        .unwrap();

    // Deliberately consume more than the configured startup grace before dispatch.
    // This preparation latency must not count against physical Runner startup.
    thread::sleep(Duration::from_millis(2_200));
    let dispatched = runtime
        .registry()
        .mark_dispatch_issued(&ready.attempt_id, ready.row_version, wall_clock_ms())
        .unwrap();
    let launch = Command::new("systemd-run")
        .arg(format!("--unit={}", dispatched.unit_name))
        .arg("--collect")
        .arg("--property=Type=exec")
        .arg("/usr/bin/sleep")
        .arg("30")
        .output()
        .unwrap();
    assert!(launch.status.success());
    thread::sleep(Duration::from_millis(20));

    runtime.reconcile_attempt(&dispatched.attempt_id).unwrap();
    let projection = runtime.registry().project_job(&created.job.job_id).unwrap();
    let current = runtime
        .registry()
        .get_attempt(&dispatched.attempt_id)
        .unwrap();
    assert_eq!(
        current.state,
        AttemptState::Starting,
        "pre-dispatch preparation latency consumed the startup grace"
    );
    assert_ne!(projection.status, "orphaned");
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 1);

    let stopped = Command::new("systemctl")
        .args(["stop", &dispatched.unit_name])
        .output()
        .unwrap();
    assert!(stopped.status.success());
    thread::sleep(Duration::from_millis(2_100));
    runtime.reconcile_attempt(&dispatched.attempt_id).unwrap();
    let converged = runtime.registry().project_job(&created.job.job_id).unwrap();
    assert_eq!(converged.status, "lost");
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
    let _ = Command::new("systemctl")
        .args(["reset-failed", &dispatched.unit_name])
        .output();
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_live_unit_without_launch_token_is_orphaned_and_holds_capacity() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("orphaned");
    let runtime = context.runtime(1);
    let created = created_admission(
        runtime
            .registry()
            .submit(&context.direct_submit("request:orphaned-live", 1))
            .unwrap(),
    );
    let attempt = runtime
        .registry()
        .mark_bundle_ready(
            &created.attempt.attempt_id,
            created.attempt.row_version,
            &digest(b"simulated-bundle"),
            1,
        )
        .unwrap();
    let attempt = runtime
        .registry()
        .mark_dispatch_issued(&attempt.attempt_id, attempt.row_version, 2)
        .unwrap();
    let launch = Command::new("systemd-run")
        .arg(format!("--unit={}", attempt.unit_name))
        .arg("--collect")
        .arg("--property=Type=exec")
        .arg("/usr/bin/sleep")
        .arg("30")
        .output()
        .unwrap();
    assert!(launch.status.success());
    std::thread::sleep(std::time::Duration::from_millis(20));
    runtime.reconcile_attempt(&attempt.attempt_id).unwrap();
    let projection = runtime.registry().project_job(&created.job.job_id).unwrap();
    assert_eq!(projection.status, "orphaned");
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 1);
    assert_eq!(
        runtime
            .registry()
            .get_reservation(&attempt.attempt_id)
            .unwrap()
            .state,
        crate::ReservationState::HeldOrphaned
    );

    // A later orphan-recovery pass must keep trusting the exact live transient unit.
    // The Attempt has not bound PID/cgroup identity yet, so treating that absence as
    // proof that the process tree is gone would release capacity and permit redrive
    // while the original physical execution is still alive.
    runtime.reconcile_all().unwrap();
    let still_orphaned = runtime.registry().project_job(&created.job.job_id).unwrap();
    assert_eq!(still_orphaned.status, "orphaned");
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 1);
    assert_eq!(
        runtime
            .registry()
            .get_reservation(&attempt.attempt_id)
            .unwrap()
            .state,
        crate::ReservationState::HeldOrphaned
    );

    let stopped = Command::new("systemctl")
        .args(["stop", &attempt.unit_name])
        .output()
        .unwrap();
    assert!(stopped.status.success());
    runtime.reconcile_all().unwrap();
    let converged = runtime.registry().project_job(&created.job.job_id).unwrap();
    assert_eq!(converged.status, "lost");
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
    let _ = Command::new("systemctl")
        .args(["reset-failed", &attempt.unit_name])
        .output();
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_reconciler_rebuilds_bundle_after_admission_commit() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("bundle-rebuild");
    let runtime = context.runtime(2000);
    let created = created_admission(
        runtime
            .registry()
            .submit(&context.direct_submit("request:bundle-rebuild", 1))
            .unwrap(),
    );
    let attempts_root = context.registry.store_root.join("attempts");
    let stale = attempts_root.join(format!(
        ".{}.staging-crashed-core",
        created.attempt.attempt_id
    ));
    fs::create_dir_all(&stale).unwrap();
    fs::write(stale.join("partial"), b"partial bundle").unwrap();

    runtime.reconcile_all().unwrap();
    let completed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: created.job.job_id,
            wait_ms: 10_000,
            wait_until: crate::JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 1024,
            stderr_tail_bytes: 1024,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(completed.status, "succeeded");
    // Unknown staging may belong to another Runtime instance. Recovery must converge
    // the durable Attempt without guessing staging ownership or deleting it.
    assert_eq!(fs::read(stale.join("partial")).unwrap(), b"partial bundle");
    let attempt = runtime
        .registry()
        .get_latest_attempt(&completed.job_id)
        .unwrap()
        .unwrap();
    assert!(Path::new(&attempt.bundle_path)
        .join("bundle-manifest.json")
        .is_file());
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_corrupt_runner_result_is_orphaned_and_quarantined() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("corrupt-result");
    context.write(
        "runtime_corrupt.py",
        "import time\nprint('RUNTIME_CORRUPT_RUNNING', flush=True)\ntime.sleep(30)\n",
    );
    let runtime = context.runtime(2000);
    let started = runtime
        .run_job(&context.request("runtime_corrupt.py", 0))
        .unwrap();
    assert_eq!(started.status, "working");
    let attempt = runtime
        .registry()
        .get_latest_attempt(&started.job_id)
        .unwrap()
        .unwrap();
    fs::write(
        Path::new(&attempt.bundle_path).join("result.json"),
        b"{corrupt",
    )
    .unwrap();
    runtime.reconcile_attempt(&attempt.attempt_id).unwrap();
    let observation = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id,
            wait_ms: 0,
            wait_until: crate::JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 1024,
            stderr_tail_bytes: 1024,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observation.status, "orphaned");
    assert!(observation
        .error_summary
        .as_deref()
        .is_some_and(|message| message.contains("invalid Runner result")));
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 1);
    assert_eq!(
        runtime
            .registry()
            .get_reservation(&attempt.attempt_id)
            .unwrap()
            .state,
        crate::ReservationState::HeldOrphaned
    );
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_failed_unit_is_released_only_after_durable_terminal_commit() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("failed-unit-release");
    context.write(
        "runtime_failed_unit.py",
        "import sys
print('FAILED_UNIT_EVIDENCE', flush=True)
sys.exit(7)
",
    );
    let runtime = context.runtime(2_000);
    let result = runtime
        .run_job(&context.request("runtime_failed_unit.py", 30_000))
        .unwrap();
    assert_eq!(result.status, "failed");
    assert!(result
        .artifacts
        .iter()
        .any(|artifact| artifact.kind == "terminal_evidence"));
    let attempt = runtime
        .registry()
        .get_latest_attempt(&result.job_id)
        .unwrap()
        .unwrap();
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        let output = Command::new("systemctl")
            .args([
                "show",
                &attempt.unit_name,
                "--property=LoadState",
                "--value",
            ])
            .output()
            .unwrap();
        if String::from_utf8_lossy(&output.stdout).trim() == "not-found" {
            break;
        }
        assert!(Instant::now() < deadline, "failed unit was not released");
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_fast_failures_never_race_into_lost() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("fast-failure-race");
    context.write(
        "runtime_fast_fail.py",
        "import sys\nprint('RUNTIME_FAST_FAILURE', flush=True)\nsys.exit(7)\n",
    );
    let runtime = context.runtime(2000);
    for index in 0..10 {
        let mut request = context.request("runtime_fast_fail.py", 10_000);
        request.client_request_id = format!("request:fast-failure:{index}:{}", Uuid::now_v7());
        let observation = runtime.run_job(&request).unwrap();
        assert_eq!(
            observation.status, "failed",
            "fast failure {index} was misclassified as {}",
            observation.status
        );
        assert!(observation.stdout_tail.contains("RUNTIME_FAST_FAILURE"));
    }
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_fast_successes_never_race_into_orphaned_capacity() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("fast-success-race");
    context.write(
        "runtime_fast_success.py",
        "print('RUNTIME_FAST_SUCCESS', flush=True)\n",
    );
    let runtime = context.runtime(2000);
    for index in 0..20 {
        let mut request = context.request("runtime_fast_success.py", 10_000);
        request.client_request_id = format!("request:fast-success:{index}:{}", Uuid::now_v7());
        let observation = runtime.run_job(&request).unwrap();
        assert_eq!(
            observation.status, "succeeded",
            "fast success {index} was misclassified as {}",
            observation.status
        );
        assert!(observation.stdout_tail.contains("RUNTIME_FAST_SUCCESS"));
        assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
    }
    assert!(runtime
        .registry()
        .list_held_orphaned_attempts()
        .unwrap()
        .is_empty());
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, staged Finance Python environment, and explicit local opt-in"]
fn runtime_finance_i8_graduation_matches_canonical_semantics_with_job_owned_inputs() {
    if std::env::var("ORDIVON_FINANCE_GRADUATION").as_deref() != Ok("1") {
        return;
    }
    let runner_path =
        PathBuf::from(std::env::var("ORDIVON_RUNNER_PATH").expect("ORDIVON_RUNNER_PATH"));
    let finance_repo =
        fs::canonicalize(std::env::var("ORDIVON_FINANCE_REPO").expect("ORDIVON_FINANCE_REPO"))
            .unwrap();
    let python =
        fs::canonicalize(std::env::var("ORDIVON_FINANCE_PYTHON").expect("ORDIVON_FINANCE_PYTHON"))
            .unwrap();
    let pythonpath = fs::canonicalize(
        std::env::var("ORDIVON_FINANCE_PYTHONPATH").expect("ORDIVON_FINANCE_PYTHONPATH"),
    )
    .unwrap();
    let environment_root = fs::canonicalize(
        std::env::var("ORDIVON_FINANCE_ENV_ROOT").expect("ORDIVON_FINANCE_ENV_ROOT"),
    )
    .unwrap();
    let finance_revision = command_output("git", &["rev-parse", "HEAD"], &finance_repo);
    assert_eq!(finance_revision, "5c35e8dbcc3efbe10df50261f6308ae7babe3eaa");
    assert!(command_output("git", &["status", "--porcelain"], &finance_repo).is_empty());

    let root = PathBuf::from("/root/.local/share/ordivon-integration")
        .join(format!("finance-i8-{}", Uuid::now_v7()));
    let executor = UniversalExecutorConfig {
        store_root: root.join("store"),
        workspace_root: None,
        workspace_uid: None,
        workspace_gid: None,
        runner_path: Some(runner_path),
        allowed_executable_roots: vec![PathBuf::from("/usr/bin"), environment_root.clone()],
        max_runtime_ms: 24 * 60 * 60 * 1000,
        max_output_bytes: 64 * 1024 * 1024,
    };
    executor.ensure_store().unwrap();
    let workspace_id = format!("finance-i8-{}", Uuid::now_v7());
    create_git_workspace(
        &executor,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.clone(),
            source_repo: finance_repo.to_string_lossy().into_owned(),
            source_revision: finance_revision.clone(),
        },
    )
    .unwrap();
    let registry = RegistryConfig {
        db_path: root.join("registry/registry.sqlite3"),
        store_root: root.join("registry"),
        busy_timeout_ms: 5000,
    };
    let runtime = Runtime::new_with_input_authorities(
        RuntimeConfig {
            node_id: "test-node".to_string(),
            registry,
            executor: executor.clone(),
            startup_grace_ms: 2_000,
            windows: None,
        },
        vec![InputAuthority {
            name: "finance-state".to_string(),
            root: finance_repo.join("state"),
        }],
    )
    .unwrap();

    let state_root = finance_repo.join("state");
    let mut relative_inputs = vec![
        PathBuf::from("control/finance.db"),
        PathBuf::from("control/finance.db-shm"),
        PathBuf::from("control/finance.db-wal"),
    ];
    let holdability = state_root.join("data/fragments/okx/tradfi/holdability");
    let mut fragments = fs::read_dir(&holdability)
        .unwrap()
        .map(|entry| {
            PathBuf::from("data/fragments/okx/tradfi/holdability").join(entry.unwrap().file_name())
        })
        .collect::<Vec<_>>();
    fragments.sort();
    assert_eq!(fragments.len(), 3);
    relative_inputs.extend(fragments);
    let inputs = relative_inputs
        .iter()
        .map(|relative| {
            let source = state_root.join(relative);
            assert!(
                source.is_file(),
                "missing Finance input {}",
                source.display()
            );
            InputBindingRequest {
                authority: "finance-state".to_string(),
                relative_object: relative.to_string_lossy().into_owned(),
                expected_digest: file_digest(&source),
                presentation_relative_path: Path::new("finance/state")
                    .join(relative)
                    .to_string_lossy()
                    .into_owned(),
            }
        })
        .collect::<Vec<_>>();
    let mut env = BTreeMap::new();
    env.insert(
        "PYTHONPATH".to_string(),
        pythonpath.to_string_lossy().into_owned(),
    );
    env.insert("PYTHONDONTWRITEBYTECODE".to_string(), "1".to_string());
    let request = JobRunRequest {
        schema_version: RUNTIME_SCHEMA_VERSION,
        client_request_id: format!("request:finance-i8:{}", Uuid::now_v7()),
        principal: "principal:finance-graduation".to_string(),
        global_limit: 8,
        execution: UniversalExecutionRequest {
            workspace_id: workspace_id.clone(),
            executable: python.to_string_lossy().into_owned(),
            args: vec![
                "scripts/lab-run.py".to_string(),
                "experiments/carrier-holding-cost-sensitivity.spec.json".to_string(),
                "--db".to_string(),
                "/run/ordivon/inputs/finance/state/control/finance.db".to_string(),
                "--state-root".to_string(),
                "/run/ordivon/inputs/finance/state".to_string(),
            ],
            cwd_relative: ".".to_string(),
            env,
            timeout_ms: 60_000,
            stdout_limit_bytes: 2 * 1024 * 1024,
            stderr_limit_bytes: 2 * 1024 * 1024,
            steps: Vec::new(),
            budget: ExecutionBudget::default(),
            execution_profile: crate::ExecutionProfile::ContainedLocal,
            execution_target: crate::ExecutionTarget::LocalLinux,
            windows_authority: crate::WindowsAuthority::Limited,
            windows_context: None,
            foreign_references: vec![ForeignReference {
                namespace: "ordivon.finance".to_string(),
                reference_type: "state_version".to_string(),
                id: "234:bb27b51397f6add8".to_string(),
                generation: Some(finance_revision.clone()),
                digest: None,
            }],
            host_dependencies: Vec::new(),
        },
        wait_ms: 30_000,
        stdout_tail_bytes: 64 * 1024,
        stderr_tail_bytes: 64 * 1024,
    };

    let terminal = runtime
        .run_job_with_inputs_via_proposal(&request, &inputs)
        .unwrap();
    assert_eq!(terminal.status, "succeeded", "{}", terminal.stderr_tail);
    let result: serde_json::Value = serde_json::from_str(&terminal.stdout_tail).unwrap();
    assert_eq!(result["stateVersionBefore"], "234:bb27b51397f6add8");
    assert_eq!(result["stateVersionAfter"], "234:bb27b51397f6add8");
    assert_eq!(
        result["semanticResultDigest"],
        "sha256:f83c6b54bd7b4ac2826e1d8866690236e4daf93d243e5e33a811542788b668da"
    );
    assert_eq!(result["codeBinding"]["revision"], finance_revision);
    assert_eq!(result["codeBinding"]["dirty"], false);
    assert_eq!(result["environmentBinding"]["pythonVersion"], "3.12.13");
    assert_eq!(result["environmentBinding"]["polarsVersion"], "1.42.1");
    assert_eq!(result["environmentBinding"]["duckdbVersion"], "1.5.5");

    let plan = runtime.registry().execution_plan(&terminal.job_id).unwrap();
    let owned_root = executor.job_input_path(&terminal.job_id);
    assert!(plan.input_set_id.is_some());
    assert_eq!(plan.effective_inputs.len(), inputs.len());
    assert!(!executor
        .input_materializations_root()
        .join(&terminal.job_id)
        .exists());
    for binding in &plan.effective_inputs {
        assert!(owned_root
            .join(&binding.presentation_relative_path)
            .is_file());
    }

    let terminal_evidence = terminal
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "terminal_evidence")
        .unwrap();
    let evidence = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: terminal.job_id.clone(),
            artifact_id: terminal_evidence.artifact_id.clone(),
            offset: 0,
            max_bytes: 256 * 1024,
        })
        .unwrap();
    let evidence: serde_json::Value = serde_json::from_str(&evidence.content).unwrap();
    assert_eq!(
        evidence["effectiveInputs"].as_array().unwrap().len(),
        inputs.len()
    );
    assert!(evidence.to_string().contains("234:bb27b51397f6add8"));
    assert!(!evidence.to_string().contains("job-inputs"));
    assert!(!evidence.to_string().contains("input-materializations"));

    let workspace_path = executor.store_root.join("workspaces").join(&workspace_id);
    assert!(command_output("git", &["status", "--porcelain"], &workspace_path).is_empty());

    drop(runtime);
    let restarted = Runtime::new(RuntimeConfig {
        node_id: "test-node".to_string(),
        registry: RegistryConfig {
            db_path: root.join("registry/registry.sqlite3"),
            store_root: root.join("registry"),
            busy_timeout_ms: 5000,
        },
        executor: executor.clone(),
        startup_grace_ms: 2_000,
        windows: None,
    })
    .unwrap();
    let replay = restarted
        .run_job_with_inputs_via_proposal(&request, &inputs)
        .unwrap();
    assert_eq!(replay.job_id, terminal.job_id);
    assert_eq!(replay.status, "succeeded");
    eprintln!(
        "FINANCE_I8_RECEIPT={}",
        serde_json::json!({
            "financeRevision": finance_revision,
            "stateVersion": result["stateVersionBefore"],
            "semanticResultDigest": result["semanticResultDigest"],
            "runtimeJobId": terminal.job_id,
            "runtimeAttemptId": terminal.attempt_id,
            "terminalEvidenceArtifactId": terminal_evidence.artifact_id,
            "terminalEvidenceDigest": terminal_evidence.digest,
            "effectiveInputCount": plan.effective_inputs.len(),
            "physicalInputsOwnedByJob": owned_root.is_dir(),
            "inputSetId": plan.input_set_id,
            "replaySameJob": replay.job_id == terminal.job_id,
            "financeWorkspaceDirty": !command_output("git", &["status", "--porcelain"], &workspace_path).is_empty(),
            "executionProfile": "contained_local",
        })
    );
    let replay_plan = restarted.registry().execution_plan(&replay.job_id).unwrap();
    assert_eq!(
        fs::read(
            executor
                .job_input_path(&replay.job_id)
                .join(&replay_plan.effective_inputs[0].presentation_relative_path)
        )
        .unwrap(),
        fs::read(state_root.join(&relative_inputs[0])).unwrap()
    );

    drop(restarted);
    remove_git_workspace(
        &executor,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id,
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    let _ = fs::remove_dir_all(&root);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_legacy_plan_without_provider_snapshot_can_dispatch_through_changed_linux_runner() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }

    let mut context = IntegrationContext::new("provider-drift-linux");
    let original_runner = context
        .executor
        .runner_path
        .clone()
        .expect("Linux integration context must configure runner_path");
    let staged_runner = context.root.join("provider-runner");
    fs::copy(&original_runner, &staged_runner).unwrap();
    fs::set_permissions(&staged_runner, fs::Permissions::from_mode(0o755)).unwrap();
    context.executor.runner_path = Some(staged_runner.clone());

    let runtime = context.runtime(1_000);
    let created = created_admission(
        runtime
            .registry()
            .submit(&context.direct_submit("request:provider-drift-linux", 1))
            .unwrap(),
    );
    assert_eq!(created.attempt.state, AttemptState::Accepted);

    let committed_plan: serde_json::Value =
        serde_json::from_str(&created.job.execution_plan_json).unwrap();
    assert_eq!(committed_plan["executable"], "/usr/bin/true");
    assert!(committed_plan.get("executionProvider").is_none());
    assert!(committed_plan.get("runnerDigest").is_none());

    let marker = context.root.join("drifted-provider-executed.txt");
    let replacement = format!(
        "#!/bin/sh\nprintf 'DRIFTED_PROVIDER_EXECUTED\\n' > '{}'\nexit 91\n",
        marker.display()
    );
    fs::write(&staged_runner, replacement).unwrap();
    fs::set_permissions(&staged_runner, fs::Permissions::from_mode(0o755)).unwrap();

    let _ = runtime.observe_job(&JobObserveRequest {
        schema_version: RUNTIME_SCHEMA_VERSION,
        job_id: created.job.job_id.clone(),
        wait_ms: 5_000,
        wait_until: JobObserveWaitUntil::Terminal,
        stdout_tail_bytes: 4_096,
        stderr_tail_bytes: 4_096,
        stdout_offset: None,
        stderr_offset: None,
    });

    assert_eq!(
        fs::read_to_string(&marker).unwrap().trim(),
        "DRIFTED_PROVIDER_EXECUTED",
        "the post-admission replacement Runner did not cross the physical dispatch boundary"
    );
    assert_ne!(file_digest(&staged_runner), file_digest(&original_runner));

    let attempt = runtime
        .registry()
        .get_latest_attempt(&created.job.job_id)
        .unwrap()
        .unwrap();
    assert!(
        attempt.runner_start_digest.is_none(),
        "a replacement that never emitted committed Runner start evidence unexpectedly bound as the admitted provider"
    );
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_provider_bound_job_rejects_linux_runner_drift_before_dispatch() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }

    let mut context = IntegrationContext::new("provider-bound-linux");
    let original_runner = context
        .executor
        .runner_path
        .clone()
        .expect("Linux integration context must configure runner_path");
    let staged_runner = context.root.join("provider-runner");
    fs::copy(&original_runner, &staged_runner).unwrap();
    fs::set_permissions(&staged_runner, fs::Permissions::from_mode(0o755)).unwrap();
    context.executor.runner_path = Some(staged_runner.clone());

    let runtime = context.runtime(1_000);
    let mut submit = context.direct_submit("request:provider-bound-linux", 1);
    submit.execution_provider = Some(crate::ExecutionProviderSnapshot {
        contract: crate::ExecutionProviderContract::LocalLinuxRunnerV1,
        executable_digest: file_digest(&staged_runner),
        wsl_distribution: None,
    });
    let created = created_admission(runtime.registry().submit(&submit).unwrap());
    assert_eq!(created.attempt.state, AttemptState::Accepted);

    let marker = context.root.join("drifted-provider-must-not-run.txt");
    let replacement = format!(
        "#!/bin/sh\nprintf 'PROVIDER_DRIFT_CROSSED_DISPATCH\\n' > '{}'\nexit 91\n",
        marker.display()
    );
    fs::write(&staged_runner, replacement).unwrap();
    fs::set_permissions(&staged_runner, fs::Permissions::from_mode(0o755)).unwrap();
    assert_ne!(file_digest(&staged_runner), file_digest(&original_runner));

    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: created.job.job_id.clone(),
            wait_ms: 5_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 4_096,
            stderr_tail_bytes: 4_096,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();

    assert_eq!(observed.status, "failed");
    assert_eq!(
        observed.execution_reason_code.as_deref(),
        Some("EXECUTION_PROVIDER_PRECONDITION_DRIFT")
    );
    assert!(observed.execution_terminal);
    assert!(
        !marker.exists(),
        "drifted Runner crossed the dispatch boundary"
    );

    let attempt = runtime
        .registry()
        .get_latest_attempt(&created.job.job_id)
        .unwrap()
        .unwrap();
    assert_eq!(attempt.state, AttemptState::Failed);
    assert!(attempt.runner_start_digest.is_none());
    let unit = Command::new("systemctl")
        .args([
            "show",
            &attempt.unit_name,
            "--property=LoadState",
            "--value",
        ])
        .output()
        .unwrap();
    assert_ne!(String::from_utf8_lossy(&unit.stdout).trim(), "loaded");

    let terminal = observed
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "terminal_evidence")
        .unwrap();
    let evidence = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: observed.job_id.clone(),
            artifact_id: terminal.artifact_id.clone(),
            offset: 0,
            max_bytes: 65_536,
        })
        .unwrap();
    let evidence: serde_json::Value = serde_json::from_str(&evidence.content).unwrap();
    assert_eq!(
        evidence["executionProvider"]["contract"],
        "local_linux_runner_v1"
    );
    assert_eq!(
        evidence["executionProvider"]["executableDigest"],
        submit
            .execution_provider
            .as_ref()
            .unwrap()
            .executable_digest
    );
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_host_dependency_drift_fails_before_dispatch() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("host-dependency-drift");
    let runtime = context.runtime(1_000);
    let dependency = context.root.join("runtime-prerequisite.bin");
    fs::write(&dependency, b"HOST_DEP_V1").unwrap();
    let expected_digest = file_digest(&dependency);
    let mut submit = context.direct_submit("request:host-dependency-drift", 1);
    submit.execution_provider = Some(crate::ExecutionProviderSnapshot {
        contract: crate::ExecutionProviderContract::LocalLinuxRunnerV1,
        executable_digest: file_digest(
            context
                .executor
                .runner_path
                .as_deref()
                .expect("Linux integration context must configure runner_path"),
        ),
        wsl_distribution: None,
    });
    submit.host_dependencies = vec![HostDependencyBinding {
        path: dependency.to_string_lossy().into_owned(),
        expected_digest: expected_digest.clone(),
    }];
    let created = created_admission(runtime.registry().submit(&submit).unwrap());
    assert_eq!(created.attempt.state, AttemptState::Accepted);
    fs::write(&dependency, b"HOST_DEP_V2").unwrap();
    assert_ne!(file_digest(&dependency), expected_digest);
    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: created.job.job_id.clone(),
            wait_ms: 5_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 4_096,
            stderr_tail_bytes: 4_096,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "failed");
    assert_eq!(
        observed.execution_reason_code.as_deref(),
        Some("HOST_DEPENDENCY_PRECONDITION_DRIFT")
    );
    assert!(observed.execution_terminal);
    let attempt = runtime
        .registry()
        .get_latest_attempt(&created.job.job_id)
        .unwrap()
        .unwrap();
    assert_eq!(attempt.state, AttemptState::Failed);
    assert!(attempt.bundle_digest.is_none());
    assert!(attempt.runner_start_digest.is_none());
    let unit = Command::new("systemctl")
        .args([
            "show",
            &attempt.unit_name,
            "--property=LoadState",
            "--value",
        ])
        .output()
        .unwrap();
    assert_ne!(String::from_utf8_lossy(&unit.stdout).trim(), "loaded");
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_host_dependency_runtime_drift_is_witnessed_after_target_start() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("host-dependency-runtime-drift");
    let dependency = context.root.join("runtime-live-dependency.txt");
    fs::write(&dependency, b"RUNTIME_V1\n").unwrap();
    let gate = context.root.join("runtime-live-gate");
    context.write(
        "runtime_host_dependency_live.py",
        &format!(
            "import pathlib,time\nprint('READY', flush=True)\ngate=pathlib.Path({gate:?})\nfor _ in range(1000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint(pathlib.Path({dependency:?}).read_text().strip(), flush=True)\n",
            gate = gate.to_string_lossy(),
            dependency = dependency.to_string_lossy(),
        ),
    );
    let runtime = context.runtime(2_000);
    let mut request = context.request("runtime_host_dependency_live.py", 0);
    request.execution.host_dependencies = vec![HostDependencyBinding {
        path: dependency.to_string_lossy().into_owned(),
        expected_digest: file_digest(&dependency),
    }];
    let started = runtime.run_job(&request).unwrap();
    assert!(matches!(started.status.as_str(), "queued" | "working"));
    let attempt = runtime
        .registry()
        .get_latest_attempt(&started.job_id)
        .unwrap()
        .unwrap();
    let stdout_path = Path::new(&attempt.bundle_path).join("stdout.log");
    let deadline = Instant::now() + Duration::from_secs(10);
    let mut ready = false;
    while Instant::now() < deadline {
        if fs::read_to_string(&stdout_path)
            .ok()
            .is_some_and(|text| text.contains("READY\n"))
        {
            ready = true;
            break;
        }
        thread::sleep(Duration::from_millis(20));
    }
    assert!(ready, "target never reached READY after Runner validation");
    let replacement = dependency.with_extension("txt.new");
    fs::write(&replacement, b"RUNTIME_V2\n").unwrap();
    fs::rename(&replacement, &dependency).unwrap();
    fs::write(&gate, b"go").unwrap();
    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
            wait_ms: 10_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 8_192,
            stderr_tail_bytes: 8_192,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "failed");
    assert_eq!(
        observed.execution_reason_code.as_deref(),
        Some("HOST_DEPENDENCY_RUNTIME_DRIFT")
    );
    assert!(observed.execution_terminal);
    let terminal = observed
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "terminal_evidence")
        .unwrap();
    let evidence = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: observed.job_id.clone(),
            artifact_id: terminal.artifact_id.clone(),
            offset: 0,
            max_bytes: 65_536,
        })
        .unwrap();
    let evidence: serde_json::Value = serde_json::from_str(&evidence.content).unwrap();
    assert_eq!(
        evidence["hostDependencyContinuity"],
        "runtime_path_drift_detected"
    );
    assert_eq!(
        evidence["hostDependencyContinuityScope"],
        "runtime_host_namespace_path_witness"
    );
    assert_eq!(
        evidence["hostDependencies"][0]["path"],
        dependency.to_string_lossy().as_ref()
    );
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_host_dependency_scope_does_not_claim_target_private_mount_view() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("host-dependency-private-mount-view");
    let dependency = context.root.join("runtime-mounted-dependency.txt");
    let alternate = context.root.join("runtime-mounted-alternate.txt");
    fs::write(&dependency, b"MOUNT_VIEW_V1\n").unwrap();
    fs::write(&alternate, b"MOUNT_VIEW_V2\n").unwrap();
    let expected_digest = file_digest(&dependency);
    let runtime = context.runtime(5_000);
    let mut request = context.request("unused.py", 10_000);
    request.execution.executable = fs::canonicalize("/usr/bin/unshare")
        .unwrap()
        .to_string_lossy()
        .into_owned();
    request.execution.args = vec![
        "-m".to_string(),
        "--propagation".to_string(),
        "private".to_string(),
        "/usr/bin/bash".to_string(),
        "-lc".to_string(),
        format!(
            "mount --bind {alternate} {dependency}; cat {dependency}",
            alternate = alternate.to_string_lossy(),
            dependency = dependency.to_string_lossy(),
        ),
    ];
    request.execution.host_dependencies = vec![HostDependencyBinding {
        path: dependency.to_string_lossy().into_owned(),
        expected_digest: expected_digest.clone(),
    }];
    let observed = runtime.run_job(&request).unwrap();
    assert_eq!(observed.status, "succeeded");
    assert_eq!(
        observed.execution_reason_code.as_deref(),
        Some("PROCESS_EXIT_ZERO")
    );
    assert_eq!(observed.stdout_tail, "MOUNT_VIEW_V2\n");
    assert_eq!(fs::read(&dependency).unwrap(), b"MOUNT_VIEW_V1\n");
    assert_eq!(file_digest(&dependency), expected_digest);
    let terminal = observed
        .artifacts
        .iter()
        .find(|artifact| artifact.kind == "terminal_evidence")
        .unwrap();
    let evidence = runtime
        .read_artifact(&ArtifactReadRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: observed.job_id.clone(),
            artifact_id: terminal.artifact_id.clone(),
            offset: 0,
            max_bytes: 65_536,
        })
        .unwrap();
    let evidence: serde_json::Value = serde_json::from_str(&evidence.content).unwrap();
    assert_eq!(
        evidence["hostDependencyContinuity"],
        "no_runtime_path_drift_observed"
    );
    assert_eq!(
        evidence["hostDependencyContinuityScope"],
        "runtime_host_namespace_path_witness"
    );
    assert_eq!(
        evidence["hostDependencies"][0]["expectedDigest"],
        expected_digest
    );
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_provider_bound_runner_start_binds_actual_runner_image() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("provider-actual-image");
    let runtime = context.runtime(5_000);
    let mut submit = context.direct_submit("request:provider-actual-image", 1);
    let provider_digest = file_digest(
        context
            .executor
            .runner_path
            .as_deref()
            .expect("Linux integration context must configure runner_path"),
    );
    submit.execution_provider = Some(crate::ExecutionProviderSnapshot {
        contract: crate::ExecutionProviderContract::LocalLinuxRunnerV1,
        executable_digest: provider_digest.clone(),
        wsl_distribution: None,
    });
    let executable = fs::canonicalize("/usr/bin/sleep").unwrap();
    submit.plan.executable = executable.to_string_lossy().into_owned();
    submit.plan.executable_digest = file_digest(&executable);
    submit.plan.args = vec!["0.75".to_string()];
    submit.plan.timeout_ms = 5_000;
    let created = created_admission(runtime.registry().submit(&submit).unwrap());
    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: created.job.job_id.clone(),
            wait_ms: 10_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 4_096,
            stderr_tail_bytes: 4_096,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "succeeded");
    let attempt = runtime
        .registry()
        .get_latest_attempt(&created.job.job_id)
        .unwrap()
        .unwrap();
    assert!(attempt.runner_start_digest.is_some());
    let runner_start: serde_json::Value = serde_json::from_slice(
        &fs::read(Path::new(&attempt.bundle_path).join("runner-start.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(runner_start["runnerExecutableDigest"], provider_digest);
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}

#[test]
#[ignore = "requires root, systemd, cgroup v2, built Runner, and explicit local opt-in"]
fn runtime_executable_runtime_drift_is_witnessed_without_rewriting_script_identity() {
    if std::env::var("ORDIVON_RUN_INTEGRATION").as_deref() != Ok("1") {
        return;
    }
    let context = IntegrationContext::new("executable-runtime-drift");
    let executable = context.root.join("live-agent-script");
    let gate = context.root.join("live-agent-gate");
    fs::write(
        &executable,
        format!(
            "#!/usr/bin/python3\nimport pathlib,time\nprint('FILE='+__file__, flush=True)\ngate=pathlib.Path({gate:?})\nfor _ in range(1000):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('ORIGINAL_DONE', flush=True)\n",
            gate = gate.to_string_lossy(),
        ),
    )
    .unwrap();
    let mut permissions = fs::metadata(&executable).unwrap().permissions();
    permissions.set_mode(0o755);
    fs::set_permissions(&executable, permissions).unwrap();
    let mut executor = context.executor.clone();
    executor.allowed_executable_roots.push(context.root.clone());
    let runtime = Runtime::new(RuntimeConfig {
        node_id: "test-node".to_string(),
        registry: context.registry.clone(),
        executor,
        startup_grace_ms: 2_000,
        windows: None,
    })
    .unwrap();
    let mut request = context.request("unused.py", 0);
    request.execution.executable = executable.to_string_lossy().into_owned();
    request.execution.args.clear();
    let started = runtime.run_job(&request).unwrap();
    assert!(matches!(started.status.as_str(), "queued" | "working"));
    let attempt = runtime
        .registry()
        .get_latest_attempt(&started.job_id)
        .unwrap()
        .unwrap();
    let stdout_path = Path::new(&attempt.bundle_path).join("stdout.log");
    let expected_identity = format!("FILE={}\n", executable.display());
    let deadline = Instant::now() + Duration::from_secs(10);
    let mut ready = false;
    while Instant::now() < deadline {
        if fs::read_to_string(&stdout_path)
            .ok()
            .is_some_and(|text| text.contains(&expected_identity))
        {
            ready = true;
            break;
        }
        thread::sleep(Duration::from_millis(20));
    }
    assert!(
        ready,
        "script did not observe its original pathname identity"
    );
    let replacement = executable.with_extension("new");
    fs::write(&replacement, "#!/bin/sh\nprintf 'REPLACEMENT\\n'\n").unwrap();
    let mut permissions = fs::metadata(&replacement).unwrap().permissions();
    permissions.set_mode(0o755);
    fs::set_permissions(&replacement, permissions).unwrap();
    fs::rename(&replacement, &executable).unwrap();
    fs::write(&gate, b"go").unwrap();
    let observed = runtime
        .observe_job(&JobObserveRequest {
            schema_version: RUNTIME_SCHEMA_VERSION,
            job_id: started.job_id.clone(),
            wait_ms: 10_000,
            wait_until: JobObserveWaitUntil::Terminal,
            stdout_tail_bytes: 8_192,
            stderr_tail_bytes: 8_192,
            stdout_offset: None,
            stderr_offset: None,
        })
        .unwrap();
    assert_eq!(observed.status, "failed");
    assert_eq!(
        observed.execution_reason_code.as_deref(),
        Some("EXECUTABLE_RUNTIME_DRIFT")
    );
    assert!(observed.stdout_tail.contains(&expected_identity));
    assert!(!observed.stdout_tail.contains("REPLACEMENT"));
    assert_eq!(runtime.registry().active_reservation_count().unwrap(), 0);
}
