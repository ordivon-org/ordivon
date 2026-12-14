use super::terminal_event::qualified_manifest;
use super::types::{PgJobReadback, PgJobSnapshot};
use crate::pg_admission::{require_pg_writer_epoch, PgAdmissionError, PgAdmissionStore};
use crate::runtime::ReservationState;
use postgres::{IsolationLevel, Transaction};

impl PgAdmissionStore {
    /// Missing Allocation is legal before dispatch. If present, its release
    /// witness must agree with the Reservation, including during exact replay.
    pub(crate) fn coherent_reservation(
        tx: &mut Transaction<'_>,
        attempt: &str,
    ) -> Result<Option<ReservationState>, PgAdmissionError> {
        let Some(row) = tx.query_opt(
            "SELECT c.state AS capacity_state, c.released_at_ms AS reservation_released_at,
                    x.state AS allocation_state, x.released_at_ms AS allocation_released_at
             FROM concurrency_reservations c LEFT JOIN job_allocations x USING (attempt_id)
             WHERE c.attempt_id=$1",
            &[&attempt],
        )?
        else {
            return Ok(None);
        };
        Ok(Self::reservation_from_row(&row))
    }

    pub(crate) fn reservation_from_row(row: &postgres::Row) -> Option<ReservationState> {
        let state = ReservationState::parse(row.get::<_, Option<&str>>("capacity_state")?).ok()?;
        let released = state == ReservationState::Released;
        let timestamp_matches = |time: Option<i64>| {
            if released {
                time.is_some_and(|ms| ms >= 0)
            } else {
                time.is_none()
            }
        };
        let allocation_matches =
            row.get::<_, Option<&str>>("allocation_state")
                .is_none_or(|allocation| {
                    allocation == (if released { "released" } else { "active" })
                        && timestamp_matches(row.get("allocation_released_at"))
                });
        (timestamp_matches(row.get("reservation_released_at")) && allocation_matches)
            .then_some(state)
    }

    /// Read a single consistent Job/Attempt/Reservation snapshot without
    /// changing durable state. Only the qualified, source-bound PG writer
    /// namespace can be observed; a staged import is never current truth.
    /// An incoherent or absent row is INCONCLUSIVE, not a missing/terminal Job.
    pub fn observe_job_readonly(
        &mut self,
        job_id: &str,
        expected_source_sha256: &str,
    ) -> Result<PgJobReadback, PgAdmissionError> {
        let mut tx = self
            .client
            .build_transaction()
            .isolation_level(IsolationLevel::RepeatableRead)
            .read_only(true)
            .start()?;
        let snapshot = Self::observe_job_snapshot(&mut tx, job_id, expected_source_sha256)?;
        tx.commit()?;
        Ok(snapshot)
    }

    /// Extend a caller's read-only REPEATABLE READ snapshot with the canonical
    /// writer, Job, Attempt, Reservation, and terminal evidence qualifications.
    pub(crate) fn observe_job_snapshot(
        tx: &mut Transaction<'_>,
        job_id: &str,
        expected_source_sha256: &str,
    ) -> Result<PgJobReadback, PgAdmissionError> {
        Ok(
            match Self::observe_job_and_manifest(tx, job_id, expected_source_sha256)? {
                Some((snapshot, _)) => PgJobReadback::Observed(snapshot),
                None => PgJobReadback::Inconclusive,
            },
        )
    }

    pub(crate) fn observe_job_and_manifest(
        tx: &mut Transaction<'_>,
        job_id: &str,
        expected_source_sha256: &str,
    ) -> Result<Option<super::QualifiedJob>, PgAdmissionError> {
        if job_id.is_empty()
            || expected_source_sha256.len() != 64
            || !expected_source_sha256
                .bytes()
                .all(|byte| byte.is_ascii_hexdigit())
        {
            return Err(PgAdmissionError::InvalidInput);
        }
        let owner = tx.query_opt(
            "SELECT state, source_sha256, promotion_allowed FROM _stage_control WHERE id='source'",
            &[],
        )?.ok_or(PgAdmissionError::Unqualified)?;
        let state: String = owner.get(0);
        let source: String = owner.get(1);
        let permitted: bool = owner.get(2);
        if state != "QUALIFIED_WRITER" || source != expected_source_sha256 || !permitted {
            return Err(PgAdmissionError::Unqualified);
        }
        // A source-qualified row can survive PITR on a new WAL timeline.
        // Current Job readback must not promote restored historical data to
        // installed/current authority without the operator-owned PG epoch.
        // This is a read-only check; forensic SQL can still inspect old rows.
        require_pg_writer_epoch(tx, expected_source_sha256, false)?;
        let Some(job) = tx.query_opt(
            "SELECT desired_state, resolution, current_attempt_id, row_version FROM jobs WHERE job_id=$1",
            &[&job_id],
        )? else {
            return Ok(None);
        };
        let Some(attempt) = tx.query_opt(
            "SELECT attempt_id, state, termination_intent, result_digest, finished_at_ms, row_version, started_at_ms \
             FROM attempts WHERE job_id=$1 ORDER BY attempt_number DESC LIMIT 1",
            &[&job_id],
        )? else {
            return Ok(None);
        };
        let attempt_id: String = attempt.get(0);
        // The selected Attempt cannot certify the whole Job while an older
        // Attempt still has an unresolved lifecycle or capacity reservation.
        // Only the selected orphan can remain held. All predecessors must
        // have released both the reservation and any existing allocation.
        let unsettled_history: bool = tx.query_one(
            "SELECT EXISTS(SELECT 1 FROM attempts a
             LEFT JOIN concurrency_reservations c USING (attempt_id)
             LEFT JOIN job_allocations x USING (attempt_id)
             WHERE a.job_id=$1 AND a.attempt_id<>$2 AND (
               a.state NOT IN ('succeeded','failed','timed_out','cancelled','lost')
               OR c.state IS DISTINCT FROM 'released' OR COALESCE(c.released_at_ms,-1)<0
               OR (x.attempt_id IS NOT NULL AND (x.state<>'released' OR COALESCE(x.released_at_ms,-1)<0))))",
            &[&job_id, &attempt_id],
        )?.get(0);
        if unsettled_history {
            return Ok(None);
        }
        let Some(reservation) = Self::coherent_reservation(tx, &attempt_id)? else {
            return Ok(None);
        };
        let snapshot = PgJobSnapshot {
            job_id: job_id.to_owned(),
            desired_state: job.get(0),
            resolution: job.get(1),
            current_attempt_id: job.get(2),
            job_row_version: job.get(3),
            attempt_id,
            attempt_state: attempt.get(1),
            termination_intent: attempt.get(2),
            result_digest: attempt.get(3),
            started_at_ms: attempt.get(6),
            finished_at_ms: attempt.get(4),
            attempt_row_version: attempt.get(5),
            reservation_state: reservation.as_db().to_owned(),
        };
        if !snapshot.lifecycle_coherent() {
            return Ok(None);
        }
        Ok(qualified_manifest(tx, &snapshot)?.map(|manifest| (Box::new(snapshot), manifest)))
    }
}
