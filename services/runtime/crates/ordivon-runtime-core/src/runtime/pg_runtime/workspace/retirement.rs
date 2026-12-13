//! Workspace retirement uses Runtime-owned PG Claim and active Job admission fences.
//! A caller's release assertion never overrides a still-HELD Claim.
//! PostgreSQL commit and Git worktree removal are separate effects; ambiguity remains explicit.
use super::*;

// An automated collector does not have evidence that the consumer released
// its Workspace merely because the final Job exited successfully. The native
// PG owner must re-read latest activity INSIDE the same admission/close fence,
// not trust the sweep's earlier global SQL snapshot. Explicit
// consumerReleased=true remains the caller's separate release assertion.
const WORKSPACE_JOB_CONTINUATION_HOLD_MS: i64 = 4 * 60 * 60 * 1000;

// Read committed AFTER the shared admission lock, so a recently completed
// Job no longer listed in activeJobIds still retains the Workspace long
// enough for consumers to inspect artifacts and source.
// Include all recorded resource activity, not just Job completion. Reuse
// existing PG jobs/attempts/events/reservations/allocations; no new registry.
pub(super) fn require_recent_pg_job_consumer_continuation(
    tx: &mut postgres::Transaction<'_>,
    workspace_id: &str,
) -> RuntimeResult<()> {
    let row = tx
        .query_one(
            "WITH owned_jobs AS (
                SELECT job_id, created_at_ms FROM jobs WHERE workspace_id=$1
            )
            SELECT GREATEST(
                COALESCE((SELECT MAX(created_at_ms) FROM owned_jobs),0),
                COALESCE((SELECT MAX(GREATEST(a.created_at_ms,a.finished_at_ms)) FROM attempts a
                          JOIN owned_jobs j ON j.job_id=a.job_id),0),
                COALESCE((SELECT MAX(e.observed_at_ms) FROM job_events e
                          JOIN owned_jobs j ON j.job_id=e.job_id),0),
                COALESCE((SELECT MAX(GREATEST(r.acquired_at_ms,r.state_observed_at_ms,r.released_at_ms))
                          FROM concurrency_reservations r JOIN attempts a ON a.attempt_id=r.attempt_id
                          JOIN owned_jobs j ON j.job_id=a.job_id),0),
                COALESCE((SELECT MAX(GREATEST(al.acquired_at_ms,al.released_at_ms))
                          FROM job_allocations al JOIN attempts a ON a.attempt_id=al.attempt_id
                          JOIN owned_jobs j ON j.job_id=a.job_id),0)
            ),
            (EXTRACT(EPOCH FROM clock_timestamp()) * 1000)::bigint",
            &[&workspace_id],
        )
        .map_err(io)?;
    let last_job_activity_ms: i64 = row.get(0);
    let now_ms: i64 = row.get(1);
    if last_job_activity_ms > now_ms.saturating_sub(WORKSPACE_JOB_CONTINUATION_HOLD_MS) {
        return Err(RuntimeError::new(
            RuntimeErrorCode::WorkspaceStateMismatch,
            "Workspace has recent PG Job activity inside the consumer continuation window; an explicit consumerReleased is required before close",
            Some("consumerReleased"),
            true,
        ));
    }
    Ok(())
}

// Durable admission generation persists even when terminal Job rows are pruned.
use universal::WorkspaceAge24Fence;

// One native witness query for the authoritative close and advisory proposal.
pub(super) const WORKSPACE_ACTIVITY_SQL: &str =
    "SELECT COALESCE(g.generation,0), g.last_created_at_ms,
                        FLOOR(EXTRACT(EPOCH FROM clock_timestamp())*1000)::bigint,
                        (SELECT COUNT(*)::bigint FROM jobs WHERE workspace_id=$1),
                        (SELECT MAX(created_at_ms) FROM jobs WHERE workspace_id=$1)
                   FROM (SELECT $1::text AS workspace_id) w
                   LEFT JOIN workspace_job_activity g USING(workspace_id)";

pub(super) struct WorkspaceActivityObservation {
    generation: i64,
    last_created_ms: Option<i64>,
    server_now_ms: i64,
}

impl WorkspaceActivityObservation {
    pub(super) fn from_row(row: &postgres::Row, offset: usize) -> RuntimeResult<Self> {
        let generation: i64 = row.get(offset);
        let last: Option<i64> = row.get(offset + 1);
        let now: i64 = row.get(offset + 2);
        let job_count: i64 = row.get(offset + 3);
        let latest_job: Option<i64> = row.get(offset + 4);
        if generation < 0
            || (generation == 0) != last.is_none()
            || last.is_some_and(|t| t < 0)
            || now < 0
            || generation < job_count
            || latest_job.is_some_and(|t| last.is_none_or(|g| g < t))
        {
            return Err(RuntimeError::new(
                RuntimeErrorCode::WorkspaceStateMismatch,
                "missing or inconsistent durable Workspace admission generation",
                Some("age24Fence"),
                false,
            ));
        }
        Ok(Self {
            generation,
            last_created_ms: last,
            server_now_ms: now,
        })
    }

