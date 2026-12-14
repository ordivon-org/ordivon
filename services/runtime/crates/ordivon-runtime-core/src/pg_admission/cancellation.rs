//! PostgreSQL admission owner: cancellation.
use super::*;
use crate::runtime::{AttemptLifecycleContract, AttemptState};

/// The original stop intent is immutable across a qualified writer upgrade.
/// Validate its stored digest and causal boundary, not a re-encoding with
/// today's source seal. A terminal reader also supplies its source event sequence.
pub(crate) fn pre_dispatch_stop_fence(
    tx: &mut postgres::Transaction<'_>,
    job: &str,
    attempt: &str,
    stopped_at: i64,
    terminal_sequence: Option<i64>,
) -> Result<bool, PgAdmissionError> {
    let rows = tx.query(
        "SELECT event_sequence,origin,previous_state,new_state,reason_code,detail_json,detail_digest,observed_at_ms
         FROM job_events WHERE job_id=$1 AND attempt_id=$2 AND event_type='STOP_REQUESTED'
         AND NOT EXISTS(SELECT 1 FROM job_events e WHERE e.job_id=$1 AND e.attempt_id=$2
             AND (e.event_type IN ('DISPATCH_ISSUED','RUNNER_BOUND','WINDOWS_NATIVE_JOB_DRAIN_OBSERVED')
                  OR ($3::bigint IS NULL AND e.event_type IN ('NATIVE_HANDOFF_PREVENTED','PROCESS_EXITED','RESERVATION_HELD_ORPHANED','JOB_TERMINAL'))))
         LIMIT 2",
        &[&job, &attempt, &terminal_sequence],
    )?;
    let [row] = rows.as_slice() else {
        return Ok(false);
    };
    let seq: i64 = row.get(0);
    let detail: String = row.get(5);
    let digest: String = row.get(6);
    let parsed = serde_json::from_str::<serde_json::Value>(&detail).ok();
    let intent_valid = parsed
        .as_ref()
        .and_then(|value| value.as_object())
        .is_some_and(|object| {
            object.len() == 1
                && object
                    .get("cancelIntentDigest")
                    .and_then(|v| v.as_str())
                    .and_then(|v| v.strip_prefix("sha256:"))
                    .is_some_and(|v| {
                        v.len() == 64
                            && v.bytes()
                                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                    })
        });
    Ok(seq > 0
        && terminal_sequence.is_none_or(|terminal| seq < terminal)
        && row.get::<_, String>(1) == "SYSTEM_DERIVED"
        && row.get::<_, Option<String>>(2).as_deref() == Some("accepted")
        && row.get::<_, Option<String>>(3).as_deref() == Some("accepted")
        && row.get::<_, String>(4) == "CANCEL_INTENT_AWAITING_DISPATCH_FENCE"
        && row.get::<_, i64>(7) == stopped_at
        && intent_valid
        && digest == format!("sha256:{}", hex::encode(Sha256::digest(detail.as_bytes()))))
}

