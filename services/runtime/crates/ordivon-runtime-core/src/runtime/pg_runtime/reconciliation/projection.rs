//! Project terminal artifacts or bounded active previews from observed facts.
//! Projection itself never admits or reissues native effects.

use super::{
    active_log_window, error, io, needs_recovery_observation, output_projection_relative_path, pg,
    pg_delivery_disposition, pg_read_error, universal, verified_terminal_log_window,
    JobObservation, JobObserveRequest, PgAdmissionStore, PgJobReadback, PgJobSnapshot, PgRuntime,
    RuntimeError, RuntimeErrorCode, RuntimeResult,
};
use serde_json::json;
use std::path::Path;

/// A bounded live preview, never authority for Job resolution or native effects.
/// Missing or unqualified preview evidence must not block Job observation.
fn active_progress(
    bundle: &Path,
    attempt_id: &str,
    step_ids: &[&str],
) -> Option<universal::RunnerProgress> {
    const LIMIT: u64 = 64 * 1024;
    let (bytes, _, _, _) = active_log_window(&bundle.join("progress.json"), LIMIT, Some(0), LIMIT)
        .ok()
        .flatten()?;
    let progress: universal::RunnerProgress = serde_json::from_slice(&bytes).ok()?;
    let step_matches = |id: Option<&str>, index: Option<u32>| match (id, index) {
        (None, None) => true,
        (Some(id), Some(index)) => step_ids.get(index as usize).copied() == Some(id),
        _ => false,
    };
    if progress.schema_version != 1
        || progress.task_id != attempt_id
        || progress.revision == 0
        || progress.total_steps as usize != step_ids.len()
        || progress.completed_steps > progress.total_steps
        || !step_matches(
            progress.current_step_id.as_deref(),
            progress.current_step_index,
        )
        || !step_matches(
            progress.failed_step_id.as_deref(),
            progress.failed_step_index,
        )
    {
        return None;
    }
    Some(progress)
}

impl PgRuntime {
    pub(in crate::runtime::pg_runtime) fn project(
        &self,
        db: &mut PgAdmissionStore,
        request: &JobObserveRequest,
    ) -> RuntimeResult<JobObservation> {
        self.project_with_verified_snapshot(db, request)
            .map(|(observation, _)| observation)
    }

