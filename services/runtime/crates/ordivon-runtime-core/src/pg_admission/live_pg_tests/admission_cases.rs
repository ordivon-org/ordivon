//! admission cases: native PG18 behavior tests.
use super::*;

/// Independent Windows native evidence reader consumes exact PostgreSQL
/// admission rows. A qualified PG row alone must NOT imply OS launch.
#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn windows_pg_bundle_consumer_reads_real_admission_without_claiming_process() {
    use crate::pg_windows_evidence::{inspect_admitted_windows_pg_bundle, PgWindowsWitnessPhase};
    use std::fs;
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let temp = tempfile::tempdir().unwrap();
    let mut input = payload("win-native-witness", "job-win-witness", "workspace-win", 2);
    // The native witness validates the frozen Plan bytes and output limits.
    input.execution_plan_json = serde_json::json!({
        "stdoutLimitBytes": 4096,
        "stderrLimitBytes": 4096
    })
    .to_string();
    input.execution_plan_digest = format!(
        "sha256:{}",
        hex::encode(Sha256::digest(input.execution_plan_json.as_bytes()))
    );
    let attempt = input.attempt_id.clone();
    let bundle = temp.path().join("pg-attempts").join(&attempt);
    fs::create_dir_all(&bundle).unwrap();
    input.bundle_path = bundle.to_string_lossy().into_owned();
    input.unit_name = format!("Ordivon.{attempt}");
    input.launch_token_digest = format!("sha256:{}", "a".repeat(64));
    input.workspace_snapshot_json = serde_json::json!({
        "executionProvider": {
            "contract":"windows_native_launcher_v1",
            "executableDigest":format!("sha256:{}", "c".repeat(64))
        }
    })
    .to_string();
    let request = b"immutable-Windows-Runner-request-v1";
    fs::write(bundle.join("request.json"), request).unwrap();
    let digest = format!("sha256:{}", hex::encode(Sha256::digest(request)));
    let mut owner = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    assert!(matches!(
        owner.admit(&input).unwrap(),
        PgAdmissionOutcome::Created(_)
    ));
    // A current PG reservation/allocation is required before BUNDLE_READY.
    // Reuse the exact same physical fixture contract as the Linux PG tests;
    // a Job row alone must never authorize a launch.
    allocate_fixture(&mut scratch, &input);
    // Absence of a PG-admitted bundle readiness receipt fails closed.
    assert!(inspect_admitted_windows_pg_bundle(
        &dsn,
        &scratch.name,
        &"a".repeat(64),
        &input.principal,
        &input.job_id,
        temp.path()
    )
    .is_err());
    let version: i64 = owner
        .client
        .query_one(
            "SELECT row_version FROM attempts WHERE attempt_id=$1",
            &[&attempt],
        )
        .unwrap()
        .get(0);
    owner
        .commit_bundle_ready_pg(&crate::pg_admission::PgBundleReady {
            attempt_id: attempt.clone(),
            expected_row_version: version,
            bundle_digest: digest.clone(),
            observed_at_ms: input.created_at_ms + 1,
            expected_source_sha256: "a".repeat(64),
        })
        .unwrap();
    let missing = inspect_admitted_windows_pg_bundle(
        &dsn,
        &scratch.name,
        &"a".repeat(64),
        &input.principal,
        &input.job_id,
        temp.path(),
    )
    .unwrap();
    assert_eq!(missing.phase, PgWindowsWitnessPhase::NoLauncherWitness);
    assert!(!missing.terminal_proven);
    // RED before guard: latest Attempt remained readable even when the
    // unresolved Job had no matching current_attempt_id.
    scratch
        .admin
        .execute(
            "UPDATE jobs SET current_attempt_id=NULL WHERE job_id=$1",
            &[&input.job_id],
        )
        .unwrap();
    assert!(inspect_admitted_windows_pg_bundle(
        &dsn,
        &scratch.name,
        &"a".repeat(64),
        &input.principal,
        &input.job_id,
        temp.path(),
    )
    .unwrap_err()
    .contains("current Attempt"));
    scratch
        .admin
        .execute(
            "UPDATE jobs SET current_attempt_id=$1 WHERE job_id=$2",
            &[&input.attempt_id, &input.job_id],
        )
        .unwrap();
    // Resolution also clears the current pointer; a contradictory
    // terminal+current pair must be rejected instead of borrowed.
    scratch
        .admin
        .execute(
            "UPDATE jobs SET resolution='succeeded' WHERE job_id=$1",
            &[&input.job_id],
        )
        .unwrap();
    assert!(inspect_admitted_windows_pg_bundle(
        &dsn,
        &scratch.name,
        &"a".repeat(64),
        &input.principal,
        &input.job_id,
        temp.path(),
    )
    .unwrap_err()
    .contains("resolved PG Job retains"));
    scratch
        .admin
        .execute(
            "UPDATE jobs SET resolution=NULL WHERE job_id=$1",
            &[&input.job_id],
        )
        .unwrap();
    assert!(inspect_admitted_windows_pg_bundle(
        &dsn,
        &scratch.name,
        &"a".repeat(64),
        "another-principal",
        &input.job_id,
        temp.path()
    )
    .is_err());
    fs::write(bundle.join("request.json"), b"tampered").unwrap();
    assert!(inspect_admitted_windows_pg_bundle(
        &dsn,
        &scratch.name,
        &"a".repeat(64),
        &input.principal,
        &input.job_id,
        temp.path()
    )
    .unwrap_err()
    .contains("request digest"));
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_rejects_synthetic_writer_without_event_sequence_uniqueness() {
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    assert!(PgAdmissionStore::connect(&dsn, &scratch.name).is_ok());
    scratch
        .admin
        .batch_execute(
            "ALTER TABLE job_events DROP CONSTRAINT job_events_job_id_event_sequence_key",
        )
        .expect("test-only weakened catalog");
    assert!(matches!(
        PgAdmissionStore::connect(&dsn, &scratch.name),
        Err(PgAdmissionError::Unqualified)
    ));
    assert_eq!(scratch.count("jobs"), 0);
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_rejects_foreign_key_that_points_at_wrong_pg_target() {
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    assert!(PgAdmissionStore::connect(&dsn, &scratch.name).is_ok());
    scratch
        .admin
        .batch_execute(
            "CREATE TABLE unrelated_jobs(job_id text PRIMARY KEY);
             ALTER TABLE attempts DROP CONSTRAINT attempts_job_id_fkey;
             ALTER TABLE attempts ADD CONSTRAINT attempts_job_id_fkey
               FOREIGN KEY(job_id) REFERENCES unrelated_jobs(job_id)",
        )
        .expect("test-only misdirected foreign key");
    assert!(matches!(
        PgAdmissionStore::connect(&dsn, &scratch.name),
        Err(PgAdmissionError::Unqualified)
    ));
    assert_eq!(scratch.count("jobs"), 0);
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_rejects_foreign_key_that_points_at_wrong_target_column() {
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    assert!(PgAdmissionStore::connect(&dsn, &scratch.name).is_ok());
    scratch
        .admin
        .batch_execute(
            "ALTER TABLE jobs ADD CONSTRAINT fixture_unique_request UNIQUE(client_request_id);
         ALTER TABLE attempts DROP CONSTRAINT attempts_job_id_fkey;
         ALTER TABLE attempts ADD CONSTRAINT attempts_job_id_fkey
           FOREIGN KEY(job_id) REFERENCES jobs(client_request_id)",
        )
        .expect("test-only same-table wrong-column reference");
    assert!(
        matches!(
            PgAdmissionStore::connect(&dsn, &scratch.name),
            Err(PgAdmissionError::Unqualified)
        ),
        "writer qualification must reject a constraint to the same table but wrong identity column"
    );
    assert_eq!(scratch.count("jobs"), 0);
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_native_atomic_admission_replay_fence_and_rollback() {
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    let mut store = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    let a = payload("request-A", "job-A", "workspace-A", 2);
    assert!(matches!(
        store.admit(&a),
        Err(PgAdmissionError::Unqualified)
    ));
    assert_eq!(scratch.count("jobs"), 0, "no write before PG qualification");
    scratch.qualify();
    for (name, raw) in [
        ("workspace", "null"),
        ("plan", "[]"),
        ("workspace", r#"{"revision":1,"revision":2}"#),
        ("plan", r#"{"plan":{"timeoutMs":1000,"timeoutMs":2000}}"#),
        ("workspace", r#"{"nested":[{"a":1,"a":2}]}"#),
    ] {
        let mut invalid = a.clone();
        if name == "workspace" {
            invalid.workspace_snapshot_json = raw.into();
        } else {
            invalid.execution_plan_json = raw.into();
        }
        assert!(matches!(
            store.admit(&invalid),
            Err(PgAdmissionError::InvalidInput)
        ));
        assert_eq!(scratch.count("jobs"), 0, "invalid JSON persisted a PG Job");
    }
    assert_eq!(
        store.admit(&a).unwrap(),
        PgAdmissionOutcome::Created("job-A".into())
    );
    // Migrate after a real committed admission, not a synthetic Jobs INSERT.
    scratch
        .admin
        .query_one(
            "SELECT set_config('ordivon.activity_writer_role', current_user, false)",
            &[],
        )
        .unwrap();
    scratch
        .admin
        .batch_execute(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/sql/pg_workspace_activity_generation_r1.sql"
        )))
        .unwrap();
    let mut observer = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    let activity = |observer: &mut PgAdmissionStore, workspace: &str| -> (i64, i64) {
        let row = observer.client.query_one(
            "SELECT generation,last_created_at_ms FROM workspace_job_activity WHERE workspace_id=$1",
            &[&workspace],
        ).unwrap();
        (row.get(0), row.get(1))
    };
    assert_eq!(activity(&mut observer, "workspace-A"), (1, a.created_at_ms));
    assert_eq!(
        store.admit(&a).unwrap(),
        PgAdmissionOutcome::Existing("job-A".into())
    );
    assert_eq!(
        observer.observe_admission(&a).unwrap(),
        PgAdmissionObservation::Confirmed(a.job_id.clone())
    );
    assert_eq!(activity(&mut observer, "workspace-A"), (1, a.created_at_ms));
    assert_eq!(scratch.count("jobs"), 1);
    assert_eq!(scratch.count("attempts"), 1);
    assert_eq!(scratch.count("concurrency_reservations"), 1);
    assert_eq!(scratch.count("idempotency_keys"), 1);
    assert_eq!(scratch.count("job_events"), 3);
    // A release Effect attached to the same ordinary Job is conflicting
    // provenance, NOT an unrelated Effect or a valid ordinary replay.
    // Preserve exact operation identity instead of accepting corruption.
    scratch
            .admin
            .execute(
                "INSERT INTO job_runtime_release_effects(job_id,effect_id,contract,request_digest,workspace_id,commit_revision,candidate_manifest_digest,expected_tool_count,receipt_path,binding_digest) VALUES($1,'effect-fixture','release-v1','test-request','ws-fixture','revision-fixture','manifest-fixture',0,'effect-receipt','effect-binding')",
                &[&a.job_id],
            )
            .unwrap();
    assert!(matches!(
        store.admit(&a),
        Err(PgAdmissionError::IdempotencyConflict)
    ));
    let mut conflicting_during_effect = a.clone();
    conflicting_during_effect.request_digest = "sha256:other-request".into();
    assert!(matches!(
        store.admit(&conflicting_during_effect),
        Err(PgAdmissionError::IdempotencyConflict)
    ));
    // A corrupted side row is still rejected for the original operation,
    // but without an independently committed operator dispatch it cannot
    // acquire global authority over unrelated ordinary Jobs.
    assert!(matches!(
        store.admit(&payload(
            "new-during-effect",
            "job-not-globally-fenced",
            "other-ws",
            2
        )),
        Ok(PgAdmissionOutcome::Created(_))
    ));
    assert_eq!(scratch.count("jobs"), 2);
    assert_eq!(scratch.count("job_events"), 6);
    scratch
        .admin
        .execute(
            "DELETE FROM job_runtime_release_effects WHERE job_id=$1",
            &[&a.job_id],
        )
        .unwrap();
    let mut conflict = a.clone();
    conflict.request_digest = "sha256:different-request".into();
    assert!(matches!(
        store.admit(&conflict),
        Err(PgAdmissionError::IdempotencyConflict)
    ));
    assert!(matches!(
        store.admit(&payload("request-B", "job-B", "workspace-A", 2)),
        Ok(PgAdmissionOutcome::Created(_))
    ));
    assert!(matches!(
        store.admit(&payload(
            "request-B-global",
            "job-B-global",
            "workspace-B",
            1
        )),
        Ok(PgAdmissionOutcome::Created(_))
    ));
    assert_eq!(
        scratch.count("job_allocations"),
        0,
        "pending Jobs consumed physical resources"
    );

    // A row uniqueness error after inserting Job must rollback every
    // consumer-visible part of this admission.
    let mut duplicate_attempt = payload("request-C", "job-C", "workspace-B", 2);
    duplicate_attempt.attempt_id = a.attempt_id.clone();
    assert!(matches!(
        store.admit(&duplicate_attempt),
        Err(PgAdmissionError::Database(_))
    ));
    assert_eq!(scratch.count("jobs"), 4);
    assert_eq!(scratch.count("attempts"), 4);
    assert_eq!(scratch.count("idempotency_keys"), 4);
    assert_eq!(scratch.count("job_events"), 12);
    // The losing Attempt uniqueness transaction also rolled back the trigger.
    assert_eq!(activity(&mut observer, "workspace-A"), (2, a.created_at_ms));
    assert_eq!(activity(&mut observer, "other-ws"), (1, a.created_at_ms));
    assert_eq!(activity(&mut observer, "workspace-B"), (1, a.created_at_ms));
    assert_eq!(
        observer.observe_admission(&duplicate_attempt).unwrap(),
        PgAdmissionObservation::Inconclusive
    );
    let mut d = payload("request-D", "job-D", "workspace-B", 2);
    d.created_at_ms = a.created_at_ms + 1;
    assert_eq!(
        store.admit(&d).unwrap(),
        PgAdmissionOutcome::Created("job-D".into())
    );
    assert_eq!(
        observer.observe_admission(&d).unwrap(),
        PgAdmissionObservation::Confirmed(d.job_id.clone())
    );
    assert_eq!(activity(&mut observer, "workspace-B"), (2, d.created_at_ms));
    assert_eq!(scratch.count("jobs"), 5);
    assert_eq!(scratch.count("job_events"), 15);
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_release_effect_fences_ordinary_admission_only_after_operator_dispatch() {
    use crate::runtime::{
        runtime_release_effect_id, runtime_release_request_identity_digest, RuntimeReleaseContract,
        RuntimeReleaseEffectBinding, RuntimeReleaseRequest, RUNTIME_SCHEMA_VERSION,
    };
    use std::path::Path;

    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    scratch
        .admin
        .execute(
            "INSERT INTO _stage_control VALUES('release','QUALIFIED_RELEASE',$1,true)",
            &[&"a".repeat(64)],
        )
        .unwrap();

    let mut release = payload(
        "release-pre-dispatch",
        "job-release-pre-dispatch",
        "workspace-release-pre-dispatch",
        0,
    );
    let request = RuntimeReleaseRequest {
        schema_version: RUNTIME_SCHEMA_VERSION,
        client_request_id: release.client_request_id.clone(),
        principal: release.principal.clone(),
        workspace_id: release.workspace_id.clone(),
        commit: "b".repeat(40),
        candidate_manifest_digest: format!("sha256:{}", "c".repeat(64)),
        expected_tool_count: 23,
    };
    release.request_digest = runtime_release_request_identity_digest(&request).unwrap();
    let receipt_path = format!(
        "/nonproduction/runtime-release-tests/effect-{}",
        runtime_release_effect_id(&request)
    );
    let binding = RuntimeReleaseEffectBinding {
        contract: RuntimeReleaseContract::RuntimeReleaseV1,
        effect_id: runtime_release_effect_id(&request),
        request_digest: release.request_digest.clone(),
        workspace_id: release.workspace_id.clone(),
        commit: request.commit.clone(),
        candidate_manifest_digest: request.candidate_manifest_digest.clone(),
        expected_tool_count: request.expected_tool_count,
        receipt_path: receipt_path.clone(),
    };
    let binding_json = serde_json::to_string(&binding).unwrap();
    let binding_digest = format!(
        "sha256:{}",
        hex::encode(Sha256::digest(binding_json.as_bytes()))
    );
    release.workspace_snapshot_json =
        serde_json::json!({"runtimeReleaseEffectDigest":binding_digest}).to_string();

    let mut owner = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    // A stale Workspace must not create an operator effect or an ordinary Job.
    assert!(matches!(
        owner.admit_release_effect(&release, &request, Path::new(&receipt_path), &|| {
            Err(PgAdmissionError::WorkspaceStale)
        }),
        Err(PgAdmissionError::WorkspaceStale)
    ));
    assert_eq!(
        scratch
            .admin
            .query_one(
                "SELECT count(*) FROM jobs WHERE job_id=$1",
                &[&release.job_id],
            )
            .unwrap()
            .get::<_, i64>(0),
        0,
    );
    assert_eq!(
        owner
            .admit_release_effect(&release, &request, Path::new(&receipt_path), &|| Ok(()))
            .unwrap(),
        PgAdmissionOutcome::Created(release.job_id.clone())
    );
    // Exact replay is resolved before the release single-flight fence.
    assert_eq!(
        owner
            .admit_release_effect(&release, &request, Path::new(&receipt_path), &|| {
                panic!("exact replay must not re-evaluate the Workspace")
            })
            .unwrap(),
        PgAdmissionOutcome::Existing(release.job_id.clone())
    );

    // A distinct ReleaseEffect is still single-flight fenced even before the
    // first operator dispatch. Unblocking ordinary work must not create an
    // ambiguous release queue.
    let mut second = payload(
        "release-pre-dispatch-second",
        "job-release-pre-dispatch-second",
        "workspace-release-pre-dispatch-second",
        0,
    );
    let second_request = RuntimeReleaseRequest {
        schema_version: RUNTIME_SCHEMA_VERSION,
        client_request_id: second.client_request_id.clone(),
        principal: second.principal.clone(),
        workspace_id: second.workspace_id.clone(),
        commit: "d".repeat(40),
        candidate_manifest_digest: format!("sha256:{}", "e".repeat(64)),
        expected_tool_count: 23,
    };
    second.request_digest = runtime_release_request_identity_digest(&second_request).unwrap();
    let second_receipt_path = format!(
        "/nonproduction/runtime-release-tests/effect-{}",
        runtime_release_effect_id(&second_request)
    );
    let second_binding = RuntimeReleaseEffectBinding {
        contract: RuntimeReleaseContract::RuntimeReleaseV1,
        effect_id: runtime_release_effect_id(&second_request),
        request_digest: second.request_digest.clone(),
        workspace_id: second.workspace_id.clone(),
        commit: second_request.commit.clone(),
        candidate_manifest_digest: second_request.candidate_manifest_digest.clone(),
        expected_tool_count: second_request.expected_tool_count,
        receipt_path: second_receipt_path.clone(),
    };
    let second_binding_json = serde_json::to_string(&second_binding).unwrap();
    let second_binding_digest = format!(
        "sha256:{}",
        hex::encode(Sha256::digest(second_binding_json.as_bytes()))
    );
    second.workspace_snapshot_json =
        serde_json::json!({"runtimeReleaseEffectDigest":second_binding_digest}).to_string();
    assert!(matches!(
        owner.admit_release_effect(
            &second,
            &second_request,
            Path::new(&second_receipt_path),
            &|| Ok(())
        ),
        Err(PgAdmissionError::PendingEffect)
    ));

    // Durable release intent is not yet a physical cutover boundary.
    assert!(matches!(
        owner.admit(&payload(
            "ordinary-before-release-dispatch",
            "job-before-release-dispatch",
            "workspace-before-release-dispatch",
            1
        )),
        Ok(PgAdmissionOutcome::Created(_))
    ));

    // dispatch_claim commits this exact event while holding the same
    // advisory lock as ordinary admission. From this boundary onward,
    // subsequent Jobs must fail closed until the release is terminal.
    scratch
        .admin
        .execute(
            "INSERT INTO job_events(event_id,job_id,attempt_id,event_sequence,event_type,origin,previous_state,new_state,reason_code,detail_json,detail_digest,observed_at_ms) VALUES('event-release-dispatch-valid-fixture',$1,$2,4,'RELEASE_OPERATOR_DISPATCH_ISSUED','OPERATOR_DERIVED',NULL,NULL,'RELEASE_OPERATOR_DISPATCH_COMMITTED','{}','sha256:fixture',$3)",
            &[&release.job_id, &release.attempt_id, &(release.created_at_ms + 1)],
        )
        .unwrap();
    assert!(matches!(
        owner.admit(&payload(
            "ordinary-after-release-dispatch",
            "job-after-release-dispatch",
            "workspace-after-release-dispatch",
            1
        )),
        Err(PgAdmissionError::PendingEffect)
    ));
    assert_eq!(scratch.count("jobs"), 2);
    assert_eq!(scratch.count("job_events"), 7);

    // Compose the real namespace journal with the real PG fence. The
    // disposable directory stands in for a quiesced dispatcher, never the
    // installed service. The journal identity survives a new DB connection.
    #[cfg(target_os = "linux")]
    let (_root, live, journal, intent) = {
        use crate::root_bundle::{RootBundleIntent, RootBundlePhase};
        use std::{collections::BTreeMap, fs, os::unix::fs::PermissionsExt};
        let root = tempfile::tempdir().unwrap();
        let live = root.path().join("live");
        let staged = root.path().join("staged");
        let journal = root.path().join("intent.json");
        let mut old = BTreeMap::new();
        let mut new = BTreeMap::new();
        let files = [
            ("ordivon-runtime-deploy", 0o755),
            ("ordivon-runtime-pg-operator", 0o755),
            ("ordivon-runtime-pg-release-dispatch", 0o755),
            ("ordivon_runtime_pg_operator.py", 0o644),
            ("mcp_probe.py", 0o644),
        ];
        for (dir, map, bytes) in [
            (&live, &mut old, b"old".as_slice()),
            (&staged, &mut new, b"new".as_slice()),
        ] {
            fs::create_dir(dir).unwrap();
            for (name, mode) in files {
                fs::write(dir.join(name), bytes).unwrap();
                fs::set_permissions(dir.join(name), fs::Permissions::from_mode(mode)).unwrap();
                map.insert(name.to_owned(), crate::universal::sha256_bytes(bytes));
            }
        }
        RootBundleIntent::prepare(&live, &staged, &journal, old, new).unwrap();
        let intent = RootBundleIntent::journal_digest(&journal).unwrap();
        assert!(matches!(
            RootBundleIntent::apply_fenced(&mut owner, &release.expected_source_sha256, &journal),
            Err(PgAdmissionError::Unqualified)
        ));
        assert_eq!(
            RootBundleIntent::observe(&journal).unwrap(),
            RootBundlePhase::Prepared
        );
        assert!(matches!(
            RootBundleIntent::observe_fenced(&mut owner, &release.expected_source_sha256, &journal),
            Err(PgAdmissionError::Unqualified)
        ));

        (root, live, journal, intent)
    };
    #[cfg(not(target_os = "linux"))]
    let intent = format!("sha256:{}", "a".repeat(64));

    // A root-bundle upgrade must not revoke the very release authority
    // that the existing operator needs to settle an outstanding effect.
    assert!(matches!(
        owner.fence_release_operator_upgrade(&release.expected_source_sha256, &intent),
        Err(PgAdmissionError::PendingEffect)
    ));
    let release_enabled = |db: &mut Client| -> bool {
        db.query_one(
            "SELECT promotion_allowed FROM _stage_control WHERE id='release'",
            &[],
        )
        .unwrap()
        .get(0)
    };
    assert!(release_enabled(&mut scratch.admin));

    // Simulate the already-verified operator settlement using the same
    // terminal Job/Attempt/reservation columns. No physical release here.
    scratch
        .admin
        .execute(
            "UPDATE jobs SET resolution='succeeded',current_attempt_id=NULL WHERE job_id=$1",
            &[&release.job_id],
        )
        .unwrap();
    scratch.admin.execute(
        "UPDATE attempts SET state='succeeded',result_digest=$2,finished_at_ms=$3 WHERE attempt_id=$1",
        &[&release.attempt_id, &format!("sha256:{}", "d".repeat(64)), &release.created_at_ms],
    ).unwrap();
    // The Job row alone cannot establish release settlement.
    assert!(matches!(
        owner.fence_release_operator_upgrade(&release.expected_source_sha256, &intent),
        Err(PgAdmissionError::PendingEffect)
    ));
    scratch.admin.execute(
        "UPDATE concurrency_reservations SET state='released',released_at_ms=$2 WHERE attempt_id=$1",
        &[&release.attempt_id, &release.created_at_ms],
    ).unwrap();
    // A different source/epoch may not revoke the current authority.
    assert!(matches!(
        owner.fence_release_operator_upgrade(&"f".repeat(64), &intent),
        Err(PgAdmissionError::Unqualified)
    ));
    assert!(release_enabled(&mut scratch.admin));
    // The application role has row-lock permission, but cannot mutate
    // promotion_allowed. The operation must use existing operator authority.
    let role = format!("test_release_fence_{}", Uuid::now_v7().simple());
    scratch.admin.batch_execute(&format!(
        "CREATE ROLE \"{role}\" NOLOGIN; GRANT USAGE ON SCHEMA \"{}\" TO \"{role}\"; GRANT SELECT ON ALL TABLES IN SCHEMA \"{}\" TO \"{role}\"; GRANT UPDATE(id) ON \"{}\"._stage_control TO \"{role}\"",
        scratch.name, scratch.name, scratch.name
    )).unwrap();
    owner
        .client
        .batch_execute(&format!("SET ROLE \"{role}\""))
        .unwrap();
    let denied = owner.fence_release_operator_upgrade(&release.expected_source_sha256, &intent);
    owner.client.batch_execute("RESET ROLE").unwrap();
    scratch
        .admin
        .batch_execute(&format!("DROP OWNED BY \"{role}\"; DROP ROLE \"{role}\""))
        .unwrap();
    assert!(matches!(
        denied,
        Err(PgAdmissionError::Database(ref error))
            if error.code() == Some(&postgres::error::SqlState::INSUFFICIENT_PRIVILEGE)
    ));
    assert!(release_enabled(&mut scratch.admin));

    owner
        .fence_release_operator_upgrade(&release.expected_source_sha256, &intent)
        .unwrap();
    assert!(!release_enabled(&mut scratch.admin));
    #[cfg(target_os = "linux")]
    {
        use crate::root_bundle::{RootBundleIntent, RootBundlePhase};
        use std::fs;
        // A replacement connection may resume the *same* immutable journal.
        let mut restarted = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
        // A persisted PG fence is necessary but not a proof that systemd
        // has drained. False/unknown independent readback must not exchange.
        assert!(RootBundleIntent::fixture_fenced_exchange(
            &mut restarted,
            &release.expected_source_sha256,
            &journal,
            false,
            false
        )
        .unwrap()
        .is_err());
        assert_eq!(
            RootBundleIntent::observe_fenced(
                &mut restarted,
                &release.expected_source_sha256,
                &journal
            )
            .unwrap()
            .unwrap(),
            RootBundlePhase::Prepared
        );
        assert!(matches!(
            RootBundleIntent::observe_fenced(&mut restarted, &"f".repeat(64), &journal),
            Err(PgAdmissionError::Unqualified)
        ));
        assert_eq!(
            RootBundleIntent::fixture_fenced_exchange(
                &mut restarted,
                &release.expected_source_sha256,
                &journal,
                false,
                true
            )
            .unwrap()
            .unwrap(),
            RootBundlePhase::Exchanged
        );
        assert_eq!(
            RootBundleIntent::fixture_fenced_exchange(
                &mut restarted,
                &release.expected_source_sha256,
                &journal,
                false,
                true
            )
            .unwrap()
            .unwrap(),
            RootBundlePhase::Exchanged
        );
        assert_eq!(
            fs::read(live.join("ordivon-runtime-deploy")).unwrap(),
            b"new"
        );
        assert_eq!(
            RootBundleIntent::observe_fenced(
                &mut restarted,
                &release.expected_source_sha256,
                &journal
            )
            .unwrap()
            .unwrap(),
            RootBundlePhase::Exchanged
        );
        assert_eq!(
            RootBundleIntent::fixture_fenced_exchange(
                &mut restarted,
                &release.expected_source_sha256,
                &journal,
                true,
                true
            )
            .unwrap()
            .unwrap(),
            RootBundlePhase::RolledBack
        );
        assert_eq!(
            fs::read(live.join("ordivon-runtime-deploy")).unwrap(),
            b"old"
        );
        assert_eq!(
            RootBundleIntent::observe_fenced(
                &mut restarted,
                &release.expected_source_sha256,
                &journal
            )
            .unwrap()
            .unwrap(),
            RootBundlePhase::RolledBack
        );
        assert!(RootBundleIntent::fixture_fenced_exchange(
            &mut restarted,
            &release.expected_source_sha256,
            &journal,
            false,
            true
        )
        .unwrap()
        .is_err());
        assert!(!release_enabled(&mut scratch.admin));
        assert!(matches!(
            restarted.with_release_operator_upgrade_fence(
                &release.expected_source_sha256,
                &format!("sha256:{}", "b".repeat(64)),
                || -> std::io::Result<()> { panic!("wrong intent must not execute") }
            ),
            Err(PgAdmissionError::Unqualified)
        ));
    }
    // Already disabled is not a new upgrade fence or evidence of ownership.
    assert!(matches!(
        owner.fence_release_operator_upgrade(&release.expected_source_sha256, &intent),
        Err(PgAdmissionError::Unqualified)
    ));
    assert!(matches!(
        owner.admit_release_effect(
            &second,
            &second_request,
            Path::new(&second_receipt_path),
            &|| { panic!("revoked admission must not evaluate Workspace") }
        ),
        Err(PgAdmissionError::Unqualified)
    ));
    // Historical replay survives revocation; ordinary work is unaffected.
    assert_eq!(
        owner
            .admit_release_effect(&release, &request, Path::new(&receipt_path), &|| {
                panic!("historical replay after fencing must not re-evaluate Workspace")
            })
            .unwrap(),
        PgAdmissionOutcome::Existing(release.job_id.clone())
    );
    assert!(matches!(
        owner.admit(&payload(
            "ordinary-during-root-upgrade",
            "job-during-root-upgrade",
            "workspace-root-upgrade",
            1
        )),
        Ok(PgAdmissionOutcome::Created(_))
    ));
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn historical_pg_stage_is_not_an_admission_authority() {
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    // Use the real writer DDL and current epoch, not a historical dump: a
    // missing table/constraint/epoch must not be what rejects staged input.
    let mut writer = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    let seed = payload("stage-seed", "job-stage-seed", "stage-workspace", 2);
    assert_eq!(
        writer.admit(&seed).unwrap(),
        PgAdmissionOutcome::Created(seed.job_id.clone())
    );
    let next = payload("stage-new", "job-stage-new", "stage-workspace", 2);
    let tables = [
        "jobs",
        "attempts",
        "idempotency_keys",
        "concurrency_reservations",
        "job_events",
    ];
    let before = tables.map(|table| scratch.count(table));
    assert_eq!(before[0], 1);

    // The first pair is the importer's actual verdict. Each following pair
    // isolates one denial predicate even if the other field appears qualified.
    for (state, permitted) in [
        ("VERIFIED_NON_AUTHORITY", false),
        ("VERIFIED_NON_AUTHORITY", true),
        ("QUALIFIED_WRITER", false),
    ] {
        assert_eq!(
            scratch
                .admin
                .execute(
                    "UPDATE _stage_control SET state=$1,promotion_allowed=$2 WHERE id='source'",
                    &[&state, &permitted],
                )
                .unwrap(),
            1,
        );
        let mut candidate = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
        assert!(
            matches!(candidate.admit(&next), Err(PgAdmissionError::Unqualified)),
            "{state}/{permitted} must reject a new Job before any write"
        );
        assert_eq!(tables.map(|table| scratch.count(table)), before);
    }
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_admission_readback_is_exact_and_never_claims_absence() {
    let dsn = std::env::var("ORDIVON_PG_TEST_DSN")
        .expect("explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification required");
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let a = payload("ack-lost", "job-ack-lost", "ws-ack-lost", 2);
    let mut observer = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    assert_eq!(
        observer.observe_admission(&a).unwrap(),
        PgAdmissionObservation::Inconclusive,
        "absence must not prove that the original COMMIT did not happen"
    );

    let mut writer = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    assert_eq!(
        writer.admit(&a).unwrap(),
        PgAdmissionOutcome::Created(a.job_id.clone())
    );
    // Treat writer COMMIT acknowledgement as lost. Read back on an
    // independent qualified connection without issuing a second write.
    assert_eq!(
        observer.observe_admission(&a).unwrap(),
        PgAdmissionObservation::Confirmed(a.job_id.clone())
    );
    assert_eq!(scratch.count("jobs"), 1);
    assert_eq!(scratch.count("attempts"), 1);
    assert_eq!(scratch.count("job_events"), 3);

    let mut conflicting = a.clone();
    conflicting.request_digest = "sha256:altered-request".into();
    assert_eq!(
        observer.observe_admission(&conflicting).unwrap(),
        PgAdmissionObservation::Inconclusive
    );
    conflicting = a.clone();
    conflicting.operation_digest = "sha256:altered-operation".into();
    assert_eq!(
        observer.observe_admission(&conflicting).unwrap(),
        PgAdmissionObservation::Inconclusive
    );
    conflicting = a.clone();
    conflicting.attempt_id = "attempt-unrelated".into();
    assert_eq!(
        observer.observe_admission(&conflicting).unwrap(),
        PgAdmissionObservation::Inconclusive
    );

    // A missing capacity reservation is independently disqualifying,
    // even while the complete original event sequence remains intact.
    scratch
        .admin
        .execute(
            "DELETE FROM concurrency_reservations WHERE attempt_id=$1",
            &[&a.attempt_id],
        )
        .unwrap();
    assert_eq!(
        observer.observe_admission(&a).unwrap(),
        PgAdmissionObservation::Inconclusive
    );
    scratch.admin.execute(
            "INSERT INTO concurrency_reservations(reservation_id,attempt_id,global_limit,state,acquired_at_ms,state_observed_at_ms) VALUES($1,$2,$3,'active',$4,$4)",
            &[&a.reservation_id,&a.attempt_id,&i64::from(a.global_limit),&a.created_at_ms],
        ).unwrap();
    assert_eq!(
        observer.observe_admission(&a).unwrap(),
        PgAdmissionObservation::Confirmed(a.job_id.clone()),
        "restoring the original reservation must restore the complete witness"
    );

    // Conversely, the key/Job/Attempt/reservation rows are not sufficient
    // without all original admission events.
    scratch
        .admin
        .execute(
            "DELETE FROM job_events WHERE job_id=$1 AND event_sequence=2",
            &[&a.job_id],
        )
        .unwrap();
    assert_eq!(
        observer.observe_admission(&a).unwrap(),
        PgAdmissionObservation::Inconclusive
    );
    assert_eq!(scratch.count("jobs"), 1);
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_clean_epoch_needs_no_old_sqlite_requests() {
    let dsn = std::env::var("ORDIVON_PG_TEST_DSN")
        .expect("explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification required");
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let mut pg = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    // This was an old SQLite request ID, but the owner explicitly
    // retired all old history. In a NEW PG epoch it is simply a new key.
    let request = payload("formerly-old-key", "new-pg-job", "new-workspace", 2);
    assert_eq!(
        pg.admit(&request).unwrap(),
        PgAdmissionOutcome::Created(request.job_id.clone())
    );
    assert_eq!(
        pg.admit(&request).unwrap(),
        PgAdmissionOutcome::Existing(request.job_id.clone())
    );
    let mut changed = request.clone();
    // A changed resolved physical Operation cannot redefine an existing
    // request key: the original replay is valid even after source drift.
    changed.operation_digest = "sha256:different-current-epoch-operation".into();
    assert_eq!(
        pg.admit(&changed).unwrap(),
        PgAdmissionOutcome::Existing(request.job_id.clone())
    );
    changed.request_digest = "sha256:different-current-epoch-request".into();
    assert!(matches!(
        pg.admit(&changed),
        Err(PgAdmissionError::IdempotencyConflict)
    ));
    assert_eq!(scratch.count("jobs"), 1);
    assert_eq!(scratch.count("attempts"), 1);
    assert_eq!(scratch.count("concurrency_reservations"), 1);
    assert_eq!(scratch.count("job_events"), 3);
}

/// Distinct queued admissions conserve durable identity without claiming
/// physical allocation or imposing the historical SQLite global slot cap.
#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_sixteen_distinct_concurrent_admissions_conserve_queued_identity() {
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let gate = Arc::new(Barrier::new(17));
    let tasks = (0..16)
        .map(|n| {
            let store = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
            let request = payload(
                &format!("distinct-request-{n}"),
                &format!("distinct-job-{n}"),
                &format!("distinct-workspace-{n}"),
                16,
            );
            (store, request)
        })
        .collect::<Vec<_>>();
    let workers = tasks
        .into_iter()
        .map(|(mut store, request)| {
            let gate = gate.clone();
            thread::spawn(move || {
                gate.wait();
                let result = store.admit(&request);
                (request, result)
            })
        })
        .collect::<Vec<_>>();
    gate.wait();
    let mut committed = Vec::new();
    let mut aborted = Vec::new();
    for worker in workers {
        let (request, result) = worker.join().unwrap();
        match result {
            Ok(PgAdmissionOutcome::Created(id)) => {
                assert_eq!(id, request.job_id);
                committed.push(request);
            }
            Err(PgAdmissionError::Database(error))
                if error.code() == Some(&postgres::error::SqlState::T_R_SERIALIZATION_FAILURE) =>
            {
                // Explicit pre-COMMIT abort only; UNKNOWN is never retried.
                aborted.push(request);
            }
            unexpected => panic!("unexpected distinct admission result: {unexpected:?}"),
        }
    }
    let known = committed.len() as i64;
    eprintln!(
        "DISTINCT_CONCURRENT_INITIAL created={known} known_aborted={}",
        aborted.len()
    );
    assert_eq!(committed.len() + aborted.len(), 16);
    for table in [
        "jobs",
        "attempts",
        "idempotency_keys",
        "concurrency_reservations",
    ] {
        assert_eq!(scratch.count(table), known, "{table}");
    }
    assert_eq!(scratch.count("job_events"), 3 * known);
    assert_eq!(scratch.count("job_allocations"), 0);
    let mut store = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    // Reuse the independent readback contract before any second write.
    let mut observer = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    for request in &committed {
        assert_eq!(
            observer.observe_admission(request).unwrap(),
            PgAdmissionObservation::Confirmed(request.job_id.clone())
        );
    }
    for request in &aborted {
        assert_eq!(
            observer.observe_admission(request).unwrap(),
            PgAdmissionObservation::Inconclusive
        );
    }
    for request in aborted {
        assert_eq!(
            store.admit(&request).unwrap(),
            PgAdmissionOutcome::Created(request.job_id.clone())
        );
        committed.push(request);
    }
    // The old cap was a slot constraint. PG admission creates queued intent.
    let next = payload(
        "distinct-request-16",
        "distinct-job-16",
        "distinct-workspace-16",
        16,
    );
    assert_eq!(
        store.admit(&next).unwrap(),
        PgAdmissionOutcome::Created(next.job_id.clone())
    );
    committed.push(next);
    for request in &committed {
        assert_eq!(
            store.admit(request).unwrap(),
            PgAdmissionOutcome::Existing(request.job_id.clone())
        );
    }
    for table in [
        "jobs",
        "attempts",
        "idempotency_keys",
        "concurrency_reservations",
    ] {
        assert_eq!(scratch.count(table), 17, "{table}");
    }
    assert_eq!(scratch.count("job_events"), 51);
    assert_eq!(scratch.count("job_allocations"), 0);
    let active: i64 = scratch
        .admin
        .query_one(
            "SELECT count(*) FROM concurrency_reservations WHERE state='active'",
            &[],
        )
        .unwrap()
        .get(0);
    assert_eq!(active, 17);
    eprintln!("DISTINCT_CONSERVATION_PASS jobs=17 attempts=17 keys=17 reservations=17 events=51 allocations=0");
    for request in &committed {
        assert_eq!(
            observer.observe_admission(request).unwrap(),
            PgAdmissionObservation::Confirmed(request.job_id.clone())
        );
    }
    // A valid foreign Attempt ID is insufficient for the event's Job.
    // The ordinary replay and cardinality projection do not witness this.
    let a = &committed[0];
    let b = &committed[1];
    assert_ne!(a.attempt_id, b.attempt_id);
    assert_eq!(
        scratch
            .admin
            .execute(
                "UPDATE job_events SET attempt_id=$1 WHERE job_id=$2 AND event_sequence=2",
                &[&b.attempt_id, &a.job_id],
            )
            .unwrap(),
        1
    );
    for table in [
        "jobs",
        "attempts",
        "idempotency_keys",
        "concurrency_reservations",
    ] {
        assert_eq!(scratch.count(table), 17, "{table}");
    }
    assert_eq!(scratch.count("job_events"), 51);
    assert_eq!(scratch.count("job_allocations"), 0);
    assert_eq!(
        store.admit(a).unwrap(),
        PgAdmissionOutcome::Existing(a.job_id.clone())
    );
    assert_eq!(
        observer.observe_admission(a).unwrap(),
        PgAdmissionObservation::Inconclusive,
        "same cardinality and successful replay must not qualify a foreign event subject"
    );
    assert_eq!(
        observer.observe_admission(b).unwrap(),
        PgAdmissionObservation::Confirmed(b.job_id.clone())
    );
    assert_eq!(
        scratch
            .admin
            .execute(
                "UPDATE job_events SET attempt_id=$1 WHERE job_id=$2 AND event_sequence=2",
                &[&a.attempt_id, &a.job_id],
            )
            .unwrap(),
        1
    );
    assert_eq!(
        observer.observe_admission(a).unwrap(),
        PgAdmissionObservation::Confirmed(a.job_id.clone())
    );
    eprintln!("DISTINCT_EXACT_IDENTITY_PASS 17/17; CROSS_JOB_EVENT_COUNTERMODEL_REJECTED");
}

#[test]
#[ignore = "requires explicit ORDIVON_PG_TEST_DSN physical PostgreSQL qualification"]
fn pg18_concurrent_duplicate_never_creates_second_job() {
    use std::time::Instant;

    let dsn = physical_pg_test_dsn();
    for (round, width) in [2, 4, 8, 4, 8, 2, 4, 8].into_iter().enumerate() {
        let mut scratch = Scratch::new(&dsn);
        scratch.qualify();
        let gate = Arc::new(Barrier::new(width + 1));
        let clock = Instant::now();
        let workers: Vec<_> = (0..width)
            .map(|n| {
                let mut store = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
                let request = payload("same-key", &format!("job-{n}"), "workspace-one", 2);
                let gate = gate.clone();
                thread::spawn(move || {
                    gate.wait();
                    let call = clock.elapsed().as_nanos() as u64;
                    let result = store.admit(&request);
                    let returned = clock.elapsed().as_nanos() as u64;
                    (n, request, call, returned, result)
                })
            })
            .collect();
        gate.wait();
        let mut history = Vec::new();
        let mut winner = None;
        let mut returned_ids = Vec::new();
        let mut requests = Vec::new();
        for worker in workers {
            let (client, request, call, returned, result) = worker.join().unwrap();
            let (kind, id) = match result {
                Ok(PgAdmissionOutcome::Created(id)) => {
                    assert_eq!(id, request.job_id);
                    assert!(winner.replace(request.clone()).is_none());
                    ("created", Some(id))
                }
                Ok(PgAdmissionOutcome::Existing(id)) => ("existing", Some(id)),
                Err(PgAdmissionError::Database(error))
                    if error.code()
                        == Some(&postgres::error::SqlState::T_R_SERIALIZATION_FAILURE) =>
                {
                    ("aborted", None)
                }
                unexpected => panic!("unsafe concurrent admission result: {unexpected:?}"),
            };
            if let Some(id) = &id {
                returned_ids.push(id.clone());
            }
            history.push(serde_json::json!({
                "client": client, "call": call, "returned": returned,
                "input": request.job_id, "kind": kind, "id": id
            }));
            requests.push(request);
        }
        let winner = winner.expect("one committed admission");
        assert!(returned_ids.iter().all(|id| id == &winner.job_id));
        for table in [
            "jobs",
            "idempotency_keys",
            "attempts",
            "concurrency_reservations",
        ] {
            assert_eq!(scratch.count(table), 1, "round {round}: {table}");
        }
        assert_eq!(scratch.count("job_events"), 3);
        // Independent fresh connection qualifies the exact immutable identity.
        let mut reader = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
        let call = clock.elapsed().as_nanos() as u64;
        assert_eq!(
            reader.observe_admission(&winner).unwrap(),
            PgAdmissionObservation::Confirmed(winner.job_id.clone())
        );
        let returned = clock.elapsed().as_nanos() as u64;
        history.push(serde_json::json!({
            "client": width, "call": call, "returned": returned,
            "input": "", "kind": "read", "id": winner.job_id
        }));
        // All callers can replay the same semantic request only after the
        // durable winner is known; do not retry an UNKNOWN commit.
        for (client, request) in requests.iter().enumerate() {
            let call = clock.elapsed().as_nanos() as u64;
            let result = reader.admit(request).unwrap();
            let returned = clock.elapsed().as_nanos() as u64;
            let PgAdmissionOutcome::Existing(id) = result else {
                panic!("replay created a second identity");
            };
            assert_eq!(id, winner.job_id);
            history.push(serde_json::json!({
                "client": client, "call": call, "returned": returned,
                "input": request.job_id, "kind": "existing", "id": id
            }));
        }
        assert_eq!(scratch.count("job_events"), 3);
        eprintln!(
            "PG_ADMISSION_HISTORY {}",
            serde_json::json!({
                "round": round, "width": width, "operations": history
            })
        );
    }
}