    pub(super) fn fence(&self, created_ms: u128) -> WorkspaceAge24Fence {
        WorkspaceAge24Fence {
            created_ms,
            activity_generation: self.generation,
            last_created_ms: self.last_created_ms,
        }
    }
}

const WORKSPACE_AGE_24H_MS: u128 = 86_400_000;

#[derive(Debug, PartialEq, Eq)]
enum Age24Rejected {
    InvalidEvidence,
    StaleWitness,
    NotExpired,
}

fn check_age24(
    expected: &WorkspaceAge24Fence,
    observed: &WorkspaceAge24Fence,
    server_now_ms: i64,
    consumer_released: bool,
) -> Result<(), Age24Rejected> {
    if observed.activity_generation < 0
        || (observed.activity_generation == 0) != observed.last_created_ms.is_none()
        || observed.last_created_ms.is_some_and(|t| t < 0)
        || server_now_ms < 0
    {
        return Err(Age24Rejected::InvalidEvidence);
    }
    if expected != observed {
        return Err(Age24Rejected::StaleWitness);
    }
    let last = observed
        .created_ms
        .max(observed.last_created_ms.map_or(0, |t| t as u128));
    let minimum_age_ms = if consumer_released {
        0
    } else {
        WORKSPACE_AGE_24H_MS
    };
    if last
        .checked_add(minimum_age_ms)
        .is_some_and(|deadline| deadline <= server_now_ms as u128)
    {
        Ok(())
    } else {
        Err(Age24Rejected::NotExpired)
    }
}

impl PgRuntime {
    pub(super) fn require_no_workspace_consumers(
        &self,
        tx: &mut postgres::Transaction<'_>,
        workspace_id: &str,
    ) -> RuntimeResult<()> {
        let active: i64 = tx
            .query_one(
                &workspace_consumer_sql("count(*)", "j.workspace_id=$1", ""),
                &[&workspace_id],
            )
            .map_err(io)?
            .get(0);
        if active != 0 {
            return Err(RuntimeError::new(
                RuntimeErrorCode::ConcurrencyLimit,
                "Workspace has PG-owned active, held or unsettled Jobs",
                Some("workspaceId"),
                false,
            ));
        }
        // A Harness Run may be paused between Jobs for an arbitrary duration.
        // Its physical claim lives here, in this Runtime DB and lock domain.
        // This guard is NEVER bypassed by a caller's consumerReleased=true.
        let root = self.config.executor.canonical_store_root().map_err(io)?;
        let claimed: bool = tx
            .query_one(
                HELD_WORKSPACE_CLAIM,
                &[&workspace_id, &root.to_string_lossy().into_owned()],
            )
            .map_err(io)?
            .get(0);
        if claimed {
            return Err(RuntimeError::new(
                RuntimeErrorCode::ConcurrencyLimit,
                "Workspace has Runtime-owned long-lived consumer Claims",
                Some("workspaceId"),
                false,
            ));
        }
        Ok(())
    }

    /// Close only when PG proves no active or held consumer, then reuse the
    /// existing workspace source/dirty/continuation and dependency checks.
    pub fn close_workspace(
        &self,
        request: &WorkspaceCloseRequest,
    ) -> RuntimeResult<WorkspaceCloseResult> {
        request
            .validate_shape()
            .map_err(super::super::error::map_universal_error)?;
        self.close_workspace_with_age24(request, request.age24_fence.as_ref())
    }

