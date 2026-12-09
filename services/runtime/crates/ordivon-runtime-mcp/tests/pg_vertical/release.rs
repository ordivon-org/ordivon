use super::{Command, Duration, Fixture, Instant, Uuid, Value, call, fs, json, rpc, thread};

/// Production regression: the real PG release row must be examined while
/// #[tokio::main] drives startup and async MCP catalog/tool handlers.
#[test]
#[ignore = "launches disposable PG18 and native MCP with qualified release configuration"]
fn qualified_pg_release_does_not_nest_tokio_on_startup_or_mcp_calls() {
    let mut fixture = Fixture::new();
    let endpoint = fixture.endpoint_with_release("qualified-release", true);
    let listed = rpc(&endpoint, "tools/list", json!({}));
    let names = listed["tools"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|item| item["name"].as_str())
        .collect::<Vec<_>>();
    assert!(names.contains(&"release.get"), "{listed}");
    assert!(
        !names.contains(&"release.apply"),
        "synthetic timer must not become release authority"
    );
    let described = call(&endpoint, "runtime.describe", json!({}));
    assert_eq!(
        described["structuredContent"]["structuredReleaseConfigured"], false,
        "{described}"
    );
}

/// A real PG+MCP contract test: an ordinary executed Job is NOT a Release
/// effect; the operator fixture explicitly commits the release side truth.
/// No installer is invoked. This exercises readback integrity, not deployment.
#[test]
#[ignore = "launches a disposable PostgreSQL cluster and native MCP"]
fn pg_release_get_never_claims_deployed_without_verified_operator_receipt() {
    use ordivon_runtime_core::{
        runtime_release_effect_id, runtime_release_request_identity_digest, RuntimeReleaseRequest,
    };
    use sha2::{Digest, Sha256};
    #[derive(serde::Serialize)]
    #[serde(rename_all = "camelCase")]
    struct Binding<'a> {
        contract: &'static str,
        effect_id: &'a str,
        request_digest: &'a str,
        workspace_id: &'a str,
        commit: &'a str,
        candidate_manifest_digest: &'a str,
        expected_tool_count: u32,
        receipt_path: &'a str,
    }

    let mut fixture = Fixture::new();
    // A sibling native systemd Runner cannot execute Cargo's private source
    // path: use the established host-visible per-fixture runner artifact.
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let commit = String::from_utf8(
        Command::new("git")
            .arg("-C")
            .arg(&repo)
            .args(["rev-parse", "HEAD"])
            .output()
            .unwrap()
            .stdout,
    )
    .unwrap()
    .trim()
    .to_string();
    let endpoint = fixture.endpoint();
    let tools = rpc(&endpoint, "tools/list", json!({}));
    let names = tools["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap())
        .collect::<Vec<_>>();
    assert!(names.contains(&"release.get"));
    assert!(
        !names.contains(&"release.apply"),
        "no unqualified release writer"
    );
    let describe = call(&endpoint, "runtime.describe", json!({}));
    assert_eq!(
        describe["structuredContent"]["structuredReleaseConfigured"],
        false
    );
    let missing = call(
        &endpoint,
        "release.get",
        json!({"clientRequestId":"release-no-such-id"}),
    );
    assert_eq!(
        missing["structuredContent"]["error"]["code"],
        "JOB_NOT_FOUND"
    );

    let open = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-release-readback","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(open["isError"], true, "{open}");
    let client_id = "pg-release-readback-test-001";
    let exec = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":client_id,"execution":{
            "workspaceId":"ws-release-readback","executable":"/usr/bin/true",
            "cwdRelative":".","timeoutMs":5000},"waitMs":5000}),
    );
    assert_ne!(exec["isError"], true, "{exec}");
    let job = exec["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_string();
    // Test the promised state, not the duration of a submit call. A real
    // native PG/systemd job can still be STARTING after the initial 5s
    // submit wait; grafting a fake ReleaseEffect before the ordinary Job
    // terminates does not test the intended missing-operator-receipt case.
    let terminal_deadline = Instant::now() + Duration::from_secs(70);
    loop {
        let actual = call(
            &endpoint,
            "job.observe",
            json!({"jobId":job,"waitMs":7000,"waitUntil":"terminal",
                "stdoutTailBytes":0,"stderrTailBytes":0}),
        );
        assert_ne!(actual["isError"], true, "{actual}");
        if actual["structuredContent"]["executionTerminal"] == true {
            assert_eq!(
                actual["structuredContent"]["status"], "succeeded",
                "original native ordinary Job did not succeed: {actual}"
            );
            break;
        }
        assert!(
            Instant::now() < terminal_deadline,
            "original native ordinary Job did not reach terminal before release graft: {actual}"
        );
    }
    let release = RuntimeReleaseRequest {
        schema_version: 1,
        client_request_id: client_id.into(),
        principal: "pg-consumer".into(),
        workspace_id: "ws-release-readback".into(),
        commit,
        candidate_manifest_digest: format!("sha256:{}", "a".repeat(64)),
        expected_tool_count: 20,
    };
    let digest = runtime_release_request_identity_digest(&release).unwrap();
    let effect = runtime_release_effect_id(&release);
    let receipt = fixture.root.join("test-release-receipt");
    let receipt_str = receipt.to_string_lossy().to_string();
    let binding = Binding {
        contract: "runtime_release_v1",
        effect_id: &effect,
        request_digest: &digest,
        workspace_id: &release.workspace_id,
        commit: &release.commit,
        candidate_manifest_digest: &release.candidate_manifest_digest,
        expected_tool_count: release.expected_tool_count,
        receipt_path: &receipt_str,
    };
    let binding_bytes = serde_json::to_vec(&binding).unwrap();
    let binding_digest = format!("sha256:{}", hex::encode(Sha256::digest(&binding_bytes)));
    let original: String = fixture
        .db
        .query_one(
            "SELECT workspace_snapshot_json FROM jobs WHERE job_id=$1",
            &[&job],
        )
        .unwrap()
        .get(0);
    let mut snapshot: Value = serde_json::from_str(&original).unwrap();
    snapshot["runtimeReleaseEffectDigest"] = json!(binding_digest);
    fixture
        .db
        .execute(
            "UPDATE jobs SET request_digest=$1,workspace_snapshot_json=$2 WHERE job_id=$3",
            &[&digest, &snapshot.to_string(), &job],
        )
        .unwrap();
    fixture.db.execute(
        "INSERT INTO job_runtime_release_effects(job_id,effect_id,contract,request_digest,\
         workspace_id,commit_revision,candidate_manifest_digest,expected_tool_count,receipt_path,binding_digest)\
         VALUES($1,$2,'runtime_release_v1',$3,$4,$5,$6,$7,$8,$9)",
        &[&job,&effect,&digest,&release.workspace_id,&release.commit,
          &release.candidate_manifest_digest,&(20_i32),&receipt_str,&binding_digest],
    ).unwrap();

    let readback = call(
        &endpoint,
        "release.get",
        json!({"clientRequestId":client_id}),
    );
    // This fixture has deliberately grafted ReleaseEffect data onto a
    // *normal Runner-exited Job*, without any operator dispatch or
    // RELEASE_EFFECT_RECEIPTED event. Never mistake its PROCESS_EXITED
    // event for a qualified installer terminal proof.
    assert_eq!(readback["isError"], true, "{readback}");
    assert_eq!(
        readback["structuredContent"]["error"]["code"], "RECONCILIATION_REQUIRED",
        "synthetic Runner terminal is not a ReleaseEffect receipt: {readback}"
    );

    fs::create_dir(&receipt).unwrap();
    fs::write(
        receipt.join("effect-request.json"),
        b"{\"contract\":\"fake\"}",
    )
    .unwrap();
    let forged = call(
        &endpoint,
        "release.get",
        json!({"clientRequestId":client_id}),
    );
    assert_eq!(forged["isError"], true, "{forged}");
    assert_eq!(
        forged["structuredContent"]["error"]["code"], "RECONCILIATION_REQUIRED",
        "false Runner terminal must fail before even opening the forged receipt"
    );

    fixture
        .db
        .execute(
            "UPDATE job_runtime_release_effects SET binding_digest=$1 WHERE job_id=$2",
            &[&format!("sha256:{}", "0".repeat(64)), &job],
        )
        .unwrap();
    let corrupted = call(
        &endpoint,
        "release.get",
        json!({"clientRequestId":client_id}),
    );
    assert_eq!(
        corrupted["structuredContent"]["error"]["code"],
        "REGISTRY_CORRUPT"
    );
    fixture
        .db
        .execute(
            "UPDATE job_runtime_release_effects SET binding_digest=$1 WHERE job_id=$2",
            &[&binding_digest, &job],
        )
        .unwrap();

    if let Some(mut old) = fixture.endpoint.take() {
        old.kill().unwrap();
        old.wait().unwrap();
    }
    let other = fixture.endpoint_for_principal("different-principal");
    let denied = call(&other, "release.get", json!({"clientRequestId":client_id}));
    assert_eq!(
        denied["structuredContent"]["error"]["code"], "JOB_NOT_FOUND",
        "release identity must not be visible across principals: {denied}"
    );
}

