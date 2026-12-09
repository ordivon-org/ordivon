use super::{
    Duration, Fixture, Instant, PathBuf, Uuid, Value, call, fs, json,
    original_harness_fixture_command, r16_dedicated_call, thread,
};

// A real native PG MCP scheduler/HTTP consumer, with only original Run source
// simulated as definitively revoked. Admission is seeded into disposable PG,
// so this does not claim real Harness authenticated *admission* or Native ACK.
#[test]
#[ignore = "requires native PG18 / test-only systemd Runner and isolated MCP service"]
fn pg_mcp_scheduler_revoked_harness_job_reuses_existing_cancel() {
    use ordivon_runtime_core::pg_admission::{
        PgAdmissionInput, PgAdmissionOutcome, PgAdmissionStore,
    };
    use sha2::{Digest, Sha256};
    let digest =
        |bytes: &[u8]| -> String { format!("sha256:{}", hex::encode(Sha256::digest(bytes))) };
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let normal_endpoint = fixture.endpoint();
    let workspace_id = format!("r16-owned-{}", Uuid::now_v7().simple());
    let opened = call(
        &normal_endpoint,
        "workspace.open",
        json!({"workspaceId":workspace_id,"sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(
        opened["isError"], true,
        "original native Workspace required: {opened}"
    );
    let normal = call(
        &normal_endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":format!("r16-ordinary-{}",Uuid::now_v7().simple()),
            "execution":{"workspaceId":workspace_id,"executable":"/usr/bin/printf",
                "args":["r16-normal"],"cwdRelative":".","timeoutMs":15000},
            "waitMs":0
        }),
    );
    assert_ne!(
        normal["isError"], true,
        "ordinary admission failed: {normal}"
    );
    let normal_id = normal["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        let observed = call(
            &normal_endpoint,
            "job.observe",
            json!({
                "jobId":normal_id,"waitMs":2000
            }),
        );
        assert_ne!(
            observed["isError"], true,
            "ordinary observe failed: {observed}"
        );
        if observed["structuredContent"]["executionTerminal"] == true {
            assert_eq!(
                observed["structuredContent"]["executionDisposition"], "succeeded",
                "ordinary native runner did not execute: {observed}"
            );
            break;
        }
        assert!(
            Instant::now() < deadline,
            "ordinary native runner not terminal: {observed}"
        );
    }
    let row = fixture
        .db
        .query_one(
            "SELECT workspace_snapshot_json,execution_plan_json FROM jobs WHERE job_id=$1",
            &[&normal_id],
        )
        .unwrap();
    let snapshot: String = row.get(0);
    let mut plan: Value = serde_json::from_str(&row.get::<_, String>(1)).unwrap();

    // Stop only this test's disposable service. It cannot issue an old Job
    // while the new accepted Attempt is prepared in the same isolated PG.
    let mut previous = fixture.endpoint.take().unwrap();
    previous.kill().unwrap();
    previous.wait().unwrap();

    fixture
        .db
        .batch_execute(
            "CREATE SCHEMA r16_issuer;
         CREATE FUNCTION r16_issuer.harness_current_dispatch_cut(text,bigint,text)
         RETURNS TABLE(event_kind text,payload_digest text,payload_kind text,
             payload_len bigint,payload_content bytea,fence_kind text,
             fence_len bigint,fence_content bytea,intent_digest text,
             intent_kind text,intent_len bigint,intent_content bytea)
         LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog
         AS $issuer$ BEGIN RETURN; END $issuer$;
         REVOKE ALL ON FUNCTION
          r16_issuer.harness_current_dispatch_cut(text,bigint,text) FROM PUBLIC;
         GRANT USAGE ON SCHEMA r16_issuer TO runtime_app;
         GRANT EXECUTE ON FUNCTION
          r16_issuer.harness_current_dispatch_cut(text,bigint,text) TO runtime_app;",
        )
        .unwrap();
    // A source-owned issuer returned no current cut: no future physical
    // dispatch may be committed for this previously accepted Test Job.
    let job = format!("job-r16-{}", Uuid::now_v7().simple());
    let attempt = format!("attempt-r16-{}", Uuid::now_v7().simple());
    let operation_digest = digest(format!("r16-operation:{job}").as_bytes());
    let launch_token =
        digest(format!("runtime-launch-v1\0{attempt}\0{operation_digest}").as_bytes());
    let frozen_ref = json!([
        {"namespace":"ordivon.harness","type":"harness_run",
         "id":"harness-run:r16-original"},
        {"namespace":"ordivon.harness","type":"dispatch_fence",
         "id":"harness-dispatch-fence:r16-original",
         "generation":"1","digest":format!("sha256:{}","f".repeat(64))}
    ]);
    plan["principal"] = json!("harness-dispatch-r16");
    plan["foreignReferences"] = frozen_ref;
    if plan["budget"]["scheduling"].is_object() {
        plan["budget"]["scheduling"]["owner"] = json!("harness-dispatch-r16");
    }
    let plan_json = serde_json::to_string(&plan).unwrap();
    let created_at = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis() as i64;
    let input = PgAdmissionInput {
        job_id: job.clone(),
        attempt_id: attempt.clone(),
        reservation_id: format!("reservation-{attempt}"),
        principal: "harness-dispatch-r16".into(),
        client_request_id: format!("r16-client-{attempt}"),
        request_digest: digest(format!("r16-request:{job}").as_bytes()),
        operation_digest,
        workspace_id: workspace_id.clone(),
        workspace_snapshot_json: snapshot,
        execution_plan_json: plan_json.clone(),
        execution_plan_digest: digest(plan_json.as_bytes()),
        launch_token_digest: digest(launch_token.as_bytes()),
        bundle_path: fixture
            .root
            .join("store")
            .join("pg-attempts")
            .join(&attempt)
            .to_string_lossy()
            .into_owned(),
        unit_name: format!("ordivon-pg-{attempt}.service"),
        global_limit: 0,
        created_at_ms: created_at,
        expected_source_sha256: "a".repeat(64),
    };
    let dsn = format!(
        "host={} user=postgres dbname=postgres",
        fixture.root.display()
    );
    let mut admission = PgAdmissionStore::connect(&dsn, "fresh").unwrap();
    assert_eq!(
        admission.admit(&input).unwrap(),
        PgAdmissionOutcome::Created(job.clone())
    );
    drop(admission);
    // This is a definite source denial, not a network error/PG UNKNOWN.
    // Single scheduler must consume the *existing* accepted Job rather than
    // launching a new Attempt or blocking unrelated ordinary Jobs.
    fixture.harness_dispatch_test = true;
    let endpoint = fixture.endpoint();
    let deadline = Instant::now() + Duration::from_secs(12);
    loop {
        let row = fixture
            .db
            .query_one("SELECT resolution FROM jobs WHERE job_id=$1", &[&job])
            .unwrap();
        let resolution: Option<String> = row.get(0);
        if resolution.as_deref() == Some("cancelled") {
            break;
        }
        if Instant::now() >= deadline {
            let state = fixture
                .db
                .query_one(
                    "SELECT j.desired_state,j.resolution,a.state,a.row_version,
                    a.bundle_digest,r.state
                 FROM jobs j JOIN attempts a ON a.attempt_id=j.current_attempt_id
                 JOIN concurrency_reservations r ON r.attempt_id=a.attempt_id
                 WHERE j.job_id=$1",
                    &[&job],
                )
                .unwrap();
            let events = fixture
                .db
                .query(
                    "SELECT event_sequence,event_type,reason_code
                 FROM job_events WHERE job_id=$1 ORDER BY event_sequence",
                    &[&job],
                )
                .unwrap();
            let allocation = fixture
                .db
                .query(
                    "SELECT state,owner FROM job_allocations WHERE attempt_id=$1",
                    &[&attempt],
                )
                .unwrap();
            let log = fs::read_to_string(fixture.root.join("endpoint.log")).unwrap_or_default();
            panic!(
                "scheduler timed out. desired={:?} resolved={:?} attempt={:?} version={} bundle={:?} reservation={:?} events={:?} alloc={:?} logTail={}",
                state.get::<_,String>(0),state.get::<_,Option<String>>(1),
                state.get::<_,String>(2),state.get::<_,i64>(3),
                state.get::<_,Option<String>>(4),state.get::<_,String>(5),
                events.iter().map(|r|(r.get::<_,i64>(0),r.get::<_,String>(1),r.get::<_,String>(2))).collect::<Vec<_>>(),
                allocation.iter().map(|r|(r.get::<_,String>(0),r.get::<_,String>(1))).collect::<Vec<_>>(),
                log.chars().rev().take(1700).collect::<String>().chars().rev().collect::<String>()
            )
        }
        thread::sleep(Duration::from_millis(120));
    }
    let state = fixture
        .db
        .query_one(
            "SELECT j.resolution,a.state,r.state
         FROM jobs j JOIN attempts a ON a.job_id=j.job_id
         JOIN concurrency_reservations r ON r.attempt_id=a.attempt_id
         WHERE j.job_id=$1",
            &[&job],
        )
        .unwrap();
    assert_eq!(
        state.get::<_, Option<String>>(0).as_deref(),
        Some("cancelled")
    );
    assert_eq!(state.get::<_, String>(1), "cancelled");
    assert_eq!(state.get::<_, String>(2), "released");
    let issued: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        issued, 0,
        "revoked original Job must never pass PG dispatch"
    );
    let issue: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='SCHEDULER_ISSUE'
         AND reason_code='HARNESS_ISSUER_NOT_CURRENT_AT_DISPATCH'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(issue, 1, "must record a single actionable source denial");
    let artifact: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM artifacts a JOIN attempts t ON t.attempt_id=a.attempt_id
         WHERE t.job_id=$1 AND a.kind='admission_cancel_evidence'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        artifact, 1,
        "existing cancelled-before-dispatch Artifact required"
    );
    let live_allocations: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_allocations a JOIN attempts t ON t.attempt_id=a.attempt_id
         WHERE t.job_id=$1 AND a.state='active'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        live_allocations, 0,
        "source revocation must release capacity"
    );

    // A dedicated Harness MCP consumer reads the exact cancelled Job and
    // its original cancellation Artifact; the ordinary bearer is forbidden.
    let dedicated_endpoint = endpoint.replacen("/mcp", "/harness/mcp", 1);
    let (wrong_status, _) = r16_dedicated_call(
        &dedicated_endpoint,
        &"p".repeat(32),
        "job.get",
        json!({"jobId":job}),
    );
    assert_eq!(
        wrong_status, 401,
        "ordinary bearer must not impersonate Harness"
    );
    let (right_status, readback) = r16_dedicated_call(
        &dedicated_endpoint,
        &"h".repeat(48),
        "job.get",
        json!({"jobId":job}),
    );
    assert_eq!(
        right_status, 200,
        "dedicated Harness bearer must authenticate"
    );
    assert_ne!(
        readback["isError"], true,
        "dedicated Job readback failed: {readback}"
    );
    assert_eq!(
        readback["structuredContent"]["job"]["resolution"], "cancelled",
        "dedicated job.get reports historical Job resolution, not job.observe: {readback}"
    );
    assert_eq!(
        readback["structuredContent"]["job"]["mechanicallyConverged"],
        true
    );
    assert_eq!(
        readback["structuredContent"]["job"]["semanticCompletionEvaluated"], false,
        "native cancellation must not claim domain Tool success"
    );
    assert_eq!(
        readback["structuredContent"]["artifacts"]["byKind"]["admission_cancel_evidence"],
        1
    );
    let artifact_id: String = fixture
        .db
        .query_one(
            "SELECT a.artifact_id FROM artifacts a JOIN attempts t ON t.attempt_id=a.attempt_id
         WHERE t.job_id=$1 AND a.kind='admission_cancel_evidence'",
            &[&job],
        )
        .unwrap()
        .get(0);
    let (artifact_status, artifact_readback) = r16_dedicated_call(
        &dedicated_endpoint,
        &"h".repeat(48),
        "artifact.read",
        json!({"jobId":job,"artifactId":artifact_id,"offset":0,"maxBytes":4096}),
    );
    assert_eq!(artifact_status, 200);
    assert_ne!(
        artifact_readback["isError"], true,
        "dedicated readback must deliver original cancellation evidence: {artifact_readback}"
    );
    let content = artifact_readback["structuredContent"]["content"]
        .as_str()
        .unwrap();
    let evidence: Value = serde_json::from_str(content).unwrap();
    assert_eq!(evidence["jobId"], job);
    assert_eq!(evidence["dispatchIssued"], false);
    assert_eq!(evidence["terminalState"], "cancelled");

    // Normal consumer can still execute after the dedicated source denial.
    let ordinary = call(
        &endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":format!("r16-followup-{}",Uuid::now_v7().simple()),
            "execution":{"workspaceId":workspace_id,"executable":"/usr/bin/printf",
                "args":["ordinary-still-works"],"cwdRelative":".","timeoutMs":15000},
            "waitMs":0
        }),
    );
    assert_ne!(
        ordinary["isError"], true,
        "unrelated Job poisoned: {ordinary}"
    );
    let follow_id = ordinary["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        let observed = call(
            &endpoint,
            "job.observe",
            json!({
                "jobId":follow_id,"waitMs":2000
            }),
        );
        assert_ne!(
            observed["isError"], true,
            "unrelated observe failed: {observed}"
        );
        if observed["structuredContent"]["executionTerminal"] == true {
            assert_eq!(
                observed["structuredContent"]["executionDisposition"], "succeeded",
                "unrelated Job must succeed: {observed}"
            );
            break;
        }
        assert!(
            Instant::now() < deadline,
            "unrelated job stalled: {observed}"
        );
    }
    eprintln!("R16_NATIVE_MCP_SCHEDULER_ISSUER_DENIED_CANCEL_RELEASED_PASS");
}

