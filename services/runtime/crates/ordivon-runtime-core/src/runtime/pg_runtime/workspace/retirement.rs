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

// R2: The Job history witness is NOT a source hash or a claimed consumer release.
// count/latest identity catches an admission with the same timestamp, provided
// the durable Job ledger is append-only. A persistent generation is required
// if ledger compaction can remove/rewrite Jobs.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct WorkspaceAge24Fence {
    pub(crate) created_ms: u128,
    pub(crate) job_count: i64,
    pub(crate) latest_job: Option<(i64, String)>,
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
) -> Result<(), Age24Rejected> {
    if observed.job_count < 0
        || (observed.job_count == 0) != observed.latest_job.is_none()
        || observed.latest_job.as_ref().is_some_and(|(t, id)| *t < 0 || id.is_empty())
        || server_now_ms < 0
    {
        return Err(Age24Rejected::InvalidEvidence);
    }
    if expected != observed {
        return Err(Age24Rejected::StaleWitness);
    }
    let last = observed.created_ms.max(
        observed.latest_job.as_ref().map_or(0, |(t, _)| *t as u128),
    );
    if last.checked_add(WORKSPACE_AGE_24H_MS)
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
        let claimed: i64 = tx
            .query_one(
                "SELECT count(*) FROM workspace_consumer_claims
             WHERE store_root=$1 AND workspace_id=$2 AND state='held'",
                &[
                    &self
                        .config
                        .executor
                        .canonical_store_root()
                        .map_err(io)?
                        .to_string_lossy()
                        .into_owned(),
                    &workspace_id,
                ],
            )
            .map_err(io)?
            .get(0);
        if claimed != 0 {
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
        self.close_workspace_with_age24(request, None)
    }

    /// Internal native R2 candidate; the caller/transport must supply an
    /// observed age witness. No new registry or cleanup authority.
    pub(crate) fn close_workspace_age24(
        &self,
        request: &WorkspaceCloseRequest,
        expected: &WorkspaceAge24Fence,
    ) -> RuntimeResult<WorkspaceCloseResult> {
        if request.consumer_released || request.expected_source_state_digest.is_none() {
            return Err(RuntimeError::new(
                RuntimeErrorCode::WorkspaceStateMismatch,
                "age-qualified retirement requires exact source CAS without a consumer-release assertion",
                Some("expectedSourceStateDigest"),
                false,
            ));
        }
        self.close_workspace_with_age24(request, Some(expected))
    }

    fn close_workspace_with_age24(
        &self,
        request: &WorkspaceCloseRequest,
        age24: Option<&WorkspaceAge24Fence>,
    ) -> RuntimeResult<WorkspaceCloseResult> {
        let mut db = self.store()?;
        let mut tx = self.begin_workspace_effect_tx(&mut db)?;
        self.require_no_workspace_consumers(&mut tx, &request.workspace_id)?;
        if !request.consumer_released {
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
            let row = tx.query_one(
                "SELECT COUNT(*)::bigint, MAX(created_at_ms),
                (SELECT job_id FROM jobs WHERE workspace_id=$1
                 ORDER BY created_at_ms DESC, job_id DESC LIMIT 1),
                FLOOR(EXTRACT(EPOCH FROM clock_timestamp())*1000)::bigint
         FROM jobs WHERE workspace_id=$1",
                &[&request.workspace_id],
            ).map_err(io)?;
            let count: i64 = row.get(0);
            let last: Option<i64> = row.get(1);
            let id: Option<String> = row.get(2);
            let now: i64 = row.get(3);
            if last.is_some() != id.is_some() {
                return Err(RuntimeError::new(
                    RuntimeErrorCode::WorkspaceStateMismatch,
                    "inconsistent Job history witness",
                    Some("workspaceId"),
                    false,
                ));
            }
            Some((count, last.zip(id), now))
        } else { None };
        let check = |created_ms: u128| {
            if let (Some(expected), Some((count, latest, now))) = (age24, &age_observed) {
                let observed = WorkspaceAge24Fence {
                    created_ms,
                    job_count: *count,
                    latest_job: latest.clone(),
                };
                check_age24(expected, &observed, *now).map_err(|reason| {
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
        let result = if age24.is_some() {
            universal::remove_git_workspace_checked(&self.config.executor, request, Some(&check))
        } else {
            universal::remove_git_workspace(&self.config.executor, request)
        }.map_err(super::super::error::map_universal_error)?;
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
    fn witness(created_ms: u128, count: i64, last: Option<(i64, &str)>) -> WorkspaceAge24Fence {
        WorkspaceAge24Fence { created_ms, job_count: count,
            latest_job: last.map(|(t,id)| (t,id.to_owned())) }
    }
    #[test]
    fn never_job_creation_boundary() {
        let w = witness(1000,0,None);
        assert_eq!(check_age24(&w,&w,86_400_999),Err(Age24Rejected::NotExpired));
        assert_eq!(check_age24(&w,&w,86_401_000),Ok(()));
    }
    #[test]
    fn last_birth_and_creation_max() {
        let w = witness(1000,1,Some((2000,"j")));
        assert_eq!(check_age24(&w,&w,86_401_999),Err(Age24Rejected::NotExpired));
        assert_eq!(check_age24(&w,&w,86_402_000),Ok(()));
        let b = witness(2000,1,Some((1000,"j")));
        assert_eq!(check_age24(&b,&b,86_401_999),Err(Age24Rejected::NotExpired));
    }
    #[test]
    fn same_time_new_job_invalidates_witness() {
        let w = witness(1000,1,Some((2000,"j")));
        let new = witness(1000,2,Some((2000,"k")));
        assert_eq!(check_age24(&w,&new,999_000_000),Err(Age24Rejected::StaleWitness));
    }
    #[test]
    fn out_of_order_job_invalidates_witness() {
        let w = witness(1000,1,Some((2000,"j")));
        let new = witness(1000,2,Some((2000,"j")));
        assert_eq!(check_age24(&w,&new,999_000_000),Err(Age24Rejected::StaleWitness));
    }
    #[test]
    fn no_source_change_does_not_imply_generation_equality() {
        let w = witness(1000,1,Some((2000,"j")));
        let new = witness(1000,2,Some((90_000_000,"k")));
        assert_eq!(check_age24(&w,&new,90_001_000),Err(Age24Rejected::StaleWitness));
        assert_eq!(check_age24(&new,&new,90_001_000),Err(Age24Rejected::NotExpired));
    }
    #[test]
    fn incarnation_mismatch() {
        let w = witness(1000,0,None);
        let new = witness(2000,0,None);
        assert_eq!(check_age24(&w,&new,999_000_000),Err(Age24Rejected::StaleWitness));
    }
    #[test]
    fn invalid_or_overflow_evidence_fails_closed() {
        for w in [witness(0,-1,None),witness(0,1,None),witness(0,0,Some((1,"j"))),
                  witness(0,1,Some((-1,"j"))),witness(0,1,Some((1,"")))] {
            assert_eq!(check_age24(&w,&w,999_000_000),Err(Age24Rejected::InvalidEvidence));
        }
        let w = witness(u128::MAX,0,None);
        assert_eq!(check_age24(&w,&w,i64::MAX),Err(Age24Rejected::NotExpired));
        let w = witness(1000,0,None);
        assert_eq!(check_age24(&w,&w,-1),Err(Age24Rejected::InvalidEvidence));
    }
    #[test]
    fn monotone_deadline_boundaries() {
        for created in [0_u128,1,1000,86_400_000] {
            for last in [0_i64,1,1000,86_400_000] {
                let w = witness(created,1,Some((last,"j")));
                let deadline = (created.max(last as u128)+WORKSPACE_AGE_24H_MS) as i64;
                for delta in [-1,0,1,1000] {
                    assert_eq!(check_age24(&w,&w,deadline+delta).is_ok(),delta>=0);
                }
            }
        }
    }
}
