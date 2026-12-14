//! Cross-entry refinement through the public Runtime API in a disposable PG epoch.
use super::*;
use crate::runtime::{
    pg_runtime::{PgRuntime, PgRuntimeConfig},
    JobCancelRequest, JobObserveRequest, JobObserveWaitUntil, JobResolution,
    RuntimeDeliveryDisposition as Delivery, RuntimeJobListRequest,
};

// As in the physical Claim fixture, the app is never the schema owner.
// Only the disposable scratch schema receives grants. DROP follows the
// schema in Scratch::drop, including when a test unwinds.
pub(super) fn projection_runtime(
    scratch: &mut Scratch,
    store: &std::path::Path,
    workspace: &std::path::Path,
    runner: &std::path::Path,
) -> PgRuntime {
    let schema = &scratch.name;
    let role = format!("{schema}_app");
    let pw = Uuid::now_v7().simple();
    scratch
        .admin
        .batch_execute(&format!(
            "CREATE ROLE {role} LOGIN PASSWORD '{pw}' IN ROLE pg_monitor"
        ))
        .unwrap();
    scratch.test_reader = Some(role.clone());
    let app = format!("{} user={role} password={pw}", physical_pg_test_dsn());
    scratch
        .admin
        .batch_execute(&format!(
            "GRANT USAGE ON SCHEMA {schema} TO {role};
         GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {role};
         GRANT UPDATE(id) ON _stage_control TO {role};
         GRANT UPDATE ON jobs,attempts,concurrency_reservations,job_allocations TO {role};
         GRANT INSERT ON job_events,artifacts TO {role};"
        ))
        .unwrap();
    PgRuntime::new(PgRuntimeConfig {
        contained_payload_path: Default::default(),
        #[cfg(windows)]
        windows: crate::WindowsExecutionConfig {
            launcher_path: runner.to_owned(),
            privileged_broker: None,
            elevated_principals: vec![],
            elevated_profiles: vec![],
            maintenance_lease_path: None,
        },
        #[cfg(windows)]
        node_id: "projection-test".into(),
        #[cfg(windows)]
        interactive_workspace_sid: None,
        dsn: app,
        schema: schema.clone(),
        source_sha256: "a".repeat(64),
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        workspace_headroom: vec![],
        executor: crate::UniversalExecutorConfig {
            store_root: store.to_owned(),
            workspace_root: Some(workspace.to_owned()),
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some(runner.to_owned()),
            allowed_executable_roots: vec![runner.parent().unwrap().into()],
            max_runtime_ms: 10000,
            max_output_bytes: 4096,
        },
    })
    .unwrap()
}