/// The PG installer is not yet published. This proves its low-level
/// transactional ReleaseEffect + Job identity has an independent operator
/// qualification and cannot be dispatched or cancelled as an ordinary Job.
#[test]
#[ignore = "launches a disposable PostgreSQL cluster with native HTTP MCP"]
fn pg_release_effect_atomic_admission_and_generic_dispatch_fence() {
    use ordivon_runtime_core::pg_admission::{
        PgAdmissionError, PgAdmissionInput, PgAdmissionOutcome, PgAdmissionStore,
    };
    use ordivon_runtime_core::{
        runtime_release_effect_id, runtime_release_request_identity_digest, RuntimeReleaseRequest,
    };
    use sha2::{Digest, Sha256};
    #[derive(serde::Serialize)]
    #[serde(rename_all = "camelCase")]
    struct Binding<'a> {
        contract: &'static str,
        effect_id: &'a str,
        request_digest: &'a str,
        workspace_id: &'a str,
        commit: &'a str,
        candidate_manifest_digest: &'a str,
        expected_tool_count: u32,
        receipt_path: &'a str,
    }

    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let commit = String::from_utf8(
        Command::new("git")
            .arg("-C")
            .arg(&repo)
            .args(["rev-parse", "HEAD"])
            .output()
            .unwrap()
            .stdout,
    )
    .unwrap()
    .trim()
    .to_string();
    let endpoint = fixture.endpoint();
    let open = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-pg-release-native","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(open["isError"], true, "{open}");
    let control = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-release-fixture-plan-001","execution":{
            "workspaceId":"ws-pg-release-native","executable":"/usr/bin/true",
            "cwdRelative":".","timeoutMs":5000},"waitMs":5000}),
    );
    assert_ne!(control["isError"], true, "{control}");
    let row = fixture.db.query_one(
        "SELECT j.execution_plan_json,j.execution_plan_digest,j.workspace_snapshot_json FROM jobs j WHERE j.client_request_id='pg-release-fixture-plan-001'",
        &[],
    ).unwrap();
    let plan: String = row.get(0);
    let plan_digest: String = row.get(1);
    let snapshot_raw: String = row.get(2);

    let request = RuntimeReleaseRequest {
        schema_version: 1,
        client_request_id: "pg-release-atomic-fixture-001".into(),
        principal: "pg-consumer".into(),
        workspace_id: "ws-pg-release-native".into(),
        commit,
        candidate_manifest_digest: format!("sha256:{}", "b".repeat(64)),
        expected_tool_count: 20,
    };
    let request_digest = runtime_release_request_identity_digest(&request).unwrap();
    let effect_id = runtime_release_effect_id(&request);
    let receipt = fixture.root.join("release-receipt-atomic-fixture");
    let receipt_s = receipt.to_string_lossy().into_owned();
    let binding = Binding {
        contract: "runtime_release_v1",
        effect_id: &effect_id,
        request_digest: &request_digest,
        workspace_id: &request.workspace_id,
        commit: &request.commit,
        candidate_manifest_digest: &request.candidate_manifest_digest,
        expected_tool_count: request.expected_tool_count,
        receipt_path: &receipt_s,
    };
    let binding_json = serde_json::to_vec(&binding).unwrap();
    let digest = format!("sha256:{}", hex::encode(Sha256::digest(binding_json)));
    let mut snapshot: Value = serde_json::from_str(&snapshot_raw).unwrap();
    snapshot["runtimeReleaseEffectDigest"] = json!(digest);
    let job = format!("job-{}", Uuid::now_v7());
    let attempt = format!("attempt-{}", Uuid::now_v7());
    let input = PgAdmissionInput {
        job_id: job.clone(),
        attempt_id: attempt.clone(),
        reservation_id: format!("reservation-{attempt}"),
        principal: request.principal.clone(),
        client_request_id: request.client_request_id.clone(),
        request_digest,
        operation_digest: format!("sha256:{}", "c".repeat(64)),
        workspace_id: request.workspace_id.clone(),
        workspace_snapshot_json: snapshot.to_string(),
        execution_plan_json: plan,
        execution_plan_digest: plan_digest,
        launch_token_digest: format!("sha256:{}", "d".repeat(64)),
        bundle_path: fixture
            .root
            .join("store/pg-attempts")
            .join(&attempt)
            .to_string_lossy()
            .into_owned(),
        unit_name: format!("ordivon-pg-{attempt}.service"),
        global_limit: 0,
        created_at_ms: 123456789,
        expected_source_sha256: "a".repeat(64),
    };
    let dsn = format!(
        "host={} user=runtime_app dbname=postgres",
        fixture.root.display()
    );
    let mut app = PgAdmissionStore::connect(&dsn, "fresh").unwrap();

    assert!(
        matches!(
            app.admit_release_effect(&input, &request, &receipt, &|| panic!(
                "unqualified admission must not invoke the Workspace guard"
            )),
            Err(PgAdmissionError::Unqualified)
        ),
        "a qualified general Job writer cannot self-qualify a ReleaseEffect"
    );
    assert_eq!(
        fixture
            .db
            .query_one(
                "SELECT count(*) FROM jobs WHERE client_request_id=$1",
                &[&request.client_request_id],
            )
            .unwrap()
            .get::<_, i64>(0),
        0
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM job_runtime_release_effects", &[])
            .unwrap()
            .get::<_, i64>(0),
        0
    );

    // Operator is *independent* of runtime_app; test-only synthetic evidence.
    fixture
        .db
        .execute(
            "INSERT INTO _stage_control VALUES('release','QUALIFIED_RELEASE',$1,true)",
            &[&"a".repeat(64)],
        )
        .unwrap();
    assert_eq!(
        app.admit_release_effect(&input, &request, &receipt, &|| Ok(()))
            .unwrap(),
        PgAdmissionOutcome::Created(job.clone())
    );
    assert_eq!(
        app.admit_release_effect(&input, &request, &receipt, &|| panic!(
            "exact replay must not invoke the Workspace guard"
        ))
        .unwrap(),
        PgAdmissionOutcome::Existing(job.clone()),
        "exact replay must not create another effect"
    );
    // Revoking future release authority cannot hide the already committed
    // immutable effect. Replay resolves BEFORE mutable operator eligibility.
    fixture
        .db
        .execute(
            "UPDATE _stage_control SET promotion_allowed=false WHERE id='release'",
            &[],
        )
        .unwrap();
    assert_eq!(
        app.admit_release_effect(&input, &request, &receipt, &|| panic!(
            "revoked exact replay must not invoke the Workspace guard"
        ))
        .unwrap(),
        PgAdmissionOutcome::Existing(job.clone()),
        "exact replay after release revocation must retain original identity"
    );
    assert_eq!(
        fixture
            .db
            .query_one(
                "SELECT count(*) FROM job_runtime_release_effects WHERE job_id=$1",
                &[&job],
            )
            .unwrap()
            .get::<_, i64>(0),
        1
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs WHERE job_id=$1", &[&job])
            .unwrap()
            .get::<_, i64>(0),
        1
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM job_events WHERE job_id=$1", &[&job])
            .unwrap()
            .get::<_, i64>(0),
        3
    );

    // Background scheduling and explicit observe cannot use generic Runner.
    thread::sleep(Duration::from_millis(1_100));
    let observed = call(
        &endpoint,
        "job.observe",
        json!({"jobId":job,"waitMs":0,"stdoutTailBytes":0,"stderrTailBytes":0}),
    );
    assert_ne!(observed["isError"], true, "{observed}");
    assert_eq!(observed["structuredContent"]["attemptState"], "accepted");
    assert_eq!(observed["structuredContent"]["executionTerminal"], false);
    assert_eq!(fixture.db.query_one(
        "SELECT count(*) FROM job_allocations x JOIN attempts a ON a.attempt_id=x.attempt_id WHERE a.job_id=$1 AND x.state='active'",
        &[&job],
    ).unwrap().get::<_,i64>(0),0);
    assert_eq!(
        fixture
            .db
            .query_one(
                "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
                &[&job],
            )
            .unwrap()
            .get::<_, i64>(0),
        0
    );
    let cancel = call(&endpoint, "job.cancel", json!({"jobId":job}));
    assert_eq!(
        cancel["structuredContent"]["error"]["code"],
        "DEPLOYMENT_IN_PROGRESS"
    );
    let get = call(
        &endpoint,
        "release.get",
        json!({"clientRequestId":request.client_request_id}),
    );
    assert_ne!(get["isError"], true, "{get}");
    assert_eq!(get["structuredContent"]["effectDisposition"], "admitted");
    assert_eq!(get["structuredContent"]["receiptAvailable"], false);
    assert_eq!(get["structuredContent"]["effectTerminal"], false);

    // An admitted release is not a physical cutover. A normal, harmless
    // Job must run and deliver its own bytes while the ReleaseEffect
    // stays untouched. The post-dispatch admission fence is covered by
    // the existing isolated PG admission contract test.
    let ordinary = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-release-predispatch-ordinary-001","execution":{
            "workspaceId":"ws-pg-release-native","executable":"/usr/bin/printf",
            "args":["ORDINARY_BEFORE_RELEASE_DISPATCH"],
            "cwdRelative":".","timeoutMs":20000},"waitMs":10000}),
    );
    assert_ne!(ordinary["isError"], true, "{ordinary}");
    let ordinary_id = ordinary["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    let mut actual = ordinary;
    let deadline = Instant::now() + Duration::from_secs(70);
    while actual["structuredContent"]["executionTerminal"] != true {
        actual = call(
            &endpoint,
            "job.observe",
            json!({"jobId":ordinary_id,"waitMs":7000,"waitUntil":"terminal"}),
        );
        assert_ne!(actual["isError"], true, "{actual}");
        assert!(
            Instant::now() < deadline,
            "ordinary Job did not converge: {actual}"
        );
    }
    assert_eq!(
        actual["structuredContent"]["executionDisposition"], "succeeded",
        "{actual}"
    );
    let stdout = actual["structuredContent"]["artifacts"]
        .as_array()
        .unwrap()
        .iter()
        .find(|a| a["kind"] == "stdout")
        .expect("ordinary stdout");
    let readback = call(
        &endpoint,
        "artifact.read",
        json!({"jobId":ordinary_id,"artifactId":stdout["artifactId"],"offset":0,"maxBytes":100}),
    );
    assert_ne!(readback["isError"], true, "{readback}");
    assert_eq!(
        readback["structuredContent"]["content"],
        "ORDINARY_BEFORE_RELEASE_DISPATCH"
    );
    let pending = call(
        &endpoint,
        "release.get",
        json!({"clientRequestId":request.client_request_id}),
    );
    assert_ne!(pending["isError"], true, "{pending}");
    assert_eq!(
        pending["structuredContent"]["effectDisposition"],
        "admitted"
    );
    assert_eq!(pending["structuredContent"]["receiptAvailable"], false);
    assert_eq!(fixture.db.query_one(
        "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type IN ('DISPATCH_ISSUED','RELEASE_OPERATOR_DISPATCH_ISSUED')",
        &[&job],
    ).unwrap().get::<_,i64>(0),0);
    assert_eq!(fixture.db.query_one(
        "SELECT count(*) FROM jobs WHERE client_request_id='pg-release-predispatch-ordinary-001'", &[]
    ).unwrap().get::<_,i64>(0),1);
    eprintln!("PREDISPATCH_ORDINARY_NATIVE_ARTIFACT_PASS_RELEASE_UNCHANGED");
}
