#[test]
#[ignore = "disposable PG18, native MCP and real Runner allocation observation"]
fn native_pg_allocation_observation_matches_exact_committed_attempt() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-allocation-observation","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let submit = |id: &str, script: &str| {
        let result = call(
            &endpoint,
            "workspace.exec",
            json!({"clientRequestId":id,"execution":{"workspaceId":"ws-allocation-observation","executable":"/usr/bin/sh","args":["-c",script],"cwdRelative":".","timeoutMs":60000},"waitMs":0}),
        );
        assert_ne!(result["isError"], true, "{result}");
        result["structuredContent"]["jobId"]
            .as_str()
            .unwrap()
            .to_owned()
    };
    let get = |job: &str| {
        let result = call(&endpoint, "job.get", json!({"jobId":job}));
        assert_ne!(result["isError"], true, "{result}");
        result["structuredContent"].clone()
    };
    let observe = |job: &str| {
        let result = call(
            &endpoint,
            "job.observe",
            json!({"jobId":job,"waitMs":0,"stdoutTailBytes":256}),
        );
        assert_ne!(result["isError"], true, "{result}");
        result["structuredContent"].clone()
    };
    let allocation = |db: &mut Client, attempt: &str| {
        db.query_opt(
            "SELECT acquired_at_ms,released_at_ms FROM job_allocations WHERE attempt_id=$1",
            &[&attempt],
        )
        .unwrap()
        .map(|row| {
            json!({
                "attemptId":attempt,
                "acquiredAtMs":row.get::<_,i64>(0),
                "releasedAtMs":row.get::<_,Option<i64>>(1)
            })
        })
    };
    // Keep the first real Runner alive until the pending observation is read.
    // A fixture-owned file is the existing release mechanism, not a scheduler
    // clock assumption or a production resource reservation.
    let release = fixture.root.join("release-allocation-observation");
    let script = format!(
        "while [ ! -f '{}' ]; do sleep 0.1; done; printf first",
        release.display()
    );
    let first = submit("allocation-observation-first", &script);
    let deadline = Instant::now() + Duration::from_secs(25);
    let first_active = loop {
        let result = get(&first);
        if result["scheduling"]["state"] == "allocated" {
            break result;
        }
        assert!(
            Instant::now() < deadline,
            "allocation not observed: {result}"
        );
        thread::sleep(Duration::from_millis(100));
    };
    let first_attempt = first_active["attempts"][0]["attemptId"]
        .as_str()
        .unwrap()
        .to_owned();
    let expected = allocation(&mut fixture.db, &first_attempt).expect("committed allocation");
    assert!(expected["releasedAtMs"].is_null(), "{expected}");
    assert_eq!(
        first_active["scheduling"]["allocationObservation"],
        expected
    );
    let active_observation = observe(&first);
    assert_eq!(active_observation["attemptId"], first_attempt);
    assert_eq!(
        active_observation["scheduling"]["allocationObservation"],
        expected
    );
    let second = submit("allocation-observation-second", "printf second");
    let pending = get(&second);
    let second_attempt = pending["attempts"][0]["attemptId"]
        .as_str()
        .unwrap()
        .to_owned();
    assert_ne!(first_attempt, second_attempt);
    assert_eq!(pending["scheduling"]["state"], "pending", "{pending}");
    assert!(
        pending["scheduling"].get("allocationObservation").is_none(),
        "{pending}"
    );
    assert!(allocation(&mut fixture.db, &second_attempt).is_none());
    fs::write(&release, b"release").unwrap();
    for (job, attempt, stdout) in [
        (&first, &first_attempt, "first"),
        (&second, &second_attempt, "second"),
    ] {
        let deadline = Instant::now() + Duration::from_secs(35);
        let terminal = loop {
            let result = observe(job);
            if result["executionTerminal"] == true {
                break result;
            }
            assert!(
                Instant::now() < deadline,
                "terminal observation missing: {result}"
            );
            thread::sleep(Duration::from_millis(100));
        };
        assert_eq!(terminal["executionDisposition"], "succeeded", "{terminal}");
        assert_eq!(terminal["stdoutTail"], stdout);
        assert_eq!(terminal["attemptId"], attempt.as_str());
        let expected = allocation(&mut fixture.db, attempt).expect("retained allocation");
        assert!(
            expected["releasedAtMs"].as_i64().unwrap()
                >= expected["acquiredAtMs"].as_i64().unwrap()
        );
        assert_eq!(terminal["scheduling"]["state"], "released");
        assert_eq!(terminal["scheduling"]["allocationObservation"], expected);
        let inspected = get(job);
        assert_eq!(inspected["attempts"][0]["attemptId"], attempt.as_str());
        assert_eq!(inspected["scheduling"]["allocationObservation"], expected);
        let dispatches: i64 = fixture
            .db
            .query_one(
                "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
                &[job],
            )
            .unwrap()
            .get(0);
        assert_eq!(dispatches, 1);
    }
}