#[test]
#[ignore = "requires disposable ORDIVON_PG_TEST_DSN with CREATE ROLE/SCHEMA"]
fn pg18_settlement_keeps_attempt_result_and_held_capacity_distinct() {
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let tmp = tempfile::TempDir::new().unwrap();
    let store = tmp.path().join("store");
    let workspace = tmp.path().join("workspace");
    std::fs::create_dir_all(&store).unwrap();
    std::fs::create_dir_all(&workspace).unwrap();
    #[cfg(windows)]
    let runner = std::path::PathBuf::from(std::env::var_os("ORDIVON_WINPG_TEST_LAUNCHER").unwrap());
    #[cfg(not(windows))]
    let runner = std::path::PathBuf::from("/usr/bin/true");
    let rt = projection_runtime(&mut scratch, &store, &workspace, &runner);
    let mut owner = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();

    for (key, resolution, witness) in [
        ("orphan", JobResolution::Orphaned, None),
        ("orphan-allocated", JobResolution::Orphaned, None),
        ("history", JobResolution::Failed, None),
        ("conflict", JobResolution::Failed, Some("b")),
        ("exact", JobResolution::Failed, Some("a")),
        ("lost", JobResolution::Lost, None),
    ] {
        let mut input = payload(key, &format!("job-{key}"), "workspace-test", 8);
        let job = &input.job_id;
        let principal = &input.principal;
        input.bundle_path = store
            .join("pg-attempts")
            .join(&input.attempt_id)
            .display()
            .to_string();
        input.execution_plan_json = serde_json::json!({
            "schemaVersion":1, "workspaceId":input.workspace_id,"workspacePath":workspace,
            "cwd":workspace,"sourceRevision":"test","principal":principal,"executable":runner,
            "executableDigest":"test","timeoutMs":5000,"stdoutLimitBytes":256,"stderrLimitBytes":256
        })
        .to_string();
        if resolution == JobResolution::Orphaned {
            input.unit_name = format!("Ordivon.{}", input.attempt_id);
        }
        owner.admit(&input).unwrap();
        let scheduling = || {
            rt.annotate_scheduling(serde_json::json!({
                "jobId":job, "attemptId":input.attempt_id
            }))
        };
        if key == "orphan-allocated" {
            allocate_fixture(&mut scratch, &input);
            assert_eq!(scheduling().unwrap()["scheduling"]["state"], "allocated");
        }
        let terminal = PgTerminalNoArtifacts {
            attempt_id: input.attempt_id.clone(),
            expected_row_version: 0,
            terminal_state: resolution.as_db().into(),
            result_digest: format!("sha256:{}", "a".repeat(64)),
            reason_code: "TEST_TERMINAL".into(),
            exit_code: None,
            finished_at_ms: 1234569,
            expected_source_sha256: input.expected_source_sha256.clone(),
        };
        if let Some(hex) = witness {
            owner
                .commit_terminal_with_artifacts(
                    &terminal,
                    &[PgArtifactRegistration {
                        artifact_id: format!("{}.result", input.attempt_id),
                        kind: "execution_result".into(),
                        relative_path: "result.json".into(),
                        digest: format!("sha256:{}", hex.repeat(64)),
                        media_type: "application/json".into(),
                        byte_length: 10,
                        truncated: false,
                        created_at_ms: 1234569,
                    }],
                )
                .unwrap();
        } else {
            owner.commit_terminal_no_artifacts(&terminal).unwrap();
        }
        if key == "history" {
            // A previously released Attempt legitimately owns a result under the same Job.
            scratch.admin.batch_execute(
                "UPDATE attempts SET attempt_number=2 WHERE job_id='job-history';
                 INSERT INTO attempts(attempt_id,job_id,attempt_number,state,termination_intent,
                    launch_token_digest,bundle_path,unit_name,created_at_ms,result_digest,finished_at_ms)
                 VALUES('previous','job-history',1,'failed','natural','old','old','old',1,'old',2);
                 INSERT INTO concurrency_reservations VALUES('prior','previous',8,'released',1,2,2,'failed');
                 INSERT INTO artifacts(artifact_id,job_id,attempt_id,kind,relative_path,digest,byte_length)
                 VALUES('prior.result','job-history','previous','execution_result','result.json',
                   'sha256:' || repeat('a',64),42);"
            ).unwrap();
        }
        let get = rt.get(principal, job, 1).unwrap();
        let list = rt
            .list(
                principal,
                &RuntimeJobListRequest {
                    limit: 1,
                    cursor: None,
                    client_request_id: Some(key.into()),
                    workspace_id: None,
                },
            )
            .unwrap();
        let row = &list["jobs"][0];
        let obs = rt
            .observe(
                principal,
                &JobObserveRequest {
                    schema_version: 1,
                    job_id: job.clone(),
                    wait_ms: 0,
                    wait_until: JobObserveWaitUntil::Terminal,
                    stdout_tail_bytes: 0,
                    stderr_tail_bytes: 0,
                    stdout_offset: None,
                    stderr_offset: None,
                },
            )
            .unwrap();
        let cancel = || {
            rt.cancel(
                principal,
                &JobCancelRequest {
                    schema_version: 1,
                    job_id: job.clone(),
                },
            )
        };
        let first = cancel();
        let repeat = cancel();
        let held = resolution == JobResolution::Orphaned;
        let state = if held { "held_orphaned" } else { "released" };
        assert_eq!(row["scheduling"]["state"], state, "{key}");
        let same_attempt = scheduling().unwrap();
        assert_eq!(same_attempt["scheduling"]["state"], state, "{key}");
        assert_eq!(
            same_attempt["scheduling"]["allocationObservation"].is_object(),
            key == "orphan-allocated"
        );
        let recovery = held || key == "conflict";
        let exact = key == "exact";
        let delivery = match key {
            "lost" => Delivery::Unknown,
            "exact" => Delivery::Committed,
            _ => Delivery::ReconciliationRequired,
        };
        let at = &get.attempts[0];
        let history = key == "history";
        let compatible = |value: &crate::runtime::JobObservation| {
            value.execution_terminal
                && value.execution_disposition == Some(resolution)
                && value.result_available == exact
                && value.recovery_required == recovery
                && value.delivery_disposition == delivery
        };
        assert_ne!(get.job.mechanically_converged, recovery, "{key}");
        assert_eq!(at.result_available, exact, "{key}");
        assert_eq!(at.artifact_count, u64::from(witness.is_some()), "{key}");
        assert_eq!(row["resultAvailable"], exact, "{key}");
        assert_eq!(row["recoveryRequired"], recovery, "{key}");
        assert_eq!(
            row["deliveryDisposition"],
            serde_json::json!(delivery),
            "{key}"
        );
        assert!(compatible(&obs), "{key}");
        if history {
            assert_eq!(obs.artifacts[0].attempt_id, "previous");
            assert_eq!(get.artifacts.count, 1);
            assert!(get.attempts_truncated);
            assert_eq!(obs.artifact_inventory_count, Some(1));
        }
        assert!(compatible(&first.unwrap()), "{key}");
        assert!(compatible(&repeat.unwrap()), "{key}");
        let inspected = rt.get(principal, job, 1).unwrap();
        assert_eq!(inspected.episodes.stop_requests, u64::from(held));
        assert_eq!(inspected.episodes.dispatches, 0);
        if exact {
            // The plan and the request index must bind the same Workspace.
            let mut change = |workspace: &str| {
                assert_eq!(
                    scratch
                        .admin
                        .execute(
                            "UPDATE jobs SET workspace_id=$2 WHERE job_id=$1",
                            &[job, &workspace]
                        )
                        .unwrap(),
                    1
                );
            };
            change("workspace-foreign");
            assert!(matches!(
                rt.get("outside-actor", job, 1),
                Err(ref error) if error.code == crate::RuntimeErrorCode::JobNotFound
            ));
            assert!(matches!(
                rt.get_with_artifact(principal, job, 1, Some("execution_result")),
                Err(ref error) if error.code == crate::RuntimeErrorCode::ReconciliationRequired
            ));
            change(&input.workspace_id);
            let recovered = rt.get(principal, job, 1).unwrap();
            assert_eq!(recovered.job.workspace_id, input.workspace_id);
            assert_eq!(recovered.episodes.dispatches, 0);
        }
        if key == "orphan-allocated" {
            scratch.admin.execute(
                "UPDATE job_allocations SET state='released',released_at_ms=1234569 WHERE attempt_id=$1",
                &[&input.attempt_id]).unwrap();
            let invalid = rt
                .list(
                    principal,
                    &RuntimeJobListRequest {
                        limit: 1,
                        cursor: None,
                        client_request_id: Some(key.into()),
                        workspace_id: None,
                    },
                )
                .unwrap();
            let invalid = &invalid["jobs"][0];
            assert!(invalid["scheduling"].is_null());
            assert_eq!(invalid["recoveryRequired"], true);
            assert_eq!(invalid["executionTerminal"], false);
            assert_eq!(
                scheduling().unwrap_err().code,
                crate::RuntimeErrorCode::ReconciliationRequired
            );
        }
    }
}

