use super::types::PgJobSnapshot;

fn snapshot() -> PgJobSnapshot {
    PgJobSnapshot {
        job_id: "j".into(),
        desired_state: "run".into(),
        resolution: None,
        current_attempt_id: Some("a".into()),
        attempt_id: "a".into(),
        attempt_state: "accepted".into(),
        termination_intent: "natural".into(),
        reservation_state: "active".into(),
        result_digest: None,
        started_at_ms: None,
        finished_at_ms: None,
        job_row_version: 0,
        attempt_row_version: 0,
    }
}

// The matrix below exhausts status/evidence categories; this law varies the
// unbounded identity, clock and row-version values rather than repeating its rows.
proptest::proptest! {
    #[test]
    fn coherent_observation_survives_identity_renaming_and_nonnegative_clock_versions(
        id in proptest::prelude::any::<u64>(),
        job_version in 0i64..=i64::MAX,
        attempt_version in 0i64..=i64::MAX,
        finish in 0i64..=i64::MAX,
    ) {
        let mut s = snapshot();
        s.job_id = format!("job-{id}");
        s.attempt_id = format!("attempt-{id}");
        s.current_attempt_id = Some(s.attempt_id.clone());
        s.job_row_version = job_version;
        s.attempt_row_version = attempt_version;
        proptest::prop_assert!(s.lifecycle_coherent());

        // The identity must be renamed on both sides of the live relation.
        s.current_attempt_id = Some(format!("different-{id}"));
        proptest::prop_assert!(!s.lifecycle_coherent());
        s.current_attempt_id = Some(s.attempt_id.clone());
        s.desired_state = "cancelled".into();
        s.termination_intent = "stop_requested".into();
        proptest::prop_assert!(s.lifecycle_coherent());
        s.attempt_state = "stopping".into();
        proptest::prop_assert!(s.lifecycle_coherent());
        s.current_attempt_id = None;
        proptest::prop_assert!(!s.lifecycle_coherent());

        // Coherence of the final observation does not require an active clock,
        // a zero version, or a particular spelling of this Job's identity.
        s.attempt_state = "cancelled".into();
        s.resolution = Some(s.attempt_state.clone());
        s.reservation_state = "released".into();
        s.result_digest = Some("sha256:result".into());
        s.finished_at_ms = Some(finish);
        proptest::prop_assert!(s.lifecycle_coherent());
    }
}

// The two formal obligations share one oracle but execute disjoint resolution domains.
#[test]
fn terminal_requires_corresponding_attempt_evidence_and_released_capacity() {
    assert_readback_coherence_matrix(false);
}

#[test]
fn orphan_never_projects_as_released_capacity() {
    assert_readback_coherence_matrix(true);
}

fn assert_readback_coherence_matrix(orphaned_resolution: bool) {
    let active = ["accepted", "starting", "running", "stopping", "recovering"];
    let terminal = [
        "succeeded",
        "failed",
        "timed_out",
        "cancelled",
        "lost",
        "orphaned",
    ];
    let invalid = ["", "RUNNING", " running", "completed", "succeeded "];
    let states = active.into_iter().chain(terminal).chain(invalid);
    let resolutions = [None]
        .into_iter()
        .chain(terminal.into_iter().map(Some))
        .chain([Some("running"), Some(""), Some("LOST")]);
    for state in states {
        for resolution in resolutions.clone() {
            if (resolution == Some("orphaned")) != orphaned_resolution {
                continue;
            }
            for current in [None, Some("a"), Some("other")] {
                for reservation in ["active", "released", "held_orphaned", "", "unknown"] {
                    for result in [None, Some(""), Some("sha256:receipt")] {
                        for finished in [None, Some(-1), Some(0), Some(42)] {
                            let mut s = snapshot();
                            s.attempt_state = state.into();
                            s.resolution = resolution.map(str::to_owned);
                            s.current_attempt_id = current.map(str::to_owned);
                            s.reservation_state = reservation.into();
                            s.result_digest = result.map(str::to_owned);
                            s.finished_at_ms = finished;
                            let expected = match resolution {
                                None => {
                                    active.contains(&state)
                                        && current == Some("a")
                                        && reservation == "active"
                                        && result.is_none()
                                        && finished.is_none()
                                }
                                Some(r) => {
                                    terminal.contains(&r)
                                        && state == r
                                        && current.is_none()
                                        && result.is_some_and(|v| !v.is_empty())
                                        && finished.is_some_and(|v| v >= 0)
                                        && reservation
                                            == if r == "orphaned" {
                                                "held_orphaned"
                                            } else {
                                                "released"
                                            }
                                }
                            };
                            assert_eq!(s.lifecycle_coherent(), expected, "{s:?}");
                        }
                    }
                }
            }
        }
    }
    if orphaned_resolution {
        return;
    }
    for bad in ["", "RUN", " run", "unknown"] {
        let mut s = snapshot();
        s.desired_state = bad.into();
        assert!(!s.lifecycle_coherent());
    }
    for bad in ["", "NATURAL", " natural", "unknown"] {
        let mut s = snapshot();
        s.termination_intent = bad.into();
        assert!(!s.lifecycle_coherent());
    }
    let mut s = snapshot();
    s.job_row_version = -1;
    assert!(!s.lifecycle_coherent());
    s.job_row_version = 0;
    s.attempt_row_version = -1;
    assert!(!s.lifecycle_coherent());
}