impl PgAdmissionStore {
    /// Persist only a cancel/stop intent. Do not infer that a runner has
    /// stopped, release capacity, or resolve an accepted Job without an
    /// independently observed dispatch fence and terminal receipt.
    pub fn request_cancel_intent(
        &mut self,
        i: &PgCancelIntent,
    ) -> Result<PgCancelOutcome, PgAdmissionError> {
        if i.job_id.is_empty()
            || i.observed_at_ms < 0
            || i.expected_source_sha256.len() != 64
            || !i
                .expected_source_sha256
                .bytes()
                .all(|b| b.is_ascii_hexdigit())
        {
            return Err(PgAdmissionError::InvalidInput);
        }

        let mut tx = self
            .client
            .build_transaction()
            .isolation_level(IsolationLevel::Serializable)
            .start()?;
        // Same serialization boundary as admission and terminal CAS.
        tx.query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])?;
        let authority = tx.query_opt(
            "SELECT state,source_sha256,promotion_allowed FROM _stage_control WHERE id='source' FOR UPDATE",
            &[],
        )?.ok_or(PgAdmissionError::Unqualified)?;
        let state: String = authority.get(0);
        let source: String = authority.get(1);
        let permitted: bool = authority.get(2);
        if state != "QUALIFIED_WRITER" || !permitted || source != i.expected_source_sha256 {
            return Err(PgAdmissionError::Unqualified);
        }
        require_pg_writer_epoch(&mut tx, &i.expected_source_sha256, true)?;

        let job = tx.query_opt(
            "SELECT resolution,desired_state,current_attempt_id FROM jobs WHERE job_id=$1 FOR UPDATE",
            &[&i.job_id],
        )?.ok_or(PgAdmissionError::InvalidInput)?;
        let resolution: Option<String> = job.get(0);
        let desired: String = job.get(1);
        let current_attempt: Option<String> = job.get(2);

        if resolution.is_some() && resolution.as_deref() != Some("orphaned") {
            tx.commit().map_err(|_| PgAdmissionError::UnknownCommit)?;
            return Ok(PgCancelOutcome::Existing(i.job_id.clone()));
        }
        let attempt_id = if resolution.as_deref() == Some("orphaned") {
            // A resolved orphan has no current_attempt_id; use the latest
            // durable Attempt and prove the reservation is still held.
            tx.query_opt(
                "SELECT attempt_id FROM attempts WHERE job_id=$1 ORDER BY attempt_number DESC LIMIT 1",
                &[&i.job_id],
            )?.ok_or(PgAdmissionError::Blocked)?.get::<_, String>(0)
        } else {
            current_attempt.ok_or(PgAdmissionError::Blocked)?
        };
        let attempt = tx.query_opt(
            "SELECT state,termination_intent FROM attempts WHERE attempt_id=$1 AND job_id=$2 FOR UPDATE",
            &[&attempt_id,&i.job_id],
        )?.ok_or(PgAdmissionError::Blocked)?;
        let previous: String = attempt.get(0);
        let previous_state =
            AttemptState::parse(&previous).map_err(|_| PgAdmissionError::Blocked)?;
        let stop_intent: String = attempt.get(1);

        // Never treat a lifecycle projection alone as evidence that a
        // stopped/terminal attempt released its real capacity.
        let reservation = tx
            .query_opt(
                "SELECT state FROM concurrency_reservations WHERE attempt_id=$1 FOR UPDATE",
                &[&attempt_id],
            )?
            .ok_or(PgAdmissionError::Blocked)?;
        let reservation_state: String = reservation.get(0);
        let is_orphan = resolution.as_deref() == Some("orphaned");
        if is_orphan {
            if previous != "orphaned" || reservation_state != "held_orphaned" {
                return Err(PgAdmissionError::Blocked);
            }
        } else if !(previous_state == AttemptState::Accepted
            || AttemptLifecycleContract::stopping_target_state(previous_state).is_some())
            || reservation_state != "active"
        {
            return Err(PgAdmissionError::Blocked);
        }

        if desired == "cancelled"
            && stop_intent == "stop_requested"
            && (is_orphan
                || previous_state == AttemptState::Accepted
                || previous_state == AttemptState::Stopping)
        {
            tx.commit().map_err(|_| PgAdmissionError::UnknownCommit)?;
            return Ok(PgCancelOutcome::Existing(i.job_id.clone()));
        }
        if !matches!(desired.as_str(), "run" | "cancelled")
            || !matches!(stop_intent.as_str(), "natural" | "stop_requested")
        {
            return Err(PgAdmissionError::Blocked);
        }

        // First record the Job intent, even when its Attempt has not yet
        // started. An accepted Attempt stays accepted until dispatch fencing
        // and terminal ownership prove that early cancellation completed.
        if desired != "cancelled" {
            let changed = tx.execute(
                "UPDATE jobs SET desired_state='cancelled',row_version=row_version+1 WHERE job_id=$1 AND desired_state='run'",
                &[&i.job_id],
            )?;
            if changed != 1 {
                return Err(PgAdmissionError::Blocked);
            }
        }
        let next_state = AttemptLifecycleContract::stopping_target_state(previous_state)
            .map(AttemptState::as_db)
            .unwrap_or(previous.as_str());
        let changed = tx.execute(
            "UPDATE attempts SET state=$1,termination_intent='stop_requested',row_version=row_version+1 WHERE attempt_id=$2 AND state=$3 AND termination_intent=$4",
            &[&next_state,&attempt_id,&previous,&stop_intent],
        )?;
        if changed != 1 {
            return Err(PgAdmissionError::Blocked);
        }
        let next_sequence: i64 = tx
            .query_one(
                "SELECT COALESCE(MAX(event_sequence),0)+1 FROM job_events WHERE job_id=$1",
                &[&i.job_id],
            )?
            .get(0);
        let reason = if is_orphan {
            "ORPHAN_CANCEL_INTENT_COMMITTED"
        } else if previous == "accepted" {
            "CANCEL_INTENT_AWAITING_DISPATCH_FENCE"
        } else {
            "CANCEL_INTENT_COMMITTED"
        };
        let detail = cancel_detail(i);
        let digest = format!("sha256:{}", hex::encode(Sha256::digest(detail.as_bytes())));
        tx.execute(
            "INSERT INTO job_events(event_id,job_id,attempt_id,event_sequence,event_type,origin,previous_state,new_state,reason_code,detail_json,detail_digest,observed_at_ms) VALUES($1,$2,$3,$4,'STOP_REQUESTED','SYSTEM_DERIVED',$5,$6,$7,$8,$9,$10)",
            &[&format!("event-{}", Uuid::now_v7()),&i.job_id,&attempt_id,&next_sequence,
                &previous,&next_state,&reason,&detail,&digest,&i.observed_at_ms],
        )?;
        // No capacity release, no resolved Job, no runner side effects.
        tx.commit().map_err(|_| PgAdmissionError::UnknownCommit)?;
        Ok(PgCancelOutcome::IntentRecorded(i.job_id.clone()))
    }
}

