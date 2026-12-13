use super::types::PgJobSnapshot;
use crate::runtime::{
    AttemptState, AttemptTerminationIntent, JobDesiredState, JobResolution, ReservationContract,
    ReservationState,
};

impl PgJobSnapshot {
    // A coherent projection is not a proof that the process ran or an external
    // effect happened. It only excludes contradictory durable PG rows.
    pub(crate) fn lifecycle_coherent(&self) -> bool {
        let Some(state) = AttemptState::known_db_state(&self.attempt_state) else {
            return false;
        };
        if self.job_row_version < 0
            || self.attempt_row_version < 0
            || JobDesiredState::parse(&self.desired_state).is_err()
            || AttemptTerminationIntent::parse(&self.termination_intent).is_err()
        {
            return false;
        }
        match self.resolution.as_deref() {
            None => {
                self.current_attempt_id.as_deref() == Some(self.attempt_id.as_str())
                    && !state.is_terminal()
                    && self.reservation_state == ReservationState::Active.as_db()
                    && self.result_digest.is_none()
                    && self.finished_at_ms.is_none()
            }
            Some(resolution) => {
                let Ok(resolution) = JobResolution::parse(resolution) else {
                    return false;
                };
                ReservationContract::terminal_target_with_evidence(
                    state,
                    self.result_digest
                        .as_deref()
                        .is_some_and(|value| !value.is_empty()),
                    self.finished_at_ms.is_some_and(|value| value >= 0),
                    Some(resolution),
                    self.current_attempt_id.is_some(),
                )
                .is_ok_and(|target| self.reservation_state == target.as_db())
            }
        }
    }
}