/// Opt-in true Publisher→restricted PG source→authenticated MCP admission→
/// source revocation→single native Scheduler→dedicated client readback.
/// Capacity is held by a **real**, harmless test-owned native Job to produce a
/// deterministic queued interval; no global Scheduler flag or second Registry.
#[test]
#[ignore = "requires disposable PG18, original Harness Python deps and native systemd runner"]
fn pg18_original_harness_issued_dedicated_mcp_admit_then_revoke_before_dispatch() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    fixture.harness_dispatch_test = true;
    let repo = fixture.repo();
    let id = Uuid::now_v7().simple().to_string();
    let issuer_schema = format!("r17_hpg_{}", &id[..19]);
    fixture.harness_schema_override = Some(issuer_schema.clone());
    let run_id = format!("harness-run:r17-native-{}", &id[..19]);
    let workspace_id = format!("r17-own-{}", &id[..19]);
    let fixture_dsn = format!(
        "host={} user=postgres dbname=postgres",
        fixture.root.display()
    );
    let original = |action: &str| -> Value {
        let out = original_harness_fixture_command()
            .arg(action)
            .arg("--dsn")
            .arg(&fixture_dsn)
            .arg("--schema")
            .arg(&issuer_schema)
            .arg("--run")
            .arg(&run_id)
            .arg("--workspace")
            .arg(&workspace_id)
            .output()
            .unwrap();
        assert!(
            out.status.success(),
            "real Harness {action} failed: {}",
            String::from_utf8_lossy(&out.stderr)
        );
        serde_json::from_slice(&out.stdout).unwrap()
    };
    let source = original("issue");
    assert_eq!(source["runId"], run_id);
    assert_eq!(source["fenceGeneration"], 2);
    fixture.db.batch_execute(&format!(
        "GRANT USAGE ON SCHEMA \"{issuer_schema}\" TO runtime_app;
         GRANT EXECUTE ON FUNCTION \"{issuer_schema}\".harness_current_dispatch_cut(text,bigint,text)
            TO runtime_app;"
    )).unwrap();
    let original_private_allowed: bool = fixture
        .db
        .query_one(
            "SELECT has_table_privilege('runtime_app',$1,'SELECT')",
            &[&format!("{issuer_schema}.runs")],
        )
        .unwrap()
        .get(0);
    assert!(
        !original_private_allowed,
        "operator Source Run table must never be readable by Runtime app"
    );

    let endpoint = fixture.endpoint();
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({
            "workspaceId":workspace_id,"sourceRepo":repo,"sourceRevision":"HEAD"
        }),
    );
    assert_ne!(
        opened["isError"], true,
        "real disposable native Git workspace: {opened}"
    );
    let described = call(&endpoint, "runtime.describe", json!({}));
    let cpu = described["structuredContent"]["scheduling"]["node"]["cpuMillis"]
        .as_u64()
        .unwrap();
    assert!(cpu > 100, "test machine must have finite CPU headroom");

    // Mature real PG fair-share test pattern: one full-CPU physical Job
    // holds capacity, forcing the genuinely admitted Harness Job to remain
    // accepted until the original PG source has been independently revoked.
    let release = fixture.root.join("r17-release-cpu");
    // An assertion failure must not leave the test-owned native blocker
    // running after its fixture database disappears.
    struct ReleaseOwnBlockerOnDrop(PathBuf);
    impl Drop for ReleaseOwnBlockerOnDrop {
        fn drop(&mut self) {
            let _ = fs::write(&self.0, b"allow own blocker exit");
            thread::sleep(Duration::from_millis(300));
        }
    }
    let _release_on_drop = ReleaseOwnBlockerOnDrop(release.clone());
    let blocker_script = format!("while [ ! -f '{}' ]; do sleep 0.1; done", release.display());
    let blocker = call(
        &endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":format!("r17-blocker-{id}"),
            "execution":{
                "workspaceId":workspace_id,
                "executable":"/usr/bin/sh","args":["-c",blocker_script],
                "cwdRelative":".","timeoutMs":60000,
                "budget":{"scheduling":{
                    "owner":"r17-original-issuer-test",
                    "resources":{"cpuMillis":cpu,"memoryBytes":16777216,"pids":8},
                    "workspaceAccess":{"readOnly":true}
                }}
            },
            "waitMs":0
        }),
    );
    assert_ne!(
        blocker["isError"], true,
        "original benign blocker rejected: {blocker}"
    );
    let blocker_id = blocker["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    let deadline = Instant::now() + Duration::from_secs(12);
    loop {
        let allocated: i64 = fixture
            .db
            .query_one(
                "SELECT count(*) FROM job_allocations x
             JOIN attempts a ON a.attempt_id=x.attempt_id
             WHERE a.job_id=$1 AND x.state='active'",
                &[&blocker_id],
            )
            .unwrap()
            .get(0);
        if allocated == 1 {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "benign full-CPU native Job not allocated: {blocker}"
        );
        thread::sleep(Duration::from_millis(40));
    }

    // Native operator-managed dedicated Bearer, not caller-added foreignRefs
    // or an unqualified open service port.
    let dedicated = endpoint.replacen("/mcp", "/harness/mcp", 1);
    let original_request = source["loweredRequest"].clone();
    let (bad_status, _) = r16_dedicated_call(
        &dedicated,
        &"p".repeat(32),
        "workspace.exec",
        original_request.clone(),
    );
    assert_eq!(
        bad_status, 401,
        "ordinary Runtime bearer cannot impersonate Harness"
    );
    let (status, admitted) = r16_dedicated_call(
        &dedicated,
        &"h".repeat(48),
        "workspace.exec",
        original_request.clone(),
    );
    assert_eq!(
        status, 200,
        "qualified dedicated MCP must accept the request: {admitted}"
    );
    assert_ne!(
        admitted["isError"], true,
        "real original Harness frozen PhysicalRequest rejected: {admitted}"
    );
    let job = admitted["structuredContent"]["jobId"]
        .as_str()
        .expect("real dedicated Harness PG admitted same Job")
        .to_owned();
    let before = fixture
        .db
        .query_one(
            "SELECT a.state,j.principal FROM attempts a JOIN jobs j ON j.job_id=a.job_id
         WHERE j.job_id=$1",
            &[&job],
        )
        .unwrap();
    assert_eq!(
        before.get::<_, String>(0),
        "accepted",
        "full CPU fixture must prove source revoked BEFORE PG dispatch"
    );
    assert_eq!(before.get::<_, String>(1), "harness-dispatch-r16");
    let dispatch_before: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        dispatch_before, 0,
        "source must be revoked before any dispatch"
    );

    // Produce a second genuine Run/Fence in the original same PG issuer,
    // intentionally colliding its test-only client key with the first.
    // The usual Harness lowering derives keys from the Run binding; this
    // exercises the Runtime invariant even under an explicit collision.
    let second_run = format!("harness-run:r17-native-other-{}", &id[..19]);
    let original_key = source["clientRequestId"].as_str().unwrap();
    let other = original_harness_fixture_command()
        .arg("issue")
        .arg("--dsn")
        .arg(&fixture_dsn)
        .arg("--schema")
        .arg(&issuer_schema)
        .arg("--run")
        .arg(&second_run)
        .arg("--workspace")
        .arg(&workspace_id)
        .arg("--client-request-id")
        .arg(original_key)
        .output()
        .unwrap();
    assert!(
        other.status.success(),
        "original second Harness publisher: {}",
        String::from_utf8_lossy(&other.stderr)
    );
    let other: Value = serde_json::from_slice(&other.stdout).unwrap();
    assert_eq!(other["runId"], second_run);
    assert_eq!(other["clientRequestId"], original_key);
    assert_ne!(other["fenceDigest"], source["fenceDigest"]);
    let (collision_status, collision) = r16_dedicated_call(
        &dedicated,
        &"h".repeat(48),
        "workspace.exec",
        other["loweredRequest"].clone(),
    );
    assert_eq!(collision_status, 200, "{collision}");
    assert_eq!(collision["isError"], true, "{collision}");
    assert_eq!(
        collision["structuredContent"]["error"]["code"], "IDEMPOTENCY_CONFLICT",
        "{collision}"
    );
    let key_jobs: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM jobs WHERE principal=$1 AND client_request_id=$2",
            &[&"harness-dispatch-r16", &original_key],
        )
        .unwrap()
        .get(0);
    assert_eq!(key_jobs, 1);
    let original_job_key: String = fixture
        .db
        .query_one(
            "SELECT job_id FROM idempotency_keys WHERE principal=$1 AND client_request_id=$2",
            &[&"harness-dispatch-r16", &original_key],
        )
        .unwrap()
        .get(0);
    assert_eq!(original_job_key, job);

    let revoked = original("revoke");
    assert_eq!(revoked["sourceStanding"], "unknown");
    assert_eq!(revoked["finalization"]["sourceStanding"], "blocked");
    assert_eq!(revoked["revision"], 3);
    fs::write(&release, b"allow harmless own blocker exit").unwrap();
    let deadline = Instant::now() + Duration::from_secs(25);
    loop {
        let state = fixture
            .db
            .query_one("SELECT resolution FROM jobs WHERE job_id=$1", &[&job])
            .unwrap()
            .get::<_, Option<String>>(0);
        if state.as_deref() == Some("cancelled") {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "real source-revoked accepted Harness Job was not cancelled: {state:?}"
        );
        thread::sleep(Duration::from_millis(100));
    }
    let issued: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events
         WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(issued, 0);
    let reason: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events
         WHERE job_id=$1 AND event_type='SCHEDULER_ISSUE'
         AND reason_code='HARNESS_ISSUER_NOT_CURRENT_AT_DISPATCH'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(reason, 1);
    let reservation: String = fixture
        .db
        .query_one(
            "SELECT r.state FROM concurrency_reservations r
         JOIN attempts a ON a.attempt_id=r.attempt_id WHERE a.job_id=$1",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(reservation, "released");
    let (read_status, readback) =
        r16_dedicated_call(&dedicated, &"h".repeat(48), "job.get", json!({"jobId":job}));
    assert_eq!(read_status, 200);
    assert_eq!(
        readback["structuredContent"]["job"]["resolution"],
        "cancelled"
    );
    assert_eq!(
        readback["structuredContent"]["job"]["semanticCompletionEvaluated"],
        false
    );
    assert_eq!(readback["structuredContent"]["episodes"]["dispatches"], 0);
    // The exact original request still recovers its existing cancelled
    // Job after the source revocation; it must not create another effect.
    let (replay_status, replay) = r16_dedicated_call(
        &dedicated,
        &"h".repeat(48),
        "workspace.exec",
        original_request,
    );
    assert_eq!(replay_status, 200, "{replay}");
    assert_ne!(replay["isError"], true, "{replay}");
    assert_eq!(replay["structuredContent"]["jobId"], job);
    assert_eq!(
        replay["structuredContent"]["status"], "cancelled",
        "{replay}"
    );
    let final_dispatches: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(final_dispatches, 0);
    let final_key_count: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM jobs WHERE principal=$1 AND client_request_id=$2",
            &[&"harness-dispatch-r16", &original_key],
        )
        .unwrap()
        .get(0);
    let final_attempt_count: i64 = fixture
        .db
        .query_one("SELECT count(*) FROM attempts WHERE job_id=$1", &[&job])
        .unwrap()
        .get(0);
    assert_eq!(final_key_count, 1);
    assert_eq!(final_attempt_count, 1);
    eprintln!("R17_CROSS_RUN_COLLISION_REJECTED_EXACT_REPLAY_SAME_CANCELLED_JOB");

    // Keep the only physical native blocker fully terminal before Fixture
    // Drop; never leave an orphaned test-owned systemd Unit or cgroup.
    let deadline = Instant::now() + Duration::from_secs(20);
    loop {
        let row = fixture
            .db
            .query_one(
                "SELECT resolution FROM jobs WHERE job_id=$1",
                &[&blocker_id],
            )
            .unwrap();
        let resolution: Option<String> = row.get(0);
        if resolution.as_deref() == Some("succeeded") {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "test-only native blocker not terminal: {resolution:?}"
        );
        thread::sleep(Duration::from_millis(100));
    }
    eprintln!("R17_GENUINE_ORIGINAL_HARNESS_DEDICATED_MCP_PG_NATIVE_REVOKE_PASS");
}

