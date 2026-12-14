//! PostgreSQL admission owner: terminal.
use super::*;
use crate::runtime::{AttemptState, ReservationContract, ReservationState};

impl PgAdmissionStore {
    /// Exact no-Artifact terminal/Job/reservation/event atomicity, no runner or
    /// external output effect. Arbitrary Artifact-bearing terminal commits are
    /// deliberately unsupported until a complete consumer-owned transaction.
    pub fn commit_terminal_no_artifacts(
        &mut self,
        i: &PgTerminalNoArtifacts,
    ) -> Result<PgTerminalOutcome, PgAdmissionError> {
        self.commit_terminal_artifacts_impl(i, &[])
    }
    pub fn commit_terminal_with_artifacts(
        &mut self,
        i: &PgTerminalNoArtifacts,
        artifacts: &[PgArtifactRegistration],
    ) -> Result<PgTerminalOutcome, PgAdmissionError> {
        if artifacts.is_empty() {
            return Err(PgAdmissionError::InvalidInput);
        }
        self.commit_terminal_artifacts_impl(i, artifacts)
    }
    fn commit_terminal_artifacts_impl(
        &mut self,
        i: &PgTerminalNoArtifacts,
        artifacts: &[PgArtifactRegistration],
    ) -> Result<PgTerminalOutcome, PgAdmissionError> {
        if !valid_pg_artifacts(artifacts) {
            return Err(PgAdmissionError::InvalidInput);
        }
        if i.attempt_id.is_empty()
            || i.result_digest.is_empty()
            || i.reason_code.is_empty()
            || i.finished_at_ms < 0
            || i.expected_row_version < 0
            || i.expected_source_sha256.len() != 64
            || !i
                .expected_source_sha256
                .bytes()
                .all(|b| b.is_ascii_hexdigit())
        {
            return Err(PgAdmissionError::InvalidInput);
        }
        let target = AttemptState::known_db_state(&i.terminal_state)
            .and_then(|state| ReservationContract::terminal_target(state).ok())
            .ok_or(PgAdmissionError::InvalidInput)?;
        // The proposal is frozen evidence. Re-read the current writer epoch,
        // Attempt/CAS fences and any competing result in a fresh transaction.
        // Never re-run the Launcher, native observation or publication here.
        retry_aborted_transaction(
            || self.commit_terminal_once(i, artifacts, target),
            |e| matches!(e, PgAdmissionError::Database(err) if serialization_abort(err)),
            std::thread::sleep,
        )
    }
    fn commit_terminal_once(
        &mut self,
        i: &PgTerminalNoArtifacts,
        artifacts: &[PgArtifactRegistration],
        target: ReservationState,
    ) -> Result<PgTerminalOutcome, PgAdmissionError> {
        let mut tx = self
            .client
            .build_transaction()
            .isolation_level(IsolationLevel::Serializable)
            .start()?;
        tx.query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])?;
        let auth=tx.query_opt(
            "SELECT state,source_sha256,promotion_allowed FROM _stage_control WHERE id='source' FOR UPDATE",&[])?;
        let Some(auth) = auth else {
            return Err(PgAdmissionError::Unqualified);
        };
        let status: String = auth.get(0);
        let seal: String = auth.get(1);
        let permitted: bool = auth.get(2);
        if status != "QUALIFIED_WRITER" || !permitted || seal != i.expected_source_sha256 {
            return Err(PgAdmissionError::Unqualified);
        }
        require_pg_writer_epoch(&mut tx, &i.expected_source_sha256, true)?;
        let current=tx.query_opt(
            "SELECT job_id,state,result_digest,row_version,unit_name,launch_token_digest,bundle_digest,termination_intent,started_at_ms FROM attempts WHERE attempt_id=$1 FOR UPDATE",
            &[&i.attempt_id])?.ok_or(PgAdmissionError::InvalidInput)?;
        let job_id: String = current.get(0);
        let previous: String = current.get(1);
        let digest: Option<String> = current.get(2);
        let version: i64 = current.get(3);
        let job = tx.query_one(
            "SELECT resolution,current_attempt_id,workspace_snapshot_json,desired_state FROM jobs WHERE job_id=$1 FOR UPDATE",
            &[&job_id],
        )?;
        let job_resolution: Option<String> = job.get(0);
        let current_attempt: Option<String> = job.get(1);
        let existing = tx.query(
            "SELECT artifact_id,kind,relative_path,digest,media_type,byte_length,truncated,created_at_ms FROM artifacts WHERE attempt_id=$1 ORDER BY artifact_id",
            &[&i.attempt_id],
        )?;
        if artifacts.is_empty() && !existing.is_empty() {
            return Err(PgAdmissionError::Blocked);
        }
        let mut sorted = artifacts.to_vec();
        sorted.sort_by(|a, b| a.artifact_id.cmp(&b.artifact_id));
        let same_artifacts = existing.len() == sorted.len()
            && existing.iter().zip(&sorted).all(|(row, a)| {
                row.get::<_, String>(0) == a.artifact_id
                    && row.get::<_, String>(1) == a.kind
                    && row.get::<_, String>(2) == a.relative_path
                    && row.get::<_, String>(3) == a.digest
                    && row.get::<_, String>(4) == a.media_type
                    && row.get::<_, i64>(5) == a.byte_length
                    && row.get::<_, bool>(6) == a.truncated
                    && row.get::<_, i64>(7) == a.created_at_ms
            });
        if AttemptState::known_db_state(&previous).is_some_and(AttemptState::is_terminal) {
            if previous == i.terminal_state
                && digest.as_deref() == Some(&i.result_digest)
                && job_resolution.as_deref() == Some(&i.terminal_state)
                && same_artifacts
            {
                if current_attempt.is_some()
                    || Self::coherent_reservation(&mut tx, &i.attempt_id)? != Some(target)
                {
                    return Err(PgAdmissionError::Blocked);
                }
                tx.commit().map_err(terminal_commit_error)?;
                return Ok(PgTerminalOutcome::Existing(job_id));
            }
            return Err(PgAdmissionError::IdempotencyConflict);
        }
        if !existing.is_empty() {
            return Err(PgAdmissionError::Blocked);
        }
        // The Job's current Attempt is the only Attempt allowed to commit a
        // fresh terminal effect. A superseded Attempt may not resolve the Job,
        // release another Attempt's capacity, or append terminal events.
        // Completed exact replay above remains legal after the Job clears
        // current_attempt_id.
        if current_attempt.as_deref() != Some(i.attempt_id.as_str()) {
            return Err(PgAdmissionError::Blocked);
        }
        if version != i.expected_row_version
            || !terminal_transition(&previous, &i.terminal_state)
            || job_resolution.is_some()
        {
            return Err(PgAdmissionError::Blocked);
        }
        // The same serializable PG transaction owning terminal+Artifacts MUST
        // enforce a Windows native source-bound kernel event. A caller cannot
        // bypass this by skipping the normal native reconciliation adapter.
        // Linux systemd/cgroup jobs and non-result LOST/orphaned recovery are
        // untouched. The native caller separately proves original OS exit.
        // The provider is an admitted Job identity, not an inference from
        // a mutable file extension. Older R8 candidate admissions used a
        // Linux-looking ".service" name even for the Windows native provider:
        // that mismatch must BLOCK instead of silently bypassing the guard.
        let snapshot_json: String = job.get(2);
        let provider: serde_json::Value =
            serde_json::from_str(&snapshot_json).map_err(|_| PgAdmissionError::Unqualified)?;
        let declared_native = provider
            .pointer("/executionProvider/contract")
            .and_then(serde_json::Value::as_str)
            == Some("windows_native_launcher_v1");
        let native_name = format!("Ordivon.{}", i.attempt_id);
        let original_native: String = current.get(4);
        let mut windows_admission_cancel = false;
        if declared_native || original_native == native_name {
            if original_native != native_name {
                return Err(PgAdmissionError::Blocked);
            }
            if previous == "accepted" && i.terminal_state == "cancelled" {
                // The dispatch fence, not a nonexistent Windows process, is the
                // authority for this distinct terminal case. Validate the original
                // stop event and exact receipt inside the same terminal CAS.
                if job.get::<_, String>(3) != "cancelled"
                    || current.get::<_, String>(7) != "stop_requested"
                    || current.get::<_, Option<i64>>(8).is_some()
                    || i.reason_code != "CANCELLED_BEFORE_DISPATCH"
                    || i.exit_code.is_some()
                {
                    return Err(PgAdmissionError::Blocked);
                }
                if !pre_dispatch_stop_fence(
                    &mut tx,
                    &job_id,
                    &i.attempt_id,
                    i.finished_at_ms,
                    None,
                )? {
                    return Err(PgAdmissionError::Blocked);
                }
                let (_, expected) =
                    pre_dispatch_cancel_evidence(&job_id, &i.attempt_id, i.finished_at_ms)
                        .map_err(|_| PgAdmissionError::InvalidInput)?;
                if i.result_digest != expected.digest
                    || artifacts != std::slice::from_ref(&expected)
                {
                    return Err(PgAdmissionError::Blocked);
                }
                windows_admission_cancel = true;
            } else if matches!(
                i.terminal_state.as_str(),
                "succeeded" | "failed" | "timed_out" | "cancelled"
            ) {
                if artifacts.is_empty() {
                    return Err(PgAdmissionError::Blocked);
                }
                let bundle_digest: Option<String> = current.get(6);
                let bundle_digest = bundle_digest.ok_or(PgAdmissionError::Blocked)?;
                native_windows_drain::require_native_windows_drain_in_terminal_tx(
                    &mut tx,
                    &native_windows_drain::PgWindowsDrainIdentity {
                        job_id: &job_id,
                        attempt_id: &i.attempt_id,
                        source_sha256: &i.expected_source_sha256,
                        launch_token_digest: &current.get::<_, String>(5),
                        request_digest: &bundle_digest,
                        result_digest: &i.result_digest,
                        expected_row_version: i.expected_row_version,
                    },
                )?;
            }
        }
        let changed=tx.execute(
            "UPDATE attempts SET state=$1,result_digest=$2,exit_code=$3,finished_at_ms=$4,row_version=row_version+1 WHERE attempt_id=$5 AND row_version=$6 AND state=$7",
            &[&i.terminal_state,&i.result_digest,&i.exit_code,&i.finished_at_ms,
              &i.attempt_id,&i.expected_row_version,&previous])?;
        if changed != 1 {
            return Err(PgAdmissionError::Blocked);
        }
        for a in artifacts {
            tx.execute(
                "INSERT INTO artifacts(artifact_id,job_id,attempt_id,kind,relative_path,digest,media_type,byte_length,truncated,created_at_ms) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                &[&a.artifact_id,&job_id,&i.attempt_id,&a.kind,&a.relative_path,
                &a.digest,&a.media_type,&a.byte_length,&a.truncated,&a.created_at_ms],
            )?;
        }
        // A terminal Attempt need not be physically quiet. While held,
        // keep any exact resource / GPU / Workspace lease charged to its
        // original owner. Never fabricate one for a pre-allocation Attempt.
        let released_at = (target == ReservationState::Released).then_some(i.finished_at_ms);
        let changed = tx.execute(
            "UPDATE concurrency_reservations SET state=$1,released_at_ms=$2,release_reason=$3,state_observed_at_ms=$4
             WHERE attempt_id=$5 AND state='active' AND released_at_ms IS NULL
             AND NOT EXISTS(SELECT 1 FROM job_allocations WHERE attempt_id=$5
                 AND (state<>'active' OR released_at_ms IS NOT NULL))",
            &[&target.as_db(), &released_at, &i.reason_code, &i.finished_at_ms, &i.attempt_id],
        )?;
        if changed != 1 {
            return Err(PgAdmissionError::Blocked);
        }
        if let Some(released_at) = released_at {
            tx.execute("UPDATE job_allocations SET state='released',released_at_ms=$1 WHERE attempt_id=$2 AND state='active'", &[&released_at,&i.attempt_id])?;
            tx.query_one(
                "SELECT pg_notify('ordivon_runtime_schedule',current_schema())",
                &[],
            )?;
        }
        let changed=tx.execute(
            "UPDATE jobs SET resolution=$1,current_attempt_id=NULL,row_version=row_version+1 WHERE job_id=$2 AND resolution IS NULL",
            &[&i.terminal_state,&job_id])?;
        if changed != 1 {
            return Err(PgAdmissionError::Blocked);
        }
        let start: i64 = tx
            .query_one(
                "SELECT COALESCE(MAX(event_sequence),0)+1 FROM job_events WHERE job_id=$1",
                &[&job_id],
            )?
            .get(0);
        let items = [
            (
                if windows_admission_cancel {
                    "NATIVE_HANDOFF_PREVENTED"
                } else if target == ReservationState::HeldOrphaned {
                    "RESERVATION_HELD_ORPHANED"
                } else {
                    "PROCESS_EXITED"
                },
                if windows_admission_cancel || target == ReservationState::HeldOrphaned {
                    "SYSTEM_DERIVED"
                } else {
                    "SYSTEM_OBSERVED"
                },
                if windows_admission_cancel {
                    serde_json::json!({
                        "resultDigest":i.result_digest,
                        "dispatchIssued":false,
                        "nativeCallIssued":false,
                        "artifactSetDigest":pg_artifact_manifest_digest(artifacts)
                    })
                } else if artifacts.is_empty() {
                    serde_json::json!({"resultDigest":i.result_digest,"exitCode":i.exit_code})
                } else {
                    serde_json::json!({
                        "resultDigest":i.result_digest,
                        "exitCode":i.exit_code,
                        "artifactSetDigest":pg_artifact_manifest_digest(artifacts)
                    })
                },
            ),
            (
                "JOB_TERMINAL",
                "SYSTEM_DERIVED",
                serde_json::json!({"resolution":i.terminal_state}),
            ),
        ];
        for (n, (event_type, origin, detail)) in items.iter().enumerate() {
            let encoded = detail.to_string();
            let digest = format!("sha256:{}", hex::encode(Sha256::digest(encoded.as_bytes())));
            tx.execute(
                "INSERT INTO job_events(event_id,job_id,attempt_id,event_sequence,event_type,origin,previous_state,new_state,reason_code,detail_json,detail_digest,observed_at_ms) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
                &[&format!("event-{}",Uuid::now_v7()),&job_id,&i.attempt_id,
                  &(start+n as i64),event_type,origin,&previous,&i.terminal_state,
                  &i.reason_code,&encoded,&digest,&i.finished_at_ms])?;
        }
        tx.commit().map_err(terminal_commit_error)?;
        Ok(PgTerminalOutcome::Committed(job_id))
    }
}

fn serialization_abort(error: &postgres::Error) -> bool {
    error.code() == Some(&postgres::error::SqlState::T_R_SERIALIZATION_FAILURE)
}

fn terminal_commit_error(error: postgres::Error) -> PgAdmissionError {
    // A server-reported 40001 at COMMIT also proves rollback. A connection
    // failure does not: keep the unknown outcome for explicit reconciliation.
    if serialization_abort(&error) {
        PgAdmissionError::Database(error)
    } else {
        PgAdmissionError::UnknownCommit
    }
}
