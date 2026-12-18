//! Native Windows PG drain, terminal and Artifact consumer tests.
use super::*;

/// Physical SQL qualification of the SAME existing Job event writer.
/// This does not simulate a kernel witness or install a Windows PG binary:
/// caller-side native Win32 qualification is independently required.
#[test]
#[ignore = "requires explicit disposable ORDIVON_PG_TEST_DSN PostgreSQL instance"]
fn windows_native_drain_event_is_current_attempt_fenced_and_never_terminal_on_its_own() {
    use crate::pg_admission::{PgNativeWindowsDrainInput, PgNativeWindowsDrainOutcome};
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let mut input = payload(
        "win-native-drain-r1",
        "job-win-native-drain-r1",
        "workspace-win-native-drain-r1",
        2,
    );
    input.launch_token_digest = format!("sha256:{}", "b".repeat(64));
    let request_digest = format!("sha256:{}", "c".repeat(64));
    let mut owner = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    assert!(matches!(
        owner.admit(&input).unwrap(),
        PgAdmissionOutcome::Created(_)
    ));
    allocate_fixture(&mut scratch, &input);
    // Only test fixture moves the record to a native issued state.
    // The real caller must pass through immutable bundle + issue fences.
    owner.client.execute(
        "UPDATE attempts SET state='starting',bundle_digest=$1,row_version=row_version+1              WHERE attempt_id=$2",
        &[&request_digest, &input.attempt_id],
    ).unwrap();
    let row_version: i64 = owner
        .client
        .query_one(
            "SELECT row_version FROM attempts WHERE attempt_id=$1",
            &[&input.attempt_id],
        )
        .unwrap()
        .get(0);
    let native = PgNativeWindowsDrainInput {
        job_id: input.job_id.clone(),
        attempt_id: input.attempt_id.clone(),
        expected_row_version: row_version,
        expected_source_sha256: "a".repeat(64),
        launch_token_digest: input.launch_token_digest.clone(),
        request_digest: request_digest.clone(),
        result_digest: format!("sha256:{}", "d".repeat(64)),
        launcher_process_id: 1244,
        launcher_creation_file_time: 8192000,
        observed_at_ms: input.created_at_ms + 9,
    };
    assert!(!owner.qualified_native_windows_drain(&native).unwrap());
    let mut stale = native.clone();
    stale.expected_row_version += 1;
    assert!(matches!(
        owner.record_native_windows_drain(&stale),
        Err(PgAdmissionError::Blocked)
    ));
    let mut wrong_source = native.clone();
    wrong_source.expected_source_sha256 = "0".repeat(64);
    assert!(matches!(
        owner.record_native_windows_drain(&wrong_source),
        Err(PgAdmissionError::Unqualified)
    ));
    assert_eq!(
        owner.record_native_windows_drain(&native).unwrap(),
        PgNativeWindowsDrainOutcome::Committed(input.job_id.clone()),
    );
    assert_eq!(
        owner.record_native_windows_drain(&native).unwrap(),
        PgNativeWindowsDrainOutcome::Existing(input.job_id.clone()),
    );
    assert!(owner.qualified_native_windows_drain(&native).unwrap());
    // Simulate a new Runtime connection after loss of the original ACK:
    // journal durability, NOT the original in-memory observation time,
    // is the recovery truth. Reconciliation can continue after restart.
    let mut reopened = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    let mut after_restart = native.clone();
    after_restart.observed_at_ms += 1000;
    assert!(reopened
        .qualified_native_windows_drain(&after_restart)
        .unwrap());
    assert!(matches!(
        reopened
            .record_native_windows_drain(&after_restart)
            .unwrap(),
        PgNativeWindowsDrainOutcome::Existing(_)
    ));
    let mut incorrect = native.clone();
    incorrect.launcher_process_id += 1;
    assert!(!owner.qualified_native_windows_drain(&incorrect).unwrap());
    assert!(matches!(
        owner.record_native_windows_drain(&incorrect),
        Err(PgAdmissionError::IdempotencyConflict)
    ));
    assert_eq!(scratch.count("artifacts"), 0);
    assert_eq!(scratch.count("job_events"), 4); // 3 admission + 1 native
    let attempt: String = owner
        .client
        .query_one(
            "SELECT state FROM attempts WHERE attempt_id=$1",
            &[&input.attempt_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(attempt, "starting");
    let resolution: Option<String> = owner
        .client
        .query_one(
            "SELECT resolution FROM jobs WHERE job_id=$1",
            &[&input.job_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(resolution, None);
    let reserved: String = owner
        .client
        .query_one(
            "SELECT state FROM concurrency_reservations WHERE attempt_id=$1",
            &[&input.attempt_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(reserved, "active");
    scratch
        .admin
        .execute(
            "UPDATE jobs SET current_attempt_id=NULL WHERE job_id=$1",
            &[&input.job_id],
        )
        .unwrap();
    assert!(!owner.qualified_native_windows_drain(&native).unwrap());
    // Even if a malicious/buggy database writer edits a journal event,
    // a digest mismatch must no longer qualify native terminal evidence.
    scratch.admin.execute(
        "UPDATE job_events SET detail_json='{}' WHERE job_id=$1 AND event_type='WINDOWS_NATIVE_JOB_DRAIN_OBSERVED'",
        &[&input.job_id],
    ).unwrap();
    assert!(!reopened
        .qualified_native_windows_drain(&after_restart)
        .unwrap());
}

/// Full DB/Artifact *consumer* test, with synthetic Win32 prerequisite.
/// Native original JobObject/pipe evidence is tested on Windows separately:
/// this verifies that the existing PG Writer never substitutes an event
/// for a terminal but DOES atomically register the correct native Result
/// and output bytes after the qualified event and bounded parser agree.
#[test]
#[ignore = "requires explicit disposable ORDIVON_PG_TEST_DSN PostgreSQL instance"]
fn windows_pg_native_journal_and_result_reach_one_verified_terminal_with_artifacts() {
    for (status, exit_code, state, reason) in [
        (
            "COMPLETED",
            0,
            "succeeded",
            "WINDOWS_NATIVE_TARGET_SUCCEEDED",
        ),
        ("FAILED", 1, "failed", "WINDOWS_NATIVE_TARGET_FAILED"),
    ] {
        verify_windows_pg_terminal_result(status, exit_code, state, reason);
    }
}

fn verify_windows_pg_terminal_result(status: &str, exit_code: i32, state: &str, reason: &str) {
    use crate::pg_readback::PgJobReadback;
    use crate::pg_windows_evidence::{
        inspect_windows_pg_bundle, terminal::prepare_windows_terminal, PgWindowsWitnessIdentity,
    };
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let temp = tempfile::tempdir().unwrap();
    let mut input = payload(
        "winpg-physical-result-r50",
        "job-winpg-native-terminal-r50",
        "workspace-winpg-native-terminal-r50",
        2,
    );
    let id = PgWindowsWitnessIdentity {
        job_id: input.job_id.clone(),
        attempt_id: input.attempt_id.clone(),
        launch_token_digest: format!("sha256:{}", "a".repeat(64)),
        request_digest: format!("sha256:{}", "b".repeat(64)),
        launcher_image_digest: format!("sha256:{}", "c".repeat(64)),
        stdout_limit_bytes: 4096,
        stderr_limit_bytes: 4096,
    };
    let store = temp.path().join("store");
    let workspace = temp.path().join("workspace");
    let bundle = store.join("pg-attempts").join(&id.attempt_id);
    std::fs::create_dir_all(&bundle).unwrap();
    std::fs::create_dir_all(&workspace).unwrap();
    input.launch_token_digest = id.launch_token_digest.clone();
    input.bundle_path = bundle.to_string_lossy().into_owned();
    input.unit_name = format!("Ordivon.{}", id.attempt_id);
    input.execution_plan_json = serde_json::json!({
        "schemaVersion":1, "workspaceId":input.workspace_id, "workspacePath":workspace,
        "cwd":workspace, "sourceRevision":"isolated", "principal":input.principal,
        "executable":std::env::current_exe().unwrap(), "executableDigest":"test",
        "timeoutMs":5000, "executionTarget":"windows_native",
        "stdoutLimitBytes":id.stdout_limit_bytes, "stderrLimitBytes":id.stderr_limit_bytes,
    })
    .to_string();
    input.execution_plan_digest = format!(
        "sha256:{}",
        hex::encode(Sha256::digest(input.execution_plan_json.as_bytes()))
    );
    input.workspace_snapshot_json = serde_json::json!({
        "executionProvider":{"contract":"windows_native_launcher_v1",
            "executableDigest":id.launcher_image_digest}
    })
    .to_string();
    let mut db = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    assert!(matches!(
        db.admit(&input).unwrap(),
        PgAdmissionOutcome::Created(_)
    ));
    allocate_fixture(&mut scratch, &input);
    // Record the real durable dispatch boundary. The Win32 receipts below
    // are still synthetic: no OS process is launched by this test.
    let source = input.expected_source_sha256.clone();
    let now = input.created_at_ms;
    let ready = db
        .commit_bundle_ready_pg(&PgBundleReady {
            attempt_id: id.attempt_id.clone(),
            expected_row_version: 0,
            bundle_digest: id.request_digest.clone(),
            observed_at_ms: now + 1,
            expected_source_sha256: source.clone(),
        })
        .unwrap();
    let version = db
        .mark_dispatch_issued_pg(
            &PgDispatchIssued {
                attempt_id: id.attempt_id.clone(),
                expected_row_version: ready,
                expected_bundle_digest: id.request_digest.clone(),
                observed_at_ms: now + 2,
                expected_source_sha256: source.clone(),
            },
            None,
            None,
        )
        .unwrap();
    let stdout = b"PG_TERMINAL_RESULT_R50";
    let stderr = b"";
    std::fs::write(bundle.join("stdout.log"), stdout).unwrap();
    std::fs::write(bundle.join("stderr.log"), stderr).unwrap();
    let hash = |v: &[u8]| format!("sha256:{}", hex::encode(Sha256::digest(v)));
    let write = |file: &str, value: serde_json::Value| {
        std::fs::write(bundle.join(file), serde_json::to_vec(&value).unwrap()).unwrap();
    };
    write(
        "windows-launcher-start.json",
        serde_json::json!({
            "schemaVersion":1,"jobId":id.job_id,"attemptId":id.attempt_id,
            "launchTokenDigest":id.launch_token_digest,"requestDigest":id.request_digest,
            "launcherImageDigest":id.launcher_image_digest,"jobName":input.unit_name,
            "launcherProcessId":200,"launcherProcessCreationTimeFileTime":300,"observedUnixMs":now + 3
        }),
    );
    write(
        "windows-start.json",
        serde_json::json!({
            "schemaVersion":1,"jobId":id.job_id,"attemptId":id.attempt_id,
            "launchTokenDigest":id.launch_token_digest,"requestDigest":id.request_digest,
            "launcherImageDigest":id.launcher_image_digest,"jobName":input.unit_name,
            "launcherProcessId":200,"launcherProcessCreationTimeFileTime":300,"observedUnixMs":now + 4,
            "processId":400,"processCreationTimeFileTime":500
        }),
    );
    write(
        "result.json",
        serde_json::json!({
            "schemaVersion":1,"jobId":id.job_id,"attemptId":id.attempt_id,
            "taskId":id.attempt_id,"launchTokenDigest":id.launch_token_digest,
            "status":status,"exitCode":exit_code,"timedOut":false,"runtimeOwnerLost":false,
            "startedUnixMs":now + 4,"finishedUnixMs":now + 5,
            "stdout":{"fileName":"stdout.log","digest":hash(stdout),"retainedBytes":stdout.len(),"truncated":false},
            "stderr":{"fileName":"stderr.log","digest":hash(stderr),"retainedBytes":stderr.len(),"truncated":false}
        }),
    );
    let witness = inspect_windows_pg_bundle(&bundle, &id).unwrap();
    let result_digest = witness.result_digest.clone().unwrap();
    let native = PgNativeWindowsDrainInput {
        job_id: id.job_id.clone(),
        attempt_id: id.attempt_id.clone(),
        expected_row_version: version,
        expected_source_sha256: source.clone(),
        launch_token_digest: id.launch_token_digest.clone(),
        request_digest: id.request_digest.clone(),
        result_digest,
        launcher_process_id: 200,
        launcher_creation_file_time: 300,
        observed_at_ms: now + 6,
    };
    assert!(!db.qualified_native_windows_drain(&native).unwrap());
    assert!(matches!(
        db.record_native_windows_drain(&native).unwrap(),
        PgNativeWindowsDrainOutcome::Committed(_)
    ));
    // Native event is NOT terminal; PG capacity remains reserved.
    assert_eq!(scratch.count("artifacts"), 0);
    let (terminal, artifacts) =
        prepare_windows_terminal(&bundle, &id, &witness, &source, version).unwrap();
    assert_eq!(terminal.terminal_state, state);
    assert_eq!(terminal.exit_code, Some(exit_code));
    assert_eq!(terminal.reason_code, reason);
    assert_eq!(artifacts.len(), 3);
    assert_eq!(artifacts[0].byte_length, stdout.len() as i64);
    // Direct Windows native terminal writer *without* a journal can no
    // longer be authorized by merely having the target Result bytes.
    // First physically remove the event only in this disposable test PG
    // schema, verify the very same CAS rejects it, restore original event
    // from the qualified API, then continue to exact terminal.
    let saved_event=db.client.query_one(
        "SELECT event_id,event_sequence,event_type,origin,previous_state,new_state,reason_code,detail_json,detail_digest,observed_at_ms FROM job_events WHERE attempt_id=$1 AND event_type='WINDOWS_NATIVE_JOB_DRAIN_OBSERVED'",
        &[&id.attempt_id],
    ).unwrap();
    db.client.execute(
        "DELETE FROM job_events WHERE attempt_id=$1 AND event_type='WINDOWS_NATIVE_JOB_DRAIN_OBSERVED'",
        &[&id.attempt_id],
    ).unwrap();
    assert!(matches!(
        db.commit_terminal_with_artifacts(&terminal, &artifacts),
        Err(PgAdmissionError::Blocked)
    ));
    assert_eq!(scratch.count("artifacts"), 0);
    db.client.execute(
        "INSERT INTO job_events(event_id,job_id,attempt_id,event_sequence,event_type,origin,previous_state,new_state,reason_code,detail_json,detail_digest,observed_at_ms) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
        &[&saved_event.get::<_,String>(0),&id.job_id,&id.attempt_id,
          &saved_event.get::<_,i64>(1),&saved_event.get::<_,String>(2),
          &saved_event.get::<_,String>(3),&saved_event.get::<_,Option<String>>(4),
          &saved_event.get::<_,Option<String>>(5),&saved_event.get::<_,String>(6),
          &saved_event.get::<_,String>(7),&saved_event.get::<_,String>(8),
          &saved_event.get::<_,i64>(9)],
    ).unwrap();
    // Actual R8 donor carried a Linux ".service" unit_name despite a
    // Windows-native executionProvider. Even with a genuine event, this
    // shape must fail closed before source promotion.
    db.client
        .execute(
            "UPDATE attempts SET unit_name='ordivon-pg-wrong-native.service' WHERE attempt_id=$1",
            &[&id.attempt_id],
        )
        .unwrap();
    assert!(matches!(
        db.commit_terminal_with_artifacts(&terminal, &artifacts),
        Err(PgAdmissionError::Blocked)
    ));
    db.client
        .execute(
            "UPDATE attempts SET unit_name=$1 WHERE attempt_id=$2",
            &[&input.unit_name, &id.attempt_id],
        )
        .unwrap();
    let mut stale = terminal.clone();
    stale.expected_row_version += 1;
    assert!(matches!(
        db.commit_terminal_with_artifacts(&stale, &artifacts),
        Err(PgAdmissionError::Blocked)
    ));
    assert_eq!(scratch.count("artifacts"), 0);
    let mut recovered = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    assert!(recovered.qualified_native_windows_drain(&native).unwrap());
    // One server-confirmed rollback at COMMIT, not a lost acknowledgement.
    // Sequences survive rollback; the second transaction must re-enter the CAS.
    scratch
        .admin
        .batch_execute(
            "CREATE SEQUENCE terminal_commit_calls;
         CREATE FUNCTION abort_first_terminal() RETURNS trigger LANGUAGE plpgsql AS $$
         BEGIN
             IF nextval('terminal_commit_calls') = 1 THEN
                 RAISE EXCEPTION SQLSTATE '40001';
             END IF;
             RETURN NEW;
         END; $$;
         CREATE CONSTRAINT TRIGGER first_terminal AFTER INSERT ON job_events
         DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.event_type='JOB_TERMINAL')
         EXECUTE FUNCTION abort_first_terminal();",
        )
        .unwrap();
    assert_eq!(
        recovered
            .commit_terminal_with_artifacts(&terminal, &artifacts)
            .unwrap(),
        PgTerminalOutcome::Committed(id.job_id.clone())
    );
    assert_eq!(
        scratch
            .admin
            .query_one("SELECT last_value FROM terminal_commit_calls", &[])
            .unwrap()
            .get::<_, i64>(0),
        2
    );
    assert_eq!(scratch.count("artifacts"), 3);
    assert!(matches!(
        recovered.observe_job_readonly(&id.job_id,&source).unwrap(),
        PgJobReadback::Observed(snapshot)
            if snapshot.resolution.as_deref()==Some(state)
               && snapshot.attempt_state==state
               && snapshot.reservation_state=="released"
               && snapshot.current_attempt_id.is_none()
               && snapshot.result_digest.as_deref()==Some(terminal.result_digest.as_str())
    ));
    assert_eq!(
        recovered
            .commit_terminal_with_artifacts(&terminal, &artifacts)
            .unwrap(),
        PgTerminalOutcome::Existing(id.job_id.clone()),
    );
    assert_eq!(
        recovered.admit(&input).unwrap(),
        PgAdmissionOutcome::Existing(id.job_id.clone()),
    );
    #[cfg(target_os = "linux")]
    if exit_code == 1 {
        use crate::runtime::{
            JobCancelRequest, JobObserveRequest, JobObserveWaitUntil, JobResolution,
            RuntimeDeliveryDisposition,
        };
        let rt = super::settlement_projection_cases::projection_runtime(
            &mut scratch,
            &store,
            &workspace,
            std::path::Path::new("/usr/bin/true"),
        );
        let projected = rt
            .observe(
                &input.principal,
                &JobObserveRequest {
                    schema_version: 1,
                    job_id: id.job_id.clone(),
                    wait_ms: 0,
                    wait_until: JobObserveWaitUntil::Terminal,
                    stdout_tail_bytes: 4096,
                    stderr_tail_bytes: 4096,
                    stdout_offset: None,
                    stderr_offset: None,
                },
            )
            .unwrap();
        assert!(projected.execution_terminal && projected.result_available);
        assert_eq!(
            projected.attempt_id.as_deref(),
            Some(id.attempt_id.as_str())
        );
        assert_eq!(projected.exit_code, Some(1));
        assert_eq!(projected.execution_disposition, Some(JobResolution::Failed));
        assert_eq!(projected.execution_reason_code.as_deref(), Some(reason));
        assert_eq!(
            projected.delivery_disposition,
            RuntimeDeliveryDisposition::Committed,
        );
        assert!(!projected.recovery_required);
        assert_eq!(
            rt.cancel(
                &input.principal,
                &JobCancelRequest {
                    schema_version: 1,
                    job_id: id.job_id.clone(),
                },
            )
            .unwrap(),
            projected,
        );
    }
    for event in ["DISPATCH_ISSUED", "PROCESS_EXITED", "JOB_TERMINAL"] {
        assert_eq!(
            scratch.count(&format!("job_events WHERE event_type='{event}'")),
            1,
            "{status} replay must not duplicate {event}",
        );
    }
    assert_eq!(scratch.count("attempts"), 1);
    assert_eq!(
        scratch.count("job_events WHERE event_type='STOP_REQUESTED'"),
        0
    );
    // Strong readback checks process and terminal event digests, not merely
    // an SQL state string. This remains an SQL consumer test, NOT OS proof.
    let digest: &str = &terminal.result_digest;
    assert_eq!(
        digest,
        hash(&std::fs::read(bundle.join("result.json")).unwrap())
    );
}

/// One real native Windows process / one real PG18 Job / verified Artifacts.
/// This test is excluded from ordinary CI because it needs an explicitly
/// isolated Windows PostgreSQL DSN and an exact built Launcher executable.
/// No production SCM, schema, Gateway, or old Windows SQLite is touched.
#[cfg(windows)]
#[test]
#[ignore = "requires isolated Windows PG18 DSN, original Launcher and physical Win32 kernel"]
fn winpg_native_real_launcher_and_postgres_same_attempt_terminal_artifact() {
    run_winpg_native_real_attempt(false, false);
}
#[cfg(windows)]
#[test]
#[ignore = "requires isolated Windows PG18 DSN, original Launcher and physical Win32 kernel"]
fn winpg_native_wrong_peer_cannot_journal_or_terminal() {
    run_winpg_native_real_attempt(true, false);
}
#[cfg(windows)]
#[test]
#[ignore = "requires isolated Windows PG18 DSN, original Launcher and physical Win32 kernel"]
fn winpg_native_cancel_after_target_start_preserves_pg_terminal_artifact() {
    run_winpg_native_real_attempt(false, true);
}
#[cfg(windows)]
fn run_winpg_native_real_attempt(force_wrong_peer: bool, cancel_after_start: bool) {
    use crate::pg_readback::PgJobReadback;
    use crate::pg_windows_evidence::{
        reconcile_admitted_windows_pg_terminal, PgWindowsWitnessIdentity,
    };
    use std::{
        path::PathBuf,
        process::{Command, Stdio},
        time::{Duration, Instant},
    };
    use windows_sys::Win32::{
        Foundation::{CloseHandle, FILETIME},
        System::Threading::{GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION},
    };
    let dsn = physical_pg_test_dsn();
    let launcher = PathBuf::from(
        std::env::var("ORDIVON_WINPG_TEST_LAUNCHER")
            .expect("explicit original C# Launcher candidate required"),
    );
    let private_root = PathBuf::from(
        std::env::var("ORDIVON_WINPG_TEST_ROOT")
            .expect("explicit own disposable Windows test Workspace required"),
    );
    assert!(launcher.is_file());
    assert!(private_root.is_dir());
    let image = crate::universal::sha256_file(&launcher).expect("exact original binary SHA-256");
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let store_root = tempfile::tempdir_in(private_root).expect("isolated native PG store");
    let unique = Uuid::now_v7().simple();
    let job = format!("job-winpg-native-real-{unique}");
    let attempt = format!("attempt-winpg-native-real-{unique}");
    let bundle = store_root.path().join("pg-attempts").join(&attempt);
    std::fs::create_dir_all(&bundle).unwrap();
    let mut input = payload(
        &format!("winpg-{unique}"),
        &job,
        &format!("workspace-native-{unique}"),
        2,
    );
    input.attempt_id = attempt.clone();
    input.reservation_id = format!("reservation-winpg-{unique}");
    input.launch_token_digest = format!("sha256:{}", "a".repeat(64));
    input.bundle_path = bundle.to_string_lossy().into_owned();
    input.unit_name = format!("Ordivon.{attempt}");
    let request = b"{}";
    std::fs::write(bundle.join("request.json"), request)
        .expect("immutable synthetic launch request bytes");
    let request_digest = format!("sha256:{}", hex::encode(Sha256::digest(request)));
    let source = "a".repeat(64);
    let id = PgWindowsWitnessIdentity {
        job_id: job.clone(),
        attempt_id: attempt.clone(),
        launch_token_digest: input.launch_token_digest.clone(),
        request_digest: request_digest.clone(),
        launcher_image_digest: image,
        stdout_limit_bytes: 4096,
        stderr_limit_bytes: 4096,
    };
    let exe = PathBuf::from(std::env::var("SystemRoot").unwrap_or_else(|_| "C:\\Windows".into()))
        .join("System32")
        .join("cmd.exe");
    assert!(exe.is_file());
    let workspace = tempfile::tempdir().unwrap();
    let rt = super::settlement_projection_cases::projection_runtime(
        &mut scratch,
        store_root.path(),
        workspace.path(),
        &launcher,
    );
    input.execution_plan_json = serde_json::json!({
        "schemaVersion":1, "workspaceId":input.workspace_id, "workspacePath":workspace.path(),
        "sourceRevision":"isolated", "cwd":bundle,"executable":exe,
        "executableDigest":crate::universal::sha256_file(&exe).unwrap(), "timeoutMs":17000,
        "principal":input.principal, "executionTarget":"windows_native",
        "stdoutLimitBytes":id.stdout_limit_bytes,
        "stderrLimitBytes":id.stderr_limit_bytes,
    })
    .to_string();
    input.execution_plan_digest = format!(
        "sha256:{}",
        hex::encode(Sha256::digest(input.execution_plan_json.as_bytes()))
    );
    input.workspace_snapshot_json = serde_json::json!({
        "executionProvider":{"contract":"windows_native_launcher_v1",
            "executableDigest":id.launcher_image_digest}
    })
    .to_string();
    let mut db = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
    assert!(matches!(
        db.admit(&input).unwrap(),
        PgAdmissionOutcome::Created(_)
    ));
    allocate_fixture(&mut scratch, &input);
    let ver = db
        .commit_bundle_ready_pg(&PgBundleReady {
            attempt_id: attempt.clone(),
            expected_row_version: 0,
            bundle_digest: request_digest.clone(),
            observed_at_ms: input.created_at_ms + 1,
            expected_source_sha256: source.clone(),
        })
        .unwrap();
    assert_eq!(ver, 1);
    assert_eq!(
        db.mark_dispatch_issued_pg(
            &PgDispatchIssued {
                attempt_id: attempt.clone(),
                expected_row_version: ver,
                expected_bundle_digest: request_digest.clone(),
                observed_at_ms: input.created_at_ms + 2,
                expected_source_sha256: source.clone(),
            },
            None,
            None
        )
        .unwrap(),
        2
    );
    assert!(reconcile_admitted_windows_pg_terminal(
        &mut db,
        &source,
        "wrong-principal",
        &job,
        store_root.path()
    )
    .is_err());
    assert!(!reconcile_admitted_windows_pg_terminal(
        &mut db,
        &source,
        &input.principal,
        &job,
        store_root.path()
    )
    .unwrap());
    let stdout = bundle.join("launcher-piped-stdout.txt");
    let stderr = bundle.join("launcher-piped-stderr.txt");
    // The Launcher now opens its owner before starting the target. PID+1
    // may be absent or belong to an unrelated application. Keep a distinct
    // test-owned process alive on a pipe until the wrong-peer check finishes.
    let mut other = force_wrong_peer.then(|| {
        Command::new(&exe)
            .args(["/d", "/q"])
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("owned alternate test process")
    });
    let mut argv = vec![
        "--runtime-bundle".into(),
        input.bundle_path.clone(),
        "--runtime-job-id".into(),
        job.clone(),
        "--runtime-attempt-id".into(),
        attempt.clone(),
        "--runtime-launch-token-digest".into(),
        input.launch_token_digest.clone(),
        "--runtime-request-digest".into(),
        request_digest.clone(),
        "--job-name".into(),
        input.unit_name.clone(),
        "--authority".into(),
        "limited".into(),
        "--timeout-ms".into(),
        "17000".into(),
        "--stdout-limit-bytes".into(),
        "4096".into(),
        "--stderr-limit-bytes".into(),
        "4096".into(),
        "--pg-terminal-peer-process-id".into(),
        if force_wrong_peer {
            other.as_ref().unwrap().id()
        } else {
            std::process::id()
        }
        .to_string(),
        "--executable".into(),
        exe.to_string_lossy().into_owned(),
        "--cwd".into(),
        input.bundle_path.clone(),
        "--".into(),
        "/c".into(),
        "echo".into(),
        "WINPG_TRUE_SINGLE_JOB_R50".into(),
    ];
    if cancel_after_start {
        argv.truncate(argv.len() - 2);
        argv.push(
            "echo WINPG_TRUE_SINGLE_JOB_R50 & ping -n 15 127.0.0.1 >nul & echo WINPG_LATE_EFFECT"
                .into(),
        );
    }
    // Real original Windows process; parent owns the process identity.
    let mut child = Command::new(&launcher)
        .args(&argv)
        .stdout(Stdio::from(std::fs::File::create(stdout).unwrap()))
        .stderr(Stdio::from(std::fs::File::create(stderr).unwrap()))
        .spawn()
        .expect("original Win32 Launcher spawn");
    let pid = child.id();
    let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    assert!(
        !handle.is_null(),
        "original kernel process handle unavailable"
    );
    let blank = FILETIME {
        dwLowDateTime: 0,
        dwHighDateTime: 0,
    };
    let (mut birth, mut exit, mut kernel, mut user) = (blank, blank, blank, blank);
    let ok = unsafe { GetProcessTimes(handle, &mut birth, &mut exit, &mut kernel, &mut user) };
    unsafe {
        CloseHandle(handle);
    }
    assert_ne!(ok, 0, "original process birth FILETIME unavailable");
    let created = ((birth.dwHighDateTime as u64) << 32) | birth.dwLowDateTime as u64;
    assert!(created > 0);
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis() as u64;
    // Parent alone publishes launch identity from the original OS PID and
    // creation FILETIME; Launcher is NOT passed --emit-launcher-start.
    let parent = serde_json::json!({
        "schemaVersion":1,"jobId":job,"attemptId":attempt,
        "launchTokenDigest":input.launch_token_digest,
        "requestDigest":request_digest,"jobName":input.unit_name,
        "launcherProcessId":pid,
        "launcherProcessCreationTimeFileTime":created,
        "launcherImageDigest":id.launcher_image_digest,
        "observedUnixMs":now
    });
    std::fs::write(
        bundle.join("windows-launcher-start.json"),
        serde_json::to_vec(&parent).unwrap(),
    )
    .unwrap();
    if cancel_after_start {
        // Wait for actual stdout from the original target, not a sleep or the
        // existence of an untrusted start file alone.
        let deadline = Instant::now() + Duration::from_secs(8);
        while Instant::now() < deadline
            && !std::fs::read_to_string(bundle.join("stdout.log"))
                .is_ok_and(|text| text.contains("WINPG_TRUE_SINGLE_JOB_R50"))
        {
            std::thread::sleep(Duration::from_millis(20));
        }
        assert!(std::fs::read_to_string(bundle.join("stdout.log"))
            .unwrap()
            .contains("WINPG_TRUE_SINGLE_JOB_R50"));
        // Physical target stdout is already observed. Bind the original
        // live Launcher/target Job Object using the production reconciler.
        use crate::pg_windows_evidence::reconcile_admitted_windows_pg_running;
        let start_path = bundle.join("windows-start.json");
        let exact_start = std::fs::read(&start_path).unwrap();
        let mut forged: serde_json::Value = serde_json::from_slice(&exact_start).unwrap();
        let real_birth = forged["processCreationTimeFileTime"].as_u64().unwrap();
        forged["processCreationTimeFileTime"] = serde_json::json!(real_birth + 1);
        std::fs::write(&start_path, serde_json::to_vec(&forged).unwrap()).unwrap();
        let rejected = reconcile_admitted_windows_pg_running(
            &mut db,
            &source,
            &input.principal,
            &job,
            store_root.path(),
        );
        std::fs::write(&start_path, &exact_start).unwrap();
        assert!(!rejected.unwrap(), "wrong target birth must remain unbound");
        assert!(matches!(
            db.observe_job_readonly(&job, &source).unwrap(),
            PgJobReadback::Observed(snapshot) if snapshot.attempt_state == "starting"
        ));
        assert!(reconcile_admitted_windows_pg_running(
            &mut db,
            &source,
            &input.principal,
            &job,
            store_root.path(),
        )
        .unwrap());
        assert!(
            !reconcile_admitted_windows_pg_running(
                &mut db,
                &source,
                &input.principal,
                &job,
                store_root.path(),
            )
            .unwrap(),
            "exact replay must not append a second RUNNER_BOUND"
        );
        assert!(matches!(
            db.observe_job_readonly(&job, &source).unwrap(),
            PgJobReadback::Observed(snapshot) if snapshot.attempt_state == "running"
                && snapshot.resolution.is_none() && snapshot.reservation_state == "active"
                && snapshot.started_at_ms.is_some()
        ));
        let bound_events = db
            .client
            .query(
                "SELECT detail_json FROM job_events WHERE job_id=$1 AND event_type='RUNNER_BOUND'",
                &[&job],
            )
            .unwrap();
        assert_eq!(bound_events.len(), 1);
        let detail: serde_json::Value =
            serde_json::from_str(&bound_events[0].get::<_, String>(0)).unwrap();
        assert_eq!(
            detail["runnerStartDigest"],
            serde_json::json!(format!(
                "sha256:{}",
                hex::encode(Sha256::digest(&exact_start))
            ))
        );
        // Same logical JSON, different bytes: the durable RUNNER_BOUND
        // commitment must not be replaced during terminal reconciliation.
        let mut changed_start = exact_start.clone();
        changed_start.push(b' ');
        std::fs::write(&start_path, &changed_start).unwrap();
        let terminal = reconcile_admitted_windows_pg_terminal(
            &mut db,
            &source,
            &input.principal,
            &job,
            store_root.path(),
        );
        std::fs::write(&start_path, &exact_start).unwrap();
        assert!(terminal
            .unwrap_err()
            .contains("start changed after RUNNER_BOUND"));
        println!("WINPG_REAL_OS_RUNNING_BINDING_EXACT_REPLAY_WRONG_BIRTH=PASS");
        let cancel = PgCancelIntent {
            job_id: job.clone(),
            observed_at_ms: crate::universal::now_unix_ms().unwrap() as i64,
            expected_source_sha256: source.clone(),
        };
        assert_eq!(
            db.request_cancel_intent(&cancel).unwrap(),
            PgCancelOutcome::IntentRecorded(job.clone())
        );
        let mut reopened = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
        assert_eq!(
            reopened.observe_cancel_intent(&cancel).unwrap(),
            PgCancelObservation::Confirmed(job.clone())
        );
        assert!(matches!(
            reopened.observe_job_readonly(&job, &source).unwrap(),
            PgJobReadback::Observed(snapshot) if snapshot.resolution.is_none()
                && snapshot.attempt_state == "stopping"
                && snapshot.reservation_state == "active"
        ));
        // Recovery after the intent commits uses the real public Runtime
        // cancel path, not a test-authored marker or another dispatch.
        let observed = rt
            .cancel(
                &input.principal,
                &crate::runtime::JobCancelRequest {
                    schema_version: 1,
                    job_id: job.clone(),
                },
            )
            .unwrap();
        assert_eq!(observed.attempt_id.as_deref(), Some(attempt.as_str()));
        assert!(observed.recovery_required || observed.execution_terminal);
        db = reopened;
    }
    let deadline = Instant::now() + Duration::from_secs(35);
    let await_exit = |child: &mut std::process::Child| loop {
        if let Some(status) = child.try_wait().unwrap() {
            break status;
        }
        assert!(
            Instant::now() < deadline,
            "native Launcher did not exit by its deadline"
        );
        std::thread::sleep(Duration::from_millis(20));
    };
    let mut committed = false;
    let mut rejected_peer = false;
    while Instant::now() < deadline {
        match reconcile_admitted_windows_pg_terminal(
            &mut db,
            &source,
            &input.principal,
            &job,
            store_root.path(),
        ) {
            Ok(true) => {
                assert!(
                    cancel_after_start,
                    "normal completion must exercise both writers"
                );
                committed = true;
                break;
            }
            Ok(false) if !force_wrong_peer && !cancel_after_start => {
                // The original Launcher has acknowledged the kernel drain. Race
                // two real reconcilers only after exit, never two launches.
                if scratch.count("job_events WHERE event_type='WINDOWS_NATIVE_JOB_DRAIN_OBSERVED'")
                    == 0
                {
                    std::thread::sleep(Duration::from_millis(50));
                    continue;
                }
                assert!(await_exit(&mut child).success());
                let cut = rt.get(&input.principal, &job, 1).unwrap();
                assert!(!cut.job.mechanically_converged && !cut.attempts[0].result_available);
                let root = store_root.path().to_owned();
                let key = job.clone();
                let principal = input.principal.clone();
                let seal = source.clone();
                let (before, replies) = super::history_cases::overlapping_writers(
                    &mut scratch,
                    &dsn,
                    [(); 2],
                    move |writer, ()| {
                        reconcile_admitted_windows_pg_terminal(
                            writer, &seal, &principal, &key, &root,
                        )
                    },
                );
                assert_eq!(replies, [Ok(true), Ok(true)]);
                assert_eq!(scratch.count("job_events"), before + 2);
                for event in ["DISPATCH_ISSUED", "PROCESS_EXITED", "JOB_TERMINAL"] {
                    assert_eq!(
                        scratch.count(&format!("job_events WHERE event_type='{event}'")),
                        1
                    );
                }
                assert_eq!(
                    scratch.count("concurrency_reservations WHERE state='released'"),
                    1
                );
                committed = true;
                break;
            }
            Ok(false) => std::thread::sleep(Duration::from_millis(50)),
            Err(e) if force_wrong_peer && e.contains("did not confirm client identity") => {
                rejected_peer = true;
                break;
            }
            Err(e) => panic!("native WindowsPG owner/journal/terminal: {e}"),
        }
    }
    let exit = await_exit(&mut child);
    if force_wrong_peer {
        assert!(
            rejected_peer,
            "wrong peer must fail its issuer-side Ready gate"
        );
        let peer = other.as_mut().unwrap();
        assert!(peer.try_wait().unwrap().is_none());
        drop(peer.stdin.take());
        peer.wait().unwrap();
        assert!(!committed);
        assert!(!exit.success(), "original Launcher must reject wrong peer");
        let journal_count:i64=db.client.query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='WINDOWS_NATIVE_JOB_DRAIN_OBSERVED'",
            &[&job],
        ).unwrap().get(0);
        assert_eq!(
            journal_count, 0,
            "wrong peer may not record trusted PG native drain"
        );
        assert_eq!(scratch.count("artifacts"), 0);
        assert!(
            matches!(
                db.observe_job_readonly(&job,&source).unwrap(),
                PgJobReadback::Observed(snapshot)
                    if snapshot.resolution.is_none()
                       && snapshot.attempt_state=="starting"
                       && snapshot.reservation_state=="active"
            ),
            "wrong peer may not terminalize Job or release reservation"
        );
        let launcher_error = std::fs::read_to_string(bundle.join("launcher-error.json"))
            .expect("original launcher rejection receipt");
        let receipt: serde_json::Value = serde_json::from_str(&launcher_error).unwrap();
        assert_eq!(receipt["jobId"], job);
        assert_eq!(receipt["attemptId"], attempt);
        assert_eq!(receipt["launchTokenDigest"], input.launch_token_digest);
        assert_eq!(receipt["requestDigest"], request_digest);
        assert_eq!(receipt["exceptionType"], "System.InvalidOperationException");
        assert!(receipt["observedUnixMs"].as_u64().unwrap() >= now);
        assert!(std::fs::read_to_string(bundle.join("stdout.log"))
            .unwrap()
            .contains("WINPG_TRUE_SINGLE_JOB_R50"));
        println!("WINPG_REAL_OS_WRONG_PEER_NO_PG_JOURNAL_TERMINAL=PASS");
        return;
    }
    assert!(
        committed,
        "native Windows PG must reach same original Attempt terminal"
    );
    if cancel_after_start {
        assert_eq!(exit.code(), Some(125), "native cancelled target exit");
    } else {
        assert!(exit.success(), "original Launcher did not exit0: {exit:?}");
    }
    let expected_terminal = if cancel_after_start {
        "cancelled"
    } else {
        "succeeded"
    };
    assert!(
        matches!(
            db.observe_job_readonly(&job,&source).unwrap(),
            PgJobReadback::Observed(snapshot)
                if snapshot.resolution.as_deref()==Some(expected_terminal)
                   && snapshot.attempt_state==expected_terminal
                   && snapshot.reservation_state=="released"
                   && snapshot.current_attempt_id.is_none()
        ),
        "real same PG Job terminal lacks verified readback"
    );
    let cut = rt.get(&input.principal, &job, 1).unwrap();
    assert!(cut.job.mechanically_converged && cut.attempts[0].result_available);
    assert_eq!(cut.episodes.dispatches, 1);
    assert_eq!(cut.artifacts.count, 3);
    let page = rt
        .list(
            &input.principal,
            &crate::runtime::RuntimeJobListRequest {
                limit: 1,
                cursor: None,
                workspace_id: None,
                client_request_id: Some(input.client_request_id.clone()),
            },
        )
        .unwrap();
    assert_eq!(page["jobs"][0]["executionDisposition"], expected_terminal);
    assert_eq!(page["jobs"][0]["deliveryDisposition"], "committed");
    let observation = rt
        .observe(
            &input.principal,
            &crate::runtime::JobObserveRequest {
                schema_version: 1,
                job_id: job.clone(),
                wait_ms: 0,
                wait_until: crate::runtime::JobObserveWaitUntil::Terminal,
                stdout_tail_bytes: 4096,
                stderr_tail_bytes: 4096,
                stdout_offset: None,
                stderr_offset: None,
            },
        )
        .unwrap();
    let replay = rt
        .cancel(
            &input.principal,
            &crate::runtime::JobCancelRequest {
                schema_version: 1,
                job_id: job.clone(),
            },
        )
        .unwrap();
    assert_eq!(replay, observation);
    assert_eq!(replay.execution_disposition, cut.job.resolution);
    assert!(replay.result_available && !replay.recovery_required);
    assert_eq!(
        replay.delivery_disposition,
        crate::runtime::RuntimeDeliveryDisposition::Committed
    );
    assert_eq!(replay.artifact_inventory_count, Some(3));
    assert!(replay.stdout_tail.contains("WINPG_TRUE_SINGLE_JOB_R50"));
    assert_eq!(
        scratch.count("job_events WHERE event_type='STOP_REQUESTED'"),
        i64::from(cancel_after_start)
    );
    let rows = db
        .client
        .query(
            "SELECT kind,relative_path,digest,byte_length FROM artifacts WHERE attempt_id=$1",
            &[&attempt],
        )
        .unwrap();
    assert_eq!(rows.len(), 3, "same Attempt must register three Artifacts");
    for row in rows {
        let path: String = row.get(1);
        let expected_digest: String = row.get(2);
        let length: i64 = row.get(3);
        let contents = std::fs::read(bundle.join(&path)).unwrap();
        assert_eq!(contents.len() as i64, length);
        assert_eq!(
            format!("sha256:{}", hex::encode(Sha256::digest(&contents))),
            expected_digest
        );
    }
    assert!(std::fs::read_to_string(bundle.join("stdout.log"))
        .unwrap()
        .contains("WINPG_TRUE_SINGLE_JOB_R50"));
    if cancel_after_start {
        assert!(!std::fs::read_to_string(bundle.join("stdout.log"))
            .unwrap()
            .contains("WINPG_LATE_EFFECT"));
        let count: i64 = db
            .client
            .query_one(
                "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='STOP_REQUESTED'",
                &[&job],
            )
            .unwrap()
            .get(0);
        assert_eq!(count, 1);
        println!("WINPG_REAL_OS_CANCEL_AFTER_START_SAME_PG_TERMINAL_ARTIFACT=PASS");
    } else {
        println!("WINPG_REAL_OS_SAME_PG_ATTEMPT_TERMINAL_ARTIFACT=PASS");
    }
}

/// A cancelled accepted Windows Attempt has no native process to drain.
/// Exercise both the queued case and a bundle prepared before cancellation.
#[test]
#[ignore = "requires explicit disposable ORDIVON_PG_TEST_DSN PostgreSQL instance"]
fn windows_pg_accepted_cancel_requires_stop_fence_not_process_drain() {
    use crate::pg_readback::PgJobReadback;
    let dsn = physical_pg_test_dsn();
    for (prepared, rotate) in [(false, false), (true, false), (false, true), (true, true)] {
        let mut scratch = Scratch::new(&dsn);
        scratch.qualify();
        let mut db = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();
        let mut input = payload("win-cancel", "win-cancel-job", "win-cancel-ws", 2);
        input.unit_name = format!("Ordivon.{}", input.attempt_id);
        input.workspace_snapshot_json = serde_json::json!({
            "executionProvider": {"contract":"windows_native_launcher_v1",
                "executableDigest":format!("sha256:{}", "c".repeat(64))}
        })
        .to_string();
        assert!(matches!(
            db.admit(&input).unwrap(),
            PgAdmissionOutcome::Created(_)
        ));
        if prepared {
            allocate_fixture(&mut scratch, &input);
            db.commit_bundle_ready_pg(&PgBundleReady {
                attempt_id: input.attempt_id.clone(),
                expected_row_version: 0,
                bundle_digest: format!("sha256:{}", "b".repeat(64)),
                observed_at_ms: input.created_at_ms + 1,
                expected_source_sha256: input.expected_source_sha256.clone(),
            })
            .unwrap();
        }
        let finished = input.created_at_ms + 2;
        let bytes = serde_json::to_vec(&serde_json::json!({
            "schemaVersion":1,"jobId":input.job_id,"attemptId":input.attempt_id,
            "dispatchIssued":false,"terminalState":"cancelled","finishedAtMs":finished
        }))
        .unwrap();
        let digest = format!("sha256:{}", hex::encode(Sha256::digest(&bytes)));
        let artifact = PgArtifactRegistration {
            artifact_id: format!("artifact-{}-admission-cancel", input.attempt_id),
            kind: "admission_cancel_evidence".into(),
            relative_path: "admission-cancel-evidence.json".into(),
            digest: digest.clone(),
            media_type: "application/json".into(),
            byte_length: bytes.len() as i64,
            truncated: false,
            created_at_ms: finished,
        };
        let mut terminal = PgTerminalNoArtifacts {
            attempt_id: input.attempt_id.clone(),
            expected_row_version: i64::from(prepared),
            terminal_state: "cancelled".into(),
            result_digest: digest,
            reason_code: "CANCELLED_BEFORE_DISPATCH".into(),
            exit_code: None,
            finished_at_ms: finished,
            expected_source_sha256: input.expected_source_sha256.clone(),
        };
        // No committed stop intent, so cancellation evidence is not sufficient.
        assert!(matches!(
            db.commit_terminal_with_artifacts(&terminal, std::slice::from_ref(&artifact)),
            Err(PgAdmissionError::Blocked)
        ));
        db.request_cancel_intent(&PgCancelIntent {
            job_id: input.job_id.clone(),
            observed_at_ms: finished,
            expected_source_sha256: input.expected_source_sha256.clone(),
        })
        .unwrap();
        terminal.expected_row_version += 1;
        // A release may rotate the writer seal after STOP_REQUESTED. Keep
        // the original journal event; qualify the new source and epoch in
        // this disposable scratch schema, never in production.
        if rotate {
            let next = "e".repeat(64);
            let physical = scratch.admin.query_one(
                "SELECT (SELECT system_identifier::text FROM pg_control_system()), (SELECT timeline_id FROM pg_control_checkpoint())",
                &[],
            ).unwrap();
            let epoch = pg_writer_epoch_digest(
                &next,
                &physical.get::<_, String>(0),
                physical.get::<_, i32>(1),
            );
            scratch
                .admin
                .execute(
                    "UPDATE _stage_control SET source_sha256=$1 WHERE id='source'",
                    &[&next],
                )
                .unwrap();
            scratch
                .admin
                .execute(
                    "UPDATE _stage_control SET source_sha256=$1 WHERE id='epoch'",
                    &[&epoch],
                )
                .unwrap();
            assert!(matches!(
                db.commit_terminal_with_artifacts(&terminal, std::slice::from_ref(&artifact)),
                Err(PgAdmissionError::Unqualified)
            ));
            terminal.expected_source_sha256 = next;
        }
        // Corrupting the original evidence must fail closed, before any terminal effect.
        let stop_digest: String = scratch.admin.query_one(
            "SELECT detail_digest FROM job_events WHERE attempt_id=$1 AND event_type='STOP_REQUESTED'",
            &[&input.attempt_id],
        ).unwrap().get(0);
        scratch.admin.execute("UPDATE job_events SET detail_digest=$1 WHERE attempt_id=$2 AND event_type='STOP_REQUESTED'", &[&format!("sha256:{}", "0".repeat(64)), &input.attempt_id]).unwrap();
        assert!(matches!(
            db.commit_terminal_with_artifacts(&terminal, std::slice::from_ref(&artifact)),
            Err(PgAdmissionError::Blocked)
        ));
        scratch.admin.execute("UPDATE job_events SET detail_digest=$1 WHERE attempt_id=$2 AND event_type='STOP_REQUESTED'", &[&stop_digest, &input.attempt_id]).unwrap();
        let mut wrong = artifact.clone();
        wrong.byte_length += 1;
        assert!(matches!(
            db.commit_terminal_with_artifacts(&terminal, &[wrong]),
            Err(PgAdmissionError::Blocked)
        ));
        assert_eq!(scratch.count("artifacts"), 0);
        assert_eq!(
            db.commit_terminal_with_artifacts(&terminal, std::slice::from_ref(&artifact))
                .unwrap(),
            PgTerminalOutcome::Committed(input.job_id.clone())
        );
        assert_eq!(
            db.commit_terminal_with_artifacts(&terminal, std::slice::from_ref(&artifact))
                .unwrap(),
            PgTerminalOutcome::Existing(input.job_id.clone())
        );
        assert!(matches!(
            db.observe_job_readonly(&input.job_id, &terminal.expected_source_sha256).unwrap(),
            PgJobReadback::Observed(snapshot)
                if snapshot.resolution.as_deref()==Some("cancelled")
                   && snapshot.attempt_state=="cancelled"
                   && snapshot.reservation_state=="released"
                   && snapshot.current_attempt_id.is_none()
                   && snapshot.result_digest.as_deref()==Some(terminal.result_digest.as_str())
        ));
        assert_eq!(scratch.count("artifacts"), 1);
        let count: i64 = scratch.admin.query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type IN ('DISPATCH_ISSUED','RUNNER_BOUND','WINDOWS_NATIVE_JOB_DRAIN_OBSERVED','PROCESS_EXITED')",
            &[&input.job_id],
        ).unwrap().get(0);
        assert_eq!(count, 0);
        let prevented: i64 = scratch.admin.query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='NATIVE_HANDOFF_PREVENTED' AND origin='SYSTEM_DERIVED'",
            &[&input.job_id],
        ).unwrap().get(0);
        assert_eq!(prevented, 1);
        scratch.admin.execute("UPDATE job_events SET detail_digest=$1 WHERE attempt_id=$2 AND event_type='STOP_REQUESTED'", &[&format!("sha256:{}", "0".repeat(64)), &input.attempt_id]).unwrap();
        assert!(matches!(
            db.observe_job_readonly(&input.job_id, &terminal.expected_source_sha256)
                .unwrap(),
            PgJobReadback::Inconclusive
        ));
        scratch.admin.execute("UPDATE job_events SET detail_digest=$1 WHERE attempt_id=$2 AND event_type='STOP_REQUESTED'", &[&stop_digest, &input.attempt_id]).unwrap();
        let active: i64 = scratch
            .admin
            .query_one(
                "SELECT count(*) FROM job_allocations WHERE attempt_id=$1 AND state='active'",
                &[&input.attempt_id],
            )
            .unwrap()
            .get(0);
        assert_eq!(active, 0);
    }
}