    /// Return the same qualified snapshot used for all SQL projection fields,
    /// so the release reader can bind the immutable native receipt to it.
    pub(in crate::runtime::pg_runtime) fn project_with_verified_snapshot(
        &self,
        db: &mut PgAdmissionStore,
        request: &JobObserveRequest,
    ) -> RuntimeResult<(JobObservation, Box<PgJobSnapshot>)> {
        let mut tx = db
            .client
            .build_transaction()
            .isolation_level(postgres::IsolationLevel::RepeatableRead)
            .read_only(true)
            .start()
            .map_err(pg_read_error)?;
        let snapshot = match PgAdmissionStore::observe_job_snapshot(
            &mut tx,
            &request.job_id,
            &self.config.source_sha256,
        )
        .map_err(pg)?
        {
            PgJobReadback::Observed(s) => s,
            PgJobReadback::Inconclusive => {
                return Err(RuntimeError::new(
                    RuntimeErrorCode::ReconciliationRequired,
                    "committed PG Job lacks coherent exact lifecycle evidence",
                    Some("jobId"),
                    false,
                )
                .with_operation_id(&request.job_id));
            }
        };
        let (a, p, operation, exit) = self.readback_attempt(&mut tx, &snapshot)?;
        let terminal = snapshot.resolution.is_some();
        // The same qualified repeatable-read cut as the Job and Attempt.
        // Never infer a cause from an exit status, or read another Attempt.
        let reason: Option<String> = if let Some(resolution) = snapshot.resolution.as_deref() {
            tx.query_one(
                "SELECT CASE WHEN count(*)=1 AND count(*) FILTER (WHERE origin='SYSTEM_DERIVED' AND new_state=$3)=1 THEN min(NULLIF(reason_code,'')) END FROM job_events WHERE job_id=$1 AND attempt_id=$2 AND event_type='JOB_TERMINAL'",
                &[&snapshot.job_id, &snapshot.attempt_id, &resolution],
            ).map_err(pg_read_error)?.get(0)
        } else {
            None
        };
        let rows=tx.query("SELECT artifact_id,kind,digest,byte_length,truncated,relative_path FROM artifacts WHERE job_id=$1 ORDER BY artifact_id", &[&request.job_id]).map_err(pg_read_error)?;
        // SQL projection is coherent; native stream I/O remains outside the transaction.
        tx.commit().map_err(pg_read_error)?;
        let artifacts=rows.iter().map(|r|json!({"artifactId":r.get::<_,String>(0),"attemptId":a.attempt_id,"kind":r.get::<_,String>(1),"digest":r.get::<_,String>(2),"retainedBytes":r.get::<_,i64>(3),"truncated":r.get::<_,bool>(4)})).collect::<Vec<_>>();
        // Preserve the existing projection for historical terminal variants.
        // An OS-only LOST reconciliation is the new explicit exception:
        // it has a committed native-stop Artifact, not a Runner result.json.
        let result_available = terminal
            && rows
                .iter()
                .any(|row| row.get::<_, String>(1) == "execution_result");
        let delivery = pg_delivery_disposition(snapshot.resolution.as_deref(), result_available);
        let mut value = json!({"jobId":request.job_id,"operationDigest":operation,"status":snapshot.resolution.clone().unwrap_or(snapshot.attempt_state.clone()),"desiredState":snapshot.desired_state,"attemptId":a.attempt_id,"attemptState":snapshot.attempt_state,"terminationIntent":snapshot.termination_intent,"exitCode":exit,"executionTerminal":terminal,"executionDisposition":snapshot.resolution,"executionReasonCode":reason,"deliveryDisposition":delivery,"effectiveLimits":{"timeoutMs":p.timeout_ms,"stdoutLimitBytes":p.stdout_limit_bytes,"stderrLimitBytes":p.stderr_limit_bytes},"recoveryRequired":needs_recovery_observation(a.state, terminal),"semanticCompletionEvaluated":false,"resultAvailable":result_available,"artifactsAvailable":!artifacts.is_empty(),"artifactInventoryCount":rows.len(),"artifacts":artifacts});
        for (kind, limit, offset) in [
            ("stdout", request.stdout_tail_bytes, request.stdout_offset),
            ("stderr", request.stderr_tail_bytes, request.stderr_offset),
        ] {
            // Lost/orphaned or other no-Artifact terminal outcomes have no
            // committed stream bytes. Do not fail observation merely because
            // a log is absent, and never project unregistered terminal bytes.
            if terminal && !rows.iter().any(|row| row.get::<_, String>(1) == kind) {
                continue;
            }
            let registered = if terminal {
                rows.iter().find(|row| row.get::<_, String>(1) == kind)
            } else {
                None
            };
            let relative: Option<String> = registered.map(|row| row.get(5));
            let relative_path =
                output_projection_relative_path(kind, terminal, relative.as_deref())?;
            let path = Path::new(&a.bundle_path).join(&relative_path);
            let projected = if terminal {
                // The terminal log is immutable evidence. Verify the entire
                // exact file against PostgreSQL before returning any bytes.
                let expected = registered
                    .ok_or_else(|| error("terminal output Artifact registration missing"))?;
                let dir =
                    universal::open_directory_nofollow(Path::new(&a.bundle_path)).map_err(io)?;
                let file =
                    universal::open_regular_file_beneath(&dir, &relative_path, true).map_err(io)?;
                Some(verified_terminal_log_window(
                    file,
                    self.config.executor.max_output_bytes,
                    expected.get::<_, i64>(3),
                    &expected.get::<_, String>(2),
                    offset,
                    limit,
                )?)
            } else if a.bundle_digest.is_none() {
                // Admission can be durable before the native bundle exists.
                // Do not inspect an uncommitted filesystem carrier.
                None
            } else {
                active_log_window(&path, self.config.executor.max_output_bytes, offset, limit)?
            };
            if let Some((window, begin, end, available)) = projected {
                value[format!("{kind}Tail")] = json!(String::from_utf8_lossy(&window));
                value[format!("{kind}Offset")] = json!(begin);
                value[format!("{kind}NextOffset")] = json!(end);
                value[format!("{kind}AvailableBytes")] = json!(available);
                value[format!("{kind}Eof")] = json!(end == available);
            }
        }
        if !terminal && a.bundle_digest.is_some() {
            let step_ids: Vec<&str> = if p.steps.is_empty() {
                vec!["command"]
            } else {
                p.steps.iter().map(|step| step.id.as_str()).collect()
            };
            if let Some(progress) =
                active_progress(Path::new(&a.bundle_path), &a.attempt_id, &step_ids)
            {
                value["progressRevision"] = json!(progress.revision);
                value["completedSteps"] = json!(progress.completed_steps);
                value["totalSteps"] = json!(progress.total_steps);
                value["currentStepId"] = json!(progress.current_step_id);
                value["currentStepIndex"] = json!(progress.current_step_index);
                value["failedStepId"] = json!(progress.failed_step_id);
                value["failedStepIndex"] = json!(progress.failed_step_index);
            }
        }
        let observation = serde_json::from_value(value).map_err(io)?;
        Ok((observation, snapshot))
    }
}

