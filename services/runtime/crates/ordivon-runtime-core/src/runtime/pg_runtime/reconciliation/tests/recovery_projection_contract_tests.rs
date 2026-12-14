//! Independent finite oracle. No call back into the production state graph.
use super::*;
use crate::runtime::RuntimeDeliveryDisposition as Delivery;

#[test]
fn settlement_refines_the_product_of_lifecycle_custody_and_result() {
    let active = ["accepted", "starting", "running", "stopping", "recovering"];
    let terminal = [
        "succeeded",
        "failed",
        "timed_out",
        "cancelled",
        "lost",
        "orphaned",
    ];
    let mut cases = 0;
    for state in active.into_iter().chain(terminal).chain(["alien"]) {
        for resolution in terminal
            .into_iter()
            .chain(["alien"])
            .map(Some)
            .chain([None])
        {
            for reservation in ["active", "held_orphaned", "released", "alien"] {
                for bits in 0..8 {
                    let current = bits & 1 != 0;
                    let digest = bits & 2 != 0;
                    let finished = bits & 4 != 0;
                    let s = PgJobSnapshot {
                        job_id: "j".into(),
                        desired_state: "run".into(),
                        resolution: resolution.map(String::from),
                        current_attempt_id: current.then(|| "a".into()),
                        attempt_id: "a".into(),
                        attempt_state: state.into(),
                        termination_intent: "natural".into(),
                        reservation_state: reservation.into(),
                        result_digest: digest.then(|| "d".into()),
                        started_at_ms: None,
                        finished_at_ms: finished.then_some(1),
                        job_row_version: 1,
                        attempt_row_version: 1,
                    };
                    let live = active.contains(&state)
                        && resolution.is_none()
                        && reservation == "active"
                        && bits == 1;
                    let held = state == "orphaned";
                    let closed = terminal.contains(&state)
                        && resolution == Some(state)
                        && bits == 6
                        && reservation == if held { "held_orphaned" } else { "released" };
                    for (count, complete) in [
                        (0, None),
                        (1, None),
                        (1, Some("d")),
                        (1, Some("other")),
                        (2, Some("d")),
                    ] {
                        let exact = count == 1 && complete == Some("d");
                        let conflict = count > 0 && !exact;
                        let released = closed && !held;
                        let available = released && state != "lost" && exact;
                        let recovery = if live {
                            matches!(state, "starting" | "stopping" | "recovering")
                        } else {
                            !released || conflict
                        };
                        let delivery = if live {
                            Delivery::InProgress
                        } else if released && state == "lost" {
                            Delivery::Unknown
                        } else if available {
                            Delivery::Committed
                        } else {
                            Delivery::ReconciliationRequired
                        };
                        let actual = PgSettlement::qualify(&s, count, complete);
                        assert_eq!(
                            (
                                actual.resolution().map(JobResolution::as_db),
                                actual.mechanically_converged(),
                                actual.result_available(),
                                actual.recovery_required(),
                                actual.delivery()
                            ),
                            (
                                closed.then_some(state),
                                released && !conflict,
                                available,
                                recovery,
                                delivery
                            ),
                            "{s:?}, results={count}, complete={complete:?}"
                        );
                        cases += 1;
                    }
                }
            }
        }
    }
    assert_eq!(cases, 15360);
}
