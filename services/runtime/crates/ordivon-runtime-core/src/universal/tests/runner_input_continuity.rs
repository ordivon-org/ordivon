use super::*;

#[test]
fn runner_rejects_workspace_source_drift_before_spawning_target() {
    let sandbox = Sandbox::new("runner-source-drift");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-runner-source-drift";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path(workspace_id);
    fs::write(
        workspace.join("effect.py"),
        "from pathlib import Path\nPath('effect-marker').write_text('spawned')\n",
    )
    .unwrap();
    let committed = workspace_source_state_digest(&config, workspace_id).unwrap();
    fs::write(workspace.join("README.md"), "drifted after admission\n").unwrap();

    let task_dir = sandbox.root.join("task-source-drift");
    fs::create_dir_all(&task_dir).unwrap();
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
        task_id: "task-source-drift".to_string(),
        workspace_id: workspace_id.to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: Some(committed),
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec!["effect.py".to_string()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 2_000,
        stdout_limit_bytes: 1_024,
        stderr_limit_bytes: 1_024,
        host_dependencies: Vec::new(),
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    run_job_runner(&task_dir).unwrap();

    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert!(result.exit_code.is_none());
    assert_eq!(
        result.infrastructure_error_code.as_deref(),
        Some("WORKSPACE_STATE_MISMATCH")
    );
    assert!(result
        .infrastructure_error
        .as_deref()
        .is_some_and(|message| message.contains("WorkspaceStateMismatch")));
    assert!(!workspace.join("effect-marker").exists());
}

#[test]
fn runner_projects_private_build_target_through_stable_inherited_fd() {
    let sandbox = Sandbox::new("runner-stable-build-target");
    let workspace = sandbox.root.join("workspace-stable-build-target");
    let backing = sandbox.root.join("private-target-backing");
    let task_dir = sandbox.root.join("task-stable-build-target");
    fs::create_dir_all(&workspace).unwrap();
    fs::create_dir_all(&backing).unwrap();
    fs::create_dir_all(&task_dir).unwrap();
    fs::write(
        workspace.join("probe.py"),
        "import os\nfrom pathlib import Path\nroot=Path(os.environ['CARGO_TARGET_DIR'])\n(root/'probe.txt').write_text('PRIVATE')\nprint(os.environ['CARGO_TARGET_DIR'])\nprint((root/'probe.txt').read_text())\n",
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
        task_id: "task-stable-build-target".to_string(),
        workspace_id: "workspace-stable-build-target".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: Some(backing.to_string_lossy().into_owned()),
        input_presentation_root: None,
        input_commitments: Vec::new(),
        host_dependencies: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec!["probe.py".to_string()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::from([(
            "CARGO_TARGET_DIR".to_string(),
            "/proc/self/fd/198".to_string(),
        )]),
        steps: Vec::new(),
        timeout_ms: 2_000,
        stdout_limit_bytes: 1_024,
        stderr_limit_bytes: 1_024,
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    run_job_runner(&task_dir).unwrap();

    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Completed);
    assert_eq!(
        fs::read_to_string(backing.join("probe.txt")).unwrap(),
        "PRIVATE"
    );
    assert_eq!(
        fs::read_to_string(task_dir.join("stdout.log")).unwrap(),
        "/proc/self/fd/198\nPRIVATE\n"
    );
}

#[test]
fn runner_rejects_host_dependency_drift_before_spawning_target() {
    let sandbox = Sandbox::new("runner-host-dependency-drift");
    let workspace = sandbox.root.join("workspace-host-dependency-drift");
    fs::create_dir_all(&workspace).unwrap();
    fs::write(
        workspace.join("effect.py"),
        "from pathlib import Path\nPath('effect-marker').write_text('spawned')\n",
    )
    .unwrap();
    let dependency = sandbox.root.join("host-dependency.so");
    fs::write(&dependency, b"CHANGED").unwrap();
    let task_dir = sandbox.root.join("task-host-dependency-drift");
    fs::create_dir_all(&task_dir).unwrap();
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
        task_id: "task-host-dependency-drift".to_string(),
        workspace_id: "workspace-host-dependency-drift".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        host_dependencies: vec![RunnerHostDependencyCommitment {
            path: dependency.to_string_lossy().into_owned(),
            digest: sha256_bytes(b"ORIGINAL"),
        }],
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec!["effect.py".to_string()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 2_000,
        stdout_limit_bytes: 1_024,
        stderr_limit_bytes: 1_024,
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    run_job_runner(&task_dir).unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert!(result.exit_code.is_none());
    assert_eq!(
        result.infrastructure_error_code.as_deref(),
        Some("INPUT_STATE_MISMATCH")
    );
    assert!(result
        .infrastructure_error
        .as_deref()
        .is_some_and(|message| message.contains("Host Dependency")));
    assert!(!workspace.join("effect-marker").exists());
}

#[test]
fn runner_fails_when_host_dependency_drifts_after_target_start() {
    let sandbox = Sandbox::new("runner-host-dependency-runtime-drift");
    let workspace = sandbox.root.join("workspace-host-dependency-runtime-drift");
    fs::create_dir_all(&workspace).unwrap();
    let dependency = sandbox.root.join("runtime-dependency.txt");
    fs::write(&dependency, b"RUNTIME_V1\n").unwrap();
    let gate = sandbox.root.join("runtime-gate");
    let script = workspace.join("delayed-read.py");
    fs::write(
        &script,
        format!(
            "import pathlib,time\nprint('READY', flush=True)\ngate=pathlib.Path({gate:?})\nfor _ in range(500):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint(pathlib.Path({dependency:?}).read_text().strip(), flush=True)\n",
            gate = gate.to_string_lossy(),
            dependency = dependency.to_string_lossy(),
        ),
    )
    .unwrap();
    let task_dir = sandbox.root.join("task-host-dependency-runtime-drift");
    fs::create_dir_all(&task_dir).unwrap();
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
        task_id: "task-host-dependency-runtime-drift".to_string(),
        workspace_id: "workspace-host-dependency-runtime-drift".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        host_dependencies: vec![RunnerHostDependencyCommitment {
            path: dependency.to_string_lossy().into_owned(),
            digest: sha256_file(&dependency).unwrap(),
        }],
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec![script.to_string_lossy().into_owned()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 5_000,
        stdout_limit_bytes: 4_096,
        stderr_limit_bytes: 4_096,
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    let runner_task_dir = task_dir.clone();
    let runner = thread::spawn(move || run_job_runner(&runner_task_dir));
    let stdout = task_dir.join("stdout.log");
    let mut ready = false;
    for _ in 0..500 {
        if fs::read_to_string(&stdout)
            .ok()
            .is_some_and(|text| text.contains("READY\n"))
        {
            ready = true;
            break;
        }
        thread::sleep(Duration::from_millis(10));
    }
    assert!(
        ready,
        "target never reached the post-validation READY point"
    );
    let replacement = dependency.with_extension("txt.new");
    fs::write(&replacement, b"RUNTIME_V2\n").unwrap();
    fs::rename(&replacement, &dependency).unwrap();
    fs::write(&gate, b"go").unwrap();
    runner.join().unwrap().unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert_eq!(
        result.infrastructure_error_code.as_deref(),
        Some("HOST_DEPENDENCY_RUNTIME_DRIFT")
    );
    assert!(result
        .infrastructure_error
        .as_deref()
        .is_some_and(|message| message.contains("Host Dependency")));
}

#[test]
fn runner_ignores_ancestor_metadata_event_when_host_dependency_identity_is_unchanged() {
    let sandbox = Sandbox::new("runner-host-dependency-ancestor-metadata");
    let workspace = sandbox
        .root
        .join("workspace-host-dependency-ancestor-metadata");
    fs::create_dir_all(&workspace).unwrap();
    let dependency_root = sandbox.root.join("dependency-tree");
    let dependency_lib = dependency_root.join("lib");
    fs::create_dir_all(&dependency_lib).unwrap();
    let dependency = dependency_lib.join("runtime-dependency.txt");
    fs::write(&dependency, b"STABLE\n").unwrap();
    let gate = sandbox.root.join("dependency-gate");
    let script = workspace.join("wait.py");
    fs::write(
        &script,
        format!(
            "import pathlib,time\nprint('READY', flush=True)\ngate=pathlib.Path({gate:?})\nfor _ in range(500):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('DONE', flush=True)\n",
            gate = gate.to_string_lossy(),
        ),
    )
    .unwrap();
    let executable = real_executable("/usr/bin/python3");
    let task_dir = sandbox.root.join("task-host-dependency-ancestor-metadata");
    fs::create_dir_all(&task_dir).unwrap();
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
        task_id: "task-host-dependency-ancestor-metadata".to_string(),
        workspace_id: "workspace-host-dependency-ancestor-metadata".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        host_dependencies: vec![RunnerHostDependencyCommitment {
            path: dependency.to_string_lossy().into_owned(),
            digest: sha256_file(&dependency).unwrap(),
        }],
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec![script.to_string_lossy().into_owned()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 5_000,
        stdout_limit_bytes: 4_096,
        stderr_limit_bytes: 4_096,
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    let runner_task_dir = task_dir.clone();
    let runner = thread::spawn(move || run_job_runner(&runner_task_dir));
    let stdout = task_dir.join("stdout.log");
    let mut ready = false;
    for _ in 0..500 {
        if fs::read_to_string(&stdout)
            .ok()
            .is_some_and(|text| text.contains("READY\n"))
        {
            ready = true;
            break;
        }
        thread::sleep(Duration::from_millis(10));
    }
    assert!(
        ready,
        "target never reached READY before dependency ancestor metadata event"
    );
    let ancestor = fs::File::open(&dependency_root).unwrap();
    ancestor
        .set_times(std::fs::FileTimes::new().set_modified(std::time::SystemTime::now()))
        .unwrap();
    thread::sleep(Duration::from_millis(100));
    fs::write(&gate, b"go").unwrap();
    runner.join().unwrap().unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(
        result.status,
        RunnerTerminalStatus::Completed,
        "ancestor metadata event must not prove Host Dependency drift: code={:?}, error={:?}",
        result.infrastructure_error_code,
        result.infrastructure_error
    );
    assert_eq!(result.infrastructure_error_code, None);
}

#[test]
fn runner_ignores_ancestor_metadata_event_when_executable_identity_is_unchanged() {
    let sandbox = Sandbox::new("runner-script-ancestor-metadata");
    let workspace = sandbox.root.join("workspace-script-ancestor-metadata");
    fs::create_dir_all(&workspace).unwrap();
    let executable_root = sandbox.root.join("executable-tree");
    let executable_bin = executable_root.join("bin");
    fs::create_dir_all(&executable_bin).unwrap();
    let executable = executable_bin.join("agent-script");
    let gate = sandbox.root.join("script-gate");
    fs::write(
        &executable,
        "#!/bin/sh\nprintf 'READY\\n'\nwhile [ ! -f \"$1\" ]; do sleep 0.01; done\nprintf 'DONE\\n'\n",
    )
    .unwrap();
    let mut permissions = fs::metadata(&executable).unwrap().permissions();
    permissions.set_mode(0o755);
    fs::set_permissions(&executable, permissions).unwrap();
    let expected_digest = sha256_file(&executable).unwrap();
    let task_dir = sandbox.root.join("task-script-ancestor-metadata");
    fs::create_dir_all(&task_dir).unwrap();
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
        task_id: "task-script-ancestor-metadata".to_string(),
        workspace_id: "workspace-script-ancestor-metadata".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        host_dependencies: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: expected_digest,
        args: vec![gate.to_string_lossy().into_owned()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 5_000,
        stdout_limit_bytes: 4_096,
        stderr_limit_bytes: 4_096,
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    let runner_task_dir = task_dir.clone();
    let runner = thread::spawn(move || run_job_runner(&runner_task_dir));
    let stdout = task_dir.join("stdout.log");
    let mut ready = false;
    for _ in 0..500 {
        if fs::read_to_string(&stdout)
            .ok()
            .is_some_and(|text| text.contains("READY\n"))
        {
            ready = true;
            break;
        }
        thread::sleep(Duration::from_millis(10));
    }
    assert!(
        ready,
        "target never reached READY before ancestor metadata event"
    );
    let ancestor = fs::File::open(&executable_root).unwrap();
    ancestor
        .set_times(std::fs::FileTimes::new().set_modified(std::time::SystemTime::now()))
        .unwrap();
    thread::sleep(Duration::from_millis(100));
    fs::write(&gate, b"go").unwrap();
    runner.join().unwrap().unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(
        result.status,
        RunnerTerminalStatus::Completed,
        "ancestor metadata event must not prove executable drift: code={:?}, error={:?}",
        result.infrastructure_error_code,
        result.infrastructure_error
    );
    assert_eq!(result.infrastructure_error_code, None);
    let stdout = fs::read_to_string(stdout).unwrap();
    assert!(stdout.contains("READY\n"));
    assert!(stdout.contains("DONE\n"));
}

#[test]
fn runner_fails_when_symlinked_executable_target_is_modified_in_place() {
    let sandbox = Sandbox::new("runner-symlink-target-runtime-modify");
    let workspace = sandbox.root.join("workspace-symlink-target-runtime-modify");
    fs::create_dir_all(&workspace).unwrap();
    let target_root = sandbox.root.join("target-tree");
    let link_root = sandbox.root.join("link-tree");
    fs::create_dir_all(&target_root).unwrap();
    fs::create_dir_all(&link_root).unwrap();
    let target = target_root.join("agent-script-real");
    fs::write(
        &target,
        "#!/bin/sh\nprintf 'READY\\n'\nsleep 5\nprintf 'DONE\\n'\n",
    )
    .unwrap();
    let mut permissions = fs::metadata(&target).unwrap().permissions();
    permissions.set_mode(0o755);
    fs::set_permissions(&target, permissions).unwrap();
    let executable = link_root.join("agent-script");
    std::os::unix::fs::symlink(&target, &executable).unwrap();
    let task_dir = sandbox.root.join("task-symlink-target-runtime-modify");
    fs::create_dir_all(&task_dir).unwrap();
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
        task_id: "task-symlink-target-runtime-modify".to_string(),
        workspace_id: "workspace-symlink-target-runtime-modify".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        host_dependencies: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: Vec::new(),
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 7_000,
        stdout_limit_bytes: 4_096,
        stderr_limit_bytes: 4_096,
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    let runner_task_dir = task_dir.clone();
    let runner = thread::spawn(move || run_job_runner(&runner_task_dir));
    let stdout = task_dir.join("stdout.log");
    let mut ready = false;
    for _ in 0..500 {
        if fs::read_to_string(&stdout)
            .ok()
            .is_some_and(|text| text.contains("READY\n"))
        {
            ready = true;
            break;
        }
        thread::sleep(Duration::from_millis(10));
    }
    assert!(
        ready,
        "symlinked target never reached READY before in-place modify"
    );
    fs::write(&target, "#!/bin/sh\nprintf 'MODIFIED\\n'\n").unwrap();
    runner.join().unwrap().unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert_eq!(
        result.infrastructure_error_code.as_deref(),
        Some("EXECUTABLE_RUNTIME_DRIFT")
    );
}

#[test]
fn runner_preserves_shebang_path_semantics_but_fails_on_runtime_executable_drift() {
    let sandbox = Sandbox::new("runner-script-runtime-drift");
    let workspace = sandbox.root.join("workspace-script-runtime-drift");
    fs::create_dir_all(&workspace).unwrap();
    let gate = sandbox.root.join("script-gate");
    let executable = workspace.join("agent-script");
    fs::write(
        &executable,
        format!(
            "#!/usr/bin/python3\nimport pathlib,time\nprint('FILE='+__file__, flush=True)\ngate=pathlib.Path({gate:?})\nfor _ in range(500):\n    if gate.exists(): break\n    time.sleep(0.01)\nprint('SCRIPT_V1_DONE', flush=True)\n",
            gate = gate.to_string_lossy(),
        ),
    )
    .unwrap();
    let mut permissions = fs::metadata(&executable).unwrap().permissions();
    permissions.set_mode(0o755);
    fs::set_permissions(&executable, permissions).unwrap();
    let expected_digest = sha256_file(&executable).unwrap();
    let task_dir = sandbox.root.join("task-script-runtime-drift");
    fs::create_dir_all(&task_dir).unwrap();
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
        task_id: "task-script-runtime-drift".to_string(),
        workspace_id: "workspace-script-runtime-drift".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: None,
        input_commitments: Vec::new(),
        host_dependencies: Vec::new(),
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: expected_digest,
        args: Vec::new(),
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 5_000,
        stdout_limit_bytes: 4_096,
        stderr_limit_bytes: 4_096,
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    let runner_task_dir = task_dir.clone();
    let runner = thread::spawn(move || run_job_runner(&runner_task_dir));
    let stdout = task_dir.join("stdout.log");
    let expected_file_line = format!("FILE={}\n", executable.display());
    let mut ready = false;
    for _ in 0..500 {
        if fs::read_to_string(&stdout)
            .ok()
            .is_some_and(|text| text.contains(&expected_file_line))
        {
            ready = true;
            break;
        }
        thread::sleep(Duration::from_millis(10));
    }
    assert!(
        ready,
        "shebang target did not preserve its original file path"
    );
    let replacement = executable.with_extension("new");
    fs::write(&replacement, "#!/bin/sh\nprintf 'SCRIPT_V2\\n'\n").unwrap();
    let mut permissions = fs::metadata(&replacement).unwrap().permissions();
    permissions.set_mode(0o755);
    fs::set_permissions(&replacement, permissions).unwrap();
    fs::rename(&replacement, &executable).unwrap();
    fs::write(&gate, b"go").unwrap();
    runner.join().unwrap().unwrap();
    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert_eq!(
        result.infrastructure_error_code.as_deref(),
        Some("EXECUTABLE_RUNTIME_DRIFT")
    );
    assert!(fs::read_to_string(stdout)
        .unwrap()
        .contains(&expected_file_line));
}

#[test]
fn runner_rejects_immutable_input_drift_before_spawning_target() {
    let sandbox = Sandbox::new("runner-input-drift");
    let workspace = sandbox.root.join("workspace-input-drift");
    fs::create_dir_all(&workspace).unwrap();
    fs::write(
        workspace.join("effect.py"),
        "from pathlib import Path\nPath('effect-marker').write_text('spawned')\n",
    )
    .unwrap();
    let input_view = sandbox.root.join("input-view");
    fs::create_dir_all(&input_view).unwrap();
    let presented = input_view.join("presented-input.bin");
    fs::write(&presented, b"BADD").unwrap();

    let task_dir = sandbox.root.join("task-input-drift");
    fs::create_dir_all(&task_dir).unwrap();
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
        task_id: "task-input-drift".to_string(),
        workspace_id: "workspace-input-drift".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: Some(input_view.to_string_lossy().into_owned()),
        input_commitments: vec![RunnerInputCommitment {
            presentation_path: presented.to_string_lossy().into_owned(),
            digest: sha256_bytes(b"GOOD"),
            byte_length: 4,
        }],
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec!["effect.py".to_string()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 2_000,
        stdout_limit_bytes: 1_024,
        stderr_limit_bytes: 1_024,
        host_dependencies: Vec::new(),
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    run_job_runner(&task_dir).unwrap();

    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert!(result.exit_code.is_none());
    assert_eq!(
        result.infrastructure_error_code.as_deref(),
        Some("INPUT_STATE_MISMATCH")
    );
    assert!(result
        .infrastructure_error
        .as_deref()
        .is_some_and(|message| message.contains("digest changed after admission")));
    assert!(!workspace.join("effect-marker").exists());
}

#[test]
fn runner_rejects_undeclared_input_directory_before_spawning_target() {
    let sandbox = Sandbox::new("runner-input-extra-directory");
    let workspace = sandbox.root.join("workspace-input-extra-directory");
    fs::create_dir_all(&workspace).unwrap();
    fs::write(
        workspace.join("effect.py"),
        "from pathlib import Path\nPath('effect-marker').write_text('spawned')\n",
    )
    .unwrap();
    let input_view = sandbox.root.join("input-view-extra-directory");
    fs::create_dir_all(input_view.join("state")).unwrap();
    fs::create_dir_all(input_view.join("undeclared-empty")).unwrap();
    let presented = input_view.join("state/declared.bin");
    fs::write(&presented, b"GOOD").unwrap();

    let task_dir = sandbox.root.join("task-input-extra-directory");
    fs::create_dir_all(&task_dir).unwrap();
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
        task_id: "task-input-extra-directory".to_string(),
        workspace_id: "workspace-input-extra-directory".to_string(),
        workspace_path: workspace.to_string_lossy().into_owned(),
        workspace_source_digest: None,
        build_target_backing: None,
        input_presentation_root: Some(input_view.to_string_lossy().into_owned()),
        input_commitments: vec![RunnerInputCommitment {
            presentation_path: presented.to_string_lossy().into_owned(),
            digest: sha256_bytes(b"GOOD"),
            byte_length: 4,
        }],
        executable: executable.to_string_lossy().into_owned(),
        executable_digest: sha256_file(&executable).unwrap(),
        args: vec!["effect.py".to_string()],
        cwd: workspace.to_string_lossy().into_owned(),
        env: BTreeMap::new(),
        steps: Vec::new(),
        timeout_ms: 2_000,
        stdout_limit_bytes: 1_024,
        stderr_limit_bytes: 1_024,
        host_dependencies: Vec::new(),
    };
    write_json_atomic(&task_dir.join("request.json"), &request).unwrap();
    run_job_runner(&task_dir).unwrap();

    let result: RunnerResult =
        serde_json::from_slice(&fs::read(task_dir.join("result.json")).unwrap()).unwrap();
    assert_eq!(result.status, RunnerTerminalStatus::Failed);
    assert_eq!(
        result.infrastructure_error_code.as_deref(),
        Some("INPUT_STATE_MISMATCH")
    );
    assert!(result
        .infrastructure_error
        .as_deref()
        .is_some_and(|message| message.contains("undeclared-empty")));
    assert!(!workspace.join("effect-marker").exists());
}
