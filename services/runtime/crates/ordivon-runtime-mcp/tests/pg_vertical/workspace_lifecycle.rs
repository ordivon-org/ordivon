/// Cross-owner Harness dispatch fencing carries Runtime-native ForeignReference
/// correlation, not a capability or a new Runtime-owned authority. The PG Job
/// must freeze it in the exact request digest + native Runner plan. Repeating
/// the same request cannot create another Job, while changing the fence
/// generation/digest under the same idempotency key cannot replay the old Job.
/// This is true PostgreSQL + authenticated HTTP MCP + native systemd Runner,
/// not a Python fixture pretending PG accepted metadata.
#[test]
#[ignore = "launches disposable PostgreSQL18, native HTTP MCP and systemd Runner"]
fn native_pg_harness_dispatch_fence_is_frozen_identity_not_authority() {
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let ws = format!("ws-harness-fence-{}", Uuid::now_v7().simple());
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":ws,"sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let key = format!("harness-fence-{}", Uuid::now_v7().simple());
    let fence_id = format!("fence-{}", Uuid::now_v7().simple());
    let refs = json!([
        {
            "namespace":"ordivon.host",
            "type":"harness_run",
            "id":"run-source-verified-1",
            "generation":"1",
            "digest":format!("sha256:{}", "a".repeat(64))
        },
        {
            "namespace":"ordivon.harness",
            "type":"dispatch_fence",
            "id":fence_id,
            "generation":"3",
            "digest":format!("sha256:{}", "b".repeat(64))
        }
    ]);
    let mut request = json!({
        "clientRequestId":key,
        "execution":{
            "workspaceId":ws,
            "executable":"/usr/bin/printf",
            "args":["harness-fence-pg-native"],
            "cwdRelative":".",
            "timeoutMs":15000,
            "foreignReferences":refs
        },
        "waitMs":0
    });
    let first = call(&endpoint, "workspace.exec", request.clone());
    assert_ne!(
        first["isError"], true,
        "PG Runtime must accept validated identity-only Harness refs, not reject all ForeignReferences: {first}"
    );
    let job = first["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    assert!(!job.is_empty());
    let persisted = fixture
        .db
        .query_one(
            "SELECT request_digest,execution_plan_json FROM jobs WHERE job_id=$1",
            &[&job],
        )
        .unwrap();
    let frozen_identity: String = persisted.get(0);
    assert!(
        frozen_identity.starts_with("runtime-request-v2:"),
        "PG must retain the Runtime-owned canonical proposal identity, not a fabricated digest prefix"
    );
    let frozen_plan: serde_json::Value =
        serde_json::from_str(&persisted.get::<_, String>(1)).unwrap();
    assert_eq!(
        frozen_plan["foreignReferences"], request["execution"]["foreignReferences"],
        "cross-owner references must survive durable PG plan without dropping, sorting, or inventing authority"
    );
    let repeat = call(&endpoint, "workspace.exec", request.clone());
    assert_ne!(
        repeat["isError"], true,
        "exact replay must resolve committed PG identity: {repeat}"
    );
    assert_eq!(repeat["structuredContent"]["jobId"], job);
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );

    // The same key with a changed foreign Fence represents a distinct intent,
    // so it cannot quietly borrow or relaunch the original admitted Job.
    request["execution"]["foreignReferences"][1]["generation"] = json!("4");
    let wrong_generation = call(&endpoint, "workspace.exec", request.clone());
    assert_eq!(wrong_generation["isError"], true, "{wrong_generation}");
    assert_eq!(
        wrong_generation["structuredContent"]["error"]["code"], "IDEMPOTENCY_CONFLICT",
        "{wrong_generation}"
    );
    request["execution"]["foreignReferences"][1]["generation"] = json!("3");
    request["execution"]["foreignReferences"][1]["digest"] =
        json!(format!("sha256:{}", "c".repeat(64)));
    let wrong_digest = call(&endpoint, "workspace.exec", request.clone());
    assert_eq!(wrong_digest["isError"], true, "{wrong_digest}");
    assert_eq!(
        wrong_digest["structuredContent"]["error"]["code"], "IDEMPOTENCY_CONFLICT",
        "{wrong_digest}"
    );
    request["execution"]["foreignReferences"][1]["digest"] =
        json!(format!("sha256:{}", "b".repeat(64)));
    let original = request["execution"]["foreignReferences"][1].clone();
    request["clientRequestId"] = json!(format!("harness-invalid-{}", Uuid::now_v7()));
    request["execution"]["foreignReferences"]
        .as_array_mut()
        .unwrap()
        .push(original);
    let duplicate = call(&endpoint, "workspace.exec", request);
    assert_eq!(duplicate["isError"], true, "{duplicate}");
    assert_eq!(
        duplicate["structuredContent"]["error"]["code"], "INVALID_REQUEST",
        "{duplicate}"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );

    let deadline = Instant::now() + Duration::from_secs(70);
    loop {
        let observed = call(
            &endpoint,
            "job.observe",
            json!({"jobId":job,"waitMs":7000,"waitUntil":"terminal",
                "stdoutTailBytes":256,"stderrTailBytes":256}),
        );
        assert_ne!(observed["isError"], true, "{observed}");
        if observed["structuredContent"]["executionTerminal"] == true {
            assert_eq!(
                observed["structuredContent"]["status"], "succeeded",
                "{observed}"
            );
            assert_eq!(
                observed["structuredContent"]["stdoutTail"],
                "harness-fence-pg-native"
            );
            break;
        }
        assert!(
            Instant::now() < deadline,
            "native fenced Job did not converge"
        );
    }
    assert_eq!(
        fixture
            .db
            .query_one(
                "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
                &[&job],
            )
            .unwrap()
            .get::<_, i64>(0),
        1,
        "replay/tamper must not launch a second native effect"
    );
    let retained: String = fixture
        .db
        .query_one(
            "SELECT execution_plan_json FROM jobs WHERE job_id=$1",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&retained).unwrap()["foreignReferences"],
        frozen_plan["foreignReferences"]
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT request_digest FROM jobs WHERE job_id=$1", &[&job])
            .unwrap()
            .get::<_, String>(0),
        frozen_identity
    );
}