impl PgAdmissionStore {
    /// Reconcile a lost COMMIT acknowledgement using a NEW qualified PG
    /// connection. Only an exact durable STOP_REQUESTED event plus coherent
    /// Job/Attempt/Reservation state proves this particular cancel intent.
    /// Absence is INCONCLUSIVE, never proof that a mutation did not commit.
    pub fn observe_cancel_intent(
        &mut self,
        i: &PgCancelIntent,
    ) -> Result<PgCancelObservation, PgAdmissionError> {
        if i.job_id.is_empty()
            || i.observed_at_ms < 0
            || i.expected_source_sha256.len() != 64
            || !i
                .expected_source_sha256
                .bytes()
                .all(|b| b.is_ascii_hexdigit())
        {
            return Err(PgAdmissionError::InvalidInput);
        }
        let mut tx = self
            .client
            .build_transaction()
            .isolation_level(IsolationLevel::RepeatableRead)
            .read_only(true)
            .start()?;
        let authority = tx.query_opt(
            "SELECT state,source_sha256,promotion_allowed FROM _stage_control WHERE id='source'",
            &[],
        )?.ok_or(PgAdmissionError::Unqualified)?;
        let state: String = authority.get(0);
        let source: String = authority.get(1);
        let permitted: bool = authority.get(2);
        if state != "QUALIFIED_WRITER" || !permitted || source != i.expected_source_sha256 {
            return Err(PgAdmissionError::Unqualified);
        }
        require_pg_writer_epoch(&mut tx, &i.expected_source_sha256, false)?;
        let Some(job) = tx.query_opt(
            "SELECT desired_state,resolution,current_attempt_id FROM jobs WHERE job_id=$1",
            &[&i.job_id],
        )?
        else {
            return Ok(PgCancelObservation::Inconclusive);
        };
        let desired: String = job.get(0);
        let resolution: Option<String> = job.get(1);
        let current_attempt: Option<String> = job.get(2);
        if desired != "cancelled" {
            return Ok(PgCancelObservation::Inconclusive);
        }
        let attempt_id = if resolution.is_some() {
            tx.query_opt(
                "SELECT attempt_id FROM attempts WHERE job_id=$1 ORDER BY attempt_number DESC LIMIT 1",
                &[&i.job_id],
            )?.map(|row| row.get::<_, String>(0))
        } else {
            current_attempt
        };
        let Some(attempt_id) = attempt_id else {
            return Ok(PgCancelObservation::Inconclusive);
        };
        let Some(attempt) = tx.query_opt(
            "SELECT state,termination_intent FROM attempts WHERE attempt_id=$1 AND job_id=$2",
            &[&attempt_id, &i.job_id],
        )?
        else {
            return Ok(PgCancelObservation::Inconclusive);
        };
        let attempt_state: String = attempt.get(0);
        let intent: String = attempt.get(1);
        if intent != "stop_requested" {
            return Ok(PgCancelObservation::Inconclusive);
        }
        let Some(reservation) = tx.query_opt(
            "SELECT state FROM concurrency_reservations WHERE attempt_id=$1",
            &[&attempt_id],
        )?
        else {
            return Ok(PgCancelObservation::Inconclusive);
        };
        let reservation_state: String = reservation.get(0);
        let coherent = if resolution.as_deref() == Some("orphaned") {
            attempt_state == "orphaned" && reservation_state == "held_orphaned"
        } else if resolution.is_some() {
            matches!(
                attempt_state.as_str(),
                "succeeded" | "failed" | "timed_out" | "cancelled" | "lost"
            ) && reservation_state == "released"
        } else {
            matches!(attempt_state.as_str(), "accepted" | "stopping")
                && reservation_state == "active"
        };
        if !coherent {
            return Ok(PgCancelObservation::Inconclusive);
        }
        let detail = cancel_detail(i);
        let event_digest = format!("sha256:{}", hex::encode(Sha256::digest(detail.as_bytes())));
        let event_exists: bool = tx.query_one(
            "SELECT EXISTS(SELECT 1 FROM job_events WHERE job_id=$1 AND attempt_id=$2 AND event_type='STOP_REQUESTED' AND origin='SYSTEM_DERIVED' AND detail_digest=$3 AND detail_json=$4 AND observed_at_ms=$5 AND reason_code IN ('CANCEL_INTENT_AWAITING_DISPATCH_FENCE','CANCEL_INTENT_COMMITTED','ORPHAN_CANCEL_INTENT_COMMITTED'))",
            &[&i.job_id,&attempt_id,&event_digest,&detail,&i.observed_at_ms],
        )?.get(0);
        if !event_exists {
            return Ok(PgCancelObservation::Inconclusive);
        }
        tx.commit().map_err(|_| PgAdmissionError::UnknownCommit)?;
        Ok(PgCancelObservation::Confirmed(i.job_id.clone()))
    }
}
