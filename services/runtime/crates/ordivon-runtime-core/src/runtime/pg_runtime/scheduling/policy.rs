//! Pure, advisory scheduling policy: fairness and pressure screening.
//! Actual allocation authority remains PostgreSQL `claim_resources`.
use crate::resource_scheduling::{NodeResources, ResourceScheduling, WorkspaceAccess};
use crate::runtime::{AttemptState, ReservationContract, ReservationState};
use serde_json::json;
use std::collections::{BTreeMap, BTreeSet};

/// Immutable PG candidate snapshot. Dominant shares are rescored after every
/// successful allocation; execution plans need not be queried or decoded again.
#[derive(Clone)]
pub(super) struct PendingCandidate {
    pub(super) priority: i16,
    pub(super) order: usize,
    pub(super) job: String,
    pub(super) principal: String,
    pub(super) attempt_id: String,
    pub(super) workspace_id: String,
    pub(super) spec: ResourceScheduling,
}

/// An advisory snapshot for rejecting candidates that definitively cannot
/// fit the observed resources or conflict with an already committed lease.
/// This is never allocation authority: claim_resources rechecks PostgreSQL
/// under its existing transaction lock before admitting any new Attempt.
#[derive(Default)]
pub(super) struct SchedulerPreflight {
    pub(super) reserved_cpu: u64,
    // New claims are not yet reflected in the native snapshot. Windows also
    // charges active PG reservations in full, matching claim_resources. Linux
    // reads per-cgroup usage only under the authoritative transaction.
    pub(super) unspent_memory: u64,
    pub(super) unspent_pids: u64,
    pub(super) active_attempts: BTreeSet<String>,
    pub(super) leases: BTreeMap<String, Vec<WorkspaceAccess>>,
    pub(super) gpu_leases: BTreeSet<String>,
}

pub(super) use crate::resource_scheduling::PreflightBlocker;

impl SchedulerPreflight {
    pub(super) fn decision(
        &self,
        candidate: &PendingCandidate,
        node: &NodeResources,
    ) -> Result<(), PreflightBlocker> {
        if self.active_attempts.contains(&candidate.attempt_id) {
            return Ok(());
        }
        if candidate
            .spec
            .resources
            .exclusive_gpu_uuid
            .as_ref()
            .is_some_and(|id| self.gpu_leases.contains(id))
        {
            return Err(PreflightBlocker::GpuLease);
        }
        node.pressure_decision(&candidate.spec.resources)
            .map_err(PreflightBlocker::Pressure)?;
        node.capacity_decision(
            self.reserved_cpu,
            &candidate.spec.resources,
            self.unspent_memory,
            self.unspent_pids,
        )
        .map_err(PreflightBlocker::Capacity)?;
        if self
            .leases
            .get(&candidate.workspace_id)
            .is_some_and(|active| {
                active
                    .iter()
                    .any(|lease| lease.conflicts(&candidate.spec.workspace_access))
            })
        {
            return Err(PreflightBlocker::WorkspaceLease);
        }
        Ok(())
    }

    pub(super) fn allows(&self, candidate: &PendingCandidate, node: &NodeResources) -> bool {
        self.decision(candidate, node).is_ok()
    }

    /// One-pass filter of candidates already known to be infeasible in the
    /// current immutable native/PG snapshot. Subsequent allocations can only
    /// tighten this preflight; final authority remains the PG claim.
    pub(super) fn retain_initially_feasible(
        &self,
        candidates: &mut Vec<PendingCandidate>,
        node: &NodeResources,
    ) {
        candidates.retain(|candidate| self.allows(candidate, node));
    }

    pub(super) fn record_allocation(&mut self, candidate: &PendingCandidate) -> bool {
        if !self.active_attempts.insert(candidate.attempt_id.clone()) {
            return false;
        }
        if let Some(id) = &candidate.spec.resources.exclusive_gpu_uuid {
            self.gpu_leases.insert(id.clone());
        }
        self.reserved_cpu = self
            .reserved_cpu
            .saturating_add(u64::from(candidate.spec.resources.cpu_millis));
        self.unspent_memory = self
            .unspent_memory
            .saturating_add(candidate.spec.resources.memory_bytes);
        self.unspent_pids = self
            .unspent_pids
            .saturating_add(u64::from(candidate.spec.resources.pids));
        self.leases
            .entry(candidate.workspace_id.clone())
            .or_default()
            .push(candidate.spec.workspace_access.clone());
        true
    }
}

