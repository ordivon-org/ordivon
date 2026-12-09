//! WorkingSet and caller ingress wire semantics, independent of the store.
use super::super::wire::{cmp_natural, exact, f, natural, sha, text, Check};
use ordivon_harness_core::{CanonicalDocument as Doc, CanonicalRef as Ref};
use std::{cmp::Ordering, collections::BTreeSet};

fn pin(v: Ref<'_>) -> Check<&str> {
    exact(
        v,
        &["slot", "logicalRef", "logicalGeneration", "resolvedDigest"],
    )?;
    text(v, "logicalRef", 500)?;
    text(v, "logicalGeneration", 500)?;
    sha(v, "resolvedDigest")?;
    text(v, "slot", 160)
}
fn ordered_slots<'a>(last: &mut Option<&'a str>, slot: &'a str) -> Check<()> {
    if last.is_some_and(|prior| prior >= slot) {
        return None;
    }
    *last = Some(slot);
    Some(())
}
/// Returns only the normalized optional fields. The source codec omits
/// defaults/empty lists and fills the historical missing toolProgram flag.
pub(in crate::provider_semantics) fn request_extensions(
    value: &Doc,
    messages: usize,
) -> Check<Vec<(String, Doc)>> {
    let v = value.as_borrowed();
    let mut out = Vec::new();
    let mut promotion_enabled = false;
    if let Some(c) = f(v, "capabilities").filter(|c| !c.is_null()) {
        let keys = [
            "conclusion",
            "workingSetTransition",
            "callerIngressPromotion",
            "workingSetHistory",
            "toolProgram",
        ];
        let fields = if f(c, "toolProgram").is_some() {
            &keys[..]
        } else {
            &keys[..4]
        };
        exact(c, fields)?;
        let mut flags = [true, false, false, false, false];
        for (i, key) in fields.iter().enumerate() {
            flags[i] = f(c, key)?.as_bool()?;
        }
        if !flags[0] {
            return None;
        }
        promotion_enabled = flags[2];
        if flags != [true, false, false, false, false] {
            let doc = Doc::object(
                keys.iter()
                    .zip(flags)
                    .map(|(key, b)| ((*key).to_owned(), Doc::boolean(b)))
                    .collect(),
            )
            .ok()?;
            out.push(("capabilities".to_owned(), doc));
        }
    }
    let mut ingress_count = 0;
    if let Some(refs) = f(v, "callerIngressRefs") {
        ingress_count = refs.array_len()?;
        let mut last = None;
        let mut positions = BTreeSet::new();
        for i in 0..ingress_count {
            let r = refs.index(i)?;
            exact(r, &["callerMessageIndex", "requestMessageIndex"])?;
            let caller = natural(f(r, "callerMessageIndex")?)?;
            if last.is_some_and(|prior| cmp_natural(prior, caller) != Ordering::Less) {
                return None;
            }
            last = Some(caller);
            let request = natural(f(r, "requestMessageIndex")?)?
                .parse::<usize>()
                .ok()?;
            if request >= messages || !positions.insert(request) {
                return None;
            }
        }
        if ingress_count != 0 {
            out.push((
                "callerIngressRefs".to_owned(),
                value.get("callerIngressRefs")?,
            ));
        }
    }
    if promotion_enabled && ingress_count == 0 {
        return None;
    }
    if let Some(refs) = f(v, "workingSetRefs") {
        let count = refs.array_len()?;
        let mut last = None;
        let mut end = 0;
        for i in 0..count {
            let r = refs.index(i)?;
            exact(
                r,
                &["pin", "requestMessageStartIndex", "requestMessageEndIndex"],
            )?;
            ordered_slots(&mut last, pin(f(r, "pin")?)?)?;
            let start = natural(f(r, "requestMessageStartIndex")?)?
                .parse::<usize>()
                .ok()?;
            let next = natural(f(r, "requestMessageEndIndex")?)?
                .parse::<usize>()
                .ok()?;
            if start != end || next <= start || next > messages {
                return None;
            }
            end = next;
        }
        if count != 0 {
            out.push(("workingSetRefs".to_owned(), value.get("workingSetRefs")?));
        }
    }
    Some(out)
}
pub(in crate::provider_semantics) fn transition(v: Ref<'_>) -> Check<()> {
    exact(
        v,
        &["schemaVersion", "kind", "nextAttemptId", "pins", "basis"],
    )?;
    if f(v, "schemaVersion")?.integer_text() != Some("1")
        || f(v, "kind")?.as_str() != Some("ordivon.agent-working-set-transition-proposal")
    {
        return None;
    }
    text(v, "nextAttemptId", 500)?;
    text(v, "basis", 2048)?;
    let pins = f(v, "pins")?;
    let mut last = None;
    for i in 0..pins.array_len()? {
        ordered_slots(&mut last, pin(pins.index(i)?)?)?;
    }
    Some(())
}
pub(in crate::provider_semantics) fn promotion(v: Ref<'_>) -> Check<()> {
    exact(
        v,
        &[
            "schemaVersion",
            "kind",
            "nextAttemptId",
            "promotionSlot",
            "callerMessageIndexes",
            "basis",
        ],
    )?;
    if f(v, "schemaVersion")?.integer_text() != Some("1")
        || f(v, "kind")?.as_str() != Some("ordivon.agent-caller-ingress-promotion-proposal")
    {
        return None;
    }
    text(v, "nextAttemptId", 500)?;
    text(v, "promotionSlot", 160)?;
    text(v, "basis", 2048)?;
    let indexes = f(v, "callerMessageIndexes")?;
    let count = indexes.array_len()?;
    if !(1..=32).contains(&count) {
        return None;
    }
    let mut last = None;
    for i in 0..count {
        let next = natural(indexes.index(i)?)?;
        if last.is_some_and(|prior| cmp_natural(prior, next) != Ordering::Less) {
            return None;
        }
        last = Some(next);
    }
    Some(())
}