#[test]
#[ignore = "real PostgreSQL/systemd resource queue and mount contract"]
fn resource_queue_shared_workspace_restart_and_native_write_leases() {
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let mut endpoint = fixture.endpoint();
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-resource-queue","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let node = call(&endpoint, "runtime.describe", json!({}));
    assert!(node["structuredContent"]["globalExecutionLimit"].is_null());
    let cpu = node["structuredContent"]["scheduling"]["node"]["cpuMillis"]
        .as_u64()
        .unwrap();
    let schedule = |cpu: u64, access: Value| json!({"resources":{"cpuMillis":cpu,"memoryBytes":16777216,"pids":8},"workspaceAccess":access});
    let submit = |endpoint: &str, id: &str, args: Vec<&str>, cpu: u64, access: Value| {
        call(
            endpoint,
            "workspace.exec",
            json!({"clientRequestId":id,"execution":{"workspaceId":"ws-resource-queue","executable":"/usr/bin/sh","args":args,"cwdRelative":".","timeoutMs":120000,"budget":{"scheduling":schedule(cpu,access)}},"waitMs":0,"stdoutTailBytes":0,"stderrTailBytes":0}),
        )
    };
    let wait = |db: &mut Client, jobs: &[String]| {
        let deadline = Instant::now() + Duration::from_secs(20);
        loop {
            let count: i64 = db
                .query_one(
                    "SELECT count(*) FROM jobs WHERE job_id=ANY($1) AND resolution IS NULL",
                    &[&jobs],
                )
                .unwrap()
                .get(0);
            if count == 0 {
                break;
            }
            assert!(Instant::now() < deadline, "queued jobs failed to converge");
            thread::sleep(Duration::from_millis(100));
        }
    };
    // A full CPU request blocks a CPU-consuming peer but not CPU-free waiting work.
    let release_blocker = fixture.root.join("release-blocker");
    let blocker_script = format!(
        "while [ ! -f '{}' ]; do sleep 0.1; done",
        release_blocker.display()
    );
    let blocker = submit(
        &endpoint,
        "resource-blocker",
        vec!["-c", blocker_script.as_str()],
        cpu,
        json!({"readOnly":true}),
    );
    assert_ne!(blocker["isError"], true, "{blocker}");
    let blocked = submit(
        &endpoint,
        "resource-pending",
        vec!["-c", "true"],
        100,
        json!({"readOnly":true}),
    );
    assert_ne!(blocked["isError"], true, "{blocked}");
    assert_eq!(
        blocked["structuredContent"]["scheduling"]["state"], "pending",
        "{blocked}"
    );
    let replay = submit(
        &endpoint,
        "resource-pending",
        vec!["-c", "true"],
        100,
        json!({"readOnly":true}),
    );
    assert_eq!(
        replay["structuredContent"]["jobId"],
        blocked["structuredContent"]["jobId"]
    );
    let queued_cancel = submit(
        &endpoint,
        "resource-pending-cancel",
        vec!["-c", "true"],
        100,
        json!({"readOnly":true}),
    );
    let cancelled = call(
        &endpoint,
        "job.cancel",
        json!({"jobId":queued_cancel["structuredContent"]["jobId"]}),
    );
    assert_eq!(
        cancelled["structuredContent"]["executionDisposition"], "cancelled",
        "{cancelled}"
    );
    let control = fixture.endpoint.as_mut().unwrap();
    assert!(Command::new("kill")
        .args(["-INT", &control.id().to_string()])
        .status()
        .unwrap()
        .success());
    let shutdown_deadline = Instant::now() + Duration::from_secs(5);
    loop {
        if let Some(status) = control.try_wait().unwrap() {
            assert!(status.success(), "unclean scheduler shutdown");
            break;
        }
        assert!(
            Instant::now() < shutdown_deadline,
            "scheduler prevented graceful control shutdown"
        );
        thread::sleep(Duration::from_millis(50));
    }
    endpoint = fixture.endpoint();
    fs::write(&release_blocker, b"release").unwrap();
    wait(
        &mut fixture.db,
        &[
            blocker["structuredContent"]["jobId"]
                .as_str()
                .unwrap()
                .into(),
            blocked["structuredContent"]["jobId"]
                .as_str()
                .unwrap()
                .into(),
        ],
    );
    let release = fixture.root.join("release-readers");
    let shared_wait = format!("while [ ! -f '{}' ]; do sleep 0.1; done", release.display());
    let mut shared = Vec::new();
    for n in 0..6 {
        let result = submit(
            &endpoint,
            &format!("shared-reader-{n}"),
            vec!["-c", shared_wait.as_str()],
            0,
            json!({"readOnly":true}),
        );
        assert_ne!(result["isError"], true, "{result}");
        shared.push(
            result["structuredContent"]["jobId"]
                .as_str()
                .unwrap()
                .to_string(),
        );
    }
    let allocated:i64=fixture.db.query_one("SELECT count(*) FROM job_allocations x JOIN attempts a ON a.attempt_id=x.attempt_id WHERE a.job_id=ANY($1) AND x.state='active'",&[&shared]).unwrap().get(0);
    assert!(
        allocated >= 5,
        "fixed global or per-Workspace count still limits shared work: {allocated}"
    );
    fs::write(&release, b"release").unwrap();
    wait(&mut fixture.db, &shared);
    let changed = call(
        &endpoint,
        "workspace.mutate",
        json!({"workspaceId":"ws-resource-queue","mutations":[{"mode":"WRITE","relativePath":"left/.keep","content":"left"},{"mode":"WRITE","relativePath":"right/.keep","content":"right"}]}),
    );
    assert_ne!(changed["isError"], true, "{changed}");
    let release_writes = fixture.root.join("release-writes");
    let left_script = format!(
        "set -e; echo left > left/out; while [ ! -f '{}' ]; do sleep 0.1; done",
        release_writes.display()
    );
    let right_script = format!(
        "set -e; echo right > right/out; while [ ! -f '{}' ]; do sleep 0.1; done",
        release_writes.display()
    );
    let left = submit(
        &endpoint,
        "scope-left",
        vec!["-c", left_script.as_str()],
        0,
        json!({"readPaths":["left"],"writePaths":["left"]}),
    );
    let right = submit(
        &endpoint,
        "scope-right",
        vec!["-c", right_script.as_str()],
        0,
        json!({"readPaths":["right"],"writePaths":["right"]}),
    );
    assert_ne!(left["isError"], true, "{left}");
    assert_ne!(right["isError"], true, "{right}");
    assert_eq!(
        left["structuredContent"]["scheduling"]["state"], "allocated",
        "{left}"
    );
    assert_eq!(
        right["structuredContent"]["scheduling"]["state"], "allocated",
        "{right}"
    );
    let conflict = submit(
        &endpoint,
        "scope-conflict",
        vec!["-c", "echo serial > left/later"],
        0,
        json!({"readPaths":["left"],"writePaths":["left"]}),
    );
    assert_eq!(
        conflict["structuredContent"]["scheduling"]["state"], "pending",
        "{conflict}"
    );
    let independent_mutation = call(
        &endpoint,
        "workspace.mutate",
        json!({"workspaceId":"ws-resource-queue","mutations":[{"mode":"WRITE","relativePath":"other/independent","content":"independent"}]}),
    );
    assert_ne!(
        independent_mutation["isError"], true,
        "unrelated mutation was blocked by a Workspace count: {independent_mutation}"
    );
    let conflicting_mutation = call(
        &endpoint,
        "workspace.mutate",
        json!({"workspaceId":"ws-resource-queue","mutations":[{"mode":"WRITE","relativePath":"left/blocked","content":"must wait"}]}),
    );
    assert_eq!(
        conflicting_mutation["structuredContent"]["error"]["code"],
        "CONCURRENCY_LIMIT"
    );
    fs::write(&release_writes, b"release").unwrap();
    let ids = [left, right, conflict]
        .iter()
        .map(|v| {
            v["structuredContent"]["jobId"]
                .as_str()
                .unwrap()
                .to_string()
        })
        .collect::<Vec<_>>();
    wait(&mut fixture.db, &ids);
    for job in &ids {
        let state: String = fixture
            .db
            .query_one("SELECT resolution FROM jobs WHERE job_id=$1", &[job])
            .unwrap()
            .get(0);
        if state != "succeeded" {
            let bundle: String = fixture
                .db
                .query_one("SELECT bundle_path FROM attempts WHERE job_id=$1", &[job])
                .unwrap()
                .get(0);
            for name in ["result.json", "stderr.log", "stderr.bin", "stderr"] {
                if let Ok(content) = fs::read_to_string(PathBuf::from(&bundle).join(name)) {
                    eprintln!(
                        "SCOPE_DIAGNOSTIC {job} {name}: {}",
                        &content[..content.len().min(8000)]
                    );
                }
            }
            eprintln!(
                "SCOPE_BUNDLE_FILES {:?}",
                fs::read_dir(&bundle)
                    .unwrap()
                    .map(|v| v.unwrap().file_name())
                    .collect::<Vec<_>>()
            );
        }
        assert_eq!(state, "succeeded", "scoped native write failed for {job}");
    }
    let denied = submit(
        &endpoint,
        "scope-denied",
        vec!["-c", "touch outside-scope"],
        0,
        json!({"readOnly":true}),
    );
    let denied_id = denied["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_string();
    wait(&mut fixture.db, std::slice::from_ref(&denied_id));
    let state: String = fixture
        .db
        .query_one("SELECT resolution FROM jobs WHERE job_id=$1", &[&denied_id])
        .unwrap()
        .get(0);
    assert_eq!(state, "failed", "native read-only boundary was bypassed");
    let listed = call(&endpoint, "job.list", json!({"limit":100}));
    assert_ne!(listed["isError"], true, "{listed}");
}

#[test]
#[ignore = "real PostgreSQL/systemd dominant-share and idle borrowing"]
fn resource_queue_owner_fairness_and_idle_borrowing() {
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-owner-fairness","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let describe = call(&endpoint, "runtime.describe", json!({}));
    let cpu = describe["structuredContent"]["scheduling"]["node"]["cpuMillis"]
        .as_u64()
        .unwrap();
    let release_blocker = fixture.root.join("release-borrower");
    let release_owners = fixture.root.join("release-owners");
    let submit = |id: &str, owner: &str, cpu: u64, marker: &PathBuf| {
        let script = format!("while [ ! -f '{}' ]; do sleep 0.1; done", marker.display());
        let result = call(
            &endpoint,
            "workspace.exec",
            json!({"clientRequestId":id,"execution":{"workspaceId":"ws-owner-fairness","executable":"/usr/bin/sh","args":["-c",script],"cwdRelative":".","timeoutMs":120000,"budget":{"scheduling":{"owner":owner,"resources":{"cpuMillis":cpu,"memoryBytes":16777216,"pids":8},"workspaceAccess":{"readOnly":true}}}},"waitMs":0}),
        );
        assert_ne!(result["isError"], true, "{result}");
        result["structuredContent"]["jobId"]
            .as_str()
            .unwrap()
            .to_string()
    };
    let borrower = submit("idle-borrower", "idle-owner", cpu, &release_blocker);
    let borrowed:bool=fixture.db.query_one("SELECT EXISTS(SELECT 1 FROM job_allocations x JOIN attempts a ON a.attempt_id=x.attempt_id WHERE a.job_id=$1 AND x.state='active')",&[&borrower]).unwrap().get(0);
    assert!(borrowed, "idle capacity was artificially capped per owner");
    let a1 = submit("owner-a-first", "owner-a", cpu / 2, &release_owners);
    let a2 = submit("owner-a-second", "owner-a", cpu / 2, &release_owners);
    let b1 = submit("owner-b-first", "owner-b", cpu / 2, &release_owners);
    fs::write(&release_blocker, b"release").unwrap();
    let deadline = Instant::now() + Duration::from_secs(20);
    loop {
        let owners=fixture.db.query("SELECT x.owner FROM job_allocations x JOIN attempts a ON a.attempt_id=x.attempt_id WHERE a.job_id=ANY($1) AND x.state='active' ORDER BY x.owner",&[&vec![a1.clone(),a2.clone(),b1.clone()]]).unwrap().iter().map(|r|r.get::<_,String>(0)).collect::<Vec<_>>();
        if owners == vec!["owner-a".to_string(), "owner-b".to_string()] {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "dominant-share scheduling did not share released capacity: {owners:?}"
        );
        thread::sleep(Duration::from_millis(100));
    }
    let second_a_allocated:bool=fixture.db.query_one("SELECT EXISTS(SELECT 1 FROM job_allocations x JOIN attempts a ON a.attempt_id=x.attempt_id WHERE a.job_id=$1 AND x.state='active')",&[&a2]).unwrap().get(0);
    assert!(
        !second_a_allocated,
        "FIFO owner monopolized shared capacity"
    );
    fs::write(&release_owners, b"release").unwrap();
    let deadline = Instant::now() + Duration::from_secs(20);
    loop {
        let pending: i64 = fixture
            .db
            .query_one("SELECT count(*) FROM jobs WHERE resolution IS NULL", &[])
            .unwrap()
            .get(0);
        if pending == 0 {
            break;
        }
        assert!(Instant::now() < deadline, "fair-share jobs did not finish");
        thread::sleep(Duration::from_millis(100));
    }
}

#[test]
#[ignore = "disposable PG18 plus actual native MCP, systemd Runner and Artifacts"]
fn b_r3_native_poisoned_candidates_cannot_block_healthy_job() {
    let mut f = Fixture::new();
    f.host_visible_test_runner = true;
    let repo = f.repo();
    let endpoint = f.endpoint();
    let ws = format!("ws-b-r3-{}", Uuid::now_v7().simple());
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":ws,"sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");

    let seed = call(
        &endpoint,
        "workspace.exec",
        json!({
      "clientRequestId":format!("b-r3-seed-{}",Uuid::now_v7()),
      "execution":{"workspaceId":ws,"executable":"/usr/bin/printf","args":["B_R3_SEED"],
                   "cwdRelative":".","timeoutMs":15000},"waitMs":0}),
    );
    assert_ne!(seed["isError"], true, "{seed}");
    let seed_id = seed["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_string();
    let seed_deadline = Instant::now() + Duration::from_secs(20);
    loop {
        let seen = call(
            &endpoint,
            "job.observe",
            json!({"jobId":seed_id,"waitMs":2000}),
        );
        assert_ne!(seen["isError"], true, "{seen}");
        if seen["structuredContent"]["executionTerminal"] == true {
            break;
        }
        assert!(
            Instant::now() < seed_deadline,
            "seed did not finish: {seen}"
        );
    }

    let seed_row=f.db.query_one("SELECT workspace_id,workspace_snapshot_json,execution_plan_json,execution_plan_digest,operation_digest FROM jobs WHERE job_id=$1",&[&seed_id]).unwrap();
    let workspace: String = seed_row.get(0);
    let original_snapshot: String = seed_row.get(1);
    let valid_plan: String = seed_row.get(2);
    let plan_digest: String = seed_row.get(3);
    let op_digest: String = seed_row.get(4);
    let mut provider_json: Value = serde_json::from_str(&original_snapshot).unwrap();
    assert!(
        provider_json["executionProvider"]["executableDigest"].is_string(),
        "{provider_json}"
    );
    provider_json["executionProvider"]["executableDigest"] =
        json!(format!("sha256:{}", "0".repeat(64)));
    let broken_provider = provider_json.to_string();
    let bad_plan = "{not-valid-json";
    let corrupt_id = format!("job-{}", Uuid::now_v7());
    let provider_id = format!("job-{}", Uuid::now_v7());
    let corrupt_attempt = format!("attempt-{}", Uuid::now_v7());
    let provider_attempt = format!("attempt-{}", Uuid::now_v7());
    let now_ms = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis() as i64;
    // Stage both malformed accepted states atomically before background scheduler sees them.
    let mut tx = f.db.transaction().unwrap();
    for (i, (job, attempt, plan, snapshot)) in [
        (&corrupt_id, &corrupt_attempt, bad_plan, &original_snapshot),
        (
            &provider_id,
            &provider_attempt,
            valid_plan.as_str(),
            &broken_provider,
        ),
    ]
    .into_iter()
    .enumerate()
    {
        let req = format!("b-r3-injected-{}-{}", i, Uuid::now_v7());
        let digest = format!("sha256:{}", "a".repeat(64));
        tx.execute("INSERT INTO jobs(job_id,principal,client_request_id,request_digest,operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,execution_plan_digest,created_at_ms,desired_state,resolution,current_attempt_id,row_version)
        VALUES($1,'pg-consumer',$2,$3,$4,$5,$6,$7,$8,$9,'run',NULL,$10,0)",
        &[job,&req,&digest,&op_digest,&workspace,snapshot,&plan,&plan_digest,&(now_ms+i as i64),attempt]).unwrap();
        tx.execute("INSERT INTO attempts(attempt_id,job_id,attempt_number,state,termination_intent,launch_token_digest,bundle_path,unit_name,created_at_ms,row_version)
        VALUES($1,$2,1,'accepted','natural',$3,$4,$5,$6,0)",
        &[attempt,job,&digest,&f.root.join("store/pg-attempts").join(attempt).to_string_lossy().to_string(),
          &format!("ordivon-pg-{attempt}.service"),&(now_ms+i as i64)]).unwrap();
        tx.execute("INSERT INTO concurrency_reservations(reservation_id,attempt_id,global_limit,state,acquired_at_ms,state_observed_at_ms)
        VALUES($1,$2,0,'active',$3,$3)",&[&format!("reservation-{}",Uuid::now_v7()),attempt,&now_ms]).unwrap();
    }
    tx.commit().unwrap();
    let good = call(
        &endpoint,
        "workspace.exec",
        json!({
      "clientRequestId":format!("b-r3-good-{}",Uuid::now_v7()),
      "execution":{"workspaceId":ws,"executable":"/usr/bin/printf","args":["B_R3_HEALTHY_NATIVE"],
                   "cwdRelative":".","timeoutMs":15000},"waitMs":0}),
    );
    assert_ne!(good["isError"], true, "{good}");
    let good_id = good["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_string();
    let deadline = Instant::now() + Duration::from_secs(25);
    let finished = loop {
        let seen = call(
            &endpoint,
            "job.observe",
            json!({"jobId":good_id,"waitMs":2000,"stdoutTailBytes":1024}),
        );
        assert_ne!(seen["isError"], true, "{seen}");
        if seen["structuredContent"]["executionTerminal"] == true {
            break seen;
        }
        assert!(
            Instant::now() < deadline,
            "healthy Job blocked by poisoned accepted Job: {seen}"
        );
    };
    assert_eq!(
        finished["structuredContent"]["executionDisposition"], "succeeded",
        "{finished}"
    );
    assert!(
        finished["structuredContent"]["stdoutTail"]
            .as_str()
            .unwrap_or("")
            .contains("B_R3_HEALTHY_NATIVE"),
        "{finished}"
    );
    let issued: i64 =
        f.db.query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&good_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(issued, 1, "must issue exactly once");
    let original_attempt_state: String =
        f.db.query_one(
            "SELECT a.state FROM attempts a WHERE a.job_id=$1",
            &[&good_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(original_attempt_state, "succeeded");
    let artifact_id: String =
        f.db.query_one(
            "SELECT artifact_id FROM artifacts WHERE job_id=$1 AND kind='stdout' LIMIT 1",
            &[&good_id],
        )
        .unwrap()
        .get(0);
    let exact = call(
        &endpoint,
        "artifact.read",
        json!({"jobId":good_id,"artifactId":artifact_id,"offset":0,"maxBytes":512}),
    );
    assert_ne!(exact["isError"], true, "{exact}");
    let data = exact["structuredContent"].to_string();
    assert!(data.contains("B_R3_HEALTHY_NATIVE"), "{exact}");
    // An already diagnosed attempt must not write an event on each 1s tick.
    let issue_deadline = Instant::now() + Duration::from_secs(12);
    loop {
        let n: i64 =
            f.db.query_one(
                "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='SCHEDULER_ISSUE'",
                &[&provider_id],
            )
            .unwrap()
            .get(0);
        if n > 0 {
            break;
        }
        assert!(
            Instant::now() < issue_deadline,
            "provider mismatch did not yield durable issue"
        );
        thread::sleep(Duration::from_millis(100));
    }
    thread::sleep(Duration::from_millis(2200));
    for (job, expected) in [
        (&corrupt_id, "SCHEDULER_CANDIDATE_INVALID"),
        (&provider_id, "SCHEDULER_RECONCILIATION_BLOCKED"),
    ] {
        let row=f.db.query_one("SELECT count(*),min(reason_code) FROM job_events WHERE job_id=$1 AND event_type='SCHEDULER_ISSUE'",&[job]).unwrap();
        assert_eq!(
            row.get::<_, i64>(0),
            1,
            "diagnostic must be bounded per Attempt"
        );
        assert_eq!(row.get::<_, String>(1), expected);
    }
    let provider_read = call(
        &endpoint,
        "job.get",
        json!({"jobId":provider_id,"eventLimit":20}),
    );
    assert_ne!(provider_read["isError"], true, "{provider_read}");
    assert_eq!(
        provider_read["structuredContent"]["scheduling"]["pendingReason"],
        Value::Null
    );
    let observed = &provider_read["structuredContent"]["scheduling"]["schedulerIssueObservation"];
    let event = f.db.query_one(
        "SELECT attempt_id,event_id,event_sequence,reason_code,observed_at_ms FROM job_events WHERE job_id=$1 AND event_type='SCHEDULER_ISSUE' ORDER BY event_sequence DESC LIMIT 1",
        &[&provider_id],
    ).unwrap();
    assert_eq!(
        observed,
        &json!({
            "attemptId": event.get::<_, String>(0),
            "eventId": event.get::<_, String>(1),
            "eventSequence": event.get::<_, i64>(2),
            "reasonCode": event.get::<_, String>(3),
            "observedAtMs": event.get::<_, i64>(4),
        }),
        "scheduler evidence must retain exact native event identity"
    );
    assert!(
        provider_read
            .to_string()
            .contains("SCHEDULER_RECONCILIATION_BLOCKED"),
        "{provider_read}"
    );
    // The current closed public Scheduling schema requires a frozen
    // ResourceScheduling request. A corrupt plan cannot be materialized
    // without inventing data: tell the Agent that its Job record is invalid,
    // not that the healthy PostgreSQL server is unavailable. A future
    // typed UNKNOWN readback should replace this temporary negative gate.
    let bad_read = call(
        &endpoint,
        "job.get",
        json!({"jobId":corrupt_id,"eventLimit":20}),
    );
    assert_eq!(bad_read["isError"], true, "{bad_read}");
    assert_eq!(
        bad_read["structuredContent"]["error"]["code"], "INVALID_REQUEST",
        "{bad_read}"
    );
    assert_eq!(
        bad_read["structuredContent"]["error"]["field"], "executionPlan",
        "{bad_read}"
    );
    // A's typed partial JobList contract and B's per-candidate isolation must
    // compose at a real PG18 MCP consumer, not merely pass schema tests.
    let native_list = call(&endpoint, "job.list", json!({"limit":100}));
    assert_ne!(
        native_list["isError"], true,
        "PG list must not fail globally on one corrupt Plan: {native_list}"
    );
    let listed_jobs = native_list["structuredContent"]["jobs"]
        .as_array()
        .expect("PG job.list must preserve original jobs");
    let corrupt_listed = listed_jobs
        .iter()
        .find(|entry| entry["jobId"].as_str() == Some(corrupt_id.as_str()))
        .expect("PG job.list must retain corrupt Plan's Job identity");
    assert_eq!(corrupt_listed["executableName"], Value::Null);
    assert_eq!(corrupt_listed["cwdRelative"], Value::Null);
    assert_eq!(corrupt_listed["operationDigest"], op_digest);
    let healthy_listed = listed_jobs
        .iter()
        .find(|entry| entry["jobId"].as_str() == Some(good_id.as_str()))
        .expect("healthy Job must remain discoverable");
    assert_eq!(healthy_listed["executionDisposition"], "succeeded");
    // R31 falsifier: this already-created PG18 accepted Job has no issued
    // Runner/OS Unit. Its immutable Plan is malformed (verified above), but
    // the PostgreSQL STOP_REQUESTED CAS and trusted current Attempt identity
    // must still finish local cancellation and release native reservations.
    // Unlike the issued-running R30 case, no OS stop is permitted here.
    let cancel_bad = call(&endpoint, "job.cancel", json!({"jobId":corrupt_id}));
    let bad_after =
        f.db.query_one(
            "SELECT j.desired_state,j.resolution,j.current_attempt_id,a.state,a.termination_intent
         FROM jobs j JOIN attempts a ON a.job_id=j.job_id WHERE j.job_id=$1",
            &[&corrupt_id],
        )
        .unwrap();
    assert_eq!(bad_after.get::<_, String>(0), "cancelled", "{cancel_bad}");
    assert_eq!(bad_after.get::<_,Option<String>>(1), Some("cancelled".into()),
        "the already-committed pre-dispatch cancel must not stay held behind broken Plan: {cancel_bad}");
    assert_eq!(
        bad_after.get::<_, Option<String>>(2),
        None,
        "resolved current Attempt pointer must be atomically cleared: {cancel_bad}"
    );
    assert_eq!(bad_after.get::<_, String>(3), "cancelled", "{cancel_bad}");
    assert_eq!(
        bad_after.get::<_, String>(4),
        "stop_requested",
        "{cancel_bad}"
    );
    let os_dispatches: i64 =
        f.db.query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&corrupt_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        os_dispatches, 0,
        "cannot invent a native launch for a never-issued Attempt"
    );
    let remaining: i64 =
        f.db.query_one(
            "SELECT count(*) FROM concurrency_reservations r JOIN attempts a
         ON a.attempt_id=r.attempt_id
         WHERE a.job_id=$1 AND r.state='active'",
            &[&corrupt_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        remaining, 0,
        "cancelled pre-dispatch Job must release PG capacity"
    );
    let proof: i64 =
        f.db.query_one(
            "SELECT count(*) FROM artifacts WHERE job_id=$1 AND kind='admission_cancel_evidence'",
            &[&corrupt_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        proof, 1,
        "must retain original PG cancellation proof without dispatch"
    );
    // Agent-facing original PG Tool consumers must observe the completed
    // cancellation without reconstructing untrustworthy Plan properties.
    let after_list = call(&endpoint, "job.list", json!({"limit":100}));
    assert_ne!(after_list["isError"], true, "{after_list}");
    let cancelled = after_list["structuredContent"]["jobs"]
        .as_array()
        .unwrap()
        .iter()
        .find(|x| x["jobId"].as_str() == Some(corrupt_id.as_str()))
        .unwrap();
    assert_eq!(
        cancelled["executionDisposition"], "cancelled",
        "{after_list}"
    );
    assert_eq!(cancelled["executionTerminal"], true, "{after_list}");
    assert_eq!(cancelled["executableName"], Value::Null);
    assert_eq!(cancelled["cwdRelative"], Value::Null);
    // A real MCP Artifact consumer validates the deterministically committed
    // original cancellation bytes, not only the PG row existence.
    let proof_id:String=f.db.query_one(
        "SELECT artifact_id FROM artifacts WHERE job_id=$1 AND kind='admission_cancel_evidence'",
        &[&corrupt_id]).unwrap().get(0);
    let proof_read = call(
        &endpoint,
        "artifact.read",
        json!({
            "jobId":corrupt_id,"artifactId":proof_id,"offset":0,"maxBytes":4096
        }),
    );
    assert_ne!(proof_read["isError"], true, "{proof_read}");
    assert_eq!(proof_read["structuredContent"]["eof"], true);
    let exact: Value =
        serde_json::from_str(proof_read["structuredContent"]["content"].as_str().unwrap()).unwrap();
    assert_eq!(exact["jobId"], corrupt_id);
    assert_eq!(exact["attemptId"], corrupt_attempt);
    assert_eq!(exact["dispatchIssued"], false);
    assert_eq!(exact["terminalState"], "cancelled");
    eprintln!("R31_NATIVE_PG18_CORRUPT_ACCEPTED_CANCEL_RELEASED original_job={corrupt_id} no_dispatch=true capacity_released=true proof=1 original_agent_joblist=true exact_artifact=true");
    eprintln!("A_B_R27_NATIVE_PG18_JOBLIST_AND_SCHEDULER_COMPOSITION_PASS corrupt={corrupt_id} healthy={good_id}");
    eprintln!("B_R3_PG18_NATIVE_GREEN good={good_id} bad={corrupt_id} provider={provider_id} issue_count=1 stdout=B_R3_HEALTHY_NATIVE");
}

/// Regression for the committed-cancel/physical-OS boundary: an accepted
/// immutable plan's corrupted JSON must not prevent stopping its already
/// issued native systemd Attempt. Test-owned PostgreSQL, Git, and native Unit.
#[test]
#[ignore = "requires disposable PG18, native HTTP MCP, real systemd runner"]
fn b_r3_native_cancel_corrupt_frozen_plan_stops_issued_os_unit() {
    let mut f = Fixture::new();
    f.host_visible_test_runner = true;
    let repo = f.repo();
    let endpoint = f.endpoint();
    let ws = format!("ws-r30-cancel-{}", Uuid::now_v7().simple());
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({
            "workspaceId":ws,"sourceRepo":repo,"sourceRevision":"HEAD"
        }),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let admitted = call(
        &endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":format!("r30-cancel-{}",Uuid::now_v7()),
            "execution":{"workspaceId":ws,"executable":"/usr/bin/sleep",
            "args":["25"],"cwdRelative":".","timeoutMs":35000},
            "waitMs":0
        }),
    );
    assert_ne!(admitted["isError"], true, "{admitted}");
    let job_id = admitted["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    let deadline = Instant::now() + Duration::from_secs(18);
    let unit_name = loop {
        let row =
            f.db.query_opt(
                "SELECT a.state,a.unit_name FROM attempts a JOIN jobs j
             ON j.current_attempt_id=a.attempt_id AND a.job_id=j.job_id
             WHERE j.job_id=$1",
                &[&job_id],
            )
            .unwrap();
        if let Some(row) = row {
            let state: String = row.get(0);
            let unit: String = row.get(1);
            if state == "running" {
                let output = Command::new("/usr/bin/systemctl")
                    .args(["show", &unit, "-p", "ActiveState", "-p", "MainPID"])
                    .output()
                    .unwrap();
                let status = String::from_utf8_lossy(&output.stdout);
                if status.contains("ActiveState=active") && !status.contains("MainPID=0") {
                    break unit;
                }
            }
        }
        assert!(
            Instant::now() < deadline,
            "native Job never reached an active OS Unit"
        );
        thread::sleep(Duration::from_millis(100));
    };
    let mutated =
        f.db.execute(
            "UPDATE jobs SET execution_plan_json=$2 WHERE job_id=$1 AND resolution IS NULL",
            &[&job_id, &"{r30-poisoned-frozen-plan"],
        )
        .unwrap();
    assert_eq!(mutated, 1, "must poison only self-owned running Job");
    let cancel = call(&endpoint, "job.cancel", json!({"jobId":job_id}));
    let desired: String =
        f.db.query_one("SELECT desired_state FROM jobs WHERE job_id=$1", &[&job_id])
            .unwrap()
            .get(0);
    assert_eq!(desired, "cancelled", "cancel intent must persist: {cancel}");
    assert_eq!(
        cancel["structuredContent"]["error"]["commitState"], "committed",
        "post-commit bad Plan must retain committed identity: {cancel}"
    );
    assert_eq!(
        cancel["structuredContent"]["error"]["operationId"], job_id,
        "agent may only reconcile the SAME Job: {cancel}"
    );
    let mut drained = false;
    let stop_deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < stop_deadline {
        let output = Command::new("/usr/bin/systemctl")
            .args(["show", &unit_name, "-p", "ActiveState", "-p", "MainPID"])
            .output()
            .unwrap();
        let status = String::from_utf8_lossy(&output.stdout);
        if (status.contains("ActiveState=inactive") || status.contains("ActiveState=failed"))
            && status.contains("MainPID=0")
        {
            drained = true;
            break;
        }
        thread::sleep(Duration::from_millis(100));
    }
    // Preserve native physical cleanup even on expected RED. This test is
    // only allowed to stop its own Attempt's exact committed Unit identity.
    if !drained {
        let _ = Command::new("/usr/bin/systemctl")
            .args(["stop", &unit_name])
            .status();
    }
    assert!(
        drained,
        "committed cancel did not stop its original active OS Unit after a damaged Plan: {cancel}"
    );
    // Corrupt Plan still cannot be called a semantic success; readback must
    // preserve the Job's identity and explicitly project unknown plan fields.
    let listed = call(&endpoint, "job.list", json!({"limit":100}));
    assert_ne!(listed["isError"], true, "{listed}");
    let rows = listed["structuredContent"]["jobs"].as_array().unwrap();
    let row = rows
        .iter()
        .find(|x| x["jobId"].as_str() == Some(job_id.as_str()))
        .unwrap();
    assert_eq!(row["executableName"], Value::Null);
    assert_eq!(row["cwdRelative"], Value::Null);
    eprintln!("R30_NATIVE_PG18_CORRUPT_PLAN_CANCEL_OS_DRAIN_PASS job={job_id} original_unit={unit_name} denied_false_success={}",cancel["isError"]);
}
