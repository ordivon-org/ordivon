//! Scheduling projection from already committed original PostgreSQL Job facts.
use super::dispatch::observe_active_preflight;
use super::failure_policy::decode_accepted_candidate;
use super::native_capacity::native_resource_error;
use super::policy::{scheduling_readback, PendingCandidate};
use super::{decode, io, now, PgAdmissionStore, PgRuntime, RuntimeResult, SCHEDULING_READBACK_SQL};
use crate::resource_scheduling::{NodeResources, PlacementObservation, PlacementOutcome};

impl PgRuntime {
    pub fn annotate_scheduling(
        &self,
        mut value: serde_json::Value,
    ) -> RuntimeResult<serde_json::Value> {
        let id = value.get("jobId").and_then(|v| v.as_str()).or_else(|| {
            value
                .get("job")
                .and_then(|j| j.get("jobId"))
                .and_then(|v| v.as_str())
        });
        let Some(id) = id.map(str::to_string) else {
            return Ok(value);
        };
        let mut db = self.store()?;
        let row = db
            .client
            .query_one(SCHEDULING_READBACK_SQL, &[&id])
            .map_err(io)?;
        // Corruption of one committed Job plan is an invalid Job record, not
        // PostgreSQL transport unavailability. Until the public Scheduling
        // schema can represent an unknown frozen request, fail visibly with
        // the existing typed error rather than fabricating a default budget.
        let plan = decode_accepted_candidate(&row.get::<_, String>(0))?;
        let spec = self.scheduling_contract(&plan)?;
        let attempt_state: Option<String> = row.get(1);
        let allocated = row.get::<_, Option<&str>>("allocation_state") == Some("active");
        let desired: String = row.get(3);
        let resolution: Option<String> = row.get(4);
        let issue_json: Option<String> = row.get(5);
        let selected: Option<String> = row.get(6);
        let mut projection = scheduling_readback(
            spec.clone(),
            attempt_state.as_deref(),
            &desired,
            resolution.as_deref(),
            allocated,
            PgAdmissionStore::reservation_from_row(&row),
        );
        if projection.is_null() {
            return Err(super::RuntimeError::new(
                super::RuntimeErrorCode::ReconciliationRequired,
                "capacity has missing or conflicting settlement evidence",
                Some("attemptId"),
                false,
            ));
        }
        // A persisted issue is an observation of an earlier scheduler event,
        // not proof that the same predicate still prevents allocation now.
        // Preserve its identity from the same SQL cut and never attach it
        // to an enclosing response for a different Attempt.
        if projection["state"] == "pending" {
            if let Some(issue) =
                scheduler_issue_observation(&value, selected.as_deref(), issue_json.as_deref())?
            {
                projection["pendingReason"] = serde_json::Value::Null;
                projection["schedulerIssueObservation"] = issue;
            }
        }
        // A durable allocation is not a Runner start.
        let acquired: Option<i64> = row.get(7);
        let released: Option<i64> = row.get(8);
        if let Some(observation) =
            allocation_observation(&value, selected.as_deref(), acquired, released)
        {
            projection["allocationObservation"] = observation;
        }
        // Only explicit job.get inspection asks for a fresh advisory sample.
        // Do not add native observations to scheduler ticks, job.list or observe polling.
        if projection["state"] == "pending" && value.get("job").is_some() {
            if let Some(attempt) = selected.as_deref() {
                let matching = value
                    .get("attempts")
                    .and_then(|v| v.as_array())
                    .is_some_and(|items| {
                        items
                            .iter()
                            .any(|a| a.get("attemptId").and_then(|v| v.as_str()) == Some(attempt))
                    });
                let candidate = PendingCandidate {
                    priority: spec.priority,
                    order: 0,
                    job: id.clone(),
                    principal: plan.principal,
                    attempt_id: attempt.to_owned(),
                    workspace_id: plan.workspace_id,
                    spec,
                };
                let observation = observe_pending_placement(&mut db, &candidate, matching)?;
                projection["placementObservation"] =
                    serde_json::to_value(observation).map_err(|e| {
                        super::RuntimeError::invalid(e.to_string(), "placementObservation")
                    })?;
            }
        }
        value["scheduling"] = projection;
        Ok(value)
    }
}