fn dominant_share(
    owner: &str,
    usage: &BTreeMap<String, (u64, u64, u64)>,
    node: &NodeResources,
) -> f64 {
    let (cpu, memory, pids) = usage.get(owner).copied().unwrap_or_default();
    (cpu as f64 / node.cpu_millis.max(1) as f64)
        .max(memory as f64 / node.memory_total_bytes.max(1) as f64)
        .max(
            node.pid_capacity
                .map_or(0.0, |cap| pids as f64 / cap.max(1) as f64),
        )
}

/// Highest priority, then lowest live dominant share, then FIFO order.
pub(super) fn next_candidate(
    candidates: &[PendingCandidate],
    usage: &BTreeMap<String, (u64, u64, u64)>,
    node: &NodeResources,
) -> Option<usize> {
    candidates
        .iter()
        .enumerate()
        .min_by(|(_, a), (_, b)| {
            b.priority
                .cmp(&a.priority)
                .then_with(|| {
                    dominant_share(&a.spec.owner, usage, node).total_cmp(&dominant_share(
                        &b.spec.owner,
                        usage,
                        node,
                    ))
                })
                .then_with(|| a.order.cmp(&b.order))
        })
        .map(|(index, _)| index)
}

// Testable projection: there is no durable, cause-specific placement
// result in PG, so readback must not pretend to know why Allocation waits.
pub(in super::super) fn scheduling_readback(
    request: ResourceScheduling,
    attempt_state: Option<&str>,
    desired_state: &str,
    resolution: Option<&str>,
    allocated: bool,
    reservation: Option<ReservationState>,
) -> serde_json::Value {
    let Some(attempt) = attempt_state.and_then(AttemptState::known_db_state) else {
        return serde_json::Value::Null;
    };
    let state = match (reservation, resolution) {
        (Some(ReservationState::Active), None) if !attempt.is_terminal() => {
            if allocated {
                "allocated"
            } else if attempt == AttemptState::Accepted && desired_state == "run" {
                "pending"
            } else {
                "reserved"
            }
        }
        (Some(target), Some(result))
            if result == attempt.as_db()
                && ReservationContract::terminal_target(attempt).ok() == Some(target)
                && !(target == ReservationState::Released && allocated) =>
        {
            target.as_db()
        }
        _ => return serde_json::Value::Null,
    };
    json!({
        "state": state,
        "request": request,
        "pendingReason": (state == "pending").then_some("cause_unobserved")
    })
}

#[cfg(test)]
mod property_tests {
    use super::*;
    use crate::resource_scheduling::{NodeResources, ResourceRequest};
    use proptest::prelude::*;
    use std::collections::BTreeMap;

    fn node_with(cpu: u64, total_memory: u64, available_memory: u64) -> NodeResources {
        NodeResources {
            cpu_millis: cpu,
            memory_total_bytes: total_memory,
            memory_available_bytes: available_memory,
            pid_capacity: Some(10_000),
            pids_available: Some(10_000),
            cpu_pressure: Some(0.0),
            memory_pressure: Some(0.0),
            io_pressure: Some(0.0),
            kernel_low_memory: None,
        }
    }

    fn candidate_at(
        owner: &str,
        priority: i16,
        order: usize,
        cpu: u32,
        memory: u64,
        pids: u32,
    ) -> PendingCandidate {
        PendingCandidate {
            priority,
            order,
            job: format!("job-{order}"),
            principal: owner.into(),
            attempt_id: format!("attempt-{order}"),
            workspace_id: format!("workspace-{owner}"),
            spec: ResourceScheduling {
                resources: ResourceRequest {
                    cpu_millis: cpu,
                    memory_bytes: memory.max(1),
                    pids,
                    io_intensive: false,
                    exclusive_gpu_uuid: None,
                },
                owner: owner.into(),
                priority,
                ..Default::default()
            },
        }
    }

