//! Pure refinement of one PG lifecycle cut. Not a second state store or
//! authority to signal, dispatch, release capacity, or judge domain effects.
use super::{AttemptState, JobResolution, RuntimeDeliveryDisposition as Delivery};
use crate::PgJobSnapshot;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(super) enum PgSettlement {
    Unqualified,
    Live {
        recovery: bool,
    },
    Held,
    Released {
        resolution: JobResolution,
        result: RunnerResult,
    },
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(super) enum RunnerResult {
    Absent,
    Exact,
    Conflict,
}

impl PgSettlement {
    // Only count execution_result registrations for this Job + Attempt.
    // A single complete registration must match the terminal digest. A
    // control-only outcome (e.g. native stop) may have no Runner result.
    pub(super) fn qualify(
        snapshot: &PgJobSnapshot,
        count: i64,
        complete_digest: Option<&str>,
    ) -> Self {
        if !snapshot.lifecycle_coherent() {
            return Self::Unqualified;
        }
        let Some(raw) = snapshot.resolution.as_deref() else {
            return Self::Live {
                recovery: matches!(
                    AttemptState::known_db_state(&snapshot.attempt_state),
                    Some(
                        AttemptState::Starting | AttemptState::Stopping | AttemptState::Recovering
                    )
                ),
            };
        };
        let Ok(resolution) = JobResolution::parse(raw) else {
            return Self::Unqualified;
        };
        // lifecycle_coherent binds terminal resolution to reservation state.
        if resolution == JobResolution::Orphaned {
            return Self::Held;
        }
        let result = match (count, complete_digest) {
            (0, None) => RunnerResult::Absent,
            (1, Some(digest)) if Some(digest) == snapshot.result_digest.as_deref() => {
                RunnerResult::Exact
            }
            _ => RunnerResult::Conflict,
        };
        Self::Released { resolution, result }
    }

    pub(super) fn resolution(self) -> Option<JobResolution> {
        match self {
            Self::Unqualified | Self::Live { .. } => None,
            Self::Held => Some(JobResolution::Orphaned),
            Self::Released { resolution, .. } => Some(resolution),
        }
    }

    pub(super) fn delivery(self) -> Delivery {
        match self {
            Self::Live { .. } => Delivery::InProgress,
            Self::Released {
                resolution: JobResolution::Lost,
                ..
            } => Delivery::Unknown,
            Self::Released {
                result: RunnerResult::Exact,
                ..
            } => Delivery::Committed,
            _ => Delivery::ReconciliationRequired,
        }
    }

    pub(super) fn recovery_required(self) -> bool {
        match self {
            Self::Live { recovery } => recovery,
            Self::Released { result, .. } => result == RunnerResult::Conflict,
            Self::Held | Self::Unqualified => true,
        }
    }

    pub(super) fn mechanically_converged(self) -> bool {
        matches!(self, Self::Released { .. }) && !self.recovery_required()
    }

    pub(super) fn result_available(self) -> bool {
        self.delivery() == Delivery::Committed
    }
}