fn observed_attempt_id(value: &serde_json::Value) -> Option<&str> {
    value.get("attemptId").and_then(|v| v.as_str()).or_else(|| {
        let attempts = value.get("attempts")?.as_array()?;
        if attempts.len() == 1 {
            attempts[0].get("attemptId")?.as_str()
        } else {
            None
        }
    })
}

fn scheduler_issue_observation(
    value: &serde_json::Value,
    selected: Option<&str>,
    issue_json: Option<&str>,
) -> RuntimeResult<Option<serde_json::Value>> {
    if selected.is_none() || observed_attempt_id(value) != selected {
        return Ok(None);
    }
    issue_json.map(decode).transpose()
}

// The timestamp is the committed PG allocation-row value. It neither measures
// the wait for the advisory lock nor asserts that the native payload started.
fn allocation_observation(
    value: &serde_json::Value,
    attempt: Option<&str>,
    acquired: Option<i64>,
    released: Option<i64>,
) -> Option<serde_json::Value> {
    let attempt = attempt?;
    if observed_attempt_id(value) != Some(attempt) {
        return None;
    }
    let acquired = u64::try_from(acquired?).ok()?;
    // Do not make a negative/corrupt timestamp into zero or a measured time.
    let released = released.and_then(|ms| u64::try_from(ms).ok());
    Some(serde_json::json!({
        "attemptId": attempt,
        "acquiredAtMs": acquired,
        "releasedAtMs": released,
    }))
}

#[cfg(test)]
mod tests {
    use super::{allocation_observation, scheduler_issue_observation};
    use serde_json::json;

    #[test]
    fn scheduler_issue_evidence_requires_same_attempt() {
        let issue = json!({
            "attemptId": "a", "eventId": "e", "eventSequence": 4,
            "reasonCode": "SCHEDULER_RECONCILIATION_BLOCKED", "observedAtMs": 100
        });
        let encoded = issue.to_string();
        let same = json!({"attemptId": "a"});
        assert_eq!(
            scheduler_issue_observation(&same, Some("a"), Some(&encoded)).unwrap(),
            Some(issue)
        );
        assert!(scheduler_issue_observation(&same, Some("a"), None)
            .unwrap()
            .is_none());
        assert!(
            scheduler_issue_observation(&same, Some("b"), Some(&encoded))
                .unwrap()
                .is_none()
        );
        assert!(scheduler_issue_observation(&same, None, Some(&encoded))
            .unwrap()
            .is_none());
        assert!(scheduler_issue_observation(
            &json!({"attempts": [{"attemptId": "a"}, {"attemptId": "b"}]}),
            Some("a"),
            Some(&encoded)
        )
        .unwrap()
        .is_none());
    }

    #[test]
    fn allocation_observation_is_exact_attempt_not_native_start() {
        let direct = json!({"attemptId":"a"});
        let get = json!({"attempts":[{"attemptId":"a"}]});
        for value in [direct, get] {
            assert_eq!(
                allocation_observation(&value, Some("a"), Some(100), Some(150)),
                Some(json!({"attemptId":"a","acquiredAtMs":100,"releasedAtMs":150}))
            );
            assert_eq!(
                allocation_observation(&value, Some("a"), Some(100), None),
                Some(json!({"attemptId":"a","acquiredAtMs":100,"releasedAtMs":null}))
            );
            assert!(allocation_observation(&value, Some("other"), Some(100), None).is_none());
            assert!(allocation_observation(&value, Some("a"), None, None).is_none());
            assert!(allocation_observation(&value, Some("a"), Some(-1), None).is_none());
        }
        assert!(allocation_observation(&json!({}), Some("a"), Some(100), None).is_none());
        assert!(allocation_observation(
            &json!({"attempts":[{"attemptId":"a"},{"attemptId":"b"}]}),
            Some("a"),
            Some(100),
            None
        )
        .is_none());
    }
}

