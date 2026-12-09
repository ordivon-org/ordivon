use super::*;

#[test]
fn concurrent_atomic_writers_use_collision_free_temporary_names() {
    use std::sync::Barrier;

    let sandbox = Sandbox::new("atomic-writer-unique-temp");
    let path = sandbox.root.join("shared.json");
    let barrier = Arc::new(Barrier::new(32));
    let mut threads = Vec::new();
    for _ in 0..32 {
        let path = path.clone();
        let barrier = Arc::clone(&barrier);
        threads.push(thread::spawn(move || {
            barrier.wait();
            write_bytes_atomic(&path, b"same-bytes").unwrap();
        }));
    }
    for thread in threads {
        thread.join().unwrap();
    }
    assert_eq!(fs::read(&path).unwrap(), b"same-bytes");
    let leftovers = fs::read_dir(&sandbox.root)
        .unwrap()
        .filter_map(Result::ok)
        .map(|entry| entry.file_name().to_string_lossy().into_owned())
        .filter(|name| name.starts_with(".shared.json.tmp-"))
        .collect::<Vec<_>>();
    assert!(
        leftovers.is_empty(),
        "temporary files leaked: {leftovers:?}"
    );
}

#[test]
fn cgroup_cpu_stat_parser_extracts_required_accounting() {
    let parsed = parse_cgroup_cpu_stat(
        "usage_usec 120\nuser_usec 70\nsystem_usec 50\nnr_periods 4\nnr_throttled 1\nthrottled_usec 9\n",
    )
    .unwrap();
    assert_eq!(parsed.usage_usec, 120);
    assert_eq!(parsed.user_usec, 70);
    assert_eq!(parsed.system_usec, 50);
}

#[test]
fn cgroup_cpu_stat_parser_rejects_missing_or_duplicate_required_counters() {
    assert!(parse_cgroup_cpu_stat("usage_usec 1\nuser_usec 1\n").is_err());
    assert!(
        parse_cgroup_cpu_stat("usage_usec 1\nusage_usec 2\nuser_usec 1\nsystem_usec 0\n").is_err()
    );
}

#[test]
fn cgroup_memory_events_parser_extracts_owner_counters_and_ignores_future_keys() {
    let parsed = parse_cgroup_memory_events(
        "low 1\nhigh 2\nmax 3\noom 4\noom_kill 5\noom_group_kill 6\nfuture_counter 99\n",
    )
    .unwrap();
    assert_eq!(parsed.low, 1);
    assert_eq!(parsed.high, 2);
    assert_eq!(parsed.max, 3);
    assert_eq!(parsed.oom, 4);
    assert_eq!(parsed.oom_kill, 5);
}

#[test]
fn cgroup_io_stat_parser_sums_devices_and_allows_missing_discard_fields() {
    let parsed = parse_cgroup_io_stat(
        "8:0 rbytes=100 wbytes=200 rios=3 wios=4 dbytes=5 dios=6\n259:1 rbytes=7 wbytes=11 rios=13 wios=17\n",
    )
    .unwrap();
    assert_eq!(parsed.read_bytes, 107);
    assert_eq!(parsed.write_bytes, 211);
    assert_eq!(parsed.read_ops, 16);
    assert_eq!(parsed.write_ops, 21);
    assert_eq!(parsed.discard_bytes, 5);
    assert_eq!(parsed.discard_ops, 6);
}

#[test]
fn cgroup_io_stat_parser_rejects_malformed_required_device_counters() {
    assert!(parse_cgroup_io_stat("8:0 rbytes=1 wbytes=nope rios=1 wios=1\n").is_err());
    assert!(parse_cgroup_io_stat("8:0 rbytes=1 wbytes=2 rios=3\n").is_err());
}
#[test]
fn resource_receipt_writer_binds_attempt_identity_and_writes_separate_file() {
    let sandbox = Sandbox::new("resource-receipt-writer");
    let cgroup = sandbox.root.join("cgroup");
    let task_dir = sandbox.root.join("task");
    let workspace = sandbox.root.join("workspace");
    fs::create_dir_all(&cgroup).unwrap();
    fs::create_dir_all(&task_dir).unwrap();
    fs::create_dir_all(&workspace).unwrap();
    fs::write(
        cgroup.join("cpu.stat"),
        "usage_usec 120\nuser_usec 70\nsystem_usec 50\n",
    )
    .unwrap();
    fs::write(cgroup.join("memory.peak"), "1048576\n").unwrap();
    fs::write(cgroup.join("memory.swap.peak"), "4096\n").unwrap();
    fs::write(
        cgroup.join("memory.events.local"),
        "low 0\nhigh 1\nmax 2\noom 3\noom_kill 4\n",
    )
    .unwrap();
    fs::write(
        cgroup.join("io.stat"),
        "8:0 rbytes=10 wbytes=20 rios=1 wios=2\n",
    )
    .unwrap();
    let executable = real_executable("/usr/bin/true");
    let request = RunnerRequest {
        issuer_spawn_fence: None,
        workspace_read_paths: None,
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        job_id: Some("job-resource-receipt".to_string()),
        attempt_id: Some("attempt-resource-receipt".to_string()),
        launch_token: Some("launch-token-resource-receipt".to_string()),
        unit_name: None,
        payload: None,
        inherit_host_environment: true,
        task_id: "attempt-resource-receipt".to_string(),
        workspace_id: "workspace-resource-receipt".to_string(),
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

    write_resource_receipt_from_cgroup_root(&task_dir, &request, &cgroup, 123).unwrap();

    let receipt: RunnerResourceReceipt =
        serde_json::from_slice(&fs::read(task_dir.join(RESOURCE_RECEIPT_FILE)).unwrap()).unwrap();
    assert_eq!(receipt.schema_version, RESOURCE_RECEIPT_SCHEMA_VERSION);
    assert_eq!(receipt.task_id, "attempt-resource-receipt");
    assert_eq!(receipt.job_id, "job-resource-receipt");
    assert_eq!(receipt.attempt_id, "attempt-resource-receipt");
    assert_eq!(
        receipt.launch_token_digest,
        sha256_bytes(b"launch-token-resource-receipt")
    );
    assert_eq!(receipt.observed_unix_ms, 123);
    assert_eq!(receipt.scope, RESOURCE_RECEIPT_SCOPE_ATTEMPT_CGROUP);
    assert_eq!(receipt.provider, RESOURCE_RECEIPT_PROVIDER_LINUX_CGROUP_V2);
    assert_eq!(receipt.cpu.usage_usec, 120);
    assert_eq!(receipt.memory.peak_bytes, 1_048_576);
    assert_eq!(receipt.memory.swap_peak_bytes, Some(4_096));
    assert_eq!(receipt.memory.events.high, 1);
    assert_eq!(receipt.io.read_bytes, 10);
    assert_eq!(receipt.io.write_bytes, 20);
}
