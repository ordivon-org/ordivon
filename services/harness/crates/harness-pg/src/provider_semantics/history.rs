//! Complete ordered Provider history fold; no SQL or persistent registry.
use super::{
    attempt::Attempt,
    event::{qualify, Index},
    ProviderStatus,
};
use crate::Readback;
use std::collections::{BTreeMap, BTreeSet};

/// Return the complete sorted unresolved set, or None if any source record
/// cannot be qualified. Extra predecessor/identity guards conservatively
/// refine the original Python scanner; they do not authorize redispatch.
pub(crate) fn inspect_all_providers(read: &Readback) -> Option<Vec<String>> {
    let index = Index::new(read)?;
    let mut heads: BTreeMap<String, Attempt<'_>> = BTreeMap::new();
    let mut seen = BTreeSet::new();
    for event in &read.events {
        if !event.event_kind.starts_with("harness.provider-call-") {
            continue;
        }
        let head = qualify(read, &index, event, false).ok()?;
        let current = Attempt::new(read, &index, event, head)?;
        if let Some(prior) = heads.get(&current.head.provider_call_id) {
            current.successor(prior)?;
        } else if !current.initial()
            || current
                .head
                .previous_record_digest
                .as_ref()
                .is_some_and(|d| !seen.contains(d))
        {
            return None;
        }
        seen.insert(current.head.canonical_digest.clone());
        heads.insert(current.head.provider_call_id.clone(), current);
    }
    Some(
        heads
            .into_iter()
            .filter_map(|(id, head)| {
                matches!(
                    head.head.status,
                    ProviderStatus::Claimed | ProviderStatus::Dispatching | ProviderStatus::Unknown
                )
                .then_some(id)
            })
            .collect(),
    )
}