fn observe_pending_placement(
    db: &mut PgAdmissionStore,
    candidate: &PendingCandidate,
    matching: bool,
) -> RuntimeResult<PlacementObservation> {
    observe_pending_placement_with(db, candidate, matching, || {
        NodeResources::observe().map_err(native_resource_error)
    })
}

fn observe_pending_placement_with(
    db: &mut PgAdmissionStore,
    candidate: &PendingCandidate,
    matching: bool,
    observe_node: impl FnOnce() -> RuntimeResult<NodeResources>,
) -> RuntimeResult<PlacementObservation> {
    let started_at_ms = now()?;
    let outcome = if !matching {
        PlacementOutcome::SubjectChanged
    } else {
        let observation = (|| -> RuntimeResult<PlacementOutcome> {
            let node = observe_node()?;
            let (preflight, _) = observe_active_preflight(db)?;
            // The native and PG samples are separate observations, not an atomic grant.
            // Verify that the original accepted Attempt is still pending.
            let current: bool = db.client.query_one(
                "SELECT EXISTS(SELECT 1 FROM jobs j JOIN attempts a ON a.attempt_id=j.current_attempt_id AND a.job_id=j.job_id WHERE j.job_id=$1 AND a.attempt_id=$2 AND a.state='accepted' AND j.desired_state='run' AND j.resolution IS NULL AND NOT EXISTS(SELECT 1 FROM job_allocations x WHERE x.attempt_id=a.attempt_id AND x.state='active'))",
                &[&candidate.job, &candidate.attempt_id],
            ).map_err(io)?.get(0);
            if !current {
                return Ok(PlacementOutcome::SubjectChanged);
            }
            Ok(match preflight.decision(candidate, &node) {
                Ok(()) => match candidate
                    .spec
                    .resources
                    .exclusive_gpu_uuid
                    .as_deref()
                    .map(super::native_capacity::gpu_observation)
                {
                    Some(super::native_capacity::GpuObservation::Busy) => {
                        PlacementOutcome::Blocked {
                            blocker: crate::resource_scheduling::PreflightBlocker::GpuBusy,
                        }
                    }
                    Some(super::native_capacity::GpuObservation::Unknown) => {
                        PlacementOutcome::Blocked {
                            blocker:
                                crate::resource_scheduling::PreflightBlocker::GpuSupplyUnavailable,
                        }
                    }
                    _ => PlacementOutcome::FeasibleAdvisory,
                },
                Err(blocker) => PlacementOutcome::Blocked { blocker },
            })
        })();
        match observation {
            Ok(outcome) => outcome,
            Err(error) => PlacementOutcome::ObservationFailed {
                error_code: error.code.as_str().to_owned(),
                field: error.field,
            },
        }
    };
    Ok(PlacementObservation {
        attempt_id: candidate.attempt_id.clone(),
        started_at_ms,
        finished_at_ms: now()?,
        outcome,
    })
}

