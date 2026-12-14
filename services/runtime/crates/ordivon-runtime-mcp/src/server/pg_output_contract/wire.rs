//! Typed native PG scheduling state: unknown placement is not invented pressure.
use ordivon_runtime_core::resource_scheduling::{PlacementObservation, ResourceScheduling};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub(super) enum PgJobSchedulingState {
    Pending,
    Allocated,
    Released,
    HeldOrphaned,
    Reserved,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub(super) enum PgSchedulingPendingReason {
    /// No durable placement-failure cause is recorded. Do not turn unknown
    /// capacity, cgroup observation, or Workspace contention into a claim.
    CauseUnobserved,
}

/// Committed PG allocation timestamps for the same exact Attempt. Not
/// physical start/stop or a reason for waiting in the admission queue.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct PgAllocationObservation {
    attempt_id: String,
    acquired_at_ms: u64,
    released_at_ms: Option<u64>,
}

/// Historical, committed evidence from the selected Attempt, not the current
/// placement failure cause or proof of a blocked physical operation.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct PgSchedulerIssueObservation {
    attempt_id: String,
    event_id: String,
    event_sequence: u64,
    reason_code: String,
    observed_at_ms: u64,
}

#[derive(Debug, Clone, PartialEq, Deserialize, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct PgJobSchedulingReadback {
    state: PgJobSchedulingState,
    request: ResourceScheduling,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pending_reason: Option<PgSchedulingPendingReason>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    allocation_observation: Option<PgAllocationObservation>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    placement_observation: Option<PlacementObservation>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    scheduler_issue_observation: Option<PgSchedulerIssueObservation>,
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn held_orphaned_roundtrips_without_fabricating_an_allocation() {
        for state in ["held_orphaned", "reserved"] {
            let view = json!({"state":state,"request": ResourceScheduling::<ordivon_runtime_core::resource_scheduling::ResourceRequest>::default()});
            let typed = serde_json::from_value::<PgJobSchedulingReadback>(view.clone()).unwrap();
            assert_eq!(serde_json::to_value(typed).unwrap(), view);
        }
    }

    #[test]
    fn exact_scheduler_issue_observation_remains_optional_and_typed() {
        let request = serde_json::to_value(ResourceScheduling::<ordivon_runtime_core::resource_scheduling::ResourceRequest>::default()).unwrap();
        let valid = json!({
            "state": "pending", "request": request,
            "schedulerIssueObservation": {
                "attemptId":"a", "eventId":"e", "eventSequence":2,
                "reasonCode":"SCHEDULER_RECONCILIATION_BLOCKED", "observedAtMs":100
            }
        });
        let typed: PgJobSchedulingReadback = serde_json::from_value(valid.clone()).unwrap();
        assert_eq!(serde_json::to_value(typed).unwrap(), valid);
        for (field, invalid_value) in [
            ("eventSequence", json!(-1)),
            ("observedAtMs", json!(-1)),
            ("reasonCode", json!(false)),
            ("eventId", json!(null)),
        ] {
            let mut invalid = valid.clone();
            invalid["schedulerIssueObservation"][field] = invalid_value;
            assert!(serde_json::from_value::<PgJobSchedulingReadback>(invalid).is_err());
        }
        let schema = serde_json::to_value(schemars::schema_for!(PgJobSchedulingReadback)).unwrap();
        assert!(schema["properties"]["schedulerIssueObservation"].is_object());
        assert_eq!(
            schema["$defs"]["PgSchedulerIssueObservation"]["additionalProperties"],
            false
        );
    }

    #[test]
    fn explicit_placement_observation_preserves_typed_reason() {
        let request = serde_json::to_value(ResourceScheduling::<ordivon_runtime_core::resource_scheduling::ResourceRequest>::default()).unwrap();
        let valid = json!({"state":"pending","request":request,"placementObservation":{
            "attemptId":"a","startedAtMs":1,"finishedAtMs":2,
            "outcome":{"kind":"blocked","blocker":{"kind":"capacity","detail":{"kind":"fit","detail":{"kind":"memory","request":100,"free":90}}}}
        }});
        let typed: PgJobSchedulingReadback = serde_json::from_value(valid.clone()).unwrap();
        assert_eq!(serde_json::to_value(typed).unwrap(), valid);
        let mut invalid = valid;
        invalid["placementObservation"]["outcome"]["blocker"]["detail"]["detail"]["free"] =
            json!(-1);
        assert!(serde_json::from_value::<PgJobSchedulingReadback>(invalid).is_err());
    }
    #[test]
    fn exact_pg_allocation_observation_remains_optional_and_typed() {
        let request = serde_json::to_value(ResourceScheduling::<ordivon_runtime_core::resource_scheduling::ResourceRequest>::default()).unwrap();
        let old = json!({"state": "released", "request": request});
        let typed: PgJobSchedulingReadback = serde_json::from_value(old.clone()).unwrap();
        assert_eq!(serde_json::to_value(typed).unwrap(), old);
        let allocation = json!({
            "state": "released", "request": request,
            "allocationObservation": {"attemptId":"a","acquiredAtMs":100,"releasedAtMs":150}
        });
        let typed: PgJobSchedulingReadback = serde_json::from_value(allocation.clone()).unwrap();
        assert_eq!(serde_json::to_value(typed).unwrap(), allocation);
        let mut invalid = allocation.clone();
        invalid["allocationObservation"]["acquiredAtMs"] = json!(-1);
        assert!(serde_json::from_value::<PgJobSchedulingReadback>(invalid).is_err());
        let mut foreign = allocation;
        foreign["allocationObservation"]["inventedProof"] = json!(true);
        assert!(serde_json::from_value::<PgJobSchedulingReadback>(foreign).is_err());
        let schema = serde_json::to_value(schemars::schema_for!(PgJobSchedulingReadback)).unwrap();
        assert_eq!(schema["additionalProperties"], false);
        assert!(schema["properties"]["allocationObservation"].is_object());
        assert!(
            !schema["required"]
                .as_array()
                .unwrap()
                .contains(&json!("allocationObservation"))
        );
        assert_eq!(
            schema["$defs"]["PgAllocationObservation"]["additionalProperties"],
            false
        );
    }
}
