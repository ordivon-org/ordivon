use super::{
    Client, Duration, Fixture, Instant, NoTls, PathBuf, Uuid, Value, call, fs, json, thread,
};

/// Real native PG18+HTTP MCP+Git consumer for the existing bounded
/// Workspace.list projection. Pages must remain stable with >4 physical
/// Workspaces; a broken Git checkout is a local issue, not a lost cursor.
#[test]
#[ignore = "uses a disposable PG18 fixture and 12 real Git worktrees"]
fn pg_workspace_list_many_git_worktrees_preserves_order_and_local_issues() {
    use std::collections::BTreeSet;
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let ids = (0..12)
        .map(|i| format!("ws-r28-page-{i:02}"))
        .collect::<Vec<_>>();
    for id in &ids {
        let opened = call(
            &endpoint,
            "workspace.open",
            json!({"workspaceId":id,"sourceRepo":repo,"sourceRevision":"HEAD"}),
        );
        assert_ne!(opened["isError"], true, "open {id}: {opened}");
    }
    let dirty_id = &ids[4];
    fs::write(
        fixture
            .root
            .join("store/workspaces")
            .join(dirty_id)
            .join("untracked.txt"),
        b"R28_DIRTY_WORKTREE",
    )
    .unwrap();
    let corrupt_id = &ids[8];
    let corrupt_git = fixture
        .root
        .join("store/workspaces")
        .join(corrupt_id)
        .join(".git");
    let original_git = fs::read(&corrupt_git).unwrap();
    fs::write(&corrupt_git, "gitdir: /nonexistent/r28-corrupt-worktree\n").unwrap();

    let start = Instant::now();
    let full = call(&endpoint, "workspace.list", json!({"limit":20}));
    let full_ms = start.elapsed().as_millis();
    assert_ne!(full["isError"], true, "{full}");
    let rows = full["structuredContent"]["workspaces"]
        .as_array()
        .expect("physical Workspace page");
    assert_eq!(
        rows.len(),
        11,
        "corrupt Worktree must remain an issue: {full}"
    );
    assert!(full["structuredContent"]["nextCursor"].is_null(), "{full}");
    let issues = full["structuredContent"]["issues"].as_array().unwrap();
    assert!(
        issues.iter().any(|item| {
            item["workspaceId"] == corrupt_id.as_str() && item["stage"] == "projection"
        }),
        "physical corrupt Worktree was silently hidden: {full}"
    );
    let returned = rows
        .iter()
        .map(|r| r["workspaceId"].as_str().unwrap().to_string())
        .collect::<BTreeSet<_>>();
    assert_eq!(returned.len(), 11);
    for id in &ids {
        assert_eq!(
            returned.contains(id),
            id != corrupt_id,
            "missing or false Workspace {id}"
        );
    }
    assert!(
        rows.iter()
            .find(|r| r["workspaceId"] == dirty_id.as_str())
            .unwrap()["dirty"]
            == true
    );
    for pair in rows.windows(2) {
        let earlier = pair[0]["createdAtMs"].as_u64().unwrap();
        let later = pair[1]["createdAtMs"].as_u64().unwrap();
        assert!(
            earlier > later
                || (earlier == later
                    && pair[0]["workspaceId"].as_str().unwrap()
                        < pair[1]["workspaceId"].as_str().unwrap())
        );
    }

    let mut paged = BTreeSet::new();
    let mut cursor = Value::Null;
    let mut pages = 0;
    let started = Instant::now();
    loop {
        pages += 1;
        assert!(pages <= 7, "physical cursor was stuck on corrupt Workspace");
        let page = call(
            &endpoint,
            "workspace.list",
            json!({"limit":3,"cursor":cursor}),
        );
        assert_ne!(page["isError"], true, "{page}");
        for row in page["structuredContent"]["workspaces"].as_array().unwrap() {
            assert!(
                paged.insert(row["workspaceId"].as_str().unwrap().to_string()),
                "duplicate across stable physical cursors: {page}"
            );
        }
        cursor = page["structuredContent"]["nextCursor"].clone();
        if cursor.is_null() {
            break;
        }
    }
    assert_eq!(paged, returned, "paged and full inventory disagree");
    let paged_ms = started.elapsed().as_millis();
    // Diagnostic only, not a flaky threshold: stable repeated warm reads
    // compare identical real MCP semantics on serial and bounded projections.
    let mut full_samples_ms = Vec::with_capacity(5);
    for _ in 0..5 {
        let t = Instant::now();
        let repeat = call(&endpoint, "workspace.list", json!({"limit":20}));
        assert_ne!(repeat["isError"], true, "{repeat}");
        let seen = repeat["structuredContent"]["workspaces"]
            .as_array()
            .unwrap()
            .iter()
            .map(|r| r["workspaceId"].as_str().unwrap().to_string())
            .collect::<BTreeSet<_>>();
        assert_eq!(seen, returned, "repeated native read changed identity set");
        full_samples_ms.push(t.elapsed().as_millis());
    }
    full_samples_ms.sort_unstable();
    let median_full_ms = full_samples_ms[2];
    fs::write(&corrupt_git, original_git).unwrap();
    eprintln!(
        "R28_PG18_MCP_LIST_12_WORKTREES_P50_MS={median_full_ms} SAMPLES_MS={full_samples_ms:?}"
    );
    eprintln!("R28_PG18_MCP_LIST_12_WORKTREES_PASS full_ms={full_ms} paged_ms={paged_ms} pages={pages} returned={} issues={}",rows.len(),issues.len());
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