#[cfg(test)]
mod placement_native_tests {
    use super::*;
    use crate::resource_scheduling::{
        CapacityBlocker, PreflightBlocker, PressureBlocker, PressureDimension, ResourceRequest,
        ResourceScheduling, WorkspaceAccess,
    };
    #[test]
    #[ignore = "requires explicitly disposable socket-only ORDIVON_PG_TEST_DSN"]
    fn native_pg_advisory_placement_explains_and_reobserves_without_writes() {
        let dsn = std::env::var("ORDIVON_PG_TEST_DSN").unwrap();
        let client = postgres::Client::connect(&dsn, postgres::NoTls).unwrap();
        let mut db = PgAdmissionStore { client };
        assert!(db
            .client
            .query_one(
                "SELECT inet_server_addr() IS NULL AND current_setting('listen_addresses') = ''",
                &[]
            )
            .unwrap()
            .get::<_, bool>(0));
        db.client.batch_execute("
            CREATE TEMP TABLE jobs(job_id text PRIMARY KEY,workspace_id text,current_attempt_id text,desired_state text,resolution text);
            CREATE TEMP TABLE attempts(attempt_id text PRIMARY KEY,job_id text,state text);
            CREATE TEMP TABLE job_allocations(attempt_id text PRIMARY KEY,owner text,resources_json text,workspace_access_json text,state text);
            INSERT INTO jobs VALUES ('j','w','a','run',NULL),('other','w','b','run',NULL);
            INSERT INTO attempts VALUES ('a','j','accepted'),('b','other','running');
        ").unwrap();
        let candidate = PendingCandidate {
            priority: 0,
            order: 0,
            job: "j".into(),
            principal: "p".into(),
            attempt_id: "a".into(),
            workspace_id: "w".into(),
            spec: ResourceScheduling::default(),
        };
        let node = NodeResources {
            cpu_millis: 1000,
            memory_total_bytes: 2 * 1024 * 1024 * 1024,
            memory_available_bytes: 1024 * 1024 * 1024,
            pid_capacity: Some(10000),
            pids_available: Some(9000),
            cpu_pressure: Some(0.0),
            memory_pressure: Some(0.0),
            io_pressure: Some(0.0),
            kernel_low_memory: None,
        };
        let observe = |db: &mut PgAdmissionStore, n: NodeResources| {
            observe_pending_placement_with(db, &candidate, true, || Ok(n))
                .unwrap()
                .outcome
        };
        assert_eq!(
            observe(&mut db, node.clone()),
            PlacementOutcome::FeasibleAdvisory
        );
        let mut pressure = node.clone();
        pressure.memory_pressure = None;
        assert_eq!(
            observe(&mut db, pressure),
            PlacementOutcome::Blocked {
                blocker: PreflightBlocker::Pressure(PressureBlocker::Missing {
                    dimension: PressureDimension::Memory
                })
            }
        );
        let mut capacity = node.clone();
        capacity.pids_available = None;
        assert_eq!(
            observe(&mut db, capacity),
            PlacementOutcome::Blocked {
                blocker: PreflightBlocker::Capacity(CapacityBlocker::MissingPidSupply)
            }
        );
        let req = serde_json::to_string(&ResourceRequest::default()).unwrap();
        let access = serde_json::to_string(&WorkspaceAccess::default()).unwrap();
        db.client
            .execute(
                "INSERT INTO job_allocations VALUES ('b','other',$1,$2,'active')",
                &[&req, &access],
            )
            .unwrap();
        assert_eq!(
            observe(&mut db, node.clone()),
            PlacementOutcome::Blocked {
                blocker: PreflightBlocker::WorkspaceLease
            }
        );
        db.client
            .execute(
                "UPDATE job_allocations SET state='released' WHERE attempt_id='b'",
                &[],
            )
            .unwrap();
        assert_eq!(
            observe(&mut db, node.clone()),
            PlacementOutcome::FeasibleAdvisory
        );
        let failed = observe_pending_placement_with(&mut db, &candidate, true, || {
            Err(native_resource_error("fixture missing native observation"))
        })
        .unwrap();
        assert!(matches!(
            failed.outcome,
            PlacementOutcome::ObservationFailed { .. }
        ));
        assert_eq!(
            observe_pending_placement_with(&mut db, &candidate, false, || panic!(
                "mismatched subject must not read native resources"
            ))
            .unwrap()
            .outcome,
            PlacementOutcome::SubjectChanged
        );
        let live = observe_pending_placement(&mut db, &candidate, true).unwrap();
        assert_eq!(live.attempt_id, "a");
        assert!(!matches!(live.outcome, PlacementOutcome::SubjectChanged));
        eprintln!("LIVE_NATIVE_ADVISORY {:?}", live.outcome);
        db.client
            .execute(
                "UPDATE jobs SET desired_state='cancelled' WHERE job_id='j'",
                &[],
            )
            .unwrap();
        assert_eq!(observe(&mut db, node), PlacementOutcome::SubjectChanged);
        assert_eq!(
            db.client
                .query_one(
                    "SELECT count(*) FROM job_allocations WHERE attempt_id='a'",
                    &[]
                )
                .unwrap()
                .get::<_, i64>(0),
            0
        );
        eprintln!("PG_ADVISORY_POSITIVE_NEGATIVE_RECOVERY_AND_NO_ALLOCATION_PASS");
    }
}
