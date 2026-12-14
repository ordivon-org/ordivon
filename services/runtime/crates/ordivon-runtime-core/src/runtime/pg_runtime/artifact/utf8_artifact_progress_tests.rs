//! Test original sealed Artifact and UTF-8 consumer behavior, not source file layout.
use super::*;

#[test]
fn pg_artifact_integrity_mismatch_is_not_a_registry_failure() {
    let committed = b"initial sealed receipt";
    let digest = universal::sha256_bytes(committed);
    require_pg_artifact_identity(committed, committed.len() as i64, &digest).unwrap();
    for (bytes, expected_length) in [
        (
            b"initial sealed receipt".as_slice(),
            committed.len() as i64 + 1,
        ),
        (b"initial sealed receipT".as_slice(), committed.len() as i64),
    ] {
        let err = require_pg_artifact_identity(bytes, expected_length, &digest).unwrap_err();
        assert_eq!(err.code, RuntimeErrorCode::ArtifactIdentityConflict);
        assert_eq!(err.field.as_deref(), Some("artifactId"));
        assert!(!err.retryable);
    }
}

#[test]
fn pg_artifact_page_rejects_zero_progress_in_the_middle_of_utf8() {
    let source = "A中文B🙂C\n";
    for (offset, max_bytes) in [(1, 1), (1, 2), (8, 1), (8, 2), (8, 3)] {
        let failure = artifact_utf8_window(source, offset, max_bytes).unwrap_err();
        assert_eq!(failure.field.as_deref(), Some("maxBytes"));
    }
}

#[test]
fn pg_artifact_page_preserves_valid_byte_cursor_boundaries() {
    let source = "A中文B🙂C\n";
    for (offset, max_bytes, expected) in [
        (0, 5, (0, 4)),
        (4, 4, (4, 8)),
        (8, 4, (8, 12)),
        (12, 2, (12, 14)),
        (14, 1, (14, 14)),
    ] {
        let (begin, end) = artifact_utf8_window(source, offset, max_bytes).unwrap();
        assert_eq!((begin, end), expected);
    }
    let failure = artifact_utf8_window(source, 2, 4).unwrap_err();
    assert_eq!(failure.field.as_deref(), Some("offset"));
}

