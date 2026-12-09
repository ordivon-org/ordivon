use super::*;

#[test]
fn exec_strings_follow_linux_physical_boundary_without_cardinality_caps() {
    let args = (0..129)
        .map(|index| format!("arg-{index}"))
        .collect::<Vec<_>>();
    validate_args(&args).unwrap();

    let env = (0..65)
        .map(|index| (format!("KEY_{index}"), format!("value-{index}")))
        .collect::<BTreeMap<_, _>>();
    validate_env(&env).unwrap();

    let per_string_limit = linux_exec_string_limit_bytes().unwrap();
    validate_args(&["x".repeat(per_string_limit)]).unwrap();
    let too_large = validate_args(&["x".repeat(per_string_limit + 1)]).unwrap_err();
    assert_eq!(too_large.field.as_deref(), Some("args"));

    let aggregate_limit = linux_exec_payload_limit_bytes().unwrap();
    let chunk = 32 * 1024;
    let aggregate = (0..(aggregate_limit / chunk + 2))
        .map(|_| "x".repeat(chunk))
        .collect::<Vec<_>>();
    let too_large = validate_exec_payload(&aggregate, &BTreeMap::new(), "execution").unwrap_err();
    assert_eq!(too_large.field.as_deref(), Some("execution"));
}

#[test]
fn runner_executes_model_authored_script_and_bounds_output() {
    let sandbox = Sandbox::new("runner");
    let workspace = sandbox.root.join("workspace");
    let task_dir = sandbox.root.join("task");
    fs::create_dir_all(&workspace).unwrap();
    fs::create_dir_all(&task_dir).unwrap();
    fs::write(
        workspace.join("tool.py"),
        "from pathlib import Path\nimport os\nimport sys\nPath('result.txt').write_text('created-by-tool')\nPath('home.txt').write_text(os.environ.get('HOME', ''))\nprint('stdout-0123456789')\nprint('stderr-0123456789', file=sys.stderr)\n",
    )
    .unwrap();
    let executable = real_executable("/usr/bin/python3");
    let request = RunnerRequest {
        issuer_spawn_fence: None,
        workspace_read_paths: None,
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        job_id: None,
        attempt_id: None,
        launch_token: None,
        unit_name: None,
        payload: None,
        inherit_host_environment: true,
        task_id: "task-runner".to_string(),
        workspace_id: "workspace-runner".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec!["tool.py".to_string()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 2000,
        stdout_limit_bytes: 8,
        stderr_limit_bytes: 9,
        host_dependencies: Vec::new(),
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    run_job_runner(&task_dir).unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Completed);
    assert!(result.stdout.truncated);
    assert!(result.stderr.truncated);
    assert_eq!(result.stdout.retained_bytes, 8);
    assert_eq!(result.stderr.retained_bytes, 9);
    assert!(result.stdout.dropped_bytes > 0);
    assert_eq!(
        fs::read_to_string(workspace.join("result.txt")).unwrap(),
        "created-by-tool"
    );
    assert_eq!(
        fs::read_to_string(workspace.join("home.txt")).unwrap(),
        std::env::var("HOME").unwrap()
    );
}

#[test]
fn runner_shared_overall_deadline_is_independent_of_step_timeout_sum() {
    let sandbox = Sandbox::new("runner-shared-overall");
    let workspace = sandbox.root.join("workspace");
    let fast_dir = sandbox.root.join("fast");
    fs::create_dir_all(&workspace).unwrap();
    fs::create_dir_all(&fast_dir).unwrap();
    let true_executable = real_executable("/usr/bin/true");
    let step = |id: &str| RunnerExecutionStep {
        id: id.to_string(),
        executable: true_executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&true_executable).unwrap(),
        args: Vec::new(),
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        timeout_ms: 5_000,
        continue_on_error: false,
    };
    let fast = RunnerRequest {
        issuer_spawn_fence: None,
        workspace_read_paths: None,
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        job_id: None,
        attempt_id: None,
        launch_token: None,
        unit_name: None,
        payload: None,
        inherit_host_environment: true,
        task_id: "task-shared-overall-fast".to_string(),
        workspace_id: "workspace-shared-overall".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        executable: true_executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&true_executable).unwrap(),
        args: Vec::new(),
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: vec![step("one"), step("two")],
        timeout_ms: 2_000,
        stdout_limit_bytes: 1024,
        stderr_limit_bytes: 1024,
        host_dependencies: Vec::new(),
    };
    assert!(fast.steps.iter().map(|step| step.timeout_ms).sum::<u64>() > fast.timeout_ms);
    write_json_atomic(&fast_dir.join("request.json"), &fast).unwrap();
    run_job_runner(&fast_dir).unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(fast_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Completed);

    let slow_dir = sandbox.root.join("slow");
    fs::create_dir_all(&slow_dir).unwrap();
    let sleep_executable = real_executable("/usr/bin/sleep");
    let mut slow = fast;
    slow.task_id = "task-shared-overall-slow".to_string();
    // Keep enough scheduling margin for the first fast step even under a loaded
    // verification host, while still proving that the shared overall deadline
    // (rather than the much larger per-step timeout) terminates step two.
    slow.timeout_ms = 2_000;
    slow.steps[1] = RunnerExecutionStep {
        id: "two".to_string(),
        executable: sleep_executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&sleep_executable).unwrap(),
        args: vec!["5".to_string()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        timeout_ms: 5_000,
        continue_on_error: false,
    };
    write_json_atomic(&slow_dir.join("request.json"), &slow).unwrap();
    run_job_runner(&slow_dir).unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(slow_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert!(result.timed_out);
    assert_eq!(result.failed_step_id.as_deref(), Some("two"));
}

