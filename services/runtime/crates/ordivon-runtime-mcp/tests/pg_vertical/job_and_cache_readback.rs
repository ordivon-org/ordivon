/// Genuine native result plus synthetic prior Attempt in disposable PG.
/// Exact-key Job discovery must not attribute a prior result to the current
/// Attempt even if both the Job identity and registration bytes are valid.
#[test]
#[ignore = "disposable PG18 and native Runner"]
fn pg_job_list_exact_key_does_not_substitute_historical_result() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({
            "workspaceId":"ws-r6-list-result","sourceRepo":repo,"sourceRevision":"HEAD"
        }),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let key = "r6-list-current-result";
    let submitted = call(
        &endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":key,"execution":{"workspaceId":"ws-r6-list-result","executable":"/usr/bin/printf","args":["R6_CURRENT_NATIVE"],"cwdRelative":".","timeoutMs":15000},
            "waitMs":15000,"stdoutTailBytes":256
        }),
    );
    assert_ne!(submitted["isError"], true, "{submitted}");
    let job = submitted["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    let deadline = Instant::now() + Duration::from_secs(25);
    let current = loop {
        let o = call(
            &endpoint,
            "job.observe",
            json!({"jobId":job,"waitMs":1000,"stdoutTailBytes":256}),
        );
        assert_ne!(o["isError"], true, "{o}");
        if o["structuredContent"]["executionTerminal"] == true {
            assert_eq!(o["structuredContent"]["executionDisposition"], "succeeded");
            assert_eq!(o["structuredContent"]["stdoutTail"], "R6_CURRENT_NATIVE");
            break o["structuredContent"]["attemptId"]
                .as_str()
                .unwrap()
                .to_owned();
        }
        assert!(Instant::now() < deadline, "{o}");
    };
    let lookup = || {
        let result = call(
            &endpoint,
            "job.list",
            json!({"clientRequestId":key,"limit":2}),
        );
        assert_ne!(result["isError"], true, "{result}");
        let rows = result["structuredContent"]["jobs"].as_array().unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0]["jobId"], job);
        assert_eq!(rows[0]["attemptId"], current);
        rows[0].clone()
    };
    let before = lookup();
    assert_eq!(before["resultAvailable"], true);
    assert_eq!(before["deliveryDisposition"], "committed");
    assert_eq!(before["executionReasonCode"], "PROCESS_EXIT_ZERO");
    let at_max = call(
        &endpoint,
        "job.list",
        json!({"clientRequestId":key,"limit":2,"cursor":{"createdAtMs":i64::MAX as u64,"jobId":"z"}}),
    );
    assert_ne!(at_max["isError"], true, "{at_max}");
    assert_eq!(
        at_max["structuredContent"]["jobs"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    for bad_time in [i64::MAX as u64 + 1, u64::MAX] {
        let bad = call(
            &endpoint,
            "job.list",
            json!({"clientRequestId":key,"limit":2,"cursor":{"createdAtMs":bad_time,"jobId":"z"}}),
        );
        eprintln!("CURSOR_UNREPRESENTABLE {bad_time} => {bad}");
        assert_eq!(
            bad["isError"], true,
            "unrepresentable cursor must not become an empty success: {bad}"
        );
        assert_eq!(
            bad["structuredContent"]["error"]["code"], "INVALID_REQUEST",
            "{bad}"
        );
        assert_eq!(
            bad["structuredContent"]["error"]["field"], "cursor.createdAtMs",
            "{bad}"
        );
    }

    let prior = format!("r6-previous-{}", Uuid::now_v7());
    let prior_bundle = fixture.root.join("store/pg-attempts").join(&prior);
    let row=fixture.db.query_one("SELECT artifact_id,relative_path,byte_length,digest FROM artifacts WHERE job_id=$1 AND attempt_id=$2 AND kind='execution_result'",&[&job,&current]).unwrap();
    let artifact: String = row.get(0);
    let relative: String = row.get(1);
    let len: i64 = row.get(2);
    let digest: String = row.get(3);
    let native_bundle: String = fixture
        .db
        .query_one(
            "SELECT bundle_path FROM attempts WHERE attempt_id=$1",
            &[&current],
        )
        .unwrap()
        .get(0);
    let original = PathBuf::from(native_bundle).join(&relative);
    let historical = prior_bundle.join(&relative);
    assert!(original.starts_with(&fixture.root) && historical.starts_with(&fixture.root));
    fs::create_dir_all(historical.parent().unwrap()).unwrap();
    // Preserve exact native bytes in the synthetic historical bundle. This is
    // a representation falsifier, not evidence of a physical retry.
    fs::copy(&original, &historical).unwrap();
    let mut tx = fixture.db.transaction().unwrap();
    assert_eq!(
        tx.execute(
            "UPDATE attempts SET attempt_number=2 WHERE attempt_id=$1 AND attempt_number=1",
            &[&current]
        )
        .unwrap(),
        1
    );
    tx.execute("INSERT INTO attempts(attempt_id,job_id,attempt_number,state,termination_intent,launch_token_digest,bundle_path,unit_name,created_at_ms,row_version) SELECT $1,job_id,1,'failed','natural',launch_token_digest,$2,$3,created_at_ms,0 FROM attempts WHERE attempt_id=$4",&[&prior,&prior_bundle.to_string_lossy().to_string(),&format!("ordivon-pg-{prior}.service"),&current]).unwrap();
    assert_eq!(
        tx.execute(
            "UPDATE artifacts SET attempt_id=$1 WHERE artifact_id=$2",
            &[&prior, &artifact]
        )
        .unwrap(),
        1
    );
    tx.commit().unwrap();
    let row = fixture
        .db
        .query_one(
            "SELECT attempt_id,byte_length,digest FROM artifacts WHERE artifact_id=$1",
            &[&artifact],
        )
        .unwrap();
    assert_eq!(row.get::<_, String>(0), prior);
    assert_eq!(row.get::<_, i64>(1), len);
    assert_eq!(row.get::<_, String>(2), digest);
    // Exercise exact Attempt attribution and contradictory terminal evidence in
    // this disposable database; no new physical Attempt is asserted.
    let terminal_sequence: i64 = fixture.db.query_one(
        "SELECT event_sequence FROM job_events WHERE job_id=$1 AND attempt_id=$2 AND event_type='JOB_TERMINAL'",
        &[&job, &current],
    ).unwrap().get(0);
    fixture
        .db
        .execute(
            "UPDATE job_events SET attempt_id=$1 WHERE job_id=$2 AND event_sequence=$3",
            &[&prior, &job, &terminal_sequence],
        )
        .unwrap();
    assert!(lookup()["executionReasonCode"].is_null());
    fixture
        .db
        .execute(
            "UPDATE job_events SET attempt_id=$1 WHERE job_id=$2 AND event_sequence=$3",
            &[&current, &job, &terminal_sequence],
        )
        .unwrap();
    let extra_sequence = terminal_sequence + 1;
    fixture.db.execute(
        "INSERT INTO job_events(event_id,job_id,attempt_id,event_sequence,event_type,origin,previous_state,new_state,reason_code,detail_json,detail_digest,observed_at_ms) SELECT $1,job_id,attempt_id,$2,event_type,origin,previous_state,new_state,'CONTRADICTORY_TEST_REASON',detail_json,detail_digest,observed_at_ms FROM job_events WHERE job_id=$3 AND event_sequence=$4",
        &[&format!("reason-conflict-{}", Uuid::now_v7()), &extra_sequence, &job, &terminal_sequence],
    ).unwrap();
    assert!(lookup()["executionReasonCode"].is_null());
    fixture
        .db
        .execute(
            "DELETE FROM job_events WHERE job_id=$1 AND event_sequence=$2",
            &[&job, &extra_sequence],
        )
        .unwrap();
    fixture
        .db
        .execute(
            "UPDATE job_events SET new_state='failed' WHERE job_id=$1 AND event_sequence=$2",
            &[&job, &terminal_sequence],
        )
        .unwrap();
    assert!(lookup()["executionReasonCode"].is_null());
    fixture
        .db
        .execute(
            "UPDATE job_events SET new_state='succeeded' WHERE job_id=$1 AND event_sequence=$2",
            &[&job, &terminal_sequence],
        )
        .unwrap();
    assert_eq!(lookup()["executionReasonCode"], "PROCESS_EXIT_ZERO");
    let historical_only = lookup();
    // Restore the exact native registration before asserting the result.
    fixture
        .db
        .execute(
            "UPDATE artifacts SET attempt_id=$1 WHERE artifact_id=$2",
            &[&current, &artifact],
        )
        .unwrap();
    let restored = lookup();
    assert_eq!(restored["resultAvailable"], true);
    assert_eq!(restored["deliveryDisposition"], "committed");
    eprintln!(
        "EXACT_KEY historical_only resultAvailable={} deliveryDisposition={}",
        historical_only["resultAvailable"], historical_only["deliveryDisposition"]
    );
    assert_eq!(historical_only["artifactCount"], before["artifactCount"]);
    assert_eq!(historical_only["executionTerminal"], true);
    assert_eq!(historical_only["resultAvailable"], false);
    assert_eq!(
        historical_only["deliveryDisposition"],
        "reconciliation_required"
    );
}

/// Real MCP/PG integration for the cache operator's existing source fence.
/// The fixture owns every database row, Git worktree, cache and endpoint.
/// No installed Runtime, native dispatch, or production cache is involved.
#[test]
#[ignore = "requires disposable PG18, native MCP and owner-locked Python psycopg"]
fn pg_buildcache_operator_uses_native_workspace_get_under_admission_fence() {
    let mut fixture = Fixture::new_with_fsync(true);
    assert_eq!(
        fixture
            .db
            .query_one("SHOW fsync", &[])
            .unwrap()
            .get::<_, String>(0),
        "on"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SHOW synchronous_commit", &[])
            .unwrap()
            .get::<_, String>(0),
        "on"
    );
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let workspace_id = "ws-buildcache-native-mcp";
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":workspace_id,"sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let initial = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":workspace_id}),
    );
    assert_ne!(initial["isError"], true, "{initial}");
    let witness = &initial["structuredContent"];
    let head = witness["currentHeadRevision"].as_str().unwrap();
    let digest = witness["sourceStateDigest"].as_str().unwrap();
    assert_eq!(witness["activeJobIds"], json!([]));

    // A real MCP GET must complete while a different database connection
    // holds the existing admission lock. Never release early to make it pass.
    let mut holder = fixture.db.transaction().unwrap();
    holder
        .query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])
        .unwrap();
    let (tx, rx) = std::sync::mpsc::sync_channel(1);
    let target = endpoint.clone();
    let started = Instant::now();
    let reader = thread::spawn(move || {
        let value = call(
            &target,
            "workspace.get",
            json!({"workspaceId":workspace_id}),
        );
        tx.send(value).ok();
    });
    let result = rx.recv_timeout(Duration::from_secs(10));
    let lock_held_ms = started.elapsed().as_millis();
    holder.rollback().unwrap();
    let observed = result.expect("native workspace.get blocked on admission fence");
    reader.join().unwrap();
    assert_ne!(observed["isError"], true, "{observed}");
    assert_eq!(observed["structuredContent"]["sourceStateDigest"], digest);
    assert_eq!(observed["structuredContent"]["currentHeadRevision"], head);
    println!("NATIVE_MCP_GET_UNDER_PG_LOCK_MS={lock_held_ms}");

    // Qualify only old, settled fixture history using the canonical schema.
    let old: i64 = fixture
        .db
        .query_one(
            "SELECT (EXTRACT(EPOCH FROM clock_timestamp())*1000)::bigint - 18000000",
            &[],
        )
        .unwrap()
        .get(0);
    fixture.db.execute(
        "INSERT INTO fresh.jobs(job_id,principal,client_request_id,request_digest,operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,execution_plan_digest,created_at_ms,desired_state,resolution)
         VALUES('cache-j','pg-consumer','cache-r','req','op',$1,'{}','{}','plan',$2,'run','succeeded')",
        &[&workspace_id, &old],
    ).unwrap();
    fixture.db.execute(
        "INSERT INTO fresh.attempts(attempt_id,job_id,attempt_number,state,termination_intent,launch_token_digest,bundle_path,unit_name,created_at_ms,finished_at_ms,result_digest)
         VALUES('cache-a','cache-j',1,'succeeded','natural','launch','fixture','fixture-unit',$1,$1,'result')",
        &[&old],
    ).unwrap();
    fixture.db.execute(
        "INSERT INTO fresh.concurrency_reservations(reservation_id,attempt_id,global_limit,state,acquired_at_ms,state_observed_at_ms,released_at_ms)
         VALUES('cache-res','cache-a',1,'released',$1,$1,$1)",
        &[&old],
    ).unwrap();
    let root = fixture.root.join("store");
    let cache = root.join("cache/build").join(workspace_id);
    let other = root.join("cache/build/other-fixture");
    fs::create_dir_all(&cache).unwrap();
    fs::create_dir_all(&other).unwrap();
    fs::create_dir_all(root.join("lifecycle-receipts")).unwrap();
    fs::write(cache.join("object.o"), b"rebuildable fixture bytes").unwrap();
    fs::write(other.join("object.o"), b"other fixture bytes").unwrap();
    let config = fixture.root.join("cache-fixture.env");
    let bind = endpoint
        .strip_prefix("http://")
        .unwrap()
        .strip_suffix("/mcp")
        .unwrap();
    fs::write(
        &config,
        format!(
            "ORDIVON_PG_STORE_ROOT={}\nORDIVON_PG_SOURCE_SHA256={}\nORDIVON_PG_DSN=host={} user=postgres dbname=postgres\nORDIVON_PG_SCHEMA=fresh\nORDIVON_PG_BIND={}\nORDIVON_PG_TOKEN={}\n",
            root.display(), "a".repeat(64), fixture.root.display(), bind, "p".repeat(32)
        ),
    ).unwrap();
    fs::set_permissions(&config, fs::Permissions::from_mode(0o600)).unwrap();
    // Existing local owner config for the native incremental consumer.
    let runner = std::env::current_exe()
        .unwrap()
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .join("ordivon-runtime-runner");
    let native_config = fixture.root.join("native-cache-fixture.env");
    fs::write(&native_config,format!(
        "ORDIVON_PG_STORE_ROOT={}\nORDIVON_PG_SOURCE_SHA256={}\nORDIVON_PG_DSN=host={} user=runtime_app dbname=postgres\nORDIVON_PG_SCHEMA=fresh\nORDIVON_PG_BIND={}\nORDIVON_PG_TOKEN={}\nORDIVON_PG_PRINCIPAL=pg-consumer\nORDIVON_PG_RUNNER={}\nORDIVON_PG_EXECUTABLE_ROOTS_JSON=[\"/usr/bin\",\"/bin\"]\n",
        root.display(),"a".repeat(64),fixture.root.display(),bind,"p".repeat(32),runner.display()
    )).unwrap();
    fs::set_permissions(&native_config, fs::Permissions::from_mode(0o600)).unwrap();
    fs::set_permissions(
        root.join("lifecycle-receipts"),
        fs::Permissions::from_mode(0o700),
    )
    .unwrap();

    let script = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../scripts/ordivon-runtime-pg-buildcache-evict");
    let run_operator = |expected: &str, apply: bool| {
        let mut command = Command::new("python3");
        command
            .arg("-B")
            .arg(&script)
            .arg("--env-file")
            .arg(&config)
            .arg("--store-root")
            .arg(&root)
            .arg("--workspace-id")
            .arg(workspace_id)
            .arg("--expected-head")
            .arg(head)
            .arg("--expected-source-state-digest")
            .arg(expected);
        if apply {
            command.arg("--apply");
        }
        command
            .output()
            .expect("owner-locked Python and native cache operator")
    };
    let incremental = cache.join("cargo/debug/incremental");
    let session = incremental.join("fixture-123abc/s-123abc-456def-789ghi");
    fs::create_dir_all(&session).unwrap();
    let graph = session.join("dep-graph.bin");
    fs::write(&graph, b"original generation").unwrap();
    let op = Uuid::now_v7().to_string();
    let native_command = |expected: &str, operation: &str| {
        let mut command = Command::new("python3");
        command
            .arg("-B")
            .arg(&script)
            .arg("--env-file")
            .arg(&native_config)
            .arg("--store-root")
            .arg(&root)
            .arg("--workspace-id")
            .arg(workspace_id)
            .arg("--expected-head")
            .arg(head)
            .arg("--expected-source-state-digest")
            .arg(expected)
            .arg("--operation-id")
            .arg(operation)
            .args(["--incremental-only", "--apply"])
            .env(
                "ORDIVON_RUNTIME_PG",
                env!("CARGO_BIN_EXE_ordivon-runtime-pg"),
            );
        command
    };
    // The old settled Job cannot override a real open descriptor.
    let held = fs::File::open(&graph).unwrap();
    let denied = native_command(digest, &op).output().unwrap();
    assert_eq!(denied.status.code(), Some(2));
    assert!(graph.is_file());
    drop(held);
    // Kill the actual native child while it is waiting at the PG admission
    // fence. The same UUID must remain retryable and no filesystem effect
    // may have happened. No test-only production CLI or timing-only witness.
    let mut lock = fixture.db.transaction().unwrap();
    lock.query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])
        .unwrap();
    let mut child = Command::new(env!("CARGO_BIN_EXE_ordivon-runtime-pg"));
    child
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("LANG", "C.UTF-8")
        .env("ORDIVON_PG_STORE_ROOT", &root)
        .env("ORDIVON_PG_SOURCE_SHA256", "a".repeat(64))
        .env(
            "ORDIVON_PG_DSN",
            format!(
                "host={} user=runtime_app dbname=postgres",
                fixture.root.display()
            ),
        )
        .env("ORDIVON_PG_SCHEMA", "fresh")
        .env("ORDIVON_PG_BIND", bind)
        .env("ORDIVON_PG_TOKEN", "p".repeat(32))
        .env("ORDIVON_PG_PRINCIPAL", "pg-consumer")
        .env("ORDIVON_PG_RUNNER", &runner)
        .env("ORDIVON_PG_EXECUTABLE_ROOTS_JSON", r#"["/usr/bin","/bin"]"#)
        .args([
            "--retire-incremental-cache",
            workspace_id,
            head,
            digest,
            &op,
        ])
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    let mut child = child.spawn().unwrap();
    let deadline = Instant::now() + Duration::from_secs(10);
    let blocked = loop {
        let blocked:bool=lock.query_one(
            "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND NOT granted AND classid=0 AND objid=79245017 AND objsubid=1 AND database=(SELECT oid FROM pg_database WHERE datname=current_database()))",
            &[],
        ).unwrap().get(0);
        if blocked || child.try_wait().unwrap().is_some() || Instant::now() >= deadline {
            break blocked;
        }
        thread::sleep(Duration::from_millis(20));
    };
    let _ = child.kill();
    let killed = child.wait().unwrap();
    lock.rollback().unwrap();
    assert!(
        blocked && !killed.success(),
        "native child never reached the actual admission wait"
    );
    assert_eq!(fs::read(&graph).unwrap(), b"original generation");
    println!("NATIVE_CHILD_KILLED_AT_REAL_PG_FENCE");
    let completed = native_command(digest, &op).output().unwrap();
    assert!(
        completed.status.success(),
        "native operator: {}",
        String::from_utf8_lossy(&completed.stderr)
    );
    let native_receipt: Value = serde_json::from_slice(&completed.stdout).unwrap();
    assert_eq!(native_receipt["operationId"], op);
    assert_eq!(native_receipt["effect"], "evicted");
    assert!(!incremental.exists());
    assert!(cache.join("object.o").is_file());
    fs::create_dir_all(&session).unwrap();
    fs::write(&graph, b"new generation").unwrap();
    // No new effect on response-loss replay with the same operation.
    let replay = native_command(digest, &op).output().unwrap();
    assert!(
        replay.status.success(),
        "native replay: {}",
        String::from_utf8_lossy(&replay.stderr)
    );
    assert_eq!(
        serde_json::from_slice::<Value>(&replay.stdout).unwrap(),
        native_receipt
    );
    assert_eq!(fs::read(&graph).unwrap(), b"new generation");
    let journal = PathBuf::from(native_receipt["receipt"].as_str().unwrap());
    assert_eq!(
        fs::read(journal.join("plan.json")).unwrap(),
        fs::read(journal.join("result.json")).unwrap()
    );
    println!("NATIVE_INCREMENTAL_OPERATOR_AND_REPLAY_PASS");
    // Scope is one validated crate. Other crates (even with unknown content)
    // and regenerated generations are not part of this physical effect.
    fs::write(session.join("work-products.bin"), b"compiler products").unwrap();
    let neighbor = incremental.join("neighbor-456def");
    fs::create_dir_all(&neighbor).unwrap();
    fs::write(neighbor.join("unique-report.json"), b"retain sibling").unwrap();
    let scoped = |operation: &str, name: &str, budget: u64| {
        let mut command = native_command(digest, operation);
        command.args(["--crate-name", name, "--budget-bytes", &budget.to_string()]);
        command.output().unwrap()
    };
    let low = Uuid::now_v7().to_string();
    assert_eq!(scoped(&low, "fixture-123abc", 1).status.code(), Some(2));
    assert_eq!(fs::read(&graph).unwrap(), b"new generation");
    let scope_op = Uuid::now_v7().to_string();
    let budget = 2 * 1024 * 1024 * 1024;
    let applied = scoped(&scope_op, "fixture-123abc", budget);
    assert!(
        applied.status.success(),
        "scoped operator: {}",
        String::from_utf8_lossy(&applied.stderr)
    );
    let result: Value = serde_json::from_slice(&applied.stdout).unwrap();
    assert_eq!(result["cacheScope"], "cargo-debug-incremental-crate");
    assert_eq!(result["crateName"], "fixture-123abc");
    assert_eq!(result["budgetBytes"], budget);
    let charged = result["allocatedBytes"].as_u64().unwrap();
    assert!(charged > 0 && charged <= budget);
    assert!(!incremental.join("fixture-123abc").exists());
    assert_eq!(
        fs::read(neighbor.join("unique-report.json")).unwrap(),
        b"retain sibling"
    );
    fs::create_dir_all(&session).unwrap();
    fs::write(&graph, b"next generation").unwrap();
    let replay = scoped(&scope_op, "fixture-123abc", budget);
    assert!(
        replay.status.success(),
        "scoped replay: {}",
        String::from_utf8_lossy(&replay.stderr)
    );
    assert_eq!(
        serde_json::from_slice::<Value>(&replay.stdout).unwrap(),
        result
    );
    assert_eq!(
        scoped(&scope_op, "fixture-123abc", budget - 1)
            .status
            .code(),
        Some(2)
    );
    assert_eq!(
        scoped(&scope_op, "neighbor-456def", budget).status.code(),
        Some(2)
    );
    assert_eq!(fs::read(&graph).unwrap(), b"next generation");
    println!("NATIVE_CRATE_SCOPE_BUDGET_AND_REPLAY_PASS charged={charged}");

    if std::env::var("ORDIVON_RUN_NATIVE_PG_CACHE_TIMER").as_deref() == Ok("1") {
        let name = "timer_fixture-0123456789abc";
        let timer_crate = incremental.join(name);
        let timer_session = timer_crate.join("s-123abc-456def-789ghi");
        fs::create_dir_all(&timer_session).unwrap();
        let timer_graph = timer_session.join("dep-graph.bin");
        fs::write(&timer_graph, b"real timer graph").unwrap();
        fs::write(
            timer_session.join("work-products.bin"),
            b"real timer products",
        )
        .unwrap();
        let helper = script
            .parent()
            .unwrap()
            .join("tests/test_pg_cache_pressure_cycle.py");
        let run_timer = |effect: bool| {
            let output = Command::new("python3")
                .args(["-B", "-c", "import runpy,sys; runpy.run_path(sys.argv[1])['real_private_pending_timer'](*sys.argv[2:-1],sys.argv[-1]=='true')"])
                .arg(&helper)
                .arg(env!("CARGO_BIN_EXE_ordivon-runtime-pg"))
                .arg(&native_config)
                .arg(&root)
                .args([workspace_id, head, digest, name, if effect {"true"} else {"false"}])
                .output().unwrap();
            assert!(
                output.status.success(),
                "private timer: {} {}",
                String::from_utf8_lossy(&output.stdout),
                String::from_utf8_lossy(&output.stderr)
            );
            println!("{}", String::from_utf8_lossy(&output.stdout));
        };
        let held = fs::File::open(&timer_graph).unwrap();
        run_timer(false);
        assert_eq!(fs::read(&timer_graph).unwrap(), b"real timer graph");
        drop(held);
        run_timer(true);
        assert!(!timer_crate.exists());
        assert_eq!(
            fs::read(neighbor.join("unique-report.json")).unwrap(),
            b"retain sibling"
        );
    }

    let wrong = format!("sha256:{}", "f".repeat(64));
    assert_ne!(digest, wrong);
    let refused = run_operator(&wrong, true);
    assert_eq!(refused.status.code(), Some(2));
    assert!(cache.is_dir(), "stale native source must not detach cache");
    let dry = run_operator(digest, false);
    assert!(
        dry.status.success(),
        "{}",
        String::from_utf8_lossy(&dry.stderr)
    );
    let dry_receipt: Value = serde_json::from_slice(&dry.stdout).unwrap();
    assert_eq!(dry_receipt["effect"], "not_requested");
    assert!(cache.is_dir());
    // Measure the actual operator's lock occupancy, not its process total.
    // Sample the independent private PG lock view without acquiring that lock.
    use std::sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    };
    let stop = Arc::new(AtomicBool::new(false));
    let monitor_stop = stop.clone();
    let dsn = format!(
        "host={} user=postgres dbname=postgres",
        fixture.root.display()
    );
    let (ready_tx, ready_rx) = std::sync::mpsc::sync_channel(1);
    let monitor = thread::spawn(move || {
        let mut probe = Client::connect(&dsn, NoTls).unwrap();
        let origin = Instant::now();
        let mut samples = Vec::new();
        loop {
            let begin = origin.elapsed().as_micros();
            let held: bool = probe.query_one(
                "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND granted AND classid=0 AND objid=79245017 AND objsubid=1 AND database=(SELECT oid FROM pg_database WHERE datname=current_database()))",
                &[],
            ).unwrap().get(0);
            samples.push((begin, origin.elapsed().as_micros(), held));
            if samples.len() == 1 {
                assert!(!held, "private lock must be free before operator starts");
                ready_tx.send(()).unwrap();
            }
            if monitor_stop.load(Ordering::Acquire) && !held {
                break;
            }
            thread::sleep(Duration::from_millis(2));
        }
        samples
    });
    ready_rx.recv_timeout(Duration::from_secs(5)).unwrap();
    let effect_started = Instant::now();
    let applied = run_operator(digest, true);
    let effect_total_ms = effect_started.elapsed().as_millis();
    stop.store(true, Ordering::Release);
    let samples = monitor.join().unwrap();
    let first = samples
        .iter()
        .position(|s| s.2)
        .expect("operator PG lock not observed");
    let last = samples.iter().rposition(|s| s.2).unwrap();
    assert!(
        first > 0 && last + 1 < samples.len(),
        "lock episode not bounded"
    );
    assert!(
        samples[first..=last].iter().all(|s| s.2),
        "unexpected separated lock episodes"
    );
    // PostgreSQL's observation instant lies within each query's interval.
    // Report a conservative sample lower/upper bound rather than fake precision.
    let lower = samples[last].0.saturating_sub(samples[first].1);
    let upper = samples[last + 1].1 - samples[first - 1].0;
    println!(
        "NATIVE_CACHE_LOCK_OCCUPANCY_US=[{lower},{upper}] samples={}",
        samples.len()
    );
    assert!(
        applied.status.success(),
        "{}",
        String::from_utf8_lossy(&applied.stderr)
    );
    let receipt: Value = serde_json::from_slice(&applied.stdout).unwrap();
    assert_eq!(receipt["effect"], "evicted");
    assert_eq!(receipt["sourceStateDigest"], digest);
    assert!(!cache.exists());
    assert_eq!(
        fs::read(other.join("object.o")).unwrap(),
        b"other fixture bytes"
    );
    let after = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":workspace_id}),
    );
    assert_ne!(after["isError"], true, "{after}");
    assert_eq!(after["structuredContent"]["sourceStateDigest"], digest);
    assert_eq!(after["structuredContent"]["currentHeadRevision"], head);
    assert_eq!(after["structuredContent"]["activeJobIds"], json!([]));
    println!("NATIVE_CACHE_OPERATOR_APPLY_TOTAL_MS={}", effect_total_ms);
}