/// An authorized Job's registration cannot redirect either read path into a
/// different Job's Attempt, even when the retained bytes match the digest.
#[cfg(target_os = "linux")]
#[test]
#[ignore = "requires explicitly disposable Unix-only ORDIVON_PG_TEST_DSN"]
fn pg18_artifact_readers_reject_cross_job_attempt_origin() {
    let dsn = std::env::var("ORDIVON_PG_TEST_DSN").expect("disposable PG DSN");
    let mut admin = postgres::Client::connect(&dsn, postgres::NoTls).unwrap();
    assert!(admin
        .query_one(
            "SELECT inet_server_addr() IS NULL AND current_setting('listen_addresses') = ''",
            &[],
        )
        .unwrap()
        .get::<_, bool>(0));
    let id = Uuid::now_v7().simple().to_string();
    let schema = format!("test_artifact_{id}");
    let role = format!("test_artifact_app_{id}");
    struct Cleanup<'a> {
        dsn: &'a str,
        schema: &'a str,
        role: &'a str,
    }
    impl Drop for Cleanup<'_> {
        fn drop(&mut self) {
            if let Ok(mut db) = postgres::Client::connect(self.dsn, postgres::NoTls) {
                let _ = db.batch_execute(&format!(
                    "DROP SCHEMA IF EXISTS {} CASCADE; DROP ROLE IF EXISTS {}",
                    self.schema, self.role
                ));
            }
        }
    }
    let _cleanup = Cleanup {
        dsn: &dsn,
        schema: &schema,
        role: &role,
    };
    admin
        .batch_execute(&format!(
            "CREATE ROLE {role} LOGIN; CREATE SCHEMA {schema}; SET search_path TO {schema}"
        ))
        .unwrap();
    admin
        .batch_execute(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/sql/pg_fresh_epoch.sql"
        )))
        .unwrap();
    let source = "a".repeat(64);
    let epoch = admin
        .query_one(
            "SELECT (SELECT system_identifier::text FROM pg_control_system()),
                (SELECT timeline_id FROM pg_control_checkpoint())",
            &[],
        )
        .unwrap();
    let epoch_digest = crate::pg_admission::pg_writer_epoch_digest(
        &source,
        &epoch.get::<_, String>(0),
        epoch.get::<_, i32>(1),
    );
    admin
        .execute(
            "INSERT INTO _stage_control(id,state,source_sha256,promotion_allowed)
         VALUES('source','QUALIFIED_WRITER',$1,true),('epoch','QUALIFIED_EPOCH',$2,true)",
            &[&source, &epoch_digest],
        )
        .unwrap();
    admin
        .batch_execute(&format!(
            "GRANT USAGE ON SCHEMA {schema} TO {role};
         GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {schema} TO {role};
         REVOKE ALL ON TABLE _stage_control FROM {role};
         GRANT SELECT,UPDATE(id) ON TABLE _stage_control TO {role};
         GRANT pg_monitor TO {role};"
        ))
        .unwrap();

    let root = tempfile::TempDir::new().unwrap();
    let bundle_a = root.path().join("attempt-a");
    let bundle_b = root.path().join("attempt-b");
    fs::create_dir(&bundle_a).unwrap();
    fs::create_dir(&bundle_b).unwrap();
    let bytes = b"synthetic exact bytes";
    fs::write(bundle_a.join("out"), bytes).unwrap();
    fs::write(bundle_b.join("out"), bytes).unwrap();
    let digest = universal::sha256_bytes(bytes);
    admin.batch_execute(
        "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,operation_digest,
                          workspace_id,workspace_snapshot_json,execution_plan_json,execution_plan_digest,
                          created_at_ms,desired_state)
         VALUES ('jobA','principalA','keyA','a','a','wsA','{}','{}','a',1,'run'),
                ('jobB','principalB','keyB','b','b','wsB','{}','{}','b',1,'run')"
    ).unwrap();
    admin
        .execute(
            "INSERT INTO attempts(attempt_id,job_id,attempt_number,state,termination_intent,
                              launch_token_digest,bundle_path,unit_name,created_at_ms)
         VALUES ('attemptA','jobA',1,'succeeded','none','a',$1,'unitA',1),
                ('attemptB','jobB',1,'succeeded','none','b',$2,'unitB',1)",
            &[&bundle_a.to_str().unwrap(), &bundle_b.to_str().unwrap()],
        )
        .unwrap();
    admin.execute(
        "INSERT INTO artifacts(artifact_id,job_id,attempt_id,kind,relative_path,digest,media_type,byte_length)
         VALUES ('artifactA','jobA','attemptA','stdout','out',$1,'text/plain',$2),
                ('artifactB','jobB','attemptB','stdout','out',$1,'text/plain',$2),
                ('foreign','jobA','attemptB','other','out',$1,'text/plain',$2)",
        &[&digest, &(bytes.len() as i64)],
    ).unwrap();
    let runtime = PgRuntime::new(PgRuntimeConfig {
        contained_payload_path: Default::default(),
        dsn: format!("{dsn} user={role}"),
        schema: schema.clone(),
        source_sha256: source,
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        executor: UniversalExecutorConfig {
            store_root: root.path().join("store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some("/usr/bin/true".into()),
            allowed_executable_roots: vec!["/usr/bin".into()],
            max_runtime_ms: 10000,
            max_output_bytes: 1024 * 1024,
        },
        workspace_headroom: vec![],
    })
    .unwrap();
    let read_text = |principal: &str, job: &str, artifact: &str| {
        runtime.read_artifact(
            principal,
            &ArtifactReadRequest {
                schema_version: 1,
                job_id: job.into(),
                artifact_id: artifact.into(),
                offset: 0,
                max_bytes: 128,
            },
        )
    };
    let read_bytes = |principal: &str, job: &str, artifact: &str| {
        runtime.read_artifact_content(
            principal,
            &ArtifactContentRequest {
                schema_version: 1,
                job_id: job.into(),
                artifact_id: artifact.into(),
                max_bytes: 128,
            },
        )
    };
    assert_eq!(
        read_text("principalA", "jobA", "artifactA")
            .unwrap()
            .content
            .as_bytes(),
        bytes
    );
    assert_eq!(
        read_bytes("principalB", "jobB", "artifactB").unwrap().bytes,
        bytes
    );
    assert_eq!(
        read_bytes("principalA", "jobB", "artifactB")
            .unwrap_err()
            .code,
        RuntimeErrorCode::JobNotFound
    );
    assert_eq!(
        read_text("principalA", "jobA", "absent").unwrap_err().code,
        RuntimeErrorCode::ArtifactNotFound
    );
    let text = read_text("principalA", "jobA", "foreign");
    let content = read_bytes("principalA", "jobA", "foreign");
    assert!(
        text.is_err() && content.is_err(),
        "cross-Job Attempt origin accepted: text={text:?}, content={content:?}"
    );
    for error in [text.unwrap_err(), content.unwrap_err()] {
        assert_eq!(error.code, RuntimeErrorCode::ArtifactIdentityConflict);
        assert_eq!(error.field.as_deref(), Some("artifactId"));
        assert!(!error.retryable);
    }

    // Exercise the real historical query and existing authorized byte reader
    // in the same disposable PG authority, not a second scheduling store.
    let mut plan: RuntimeExecutionPlan = serde_json::from_value(json!({
        "schemaVersion":1,"workspaceId":"wsA","workspacePath":root.path(),
        "sourceRevision":"fixture","workspaceSourceDigest":"sha256:fixture",
        "executable":"/usr/bin/true","executableDigest":"sha256:exe",
        "args":[],"cwd":root.path(),"env":{},
        "timeoutMs":10000,"stdoutLimitBytes":1024,"stderrLimitBytes":1024,
        "principal":"principalA","budget":{"scheduling":{"owner":"principalA"}}
    }))
    .unwrap();
    let baseline = plan
        .budget
        .scheduling
        .as_ref()
        .unwrap()
        .resources
        .memory_bytes;
    let mut past = plan.clone();
    past.budget
        .scheduling
        .as_mut()
        .unwrap()
        .resources
        .memory_bytes = 268435456;
    let raw = serde_json::to_string(&past).unwrap();
    let plan_digest = universal::sha256_bytes(raw.as_bytes());
    let provider = "sha256:fixture-provider";
    use crate::runtime::job_attempt_state::{JobIdentityContract, OperationIdentityBindings};
    let operation = JobIdentityContract::operation_digest(
        "a",
        &plan_digest,
        OperationIdentityBindings::Provider {
            provider_digest: provider,
        },
    );
    let snapshot = json!({"executionProvider":{"executableDigest":provider}}).to_string();
    // In normal regression use a deterministic receipt; optionally replay
    // genuine native receipts provided by the external test runner.
    let receipts: Vec<serde_json::Value> = std::env::var("ORDIVON_RESOURCE_HISTORY_TEST_RECEIPTS")
        .ok().map(|s|serde_json::from_str(&s).unwrap()).unwrap_or_else(||vec![json!({
        "schemaVersion":1,"taskId":"attemptHistory","attemptId":"attemptHistory",
        "jobId":"jobHistory","launchTokenDigest":"tokenHistory","observedUnixMs":1,
        "scope":"attempt_cgroup_including_runner","provider":"linux_cgroup_v2",
        "cpu":{"usageUsec":1,"userUsec":1,"systemUsec":0},
        "memory":{"peakBytes":176160768,"swapPeakBytes":0,
            "events":{"low":0,"high":0,"max":0,"oom":0,"oomKill":0}},
        "io":{"readBytes":0,"writeBytes":0,"readOps":0,"writeOps":0,"discardBytes":0,"discardOps":0}
    })]);
    let mut expected = baseline;
    let mut inserted = vec![];
    for (i, receipt) in receipts.iter().enumerate() {
        let job = receipt["jobId"].as_str().unwrap();
        let attempt = receipt["attemptId"].as_str().unwrap();
        let token = receipt["launchTokenDigest"].as_str().unwrap();
        let bundle = root.path().join(attempt);
        fs::create_dir(&bundle).unwrap();
        let bytes = serde_json::to_vec(receipt).unwrap();
        fs::write(bundle.join("resource-receipt.json"), &bytes).unwrap();
        let digest = universal::sha256_bytes(&bytes);
        admin.execute(
            "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,operation_digest,
                workspace_id,workspace_snapshot_json,execution_plan_json,execution_plan_digest,
                created_at_ms,desired_state,resolution)
             VALUES($1,'principalA',$1,'a',$6,'wsA',$2,$3,$4,$5,'run','succeeded')",
            &[&job,&snapshot,&raw,&plan_digest,&(10+i as i64),&operation]).unwrap();
        admin.execute(
            "INSERT INTO attempts(attempt_id,job_id,attempt_number,state,termination_intent,
                launch_token_digest,bundle_path,unit_name,created_at_ms,finished_at_ms,result_digest)
             VALUES($1,$2,1,'succeeded','natural',$3,$4,$1,1,2,'result')",
            &[&attempt,&job,&token,&bundle.to_str().unwrap()]).unwrap();
        admin
            .execute(
                "UPDATE jobs SET current_attempt_id=$1 WHERE job_id=$2",
                &[&attempt, &job],
            )
            .unwrap();
        admin.execute(
            "INSERT INTO artifacts(artifact_id,job_id,attempt_id,kind,relative_path,digest,media_type,byte_length)
             VALUES($1,$2,$3,'resource_receipt','resource-receipt.json',$4,'application/json',$5)",
            &[&format!("{attempt}.resource-receipt"),&job,&attempt,&digest,&(bytes.len() as i64)]).unwrap();
        let peak = receipt["memory"]["peakBytes"].as_u64().unwrap()
            + receipt["memory"]["swapPeakBytes"].as_u64().unwrap_or(0);
        expected = expected.max((peak * 5).div_ceil(4));
        inserted.push((job.to_string(), attempt.to_string(), bundle, bytes));
    }
    let mut db = runtime.store().unwrap();
    let (job, attempt, bundle, _) = &inserted[0];
    admin.execute(
        "INSERT INTO attempts(attempt_id,job_id,attempt_number,state,termination_intent,
                launch_token_digest,bundle_path,unit_name,created_at_ms,finished_at_ms,result_digest)
         VALUES('unselected-newer',$1,2,'failed','natural','ignored',$2,'unit-unselected',3,4,'result')",
        &[job,&bundle.to_str().unwrap()]).unwrap();
    let calibration = runtime
        .calibrate_unbounded_memory(&mut db, &plan, provider)
        .unwrap();
    assert_eq!(calibration.memory_bytes, expected);
    let provenance = serde_json::to_value(calibration).unwrap();
    assert_eq!(
        provenance["samples"].as_array().unwrap().len(),
        inserted.len()
    );
    assert!(provenance["samples"]
        .as_array()
        .unwrap()
        .iter()
        .any(|s| s["attemptId"] == *attempt));
    assert_eq!(provenance["finiteRank95"], serde_json::Value::Null);
    println!("HISTORY_PROVENANCE {}", provenance);
    admin
        .execute(
            "UPDATE jobs SET current_attempt_id='unselected-newer' WHERE job_id=$1",
            &[job],
        )
        .unwrap();
    let excluded = serde_json::to_value(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .unwrap(),
    )
    .unwrap();
    assert_eq!(
        excluded["samples"].as_array().unwrap().len(),
        inserted.len() - 1
    );
    admin
        .execute(
            "UPDATE jobs SET current_attempt_id=$1 WHERE job_id=$2",
            &[attempt, job],
        )
        .unwrap();
    let bound_snapshot = json!({"executionProvider":{"executableDigest":provider},"resourceCalibration":{"memoryBytes":268435456,"samples":[{"artifactDigest":"sha256:fixture"}]}});
    let calibration_digest = universal::sha256_bytes(
        &serde_json::to_vec(&bound_snapshot["resourceCalibration"]).unwrap(),
    );
    let bound_operation = JobIdentityContract::operation_digest(
        "a",
        &plan_digest,
        OperationIdentityBindings::ProviderWithResourceCalibration {
            provider_digest: provider,
            calibration_digest: &calibration_digest,
        },
    );
    for (job, _, _, _) in &inserted {
        admin
            .execute(
                "UPDATE jobs SET workspace_snapshot_json=$1,operation_digest=$2 WHERE job_id=$3",
                &[&bound_snapshot.to_string(), &bound_operation, job],
            )
            .unwrap();
    }
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        Some(expected)
    );
    let mut relocated = plan.clone();
    relocated.workspace_id = "wsB".into();
    relocated.workspace_path = root.path().join("relocated").to_str().unwrap().into();
    relocated.cwd = relocated.workspace_path.clone();
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &relocated, provider)
            .map(|c| c.memory_bytes),
        Some(expected),
        "same-principal history survives a fresh Workspace"
    );
    relocated.workspace_source_digest = Some("sha256:changed".into());
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &relocated, provider)
            .map(|c| c.memory_bytes),
        Some(baseline)
    );
    let mut altered = bound_snapshot.clone();
    altered["resourceCalibration"]["samples"][0]["artifactDigest"] = "sha256:tampered".into();
    for (job, _, _, _) in &inserted {
        admin
            .execute(
                "UPDATE jobs SET workspace_snapshot_json=$1 WHERE job_id=$2",
                &[&altered.to_string(), job],
            )
            .unwrap();
    }
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        Some(baseline)
    );
    for (job, _, _, _) in &inserted {
        admin
            .execute(
                "UPDATE jobs SET workspace_snapshot_json=$1,operation_digest=$2 WHERE job_id=$3",
                &[&snapshot, &operation, job],
            )
            .unwrap();
    }
    // Exercise the actual durable PG admission consumer and observation
    // contract, not only hand-written historical rows. No OS launch occurs.
    let selected = runtime
        .calibrate_unbounded_memory(&mut db, &plan, provider)
        .unwrap();
    assert!(selected.has_evidence());
    let mut calibrated_plan = plan.clone();
    calibrated_plan
        .budget
        .scheduling
        .as_mut()
        .unwrap()
        .resources
        .memory_bytes = selected.memory_bytes;
    let committed_plan = serde_json::to_string(&calibrated_plan).unwrap();
    let committed_digest = universal::sha256_bytes(committed_plan.as_bytes());
    let committed_snapshot =
        json!({"executionProvider":{"executableDigest":provider},"resourceCalibration":selected});
    let committed_calibration_digest = universal::sha256_bytes(
        &serde_json::to_vec(&committed_snapshot["resourceCalibration"]).unwrap(),
    );
    let committed_operation = JobIdentityContract::operation_digest(
        "request-calibration-consumer",
        &committed_digest,
        OperationIdentityBindings::ProviderWithResourceCalibration {
            provider_digest: provider,
            calibration_digest: &committed_calibration_digest,
        },
    );
    let input = crate::pg_admission::PgAdmissionInput {
        job_id: "job-calibration-consumer".into(),
        attempt_id: "attempt-calibration-consumer".into(),
        reservation_id: "reservation-calibration-consumer".into(),
        principal: "principalA".into(),
        client_request_id: "key-calibration-consumer".into(),
        request_digest: "request-calibration-consumer".into(),
        operation_digest: committed_operation.clone(),
        workspace_id: plan.workspace_id.clone(),
        workspace_snapshot_json: committed_snapshot.to_string(),
        execution_plan_json: committed_plan.clone(),
        execution_plan_digest: committed_digest.clone(),
        launch_token_digest: universal::sha256_bytes(b"calibration-consumer-token"),
        bundle_path: root
            .path()
            .join("store/pg-attempts/attempt-calibration-consumer")
            .to_string_lossy()
            .into_owned(),
        unit_name: "ordivon-pg-attempt-calibration-consumer.service".into(),
        global_limit: 0,
        created_at_ms: 100,
        expected_source_sha256: "a".repeat(64),
    };
    assert_eq!(
        db.admit(&input).unwrap(),
        crate::pg_admission::PgAdmissionOutcome::Created(input.job_id.clone())
    );
    assert_eq!(
        db.observe_admission(&input).unwrap(),
        crate::pg_admission::PgAdmissionObservation::Confirmed(input.job_id.clone())
    );
    let before = runtime.get("principalA", &input.job_id, 20).unwrap();
    assert_eq!(before.job.operation_digest, committed_operation);
    assert!(!before.job.mechanically_converged);
    // A prior-version proposer would compute a v4 identity with no new
    // evidence. The durable replay consumer must retain the original v7
    // operation and must not create another Job or re-resolve the plan.
    let mut replay = input.clone();
    replay.job_id = "job-rollback-proposal".into();
    replay.attempt_id = "attempt-rollback-proposal".into();
    replay.reservation_id = "reservation-rollback-proposal".into();
    replay.execution_plan_json = serde_json::to_string(&plan).unwrap();
    replay.execution_plan_digest = universal::sha256_bytes(replay.execution_plan_json.as_bytes());
    replay.workspace_snapshot_json = snapshot.clone();
    replay.operation_digest = JobIdentityContract::operation_digest(
        &replay.request_digest,
        &replay.execution_plan_digest,
        OperationIdentityBindings::Provider {
            provider_digest: provider,
        },
    );
    assert_ne!(replay.operation_digest, input.operation_digest);
    assert_eq!(
        db.admit(&replay).unwrap(),
        crate::pg_admission::PgAdmissionOutcome::Existing(input.job_id.clone())
    );
    assert_eq!(
        db.observe_admission(&input).unwrap(),
        crate::pg_admission::PgAdmissionObservation::Confirmed(input.job_id.clone())
    );
    assert_eq!(
        runtime
            .get("principalA", &input.job_id, 20)
            .unwrap()
            .job
            .operation_digest,
        committed_operation
    );
    let n: i64 = admin
        .query_one(
            "SELECT count(*) FROM jobs WHERE principal=$1 AND client_request_id=$2",
            &[&input.principal, &input.client_request_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(n, 1);
    // Retain historical operation identity when the exact lost-ACK witness
    // detects snapshot drift: it is not license to create another effect.
    admin
        .execute(
            "UPDATE jobs SET workspace_snapshot_json='{}' WHERE job_id=$1",
            &[&input.job_id],
        )
        .unwrap();
    assert_eq!(
        db.observe_admission(&input).unwrap(),
        crate::pg_admission::PgAdmissionObservation::Inconclusive
    );
    admin
        .execute(
            "UPDATE jobs SET workspace_snapshot_json=$1 WHERE job_id=$2",
            &[&input.workspace_snapshot_json, &input.job_id],
        )
        .unwrap();
    assert_eq!(
        db.observe_admission(&input).unwrap(),
        crate::pg_admission::PgAdmissionObservation::Confirmed(input.job_id.clone())
    );
    println!(
        "V7_COMMIT_REPLAY_PASS original={} rollback={} uniqueJobs={n}",
        input.operation_digest, replay.operation_digest
    );
    // A locally self-consistent plan/hash is not enough if the original
    // committed operation does not bind it.
    for (job, _, _, _) in &inserted {
        admin
            .execute(
                "UPDATE jobs SET operation_digest='wrong-operation' WHERE job_id=$1",
                &[job],
            )
            .unwrap();
    }
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        Some(baseline),
        "unbound historical operation must not calibrate memory"
    );
    for (job, _, _, _) in &inserted {
        admin
            .execute(
                "UPDATE jobs SET operation_digest=$1 WHERE job_id=$2",
                &[&operation, job],
            )
            .unwrap();
    }
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        Some(expected)
    );
    // A changed reservation matches the normalized workload, but the
    // historical operation must still bind the original exact plan bytes.
    past.budget
        .scheduling
        .as_mut()
        .unwrap()
        .resources
        .memory_bytes = 536870912;
    let changed_plan = serde_json::to_string(&past).unwrap();
    let changed_digest = universal::sha256_bytes(changed_plan.as_bytes());
    for (job, _, _, _) in &inserted {
        admin
            .execute(
                "UPDATE jobs SET execution_plan_json=$1,execution_plan_digest=$2 WHERE job_id=$3",
                &[&changed_plan, &changed_digest, job],
            )
            .unwrap();
    }
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        Some(baseline)
    );
    for (job, _, _, _) in &inserted {
        admin
            .execute(
                "UPDATE jobs SET execution_plan_json=$1,execution_plan_digest=$2 WHERE job_id=$3",
                &[&raw, &plan_digest, job],
            )
            .unwrap();
    }
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        Some(expected)
    );
    if std::env::var_os("ORDIVON_RESOURCE_HISTORY_BENCH").is_some() {
        // Same registered objects, same authorization and file integrity.
        // Compare public reconnecting reads to R3+ connection reuse.
        let requests: Vec<_> = inserted
            .iter()
            .map(|(job, attempt, _, _)| ArtifactContentRequest {
                schema_version: 1,
                job_id: job.clone(),
                artifact_id: format!("{attempt}.resource-receipt"),
                max_bytes: 4096,
            })
            .collect();
        let mut samples = Vec::new();
        for reuse in [false, true, true, false, false, true, true, false] {
            let now = std::time::Instant::now();
            for (request, (_, _, _, expected_bytes)) in requests.iter().zip(&inserted) {
                let result = if reuse {
                    runtime.read_artifact_content_in_store(&mut db, "principalA", request)
                } else {
                    runtime.read_artifact_content("principalA", request)
                }
                .unwrap();
                assert_eq!(&result.bytes, expected_bytes);
            }
            samples.push(json!({"reuse":reuse,"elapsedMicros":now.elapsed().as_micros() as u64,"reads":requests.len()}));
        }
        let now = std::time::Instant::now();
        for _ in 0..8 {
            assert_eq!(
                runtime
                    .calibrate_unbounded_memory(&mut db, &plan, provider)
                    .unwrap()
                    .memory_bytes,
                expected
            );
        }
        println!(
            "HISTORY_COST {} fullCalibration8Micros={}",
            serde_json::to_string(&samples).unwrap(),
            now.elapsed().as_micros()
        );
    }
    println!(
        "HISTORY_REAL_REPLAY samples={} baseline={} calibrated={}",
        inserted.len(),
        baseline,
        expected
    );
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, "wrong-provider")
            .map(|c| c.memory_bytes),
        Some(baseline)
    );
    plan.args.push("different workload".into());
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        Some(baseline)
    );
    plan.args.clear();
    plan.budget.memory_max_bytes = Some(536870912);
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        None
    );
    plan.budget.memory_max_bytes = None;
    for (job, attempt, bundle, bytes) in &inserted {
        // Identically sized corruption is rejected by the existing reader.
        let mut changed = bytes.clone();
        changed[0] = b'[';
        fs::write(bundle.join("resource-receipt.json"), changed).unwrap();
        assert_eq!(
            runtime
                .read_artifact_content(
                    "principalA",
                    &ArtifactContentRequest {
                        schema_version: 1,
                        job_id: job.clone(),
                        artifact_id: format!("{attempt}.resource-receipt"),
                        max_bytes: 4096,
                    }
                )
                .unwrap_err()
                .code,
            RuntimeErrorCode::ArtifactIdentityConflict
        );
    }
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        Some(baseline)
    );
    // Digest-valid but wrongly bound receipt must also be excluded.
    for (job, attempt, bundle, bytes) in &inserted {
        let mut altered: serde_json::Value = serde_json::from_slice(bytes).unwrap();
        altered["launchTokenDigest"] = "wrong-token".into();
        let changed = serde_json::to_vec(&altered).unwrap();
        fs::write(bundle.join("resource-receipt.json"), &changed).unwrap();
        admin.execute("UPDATE artifacts SET digest=$1,byte_length=$2 WHERE job_id=$3 AND attempt_id=$4 AND kind='resource_receipt'",
            &[&universal::sha256_bytes(&changed),&(changed.len() as i64),job,attempt]).unwrap();
    }
    assert_eq!(
        runtime
            .calibrate_unbounded_memory(&mut db, &plan, provider)
            .map(|c| c.memory_bytes),
        Some(baseline)
    );
}
