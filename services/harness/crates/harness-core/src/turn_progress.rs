//! Pure Harness turn decision shared by the live port and migration probe.
use num_bigint::BigUint;
use std::collections::HashSet;
use std::fmt::Display;
pub mod evidence;

pub(crate) trait Counter: Clone + Default + Ord {
    fn increment(self) -> Result<Self, ProgressError>;
}

impl Counter for u64 {
    fn increment(self) -> Result<Self, ProgressError> {
        self.checked_add(1).ok_or(ProgressError::CounterOverflow)
    }
}

impl Counter for BigUint {
    fn increment(self) -> Result<Self, ProgressError> {
        Ok(self + 1u8)
    }
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct ProgressCounters<T = u64> {
    pub no_progress_turns: T,
    pub observation_only_turns: T,
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct GateLimits<T = u64> {
    /// Zero disables the corresponding gate.
    pub max_no_progress_turns: T,
    pub max_observation_only_turns: T,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Gate<T = u64> {
    NoProgress { turns: T },
    ObservationOnly { turns: T },
}

impl<T: Display> Gate<T> {
    pub fn reason(self) -> String {
        match self {
            Self::NoProgress { turns } => format!(
                "external observation gate closed after {turns} consecutive turns without a mutation, check, materially new bounded observation, or conclusion"
            ),
            Self::ObservationOnly { turns } => format!(
                "external observation gate closed after {turns} consecutive observation-only turns without a mutation, check, or conclusion"
            ),
        }
    }
}

/// Exact RunBudget.observation_gate_reason precedence, expressed as a pure rule.
pub fn observation_gate(counters: ProgressCounters, limits: GateLimits) -> Option<Gate> {
    gate_for(counters, limits)
}

fn gate_for<T: Counter>(counters: ProgressCounters<T>, limits: GateLimits<T>) -> Option<Gate<T>> {
    if limits.max_no_progress_turns > T::default()
        && counters.no_progress_turns >= limits.max_no_progress_turns
    {
        Some(Gate::NoProgress {
            turns: counters.no_progress_turns,
        })
    } else if limits.max_observation_only_turns > T::default()
        && counters.observation_only_turns >= limits.max_observation_only_turns
    {
        Some(Gate::ObservationOnly {
            turns: counters.observation_only_turns,
        })
    } else {
        None
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ProgressError {
    CounterOverflow,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ObservedActivity {
    None,
    ObservationOnly,
    Action,
}

impl ObservedActivity {
    pub fn flags(self) -> (bool, bool) {
        (self == Self::ObservationOnly, self == Self::Action)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct ProgressDecision<T = u64> {
    pub activity: ObservedActivity,
    pub new_evidence: bool,
    pub counters: ProgressCounters<T>,
    pub gate: Option<Gate<T>>,
}

/// Mirrors Python progress/counter/gate semantics only.
/// Caller MUST provide just status==observed Tool names and an independently
/// verified new_evidence flag from the unchanged evidence identity scorer.
/// Unknown Tool outcomes do not magically become observed progress.
pub fn decide_progress(
    observed_names: &[&str],
    observation_only_names: &[&str],
    new_evidence: bool,
    prior: ProgressCounters,
    limits: GateLimits,
) -> Result<ProgressDecision, ProgressError> {
    decide_progress_from_activity(
        classify_observed_names(observed_names.iter().copied(), observation_only_names),
        new_evidence,
        prior,
        limits,
    )
}

// The classification depends on existence, not multiplicity or order.
fn classify_observed_names<'a>(
    observed_names: impl IntoIterator<Item = &'a str>,
    observation_only_names: &[&str],
) -> ObservedActivity {
    let allowed: HashSet<&str> = observation_only_names.iter().copied().collect();
    let mut activity = ObservedActivity::None;
    for name in observed_names {
        if !allowed.contains(name) {
            return ObservedActivity::Action;
        }
        activity = ObservedActivity::ObservationOnly;
    }
    activity
}

fn decide_progress_from_activity<T: Counter>(
    activity: ObservedActivity,
    new_evidence: bool,
    prior: ProgressCounters<T>,
    limits: GateLimits<T>,
) -> Result<ProgressDecision<T>, ProgressError> {
    let counters = ProgressCounters {
        observation_only_turns: if activity == ObservedActivity::ObservationOnly {
            prior.observation_only_turns.increment()?
        } else {
            T::default()
        },
        no_progress_turns: if activity == ObservedActivity::Action || new_evidence {
            T::default()
        } else {
            prior.no_progress_turns.increment()?
        },
    };
    let gate = gate_for(counters.clone(), limits);
    Ok(ProgressDecision {
        activity,
        new_evidence,
        counters,
        gate,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn overflow_is_an_explicit_error_not_silent_saturation() {
        let decision = decide_progress(
            &[],
            &[],
            false,
            ProgressCounters {
                no_progress_turns: u64::MAX,
                observation_only_turns: 0,
            },
            GateLimits::default(),
        );
        assert_eq!(decision, Err(ProgressError::CounterOverflow));
    }

    #[test]
    fn classification_matches_set_semantics_with_duplicates_and_empty_inputs() {
        let names = ["read", "search", "edit"];
        for mask in 0..8usize {
            let allowed: Vec<&str> = names
                .iter()
                .copied()
                .enumerate()
                .filter_map(|(i, name)| ((mask & (1 << i)) != 0).then_some(name))
                .collect();
            let allowed_set: HashSet<&str> = allowed.iter().copied().collect();
            for len in 0..=4u32 {
                for mut index in 0..3usize.pow(len) {
                    let observed: Vec<&str> = (0..len)
                        .map(|_| {
                            let name = names[index % names.len()];
                            index /= names.len();
                            name
                        })
                        .collect();
                    let observed_set: HashSet<&str> = observed.iter().copied().collect();
                    assert_eq!(
                        classify_observed_names(observed.iter().copied(), &allowed).flags(),
                        (
                            !observed_set.is_empty() && observed_set.is_subset(&allowed_set),
                            !observed_set.is_subset(&allowed_set)
                        )
                    );
                }
            }
        }
    }

    #[test]
    fn progress_matches_bounded_trace_suffix_model() {
        // Six abstract actions: no observed tool, observation, action,
        // each with and without independently established new evidence.
        // Reference counters are suffix lengths of the whole trace, not
        // another implementation of the incremental counter update.
        let actions: [(&[&str], bool); 6] = [
            (&[], false),
            (&[], true),
            (&["read"], false),
            (&["read"], true),
            (&["read", "edit"], false),
            (&["read", "edit"], true),
        ];
        let limit_pairs = (0..=3)
            .flat_map(|n| (0..=3).map(move |o| (n, o)))
            .chain([(3, 6)]);
        for (no_progress_limit, observation_limit) in limit_pairs {
            let length = if observation_limit == 6 { 6 } else { 5 };
            let limits = GateLimits {
                max_no_progress_turns: no_progress_limit,
                max_observation_only_turns: observation_limit,
            };
            for trace in 0..6usize.pow(length) {
                let mut encoded = trace;
                let mut prior = ProgressCounters::default();
                let mut history = Vec::with_capacity(length as usize);
                for _ in 0..length {
                    let action = encoded % 6;
                    encoded /= 6;
                    history.push(action);
                    let (names, evidence) = actions[action];
                    let actual = decide_progress(names, &["read"], evidence, prior, limits)
                        .expect("bounded trace");
                    let no_progress = history
                        .iter()
                        .rev()
                        .take_while(|&&a| matches!(a, 0 | 2))
                        .count() as u64;
                    let observation = history
                        .iter()
                        .rev()
                        .take_while(|&&a| matches!(a, 2 | 3))
                        .count() as u64;
                    let expected_gate = [
                        (
                            no_progress_limit,
                            no_progress,
                            Gate::NoProgress { turns: no_progress },
                        ),
                        (
                            observation_limit,
                            observation,
                            Gate::ObservationOnly { turns: observation },
                        ),
                    ]
                    .into_iter()
                    .find(|(limit, count, _)| *limit != 0 && count >= limit)
                    .map(|(_, _, gate)| gate);
                    assert_eq!(
                        (
                            actual.activity.flags(),
                            actual.new_evidence,
                            actual.counters,
                            actual.gate
                        ),
                        (
                            (matches!(action, 2 | 3), matches!(action, 4 | 5)),
                            evidence,
                            ProgressCounters {
                                no_progress_turns: no_progress,
                                observation_only_turns: observation
                            },
                            expected_gate
                        ),
                        "trace prefix {history:?}, limits {limits:?}"
                    );
                    prior = actual.counters;
                }
            }
        }
    }

    #[test]
    fn no_progress_has_precedence_if_both_gates_reached() {
        let p = decide_progress(
            &["read_workspace"],
            &["read_workspace"],
            false,
            ProgressCounters {
                no_progress_turns: 2,
                observation_only_turns: 5,
            },
            GateLimits {
                max_no_progress_turns: 3,
                max_observation_only_turns: 6,
            },
        )
        .expect("bounded counters");
        assert_eq!(p.gate, Some(Gate::NoProgress { turns: 3 }));
        assert_eq!(p.gate.unwrap().reason(),
            "external observation gate closed after 3 consecutive turns without a mutation, check, materially new bounded observation, or conclusion");
    }
    #[test]
    fn zero_thresholds_disable_gates() {
        let p = decide_progress(
            &[],
            &[],
            false,
            ProgressCounters {
                no_progress_turns: 999,
                observation_only_turns: 0,
            },
            GateLimits::default(),
        )
        .expect("bounded counters");
        assert_eq!(p.gate, None);
    }
    #[test]
    fn observation_only_reason_preserves_python_wording() {
        let p = decide_progress(
            &["read"],
            &["read"],
            true,
            ProgressCounters {
                no_progress_turns: 0,
                observation_only_turns: 5,
            },
            GateLimits {
                max_no_progress_turns: 3,
                max_observation_only_turns: 6,
            },
        )
        .expect("bounded counters");
        assert_eq!(p.gate.unwrap().reason(),
            "external observation gate closed after 6 consecutive observation-only turns without a mutation, check, or conclusion");
    }
}