    fn close_workspace_with_age24(
        &self,
        request: &WorkspaceCloseRequest,
        age24: Option<&WorkspaceAge24Fence>,
    ) -> RuntimeResult<WorkspaceCloseResult> {
        let mut db = self.store()?;
        let mut tx = self.begin_workspace_effect_tx(&mut db)?;
        self.require_no_workspace_consumers(&mut tx, &request.workspace_id)?;
        // A direct, exact-source close is itself an explicit retirement request.
        // The native PG consumer and dependency fences remain authoritative;
        // an automated age-qualified scan still needs its original witness.
        let explicit_source_close =
            age24.is_none() && request.expected_source_state_digest.is_some();
        if !request.consumer_released && !explicit_source_close {
            // The external lifecycle script's initial PG snapshot is
            // advisory only: a Job can start and complete during the scan.
            // This guard shares the native admission lock with workspace.close
            // and must precede any Git/worktree effect.
            require_recent_pg_job_consumer_continuation(&mut tx, &request.workspace_id)?;
        }
        let dependents =
            universal::workspace_cleanup_dependents(&self.config.executor, &request.workspace_id)
                .map_err(io)?;
        if !dependents.is_empty() {
            return Err(RuntimeError::new(
                RuntimeErrorCode::ConcurrencyLimit,
                "Workspace has dependent Workspaces",
                Some("workspaceId"),
                false,
            ));
        }
        // Read this witness AFTER acquiring the same native lock used by
        // Job admission, not from the earlier external scan.
        let age_observed = if age24.is_some() {
            let row = tx
                .query_one(WORKSPACE_ACTIVITY_SQL, &[&request.workspace_id])
                .map_err(io)?;
            Some(WorkspaceActivityObservation::from_row(&row, 0)?)
        } else {
            None
        };
        let check = |created_ms: u128| {
            if let (Some(expected), Some(activity)) = (age24, &age_observed) {
                let observed = activity.fence(created_ms);
                check_age24(
                    expected,
                    &observed,
                    activity.server_now_ms,
                    request.consumer_released,
                )
                .map_err(|reason| {
                    universal::UniversalExecError::new(
                        universal::UniversalExecErrorCode::RevisionMismatch,
                        format!("age-qualified retirement rejected: {reason:?}"),
                        Some("workspaceId"),
                        true,
                    )
                })?;
            }
            Ok(())
        };
        let result = universal::remove_git_workspace_checked(
            &self.config.executor,
            request,
            age24
                .is_some()
                .then_some(&check as &dyn Fn(u128) -> Result<(), universal::UniversalExecError>),
            explicit_source_close,
        )
        .map_err(super::super::error::map_universal_error)?;
        workspace_effect_commit(tx.commit(), "workspace.close")?;
        Ok(result)
    }
}

#[cfg(test)]
mod continuation_resource_activity_tests {
    use super::*;

    #[test]
    #[ignore = "requires explicitly disposable ORDIVON_PG_TEST_DSN"]
    fn native_pg_recent_resource_release_extends_continuation_not_job_liveness() {
        let dsn = std::env::var("ORDIVON_PG_TEST_DSN")
            .expect("dedicated disposable PostgreSQL cluster required");
        let mut pg = postgres::Client::connect(&dsn, postgres::NoTls).unwrap();
        pg.batch_execute(
            "CREATE TEMP TABLE jobs (job_id TEXT PRIMARY KEY, workspace_id TEXT, created_at_ms BIGINT);
             CREATE TEMP TABLE attempts (attempt_id TEXT PRIMARY KEY, job_id TEXT, created_at_ms BIGINT, finished_at_ms BIGINT);
             CREATE TEMP TABLE job_events (job_id TEXT, observed_at_ms BIGINT);
             CREATE TEMP TABLE concurrency_reservations (attempt_id TEXT, acquired_at_ms BIGINT, state_observed_at_ms BIGINT, released_at_ms BIGINT);
             CREATE TEMP TABLE job_allocations (attempt_id TEXT, acquired_at_ms BIGINT, released_at_ms BIGINT);
             INSERT INTO jobs VALUES ('j','ws',1),('other','ws-other',1);
             INSERT INTO attempts VALUES ('a','j',1,1),('other-a','other',1,1);
             INSERT INTO concurrency_reservations VALUES ('a',1,1,1);
             INSERT INTO job_allocations VALUES ('a',1,1);
             INSERT INTO job_allocations VALUES ('other-a',1,(EXTRACT(EPOCH FROM clock_timestamp())*1000)::bigint);"
        ).unwrap();
        let mut tx = pg.transaction().unwrap();
        assert!(require_recent_pg_job_consumer_continuation(&mut tx, "ws").is_ok());
        for (update, restore) in [
            (
                "UPDATE concurrency_reservations SET released_at_ms=(EXTRACT(EPOCH FROM clock_timestamp())*1000)::bigint WHERE attempt_id='a'",
                "UPDATE concurrency_reservations SET released_at_ms=1 WHERE attempt_id='a'",
            ),
            (
                "UPDATE job_allocations SET released_at_ms=(EXTRACT(EPOCH FROM clock_timestamp())*1000)::bigint WHERE attempt_id='a'",
                "UPDATE job_allocations SET released_at_ms=1 WHERE attempt_id='a'",
            ),
        ] {
            tx.batch_execute(update).unwrap();
            assert!(require_recent_pg_job_consumer_continuation(&mut tx, "ws").is_err());
            tx.batch_execute(restore).unwrap();
            assert!(require_recent_pg_job_consumer_continuation(&mut tx, "ws").is_ok());
        }
        tx.rollback().unwrap();
    }
}

