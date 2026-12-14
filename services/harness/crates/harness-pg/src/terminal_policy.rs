//! Terminal qualification, not an effect ledger. No SQL, mutable state or
//! external effects. The current Rust refinement is intentionally partial:
//! the original Python owner still qualifies effect-bearing normal terminals.
use crate::{contract_semantics, RunEvent};

/// Interpretation of an already structurally verified Journal. Neither a
/// normal terminal nor a quarantine receipt certifies physical release.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TerminalStanding {
    NotTerminal,
    EffectFreeNormalTerminal,
    QualifiedSettledToolTerminal,
    PendingToolEffects,
    QualifiedSettledProviderTerminal,
    QualifiedSettledMixedTerminal,
    PendingProviderEffects,
    UnknownQuarantine,
    RequiresOriginalEffectQualification,
}

/// Matches the original Python Store's conservative effect-family selection.
/// Scan the entire original and prospective Event cut, not the latest Head.
/// An Effect Event alone is not proof of an outstanding or settled effect.
pub(crate) fn has_effect_history<'a>(kinds: impl IntoIterator<Item = &'a str>) -> bool {
    kinds.into_iter().any(|kind| {
        kind.starts_with("harness.provider-call-") || kind.starts_with("harness.tool-step-")
    })
}

pub(crate) fn standing(status: &str, events: &[RunEvent]) -> TerminalStanding {
    if !matches!(status, "completed" | "failed" | "stopped") {
        return TerminalStanding::NotTerminal;
    }
    if events.last().is_some_and(|event| {
        event.payload.field("data").is_some_and(|data| {
            contract_semantics::unknown_stop_code(&event.event_kind, data).is_some()
        })
    }) {
        // Reader has already verified the typed receipt; no release claim.
        TerminalStanding::UnknownQuarantine
    } else if has_effect_history(events.iter().map(|event| event.event_kind.as_str())) {
        TerminalStanding::RequiresOriginalEffectQualification
    } else {
        TerminalStanding::EffectFreeNormalTerminal
    }
}

/// Compose two independent all-identity folds on the same verified source
/// cut. Unsupported or invalid evidence must never become empty settlement.
pub(crate) fn qualify_standing(
    read: &crate::Readback,
) -> (TerminalStanding, Vec<String>, Vec<String>) {
    let base = standing(&read.projection.status, &read.events);
    if base != TerminalStanding::RequiresOriginalEffectQualification {
        return (base, vec![], vec![]);
    }
    let has_provider = read
        .events
        .iter()
        .any(|e| e.event_kind.starts_with("harness.provider-call-"));
    let has_tool = read
        .events
        .iter()
        .any(|e| e.event_kind.starts_with("harness.tool-step-"));
    let tools = if has_tool {
        crate::tool_semantics::inspect_all_tools(read).ok()
    } else {
        Some(vec![])
    };
    let providers = if has_provider {
        crate::provider_semantics::inspect_all_providers(read)
    } else {
        Some(vec![])
    };
    match (tools, providers) {
        (Some(tools), Some(providers)) => {
            let standing = if !providers.is_empty() {
                TerminalStanding::PendingProviderEffects
            } else if !tools.is_empty() {
                TerminalStanding::PendingToolEffects
            } else if has_provider && has_tool {
                TerminalStanding::QualifiedSettledMixedTerminal
            } else if has_provider {
                TerminalStanding::QualifiedSettledProviderTerminal
            } else {
                TerminalStanding::QualifiedSettledToolTerminal
            };
            (standing, tools, providers)
        }
        _ => (
            TerminalStanding::RequiresOriginalEffectQualification,
            vec![],
            vec![],
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn selection_includes_entire_cut_not_only_latest_head() {
        for kind in [
            "harness.provider-call-claimed",
            "harness.provider-call-dispatching",
            "harness.provider-call-completed",
            "harness.provider-call-unknown",
            "harness.tool-step-prepared",
            "harness.tool-step-recorded",
            "harness.tool-step-unknown",
            "harness.tool-step-reconciled",
            "harness.provider-call-future",
            "harness.tool-step-future",
        ] {
            assert!(has_effect_history([
                "harness.run-created",
                kind,
                "harness.trace-recorded",
                "harness.run-completed"
            ]));
            assert!(has_effect_history([
                "harness.run-created",
                "harness.trace-recorded",
                kind,
                "harness.run-stopped"
            ]));
        }
        assert!(!has_effect_history([
            "harness.run-created",
            "harness.trace-recorded",
            "harness.run-completed"
        ]));
    }
}