    fn candidates_from(specs: Vec<(String, i16, u32, u64, u32)>) -> Vec<PendingCandidate> {
        specs
            .into_iter()
            .enumerate()
            .map(|(order, (owner, priority, cpu, memory, pids))| {
                candidate_at(&owner, priority, order, cpu, memory, pids)
            })
            .collect()
    }

    type Spec = (String, i16, u32, u64, u32);

    fn arb_specs(min: usize) -> impl Strategy<Value = Vec<Spec>> {
        proptest::collection::vec(
            (
                prop::sample::select(vec!["a", "b", "c", "d"]).prop_map(|owner| owner.to_string()),
                -2i16..3,
                0u32..2_000,
                1u64..(1u64 << 30),
                1u32..64,
            ),
            min..8,
        )
    }

    fn arb_node() -> impl Strategy<Value = NodeResources> {
        (1u64..5_000, 1u64..(8u64 << 30), 1u64..(8u64 << 30))
            .prop_map(|(cpu, total, available)| node_with(cpu, total, available.min(total)))
    }

    proptest! {
        /// Selection is total, in bounds, and deterministic.
        #[test]
        fn selection_is_total_deterministic_and_in_bounds(specs in arb_specs(0), node in arb_node()) {
            let candidates = candidates_from(specs);
            let usage = BTreeMap::new();
            let first = next_candidate(&candidates, &usage, &node);
            let second = next_candidate(&candidates, &usage, &node);
            prop_assert_eq!(first, second);
            prop_assert_eq!(first.is_some(), !candidates.is_empty());
            if let Some(index) = first {
                prop_assert!(index < candidates.len());
            }
        }

        /// A unique highest priority always wins, regardless of share or order.
        #[test]
        fn unique_highest_priority_wins(specs in arb_specs(1), node in arb_node()) {
            let candidates = candidates_from(specs);
            let max = candidates.iter().map(|c| c.priority).max().unwrap();
            if candidates.iter().filter(|c| c.priority == max).count() == 1 {
                let picked = &candidates[next_candidate(&candidates, &BTreeMap::new(), &node).unwrap()];
                prop_assert_eq!(picked.priority, max);
            }
        }

        /// With equal priority and zero recorded usage, FIFO order decides.
        #[test]
        fn equal_priority_zero_share_is_fifo(specs in arb_specs(1), node in arb_node()) {
            let mut specs = specs;
            for spec in &mut specs {
                spec.1 = 0;
            }
            let candidates = candidates_from(specs);
            let picked = &candidates[next_candidate(&candidates, &BTreeMap::new(), &node).unwrap()];
            prop_assert_eq!(picked.order, 0);
        }

        /// Order is an explicit field: reversing positions cannot change the winner.
        #[test]
        fn position_permutation_does_not_change_the_winner(specs in arb_specs(1), node in arb_node()) {
            let candidates = candidates_from(specs);
            let usage = BTreeMap::new();
            let picked = next_candidate(&candidates, &usage, &node).map(|i| candidates[i].job.clone());
            let mut reversed = candidates.clone();
            reversed.reverse();
            let picked_after = next_candidate(&reversed, &usage, &node).map(|i| reversed[i].job.clone());
            prop_assert_eq!(picked, picked_after);
        }

        /// A lower live dominant share outranks a higher share at equal priority,
        /// even when the lower-share candidate arrived later.
        #[test]
        fn lower_share_wins_at_equal_priority(high in 1u32..1_000u32) {
            let node = node_with(1_000, 1 << 30, 1 << 30);
            let candidates = vec![
                candidate_at("a", 0, 0, high, 1, 1),
                candidate_at("b", 0, 1, 10, 1, 1),
            ];
            let mut usage = BTreeMap::new();
            usage.insert("a".to_string(), (u64::from(high), 0, 0));
            usage.insert("b".to_string(), (0, 0, 0));
            let picked = &candidates[next_candidate(&candidates, &usage, &node).unwrap()];
            prop_assert_eq!(picked.spec.owner.as_str(), "b");
        }

        /// Duplicate accounting is rejected and cannot double-charge the preflight.
        #[test]
        fn duplicate_allocation_is_rejected_without_changing_reservations(
            cpu in 1u32..1_000,
            memory in 1u64..(1u64 << 20),
            pids in 1u32..32,
        ) {
            let candidate = candidate_at("a", 0, 0, cpu, memory, pids);
            let mut preflight = SchedulerPreflight::default();
            prop_assert!(preflight.record_allocation(&candidate));
            let before = (
                preflight.reserved_cpu,
                preflight.unspent_memory,
                preflight.unspent_pids,
            );
            prop_assert!(!preflight.record_allocation(&candidate));
            prop_assert_eq!(
                (
                    preflight.reserved_cpu,
                    preflight.unspent_memory,
                    preflight.unspent_pids,
                ),
                before
            );
        }

        /// Recording an allowed candidate makes an over-capacity successor infeasible.
        #[test]
        fn recorded_allocation_tightens_capacity(capacity in 100u64..10_000u64, request in 1u64..99u64) {
            let node = node_with(capacity, 1 << 30, 1 << 30);
            let first = candidate_at("a", 0, 0, request as u32, 1, 1);
            let mut preflight = SchedulerPreflight::default();
            prop_assert!(preflight.allows(&first, &node));
            prop_assert!(preflight.record_allocation(&first));
            let remaining = capacity - request;
            let successor = candidate_at("b", 0, 1, (remaining + 1) as u32, 1, 1);
            prop_assert!(!preflight.allows(&successor, &node));
        }

        /// An already-accepted Attempt resumes even when the node is hostile.
        #[test]
        fn accepted_attempt_bypasses_admission_limits(cpu in 1u32..2_000, memory in 1u64..(1u64 << 20)) {
            let candidate = candidate_at("a", 0, 0, cpu, memory, 1);
            let mut preflight = SchedulerPreflight::default();
            preflight.active_attempts.insert(candidate.attempt_id.clone());
            let hostile = NodeResources {
                cpu_millis: 0,
                memory_total_bytes: 0,
                memory_available_bytes: 0,
                pid_capacity: Some(0),
                pids_available: Some(0),
                cpu_pressure: Some(100.0),
                memory_pressure: Some(100.0),
                io_pressure: Some(100.0),
                kernel_low_memory: Some(true),
            };
            prop_assert!(preflight.allows(&candidate, &hostile));
        }

        /// Kernel low-memory denies every fresh candidate regardless of size.
        #[test]
        fn kernel_low_memory_denies_fresh_candidates(cpu in 0u32..100) {
            let candidate = candidate_at("a", 0, 0, cpu, 1, 1);
            let mut node = node_with(10_000, 1 << 30, 1 << 30);
            node.kernel_low_memory = Some(true);
            prop_assert!(!SchedulerPreflight::default().allows(&candidate, &node));
        }

        /// An exclusive lease on a Workspace denies any second access to it.
        #[test]
        fn exclusive_lease_denies_a_second_candidate(cpu in 1u32..100) {
            let candidate = candidate_at("a", 0, 0, cpu, 1, 1);
            let node = node_with(10_000, 1 << 30, 1 << 30);
            let mut preflight = SchedulerPreflight::default();
            preflight
                .leases
                .insert(candidate.workspace_id.clone(), vec![Default::default()]);
            prop_assert!(!preflight.allows(&candidate, &node));
        }

        /// A whole admission sequence: recorded reservations are exactly the sum
        /// of accepted candidates and never exceed observed capacity.
        #[test]
        fn recorded_reservations_are_the_exact_sum(specs in arb_specs(0), node in arb_node()) {
            let candidates = candidates_from(specs);
            let mut preflight = SchedulerPreflight::default();
            let (mut cpu, mut memory, mut pids) = (0u64, 0u64, 0u64);
            for candidate in &candidates {
                if preflight.allows(candidate, &node) && preflight.record_allocation(candidate) {
                    cpu += u64::from(candidate.spec.resources.cpu_millis);
                    memory += candidate.spec.resources.memory_bytes;
                    pids += u64::from(candidate.spec.resources.pids);
                }
            }
            prop_assert_eq!(preflight.reserved_cpu, cpu);
            prop_assert_eq!(preflight.unspent_memory, memory);
            prop_assert_eq!(preflight.unspent_pids, pids);
            prop_assert!(preflight.reserved_cpu <= node.cpu_millis);
            prop_assert!(preflight.unspent_memory <= node.memory_available_bytes);
            if let Some(available) = node.pids_available {
                prop_assert!(preflight.unspent_pids <= available);
            }
        }

        /// The preflight filter is exactly `allows`, not a superset.
        #[test]
        fn retain_initially_feasible_keeps_exactly_the_allowed(
            specs in arb_specs(0),
            node in arb_node(),
        ) {
            let mut candidates = candidates_from(specs);
            let preflight = SchedulerPreflight::default();
            let expected: Vec<String> = candidates
                .iter()
                .filter(|candidate| preflight.allows(candidate, &node))
                .map(|candidate| candidate.job.clone())
                .collect();
            preflight.retain_initially_feasible(&mut candidates, &node);
            let observed: Vec<String> = candidates.iter().map(|c| c.job.clone()).collect();
            prop_assert_eq!(observed, expected);
        }

        /// Dominant share is exactly the max of the three normalized dimensions.
        #[test]
        fn dominant_share_is_the_max_normalized_dimension(
            cpu_usage in 0u64..1_000u64,
            memory_usage in 0u64..(1u64 << 30),
            pid_usage in 0u64..10_000u64,
        ) {
            let node = node_with(1_000, 1u64 << 30, 1u64 << 30);
            let mut usage = BTreeMap::new();
            usage.insert("a".to_string(), (cpu_usage, memory_usage, pid_usage));
            let observed = dominant_share("a", &usage, &node);
            let expected = (cpu_usage as f64 / 1_000.0)
                .max(memory_usage as f64 / (1u64 << 30) as f64)
                .max(pid_usage as f64 / 10_000.0);
            prop_assert!((observed - expected).abs() < 1e-9, "{observed} vs {expected}");
        }

    }