#[cfg(test)]
mod age24_fence_tests {
    use super::*;
    fn witness(created_ms: u128, count: i64, last: Option<i64>) -> WorkspaceAge24Fence {
        WorkspaceAge24Fence {
            created_ms,
            activity_generation: count,
            last_created_ms: last,
        }
    }
    #[test]
    fn explicit_release_retires_age_but_not_admission_generation_or_clock() {
        let w = witness(1000, 1, Some(2000));
        let same_time_new_job = witness(1000, 2, Some(2000));
        assert_eq!(check_age24(&w, &w, 2000, true), Ok(()));
        assert_eq!(
            check_age24(&w, &w, 1999, true),
            Err(Age24Rejected::NotExpired)
        );
        assert_eq!(
            check_age24(&w, &same_time_new_job, 2000, true),
            Err(Age24Rejected::StaleWitness)
        );
        assert_eq!(
            check_age24(&w, &w, 2000, false),
            Err(Age24Rejected::NotExpired)
        );
    }
    #[test]
    fn never_job_creation_boundary() {
        let w = witness(1000, 0, None);
        assert_eq!(
            check_age24(&w, &w, 86_400_999, false),
            Err(Age24Rejected::NotExpired)
        );
        assert_eq!(check_age24(&w, &w, 86_401_000, false), Ok(()));
    }
    #[test]
    fn last_birth_and_creation_max() {
        let w = witness(1000, 1, Some(2000));
        assert_eq!(
            check_age24(&w, &w, 86_401_999, false),
            Err(Age24Rejected::NotExpired)
        );
        assert_eq!(check_age24(&w, &w, 86_402_000, false), Ok(()));
        let b = witness(2000, 1, Some(1000));
        assert_eq!(
            check_age24(&b, &b, 86_401_999, false),
            Err(Age24Rejected::NotExpired)
        );
    }
    #[test]
    fn same_time_new_job_invalidates_witness() {
        let w = witness(1000, 1, Some(2000));
        let new = witness(1000, 2, Some(2000));
        assert_eq!(
            check_age24(&w, &new, 999_000_000, false),
            Err(Age24Rejected::StaleWitness)
        );
    }
    #[test]
    fn out_of_order_job_invalidates_witness() {
        let w = witness(1000, 1, Some(2000));
        let new = witness(1000, 2, Some(2000));
        assert_eq!(
            check_age24(&w, &new, 999_000_000, false),
            Err(Age24Rejected::StaleWitness)
        );
    }
    #[test]
    fn no_source_change_does_not_imply_generation_equality() {
        let w = witness(1000, 1, Some(2000));
        let new = witness(1000, 2, Some(90_000_000));
        assert_eq!(
            check_age24(&w, &new, 90_001_000, false),
            Err(Age24Rejected::StaleWitness)
        );
        assert_eq!(
            check_age24(&new, &new, 90_001_000, false),
            Err(Age24Rejected::NotExpired)
        );
    }
    #[test]
    fn incarnation_mismatch() {
        let w = witness(1000, 0, None);
        let new = witness(2000, 0, None);
        assert_eq!(
            check_age24(&w, &new, 999_000_000, false),
            Err(Age24Rejected::StaleWitness)
        );
    }
    #[test]
    fn invalid_or_overflow_evidence_fails_closed() {
        for w in [
            witness(0, -1, None),
            witness(0, 1, None),
            witness(0, 0, Some(1)),
            witness(0, 1, Some(-1)),
        ] {
            assert_eq!(
                check_age24(&w, &w, 999_000_000, false),
                Err(Age24Rejected::InvalidEvidence)
            );
        }
        let w = witness(u128::MAX, 0, None);
        assert_eq!(
            check_age24(&w, &w, i64::MAX, false),
            Err(Age24Rejected::NotExpired)
        );
        let w = witness(1000, 0, None);
        assert_eq!(
            check_age24(&w, &w, -1, false),
            Err(Age24Rejected::InvalidEvidence)
        );
    }
    #[test]
    fn monotone_deadline_boundaries() {
        for created in [0_u128, 1, 1000, 86_400_000] {
            for last in [0_i64, 1, 1000, 86_400_000] {
                let w = witness(created, 1, Some(last));
                let deadline = (created.max(last as u128) + WORKSPACE_AGE_24H_MS) as i64;
                for delta in [-1, 0, 1, 1000] {
                    assert_eq!(
                        check_age24(&w, &w, deadline + delta, false).is_ok(),
                        delta >= 0
                    );
                }
            }
        }
    }
}
