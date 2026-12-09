//! Observe/list share a typed state law; neither changes the terminal evidence source.
use super::*;

#[test]
fn nonterminal_native_transition_requires_reconciliation() {
    // Complete finite product of known database state and terminal witness.
    // The independently enumerated expected values preserve the former list contract.
    for (name, pending) in [
        ("accepted", false),
        ("starting", true),
        ("running", false),
        ("stopping", true),
        ("recovering", true),
        ("succeeded", false),
        ("failed", false),
        ("timed_out", false),
        ("cancelled", false),
        ("lost", false),
        ("orphaned", false),
        ("unknown", false),
    ] {
        let state = AttemptState::known_db_state(name);
        assert_eq!(state.is_some(), name != "unknown");
        if let Some(state) = state {
            assert_eq!(state.as_db(), name);
        }
        for terminal in [false, true] {
            assert_eq!(
                needs_recovery_observation(state, terminal),
                pending && !terminal,
                "{name}/{terminal}"
            );
        }
    }
    for terminal in [false, true] {
        assert!(!needs_recovery_observation(None, terminal));
    }
}
