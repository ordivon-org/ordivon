//! Bounded executable refinement of the presence-and-union relation in
//! tools/formal/RecursiveLegoRefinement.lean (EvidenceUnion).
//! This exercises the real production transition, not a substituted HashMap.
use ordivon_harness_core::turn_progress::{
    evidence::{advance_evidence, EvidenceState, Observation, SearchUnit},
    ObservedActivity,
};
use std::collections::HashSet;

fn tokens(mask: u8, duplicate: bool) -> Vec<&'static str> {
    let mut values = Vec::new();
    for (bit, token) in [(1, "a"), (2, "b")] {
        if mask & bit != 0 {
            values.push(token);
            if duplicate {
                values.push(token);
            }
        }
    }
    values
}

#[test]
fn evidence_entry_matches_independent_presence_and_union_model() {
    let key = ("q".to_owned(), "p".to_owned());
    let unrelated_key = ("other".to_owned(), "p".to_owned());
    let inputs: Vec<_> = (0..4)
        .flat_map(|mask| {
            [false, true].into_iter().flat_map(move |seen| {
                [false, true]
                    .into_iter()
                    .map(move |duplicate| (mask, seen, duplicate))
            })
        })
        .collect();
    let mut traces = 0;
    for initial in [None, Some(0), Some(1), Some(2), Some(3)] {
        let mut prior = EvidenceState::default();
        prior.signatures.insert("existing".to_owned());
        prior.search.insert(
            unrelated_key.clone(),
            HashSet::from(["unrelated".to_owned()]),
        );
        if let Some(mask) = initial {
            prior.search.insert(
                key.clone(),
                tokens(mask, false).into_iter().map(str::to_owned).collect(),
            );
        }
        for first in &inputs {
            for second in &inputs {
                let mut model = initial;
                let mut state = prior.clone();
                for &(mask, seen, duplicate) in [first, second] {
                    let before = state.clone();
                    let actual = advance_evidence(
                        &state,
                        &[Observation {
                            tool_name: "search_workspace",
                            status: if seen { "observed" } else { "unknown" },
                            counts_activity: true,
                            evidence_signature: "not-a-signature",
                            search_units: Some(vec![SearchUnit {
                                query: "q",
                                relative_path: "p",
                                matches: tokens(mask, duplicate),
                            }]),
                        }],
                        &["search_workspace"],
                    );
                    let fresh = seen && model.is_none_or(|old| mask & !old != 0);
                    if seen {
                        model = Some(model.unwrap_or(0) | mask);
                    }
                    assert_eq!(
                        actual.new_evidence, fresh,
                        "initial={initial:?}, first={first:?}, second={second:?}"
                    );
                    assert_eq!(
                        actual.activity,
                        if seen {
                            ObservedActivity::ObservationOnly
                        } else {
                            ObservedActivity::None
                        }
                    );
                    assert_eq!(state, before);
                    assert_eq!(actual.state.signatures, prior.signatures);
                    assert_eq!(
                        actual.state.search.get(&unrelated_key),
                        prior.search.get(&unrelated_key)
                    );
                    assert_eq!(actual.state.search.len(), 1 + usize::from(model.is_some()));
                    let observed = actual.state.search.get(&key);
                    assert_eq!(observed.is_some(), model.is_some());
                    if let Some(expected) = model {
                        let values = observed.expect("present abstract cell has a concrete key");
                        assert_eq!(values.contains("a"), expected & 1 != 0);
                        assert_eq!(values.contains("b"), expected & 2 != 0);
                        assert_eq!(values.len(), expected.count_ones() as usize);
                    }
                    state = actual.state;
                }
                traces += 1;
            }
        }
    }
    assert_eq!(traces, 1280);
    eprintln!("SOURCE_REFINEMENT 1280 complete two-step traces, 2560 transitions");
}