#[test]
fn runner_timeout_is_a_durable_failed_result() {
    let sandbox = Sandbox::new("timeout");
    let workspace = sandbox.root.join("workspace");
    let task_dir = sandbox.root.join("task");
    fs::create_dir_all(&workspace).unwrap();
    fs::create_dir_all(&task_dir).unwrap();
    fs::write(workspace.join("tool.py"), "import time\ntime.sleep(5)\n").unwrap();
    let executable = real_executable("/usr/bin/python3");
    let request = RunnerRequest {
        issuer_spawn_fence: None,
        workspace_read_paths: None,
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        job_id: None,
        attempt_id: None,
        launch_token: None,
        unit_name: None,
        payload: None,
        inherit_host_environment: true,
        task_id: "task-timeout".to_string(),
        workspace_id: "workspace-timeout".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec!["tool.py".to_string()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 50,
        stdout_limit_bytes: 1024,
        stderr_limit_bytes: 1024,
        host_dependencies: Vec::new(),
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    run_job_runner(&task_dir).unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert!(result.timed_out);
}

#[test]
fn runner_timeout_terminates_descendant_pipe_holders_before_result() {
    let sandbox = Sandbox::new("timeout-descendants");
    let workspace = sandbox.root.join("workspace");
    let task_dir = sandbox.root.join("task");
    fs::create_dir_all(&workspace).unwrap();
    fs::create_dir_all(&task_dir).unwrap();
    let executable = real_executable("/usr/bin/bash");
    let request = RunnerRequest {
        issuer_spawn_fence: None,
        workspace_read_paths: None,
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        job_id: None,
        attempt_id: None,
        launch_token: None,
        unit_name: None,
        payload: None,
        inherit_host_environment: true,
        task_id: "task-timeout-descendants".to_string(),
        workspace_id: "workspace-timeout-descendants".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec!["-lc".to_string(), "sleep 5 & wait".to_string()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 50,
        stdout_limit_bytes: 1024,
        stderr_limit_bytes: 1024,
        host_dependencies: Vec::new(),
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    let started = std::time::Instant::now();
    run_job_runner(&task_dir).unwrap();
    assert!(started.elapsed() < std::time::Duration::from_secs(2));
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert!(result.timed_out);
}

#[test]
fn runner_systemd_credential_directory_overrides_step_spoof_after_env_clear() {
    let mut command = Command::new("/usr/bin/true");
    command.env_clear();
    command.env("CREDENTIALS_DIRECTORY", "/caller/spoof");
    super::runner::apply_systemd_credential_environment(
        &mut command,
        Some(std::ffi::OsStr::new(
            "/run/credentials/ordivon-test.service",
        )),
    );
    let credentials_directory = command
        .get_envs()
        .find(|(name, _)| *name == "CREDENTIALS_DIRECTORY")
        .and_then(|(_, value)| value)
        .map(|value| value.to_string_lossy().into_owned());
    assert_eq!(
        credentials_directory.as_deref(),
        Some("/run/credentials/ordivon-test.service")
    );
}

#[test]
fn runner_result_wire_shape_remains_legacy_with_best_effort_resource_observation() {
    let sandbox = Sandbox::new("runner-separate-resource-receipt");
    let task_dir = sandbox.root.join("task");
    let workspace = sandbox.root.join("workspace");
    fs::create_dir_all(&task_dir).unwrap();
    fs::create_dir_all(&workspace).unwrap();
    let executable = real_executable("/usr/bin/true");
    let request = RunnerRequest {
        issuer_spawn_fence: None,
        workspace_read_paths: None,
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        job_id: Some("job-separate-resource-receipt".to_string()),
        attempt_id: Some("attempt-separate-resource-receipt".to_string()),
        launch_token: Some("launch-token-separate-resource-receipt".to_string()),
        unit_name: None,
        payload: None,
        inherit_host_environment: true,
        task_id: "attempt-separate-resource-receipt".to_string(),
        workspace_id: "workspace-separate-resource-receipt".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: Vec::new(),
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 5_000,
        stdout_limit_bytes: 1_024,
        stderr_limit_bytes: 1_024,
        host_dependencies: Vec::new(),
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();

    run_job_runner(&task_dir).unwrap();

    let result_value: serde_json::Value =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert!(result_value.get("resourceReceipt").is_none());
}

// Physical, root-owned PG Attempt control test. Not a PG issuer-revoke ACK:
// the native Manager may still create a Unit after the marker, but the original
// Runner must never start a new target after the marker wins its spawn fence.
#[cfg(unix)]
#[test]
#[ignore = "requires native root-owned PG Attempt control directory"]
fn pg_native_runner_cancel_wins_after_step_preparation_before_spawn() {
    assert_eq!(unsafe { libc::geteuid() }, 0, "explicit native root test");
    let sandbox = Sandbox::new("pg-native-late-spawn");
    let task_dir = sandbox.root.join("task");
    let workspace = sandbox.root.join("workspace");
    fs::create_dir_all(&task_dir).unwrap();
    fs::set_permissions(&task_dir, fs::Permissions::from_mode(0o700)).unwrap();
    fs::create_dir_all(&workspace).unwrap();
    let executable = real_executable("/usr/bin/python3");
    let request = RunnerRequest {
        issuer_spawn_fence: None,
        workspace_read_paths: None,
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        job_id: Some("job-native-late-spawn".to_string()),
        attempt_id: Some("attempt-native-late-spawn".to_string()),
        launch_token: Some("launch-token-native-late-spawn".to_string()),
        unit_name: Some("ordivon-native-late-spawn.service".to_owned()),
        payload: None,
        inherit_host_environment: true,
        task_id: "attempt-native-late-spawn".to_string(),
        workspace_id: "workspace-native-late-spawn".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec![
            "-c".to_owned(),
            "from pathlib import Path; Path('effect-marker').write_text('spawned')".to_owned(),
        ],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 5_000,
        stdout_limit_bytes: 1024,
        stderr_limit_bytes: 1024,
        host_dependencies: Vec::new(),
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    // Positive control: the exact command really can produce its effect.
    let positive_dir = sandbox.root.join("positive");
    fs::create_dir_all(&positive_dir).unwrap();
    fs::set_permissions(&positive_dir, fs::Permissions::from_mode(0o700)).unwrap();
    write_json_atomic(&positive_dir.join("request.json"), &request).unwrap();
    run_job_runner(&positive_dir).unwrap();
    let positive: RunnerResult =
        serde_json::from_slice(&fs::read(positive_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(
        positive.status,
        RunnerTerminalStatus::Completed,
        "positive native result: {positive:?}"
    );
    assert_eq!(
        fs::read_to_string(workspace.join("effect-marker")).unwrap(),
        "spawned"
    );
    fs::remove_file(workspace.join("effect-marker")).unwrap();

    // Hold the exact original lock while the original Runner enters step
    // preparation, then publish the marker before releasing the lock.
    let fence = lock_attempt_spawn_fence(&task_dir).unwrap();
    let runner_dir = task_dir.clone();
    let runner = thread::spawn(move || run_job_runner(&runner_dir).unwrap());
    let deadline = std::time::Instant::now() + Duration::from_secs(3);
    let mut prepared = false;
    while std::time::Instant::now() < deadline {
        if let Ok(bytes) = fs::read(task_dir.join("progress.json")) {
            if let Ok(value) = serde_json::from_slice::<serde_json::Value>(&bytes) {
                if value.get("currentStepId").and_then(|v| v.as_str()) == Some("command") {
                    prepared = true;
                    break;
                }
            }
        }
        thread::sleep(Duration::from_millis(5));
    }
    // Always release the lock before joining or asserting, even on failure.
    write_json_atomic(
        &task_dir.join("cancel-requested.json"),
        &serde_json::json!({"requestedAtMs":1}),
    )
    .unwrap();
    drop(fence);
    runner.join().unwrap();
    assert!(
        prepared,
        "runner never entered the original step preparation boundary"
    );
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Cancelled);
    assert!(
        result.steps.is_empty(),
        "must not fabricate an executed child"
    );
    assert!(
        !workspace.join("effect-marker").exists(),
        "post-marker native payload spawned"
    );
}