#[test]
#[ignore = "requires disposable ORDIVON_PG_TEST_DSN with CREATE ROLE/SCHEMA"]
fn pg18_observe_rechecks_commit_between_projection_and_listen() {
    let dsn = physical_pg_test_dsn();
    let mut scratch = Scratch::new(&dsn);
    scratch.qualify();
    let tmp = tempfile::TempDir::new().unwrap();
    let store = tmp.path().join("store");
    let workspace = tmp.path().join("workspace");
    std::fs::create_dir_all(&store).unwrap();
    std::fs::create_dir_all(&workspace).unwrap();
    #[cfg(windows)]
    let runner = std::path::PathBuf::from(std::env::var_os("ORDIVON_WINPG_TEST_LAUNCHER").unwrap());
    #[cfg(not(windows))]
    let runner = std::path::PathBuf::from("/usr/bin/true");
    let rt = projection_runtime(&mut scratch, &store, &workspace, &runner);
    let mut owner = PgAdmissionStore::connect(&dsn, &scratch.name).unwrap();

    // Two independent PG connections. Force the writer's commit on
    // either side of LISTEN without sleeps or elapsed-time assertions.
    use crate::runtime::pg_runtime::ScheduleCut::*;
    for (key, commit_at) in [
        ("before-listen", 0),
        ("before-wait", 1),
        ("after-timeout", 2),
        ("rebound", 0),
    ] {
        let mut input = payload(key, &format!("job-{key}"), "workspace-test", 8);
        input.bundle_path = store
            .join("pg-attempts")
            .join(&input.attempt_id)
            .display()
            .to_string();
        input.execution_plan_json = serde_json::json!({
            "schemaVersion":1,"workspaceId":input.workspace_id,"workspacePath":workspace,
            "cwd":workspace,"sourceRevision":"test","principal":input.principal,"executable":runner,
            "executableDigest":"test","timeoutMs":5000,"stdoutLimitBytes":256,"stderrLimitBytes":256
        })
        .to_string();
        owner.admit(&input).unwrap();
        let request = JobObserveRequest {
            schema_version: 1,
            job_id: input.job_id.clone(),
            wait_ms: 5000,
            wait_until: JobObserveWaitUntil::ChangeOrTerminal,
            stdout_tail_bytes: 0,
            stderr_tail_bytes: 0,
            stdout_offset: None,
            stderr_offset: None,
        };
        let mut cuts = Vec::new();
        let mut waits = 0;
        let result = rt.observe_at_schedule_cuts(&input.principal, &request, |cut| {
            cuts.push(cut);
            if key == "rebound" && cut == Subscribed {
                scratch
                    .admin
                    .execute(
                        "UPDATE jobs SET principal='other' WHERE job_id=$1",
                        &[&input.job_id],
                    )
                    .unwrap();
            }
            if cut == BeforeWait {
                waits += 1;
            }
            if matches!(cut, BeforeListen | BeforeWait) && waits == commit_at {
                owner
                    .commit_terminal_no_artifacts(&PgTerminalNoArtifacts {
                        attempt_id: input.attempt_id.clone(),
                        expected_row_version: 0,
                        terminal_state: "failed".into(),
                        result_digest: format!("sha256:{}", "a".repeat(64)),
                        reason_code: "TEST_TERMINAL".into(),
                        exit_code: None,
                        finished_at_ms: 1234569,
                        expected_source_sha256: input.expected_source_sha256.clone(),
                    })
                    .unwrap();
            }
        });
        assert_eq!(&cuts[..3], &[Reconcile, BeforeListen, Subscribed]);
        match commit_at {
            0 => assert!(cuts[3..].is_empty(), "{cuts:?}"),
            1 => assert_eq!(&cuts[3..], &[BeforeWait, Woke(true), Reconcile]),
            2 => assert_eq!(
                &cuts[3..],
                &[
                    BeforeWait,
                    Woke(false),
                    Reconcile,
                    BeforeWait,
                    Woke(true),
                    Reconcile
                ]
            ),
            _ => unreachable!(),
        }
        if key == "rebound" {
            let error = result.expect_err("reader must reauthorize after LISTEN");
            assert_eq!(error.code, crate::RuntimeErrorCode::JobNotFound);
            assert_eq!(error.operation_id.as_deref(), Some(input.job_id.as_str()));
            continue;
        }
        let observed = result.unwrap();
        assert!(observed.execution_terminal);
        assert_eq!(
            observed.attempt_id.as_deref(),
            Some(input.attempt_id.as_str())
        );
        assert_eq!(
            waits, commit_at,
            "never wait on a stale Accepted projection"
        );
        let checked = rt.get(&input.principal, &input.job_id, 1).unwrap();
        assert_eq!(checked.episodes.dispatches, 0);
        let terminals: i64 = scratch
            .admin
            .query_one(
                "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='JOB_TERMINAL'",
                &[&input.job_id],
            )
            .unwrap()
            .get(0);
        assert_eq!(terminals, 1);
    }
}