/// A real native MCP process can snapshot a Git Workspace before entering PG
/// admission, while another MCP process closes the Workspace in between.
/// The Git wrapper pauses AFTER the last source-state Git ls-files --others
/// finishes, so it does not fake source contents or alter the git operation.
/// Only the exact PG admission linearization guard can prevent an orphaned Job.
#[test]
#[ignore = "launches disposable PostgreSQL18, two native HTTP MCP services and real Git"]
fn fresh_pg_mcp_run_rejects_workspace_closed_after_source_plan_before_admit() {
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let normal_endpoint = fixture.endpoint();
    let id = format!("ws-prelock-{}", Uuid::now_v7().simple());
    let opened = call(
        &normal_endpoint,
        "workspace.open",
        json!({
            "workspaceId":id,
            "sourceRepo":repo,
            "sourceRevision":"HEAD"
        }),
    );
    assert_ne!(opened["isError"], true, "{opened}");

    let shim_dir = fixture.root.join("shim");
    let barrier = fixture.root.join("prelock_barrier");
    fs::create_dir_all(&shim_dir).unwrap();
    fs::create_dir_all(&barrier).unwrap();
    // A second MCP process alone inherits this PATH; the normal MCP and Git
    // close operation continue to use the actual installed git executable.
    let shim = shim_dir.join("git");
    fs::write(
        &shim,
        r#"#!/bin/sh
printf '%s\n' "$*" >> "$ORDIVON_TEST_GIT_BARRIER/invocations"
if [ "$4" = "ls-files" ] && [ "$5" = "--others" ]; then
    /usr/bin/git "$@" > "$ORDIVON_TEST_GIT_BARRIER/real-git-output"
    result=$?
    if [ "$result" -ne 0 ]; then exit "$result"; fi
    : > "$ORDIVON_TEST_GIT_BARRIER/entered"
    n=0
    while [ ! -f "$ORDIVON_TEST_GIT_BARRIER/release" ]; do
      if [ "$n" -gt 300 ]; then exit 73; fi
      n=$((n + 1))
      sleep 0.05
    done
    cat "$ORDIVON_TEST_GIT_BARRIER/real-git-output"
    exit 0
fi
exec /usr/bin/git "$@"
"#,
    )
    .unwrap();
    fs::set_permissions(&shim, fs::Permissions::from_mode(0o755)).unwrap();
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    drop(listener);
    let runner = std::env::current_exe()
        .unwrap()
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .join("ordivon-runtime-runner");
    assert!(runner.is_file(), "native Runner binary required");
    let path = format!("{}:{}", shim_dir.display(), std::env::var("PATH").unwrap());
    let log = fs::File::create(fixture.root.join("barrier-endpoint.log")).unwrap();
    let child = Command::new(env!("CARGO_BIN_EXE_ordivon-runtime-pg"))
        .env(
            "ORDIVON_PG_DSN",
            format!(
                "host={} user=runtime_app dbname=postgres",
                fixture.root.display()
            ),
        )
        .env("ORDIVON_PG_SCHEMA", "fresh")
        .env("ORDIVON_PG_SOURCE_SHA256", "a".repeat(64))
        .env("ORDIVON_PG_STORE_ROOT", fixture.root.join("store"))
        .env("ORDIVON_PG_RUNNER", runner)
        .env("ORDIVON_PG_EXECUTABLE_ROOTS_JSON", r#"["/usr/bin","/bin"]"#)
        .env("ORDIVON_PG_BIND", addr.to_string())
        .env("ORDIVON_PG_TOKEN", "p".repeat(32))
        .env("ORDIVON_PG_PRINCIPAL", "pg-consumer")
        .env("ORDIVON_TEST_GIT_BARRIER", &barrier)
        .env("PATH", path)
        .stdout(Stdio::null())
        .stderr(log)
        .spawn()
        .unwrap();
    struct EndpointGuard(Child);
    impl Drop for EndpointGuard {
        fn drop(&mut self) {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
    let _endpoint_guard = EndpointGuard(child);
    let deadline = Instant::now() + Duration::from_secs(12);
    while std::net::TcpStream::connect(addr).is_err() {
        assert!(
            Instant::now() < deadline,
            "2nd native MCP service failed to start: {}",
            fs::read_to_string(fixture.root.join("barrier-endpoint.log")).unwrap()
        );
        thread::sleep(Duration::from_millis(25));
    }
    let isolated_endpoint = format!("http://{addr}/mcp");
    let request_id = format!("pg-source-prelock-{}", Uuid::now_v7());
    let id_for_job = id.clone();
    let thread = thread::spawn(move || {
        call(
            &isolated_endpoint,
            "workspace.exec",
            json!({
                "clientRequestId":request_id,
                "execution":{
                    "workspaceId":id_for_job,"cwdRelative":".",
                    "executable":"/usr/bin/true","args":[],
                    "timeoutMs":10000
                },
                "waitMs":0
            }),
        )
    });
    let entered = barrier.join("entered");
    let wait_until = Instant::now() + Duration::from_secs(12);
    while !entered.exists() {
        if thread.is_finished() {
            panic!(
                "Job finished before physical source barrier: {}; shim invocations: {}",
                thread.join().unwrap(),
                fs::read_to_string(barrier.join("invocations")).unwrap_or_default()
            );
        }
        assert!(
            Instant::now() < wait_until,
            "Job did not reach Git barrier: {}\nShim invocations: {}",
            fs::read_to_string(fixture.root.join("barrier-endpoint.log")).unwrap(),
            fs::read_to_string(barrier.join("invocations")).unwrap_or_default()
        );
        thread::sleep(Duration::from_millis(25));
    }

    let closed = call(
        &normal_endpoint,
        "workspace.close",
        json!({
            "workspaceId":id,"consumerReleased":true
        }),
    );
    assert_ne!(
        closed["isError"], true,
        "close must be physically permitted before the Job obtains PG admission: {closed}"
    );
    assert_eq!(closed["structuredContent"]["removed"], true, "{closed}");
    // The historical plan's complete Git observations are now returned, and
    // control proceeds to its actual PostgreSQL admission stage.
    fs::write(barrier.join("release"), b"resume").unwrap();
    let result = thread.join().unwrap();
    let count: i64 = fixture
        .db
        .query_one("SELECT count(*) FROM jobs WHERE workspace_id=$1", &[&id])
        .unwrap()
        .get(0);
    assert_eq!(
        count, 0,
        "Job must not be durably admitted for the physically closed Workspace; result={result}"
    );
    assert_eq!(
        result["isError"], true,
        "closed Workspace must fail admission: {result}"
    );
    assert!(
        result.to_string().contains("WORKSPACE_STATE_MISMATCH"),
        "post-lock physical identity mismatch needs exact error, not a successful launch: {result}"
    );
}

/// A source-clean Workspace can have zero active Jobs after a newly
/// completed Job. The original Python lifecycle pre-scan is NOT a durable
/// quiet-period proof. Native close must recheck the last PG Job activity
/// while holding its existing advisory lock and refuse the physical Git
/// removal despite consumerReleased=false.
/// The actual production PostgreSQL Workspace.open must apply both carrier
/// budgets while holding its native PG Workspace-effect lock. Legacy Runtime
/// unit tests cannot prove this separate owner path.
#[test]
#[ignore = "launches an isolated PostgreSQL18 cluster and native Git worktree"]
fn pg_workspace_open_fails_on_either_carrier_before_git_effect() {
    use ordivon_runtime_core::{
        GitWorkspaceCreateRequest, PgRuntime, PgRuntimeConfig, UniversalExecutorConfig,
        WorkspaceHeadroomConfig,
    };

    let fixture = Fixture::new();
    let repo = fixture.repo();
    let path = fixture.root.clone();
    let baseline = PgRuntimeConfig {
        dsn: format!(
            "host={} user=runtime_app dbname=postgres",
            fixture.root.display()
        ),
        schema: "fresh".into(),
        source_sha256: "a".repeat(64),
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        workspace_headroom: Vec::new(),
        executor: UniversalExecutorConfig {
            store_root: fixture.root.join("store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: None,
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 30_000,
            max_output_bytes: 1024 * 1024,
        },
    };
    let threshold = |minimum_free_bytes| WorkspaceHeadroomConfig {
        path: path.clone(),
        minimum_free_bytes,
    };
    for (first_minimum, second_minimum, rejected) in
        [(u64::MAX, 1_u64, "first"), (1_u64, u64::MAX, "second")]
    {
        let runtime = PgRuntime::new(PgRuntimeConfig {
            workspace_headroom: vec![threshold(first_minimum), threshold(second_minimum)],
            ..baseline.clone()
        })
        .unwrap();
        let workspace_id = format!("pg-guard-{}-{}", rejected, Uuid::now_v7().simple());
        let result = runtime.open_workspace(&GitWorkspaceCreateRequest {
            schema_version: 1,
            workspace_id: workspace_id.clone(),
            source_repo: repo.to_string_lossy().into_owned(),
            source_revision: "HEAD".into(),
        });
        let error = result.expect_err("guest or host floor must reject PG open");
        assert_eq!(
            error.code,
            ordivon_runtime_core::RuntimeErrorCode::WorkspaceCapacityExceeded,
            "{rejected} carrier should independently deny PG open: {error}"
        );
        assert!(!fixture
            .root
            .join("store/workspaces")
            .join(&workspace_id)
            .exists());
    }

    let runtime = PgRuntime::new(PgRuntimeConfig {
        workspace_headroom: vec![threshold(1), threshold(1)],
        ..baseline
    })
    .unwrap();
    let admitted = runtime
        .open_workspace(&GitWorkspaceCreateRequest {
            schema_version: 1,
            workspace_id: format!("pg-guard-valid-{}", Uuid::now_v7().simple()),
            source_repo: repo.to_string_lossy().into_owned(),
            source_revision: "HEAD".into(),
        })
        .expect("both carrier floors satisfied must preserve real PG workspace.open");
    assert!(fixture
        .root
        .join("store/workspaces")
        .join(&admitted.workspace_id)
        .is_dir());
}

#[test]
#[ignore = "launches an isolated PostgreSQL18 cluster and native Git worktree"]
fn pg_workspace_close_blocks_recent_completed_job_after_stale_reclaim_scan() {
    use ordivon_runtime_core::{
        GitWorkspaceCreateRequest, PgRuntime, PgRuntimeConfig, UniversalExecutorConfig,
        WorkspaceCloseRequest,
    };

    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let workspace_id = format!("ws-quiet-recheck-{}", Uuid::now_v7().simple());
    let runtime = PgRuntime::new(PgRuntimeConfig {
        dsn: format!(
            "host={} user=runtime_app dbname=postgres",
            fixture.root.display()
        ),
        schema: "fresh".into(),
        source_sha256: "a".repeat(64),
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        workspace_headroom: Vec::new(),
        executor: UniversalExecutorConfig {
            store_root: fixture.root.join("store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: None,
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 30_000,
            max_output_bytes: 1024 * 1024,
        },
    })
    .unwrap();
    runtime
        .open_workspace(&GitWorkspaceCreateRequest {
            schema_version: 1,
            workspace_id: workspace_id.clone(),
            source_repo: repo.to_string_lossy().into_owned(),
            source_revision: "HEAD".into(),
        })
        .unwrap();

    // Give the physical carrier an old creation time: otherwise the
    // universal 4h workspace-creation guard would mask the missing PG
    // last-Job guard, and the test would falsely pass on the wrong reason.
    let now_ms = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis() as i64;
    let record_file = fixture
        .root
        .join("store/workspace-records")
        .join(format!("{workspace_id}.json"));
    let mut record: Value = serde_json::from_slice(&fs::read(&record_file).unwrap()).unwrap();
    assert!(record["createdUnixMs"].is_number());
    record["createdUnixMs"] = json!(now_ms - 7 * 60 * 60 * 1000);
    fs::write(&record_file, serde_json::to_vec(&record).unwrap()).unwrap();

    // A terminally successful Job was admitted after the reclaimer's
    // hypothetical earlier PG scan. There are no active leases left; Git
    // HEAD and source digest remain unchanged. Prior native close would
    // REMOVE this still-consumed Workspace after the old creation grace.
    let job_id = format!("job-{}", Uuid::now_v7());
    let request_id = format!("pg-recent-terminal-{}", Uuid::now_v7());
    fixture
        .db
        .execute(
            "INSERT INTO jobs (
            job_id,principal,client_request_id,request_digest,operation_digest,
            workspace_id,workspace_snapshot_json,execution_plan_json,
            execution_plan_digest,created_at_ms,desired_state,resolution
         ) VALUES ($1,'quiet-consumer',$2,'sha256:request','sha256:effect',
                   $3,'{}','{}','sha256:plan',$4,'run','succeeded')",
            &[&job_id, &request_id, &workspace_id, &now_ms],
        )
        .unwrap();

    // A succeeded Job without its terminal Attempt and released reservation
    // is an unsettled protection root, not proof of completed consumption.
    let unsettled = runtime
        .get_workspace(&ordivon_runtime_core::RuntimeWorkspaceGetRequest {
            schema_version: 1,
            workspace_id: workspace_id.clone(),
        })
        .unwrap();
    assert_eq!(unsettled["activeJobIds"], json!([job_id.clone()]));
    let attempt_id = format!("attempt-{}", Uuid::now_v7());
    let reservation_id = format!("reservation-{}", Uuid::now_v7());
    let unit_name = format!("{attempt_id}.service");
    fixture
        .db
        .execute(
            "INSERT INTO attempts (
                attempt_id,job_id,attempt_number,state,termination_intent,
                launch_token_digest,bundle_path,unit_name,created_at_ms,
                finished_at_ms,result_digest
             ) VALUES ($1,$2,1,'succeeded','natural','sha256:launch',
                       'fixture-bundle',$3,$4,$4,'sha256:result')",
            &[&attempt_id, &job_id, &unit_name, &now_ms],
        )
        .unwrap();
    fixture
        .db
        .execute(
            "INSERT INTO concurrency_reservations (
                reservation_id,attempt_id,global_limit,state,acquired_at_ms,
                state_observed_at_ms,released_at_ms
             ) VALUES ($1,$2,1,'released',$3,$3,$3)",
            &[&reservation_id, &attempt_id, &now_ms],
        )
        .unwrap();

    let visible = runtime
        .get_workspace(&ordivon_runtime_core::RuntimeWorkspaceGetRequest {
            schema_version: 1,
            workspace_id: workspace_id.clone(),
        })
        .unwrap();
    assert_eq!(
        visible["activeJobIds"],
        json!([]),
        "the Job has truly completed, and active-only readback is empty"
    );

    let denied = runtime
        .close_workspace(&WorkspaceCloseRequest {
            schema_version: 1,
            workspace_id: workspace_id.clone(),
            force: false,
            consumer_released: false,
            expected_source_state_digest: None,
        })
        .expect_err(
            "the PG-native lock must reject a recently completed Job even when activeJobIds=[]",
        );
    assert_eq!(
        denied.code.as_str(),
        "WORKSPACE_STATE_MISMATCH",
        "{denied:?}"
    );
    assert_eq!(denied.field.as_deref(), Some("consumerReleased"));
    assert!(
        denied.message.contains("recent PG Job activity"),
        "{denied:?}"
    );
    assert!(
        fixture
            .root
            .join("store/workspaces")
            .join(&workspace_id)
            .is_dir(),
        "source Git Workspace must survive the native PG close refusal"
    );
    assert!(runtime
        .get_workspace(&ordivon_runtime_core::RuntimeWorkspaceGetRequest {
            schema_version: 1,
            workspace_id,
        })
        .is_ok());
}

/// End-to-end native PostgreSQL application regression for the lock/snapshot
/// boundary: a real PgAdmissionStore.admit() transaction is queued AHEAD of
/// Workspace.close() while a third session holds the shared global advisory
/// lock. Once admission commits, close must observe the new accepted Job and
/// preserve the actual Git worktree. Under old SERIALIZABLE Workspace
/// transactions the snapshot was pinned BEFORE acquiring the lock, so close
/// could physically remove a Workspace with a newly accepted active consumer.
#[test]
#[ignore = "launches an isolated native PostgreSQL cluster and real Git worktree"]
fn pg_workspace_close_observes_admission_committed_while_waiting_for_global_lock() {
    use ordivon_runtime_core::{
        pg_admission::{PgAdmissionInput, PgAdmissionOutcome, PgAdmissionStore},
        GitWorkspaceCreateRequest, PgRuntime, PgRuntimeConfig, UniversalExecutorConfig,
        WorkspaceCloseRequest,
    };

    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let workspace_id = format!("ws-r2-lock-{}", Uuid::now_v7().simple());
    let runtime = PgRuntime::new(PgRuntimeConfig {
        dsn: format!(
            "host={} user=runtime_app dbname=postgres",
            fixture.root.display()
        ),
        schema: "fresh".into(),
        source_sha256: "a".repeat(64),
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        workspace_headroom: Vec::new(),
        executor: UniversalExecutorConfig {
            store_root: fixture.root.join("store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: None,
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 30_000,
            max_output_bytes: 1024 * 1024,
        },
    })
    .unwrap();
    runtime
        .open_workspace(&GitWorkspaceCreateRequest {
            schema_version: 1,
            workspace_id: workspace_id.clone(),
            source_repo: repo.to_string_lossy().into_owned(),
            source_revision: "HEAD".into(),
        })
        .unwrap();

    let job_id = format!("job-{}", Uuid::now_v7());
    let attempt_id = format!("attempt-{}", Uuid::now_v7());
    let input = PgAdmissionInput {
        job_id: job_id.clone(),
        attempt_id: attempt_id.clone(),
        reservation_id: format!("reservation-{}", Uuid::now_v7()),
        principal: "pg-consumer".into(),
        client_request_id: format!("ws-r2-lease-race-{}", Uuid::now_v7()),
        request_digest: format!("sha256:{}", "b".repeat(64)),
        operation_digest: format!("sha256:{}", "c".repeat(64)),
        workspace_id: workspace_id.clone(),
        workspace_snapshot_json: "{}".into(),
        execution_plan_json: "{}".into(),
        execution_plan_digest: format!("sha256:{}", "d".repeat(64)),
        launch_token_digest: format!("sha256:{}", "e".repeat(64)),
        bundle_path: fixture
            .root
            .join("store/pg-attempts")
            .join(&attempt_id)
            .to_string_lossy()
            .into_owned(),
        unit_name: format!("ordivon-pg-{attempt_id}.service"),
        global_limit: 4,
        created_at_ms: std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_millis() as i64,
        expected_source_sha256: "a".repeat(64),
    };
    let app_dsn = format!(
        "host={} user=runtime_app dbname=postgres",
        fixture.root.display()
    );
    let mut probe = Client::connect(
        &format!(
            "host={} user=postgres dbname=postgres",
            fixture.root.display()
        ),
        NoTls,
    )
    .unwrap();
    // Fixture::new() qualifies an isolated schema, but a fresh superuser
    // connection begins on public; explicitly scope the lease readback.
    probe.batch_execute("SET search_path TO fresh").unwrap();
    let mut holder = fixture
        .db
        .build_transaction()
        .isolation_level(postgres::IsolationLevel::Serializable)
        .start()
        .unwrap();
    holder
        .query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])
        .unwrap();
    holder
        .query_one(
            "SELECT state FROM _stage_control WHERE id='source' FOR UPDATE",
            &[],
        )
        .unwrap();

    // The two separate codepaths genuinely queue on the SAME global PG lock.
    let (admit_started, admit_rx) = std::sync::mpsc::sync_channel(1);
    let admission = thread::spawn(move || {
        let mut db = PgAdmissionStore::connect(&app_dsn, "fresh").unwrap();
        admit_started.send(()).unwrap();
        db.admit(&input)
    });
    admit_rx.recv_timeout(Duration::from_secs(4)).unwrap();

    let waiters = |probe: &mut Client| -> i64 {
        probe
            .query_one(
                "SELECT count(*) FROM pg_stat_activity \
             WHERE wait_event_type='Lock' AND wait_event='advisory'",
                &[],
            )
            .unwrap()
            .get(0)
    };
    let wait_until = |probe: &mut Client, count: i64| {
        let deadline = Instant::now() + Duration::from_secs(5);
        while waiters(probe) < count {
            assert!(
                Instant::now() < deadline,
                "expected real PG advisory lock wait"
            );
            thread::sleep(Duration::from_millis(20));
        }
    };
    wait_until(&mut probe, 1);

    let runtime_for_close = runtime.clone();
    let id_for_close = workspace_id.clone();
    let (close_started, close_rx) = std::sync::mpsc::sync_channel(1);
    let closer = thread::spawn(move || {
        close_started.send(()).unwrap();
        runtime_for_close.close_workspace(&WorkspaceCloseRequest {
            schema_version: 1,
            workspace_id: id_for_close,
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        })
    });
    close_rx.recv_timeout(Duration::from_secs(4)).unwrap();
    wait_until(&mut probe, 2);
    // Required global order: holder -> genuine admission -> Workspace.close.
    holder.commit().unwrap();
    assert!(
        matches!(
            admission.join().unwrap().unwrap(),
            PgAdmissionOutcome::Created(_)
        ),
        "first waiter must durably commit real PG Job and active reservation"
    );
    let denied = closer.join().unwrap().expect_err(
        "Workspace.close must not physically remove a Workspace whose Job committed while it waited on the advisory lock"
    );
    assert_eq!(
        denied.code.as_str(), "CONCURRENCY_LIMIT",
        "close must see the newly committed Job (rather than a stale SERIALIZABLE snapshot): {denied:?}"
    );
    let count: i64 = probe
        .query_one(
            "SELECT count(*) FROM jobs j JOIN attempts a ON a.job_id=j.job_id \
         JOIN concurrency_reservations r ON r.attempt_id=a.attempt_id \
         WHERE j.job_id=$1 AND j.workspace_id=$2 AND j.resolution IS NULL \
           AND r.state='active'",
            &[&job_id, &workspace_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        count, 1,
        "native admission must actually own an active PG lease"
    );
    let workspace_root = fixture.root.join("store/workspaces").join(&workspace_id);
    assert!(workspace_root.is_dir(), "real Git worktree must remain");
    assert!(
        runtime
            .get_workspace(&ordivon_runtime_core::RuntimeWorkspaceGetRequest {
                schema_version: 1,
                workspace_id,
            })
            .is_ok(),
        "Git Workspace identity and source must survive the rejected close"
    );
}