/// Join original source-issued keys with real dedicated Runtime identities.
/// A terminal source cut closes admission; it is not a whole-Run native
/// settlement or independently accepted Domain-output certificate.
#[test]
#[ignore = "requires disposable PG18, original Harness Python deps and native systemd runner"]
fn pg18_original_harness_terminal_cut_joins_observed_and_unsubmitted_keys() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    fixture.harness_dispatch_test = true;
    let repo = fixture.repo();
    let id = Uuid::now_v7().simple().to_string();
    let schema = format!("r6_join_{}", &id[..19]);
    fixture.harness_schema_override = Some(schema.clone());
    let run = format!("harness-run:r6-join-{}", &id[..19]);
    let ws = format!("r6-join-{}", &id[..19]);
    let dsn = format!(
        "host={} user=postgres dbname=postgres",
        fixture.root.display()
    );
    let observation_file = fixture.root.join("r6-original-observation.json");
    let source_call = |action: &str| -> Value {
        let out = original_harness_fixture_command()
            .arg(action)
            .arg("--dsn")
            .arg(&dsn)
            .arg("--schema")
            .arg(&schema)
            .arg("--run")
            .arg(&run)
            .arg("--workspace")
            .arg(&ws)
            .arg("--observation-file")
            .arg(&observation_file)
            .output()
            .unwrap();
        assert!(
            out.status.success(),
            "Harness {action}: {}",
            String::from_utf8_lossy(&out.stderr)
        );
        serde_json::from_slice(&out.stdout).unwrap()
    };
    let first = source_call("issue");
    fixture.db.batch_execute(&format!(
        "GRANT USAGE ON SCHEMA \"{schema}\" TO runtime_app;
         GRANT EXECUTE ON FUNCTION \"{schema}\".harness_current_dispatch_cut(text,bigint,text) TO runtime_app;"
    )).unwrap();
    let endpoint = fixture.endpoint();
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":ws,"sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let dedicated = endpoint.replacen("/mcp", "/harness/mcp", 1);
    let bearer = "h".repeat(48);
    let invoke = |name: &str, args: Value| -> Value {
        let (status, result) = r16_dedicated_call(&dedicated, &bearer, name, args);
        assert_eq!(status, 200, "{name}: {result}");
        result
    };
    let first_request = first["loweredRequest"].clone();
    let admitted = invoke("workspace.exec", first_request.clone());
    assert_ne!(admitted["isError"], true, "{admitted}");
    let job = admitted["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    let deadline = Instant::now() + Duration::from_secs(30);
    let observed = loop {
        let r = invoke("job.observe", json!({"jobId":job,"waitMs":1000}));
        assert_ne!(r["isError"], true, "{r}");
        let c = &r["structuredContent"];
        if c["executionDisposition"] == "succeeded" {
            assert_eq!(c["resultAvailable"], true, "{r}");
            break c.clone();
        }
        assert!(
            Instant::now() < deadline,
            "original native Job not succeeded: {r}"
        );
    };
    fs::write(&observation_file, serde_json::to_vec(&observed).unwrap()).unwrap();
    let recorded = source_call("record-observed");
    assert_eq!(recorded["source"]["originalRunIssuedCount"], 1);
    let next = source_call("issue-next");
    let first_key = first["clientRequestId"].as_str().unwrap();
    let next_key = next["clientRequestId"].as_str().unwrap();
    assert_ne!(first_key, next_key);
    let pre = source_call("inspect-issued");
    assert_eq!(pre["terminal"], false);
    assert_eq!(pre["source"]["originalRunIssuedCount"], 2);
    let sealed = source_call("seal-unsubmitted");
    assert_eq!(sealed["terminal"], true);
    assert_eq!(sealed["source"]["originalRunIssuedCount"], 2);
    assert_eq!(sealed["source"]["safeToAcknowledgeNoFutureSpawn"], false);
    assert_eq!(sealed["source"]["runtimeOwnerProofStanding"], "unknown");
    let entries = sealed["source"]["issuedIntents"].as_array().unwrap();
    let original = entries
        .iter()
        .find(|r| r["clientRequestId"] == first_key)
        .unwrap();
    let never = entries
        .iter()
        .find(|r| r["clientRequestId"] == next_key)
        .unwrap();
    assert_eq!(original["lastRecordedStatus"], "observed");
    assert_eq!(original["sourceOwnerJobRef"], job);
    assert_eq!(never["lastRecordedStatus"], "rejected");
    assert!(never["sourceOwnerJobRef"].is_null());
    assert_eq!(original["dispatchFenceDigest"], first["fenceDigest"]);
    assert_eq!(never["dispatchFenceDigest"], next["fenceDigest"]);
    let exact_jobs = |key: &str| -> Vec<Value> {
        let r = invoke("job.list", json!({"clientRequestId":key,"limit":2}));
        assert_ne!(r["isError"], true, "{r}");
        r["structuredContent"]["jobs"].as_array().unwrap().clone()
    };
    let matching = exact_jobs(first_key);
    assert_eq!(matching.len(), 1);
    assert_eq!(matching[0]["jobId"], job);
    assert!(exact_jobs(next_key).is_empty());
    // Attempt inventory and durable dispatch count come from the disposable
    // Runtime's own authoritative PG, not inferred from latest job.get.
    let count: i64 = fixture
        .db
        .query_one("SELECT count(*) FROM attempts WHERE job_id=$1", &[&job])
        .unwrap()
        .get(0);
    let dispatches: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!((count, dispatches), (1, 1));
    // A genuine never-submitted source key cannot admit a Job after the
    // original terminal source cut, despite previously valid Fence bytes.
    let denied = invoke("workspace.exec", next["loweredRequest"].clone());
    assert_eq!(denied["isError"], true, "{denied}");
    assert!(exact_jobs(next_key).is_empty());
    let replay = invoke("workspace.exec", first_request);
    assert_ne!(replay["isError"], true, "{replay}");
    assert_eq!(replay["structuredContent"]["jobId"], job);
    assert_eq!(exact_jobs(first_key).len(), 1);
    let after_count: i64 = fixture
        .db
        .query_one("SELECT count(*) FROM attempts WHERE job_id=$1", &[&job])
        .unwrap()
        .get(0);
    let after_dispatches: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!((after_count, after_dispatches), (1, 1));
    assert_eq!(source_call("inspect-issued"), sealed);
    eprintln!("R6_ORIGINAL_TERMINAL_ISSUED_JOIN_PASS keys=2 jobs=1 attempts=1 dispatches=1 absent=1 exact_replay=1");
}