    #[test]
    fn readback_is_exact_for_every_reservation_and_attempt_cut() {
        for attempt in [
            None,
            Some("accepted"),
            Some("running"),
            Some("failed"),
            Some("orphaned"),
        ] {
            for desired in ["run", "cancelled"] {
                for result in [None, Some("failed"), Some("orphaned")] {
                    for reservation in [
                        None,
                        Some(ReservationState::Active),
                        Some(ReservationState::Released),
                        Some(ReservationState::HeldOrphaned),
                    ] {
                        for allocated in [false, true] {
                            let value = scheduling_readback(
                                ResourceScheduling::default(),
                                attempt,
                                desired,
                                result,
                                allocated,
                                reservation,
                            );
                            let expected = match (attempt, desired, result, reservation, allocated)
                            {
                                (
                                    Some("accepted"),
                                    "run",
                                    None,
                                    Some(ReservationState::Active),
                                    false,
                                ) => Some("pending"),
                                (
                                    Some("accepted" | "running"),
                                    _,
                                    None,
                                    Some(ReservationState::Active),
                                    false,
                                ) => Some("reserved"),
                                (
                                    Some("accepted" | "running"),
                                    _,
                                    None,
                                    Some(ReservationState::Active),
                                    true,
                                ) => Some("allocated"),
                                (
                                    Some("failed"),
                                    _,
                                    Some("failed"),
                                    Some(ReservationState::Released),
                                    false,
                                ) => Some("released"),
                                (
                                    Some("orphaned"),
                                    _,
                                    Some("orphaned"),
                                    Some(ReservationState::HeldOrphaned),
                                    _,
                                ) => Some("held_orphaned"),
                                _ => None,
                            };
                            assert_eq!(value["state"].as_str(), expected);
                            assert_eq!(value.is_null(), expected.is_none());
                            assert_eq!(
                                value["pendingReason"].as_str(),
                                (expected == Some("pending")).then_some("cause_unobserved")
                            );
                        }
                    }
                }
            }
        }
    }
}