#[cfg(test)]
mod active_progress_tests {
    use super::*;

    #[test]
    fn qualified_runner_progress_advances_for_silent_steps() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("progress.json");
        let ids = ["first", "second"];
        assert!(active_progress(dir.path(), "attempt-a", &ids).is_none());
        let mut progress = json!({
            "schemaVersion": 1, "taskId": "attempt-a", "revision": 2,
            "status": "working", "completedSteps": 0, "totalSteps": 2,
            "currentStepId": "first", "currentStepIndex": 0,
            "updatedUnixMs": 100
        });
        std::fs::write(&path, serde_json::to_vec(&progress).unwrap()).unwrap();
        let first = active_progress(dir.path(), "attempt-a", &ids).unwrap();
        assert_eq!(first.completed_steps, 0);
        assert_eq!(first.current_step_id.as_deref(), Some("first"));
        progress["revision"] = json!(4);
        progress["completedSteps"] = json!(1);
        progress["currentStepId"] = json!("second");
        progress["currentStepIndex"] = json!(1);
        std::fs::write(&path, serde_json::to_vec(&progress).unwrap()).unwrap();
        let second = active_progress(dir.path(), "attempt-a", &ids).unwrap();
        assert_eq!(second.completed_steps, 1);
        assert_eq!(second.current_step_id.as_deref(), Some("second"));
        assert_ne!(first.revision, second.revision);
    }

    #[test]
    fn incomplete_progress_does_not_create_a_positive_observation() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("progress.json");
        let ids = ["first", "second"];
        let valid = json!({
            "schemaVersion": 1, "taskId": "attempt-a", "revision": 2,
            "status": "working", "completedSteps": 0, "totalSteps": 2,
            "currentStepId": "first", "currentStepIndex": 0,
            "updatedUnixMs": 100
        });
        for (field, value) in [
            ("schemaVersion", json!(2)),
            ("taskId", json!("other")),
            ("revision", json!(0)),
            ("totalSteps", json!(3)),
            ("completedSteps", json!(3)),
            ("currentStepIndex", json!(1)),
            ("currentStepId", json!("other")),
            ("failedStepIndex", json!(0)),
        ] {
            let mut sample = valid.clone();
            sample[field] = value;
            std::fs::write(&path, serde_json::to_vec(&sample).unwrap()).unwrap();
            assert!(
                active_progress(dir.path(), "attempt-a", &ids).is_none(),
                "{field}"
            );
        }
        std::fs::write(&path, b"{").unwrap();
        assert!(active_progress(dir.path(), "attempt-a", &ids).is_none());
    }
}
