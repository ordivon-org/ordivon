//! Pure bounded ToolProgram representation. This does not run a Tool,
//! resolve an observation or certify the physical effects of inner steps.
use super::super::wire::natural;
use super::super::wire::{exact, f, text, Check};
use ordivon_harness_core::{source_text::valid_trimmed, CanonicalRef as Ref};
use std::collections::BTreeSet;

const REF_KEY: &str = "$harnessObservationRef";
fn references(root: Ref<'_>, available: &BTreeSet<&str>) -> Check<()> {
    let mut todo = vec![root];
    while let Some(v) = todo.pop() {
        // Python recognizes only the exact singleton marker. An object with
        // the same key plus other fields is ordinary JSON.
        if v.object_len() == Some(1) {
            if let Some(marker) = f(v, REF_KEY) {
                exact(marker, &["stepId", "path"])?;
                if !available.contains(text(marker, "stepId", 120)?) {
                    return None;
                }
                let path = f(marker, "path")?;
                let n = path.array_len()?;
                if !(1..=16).contains(&n) {
                    return None;
                }
                for i in 0..n {
                    let segment = path.index(i)?;
                    if !segment
                        .as_str()
                        .is_some_and(|s| valid_trimmed(s, usize::MAX))
                        && natural(segment).is_none()
                    {
                        return None;
                    }
                }
                continue;
            }
        }
        if let Some(entries) = v.object_entries() {
            todo.extend(entries.map(|(_, child)| child));
        } else if let Some(n) = v.array_len() {
            for i in 0..n {
                todo.push(v.index(i)?);
            }
        }
    }
    Some(())
}

pub(in crate::provider_semantics) fn program_action(v: Ref<'_>) -> Check<()> {
    exact(
        v,
        &[
            "schemaVersion",
            "kind",
            "actionCallId",
            "program",
            "physicalToolCalls",
        ],
    )?;
    if f(v, "schemaVersion")?.integer_text() != Some("1")
        || f(v, "kind")?.as_str() != Some("ordivon.harness-tool-program-action")
    {
        return None;
    }
    text(v, "actionCallId", 300)?;
    let p = f(v, "program")?;
    exact(p, &["schemaVersion", "kind", "steps", "outputs"])?;
    if f(p, "schemaVersion")?.integer_text() != Some("1")
        || f(p, "kind")?.as_str() != Some("ordivon.harness-tool-program")
    {
        return None;
    }
    if p.canonical_bytes().len() > 131_072 {
        return None;
    }
    let steps = f(p, "steps")?;
    let count = steps.array_len()?;
    if !(1..=32).contains(&count)
        || natural(f(v, "physicalToolCalls")?)?.parse::<usize>().ok() != Some(count)
    {
        return None;
    }
    let mut available = BTreeSet::new();
    for i in 0..count {
        let s = steps.index(i)?;
        exact(s, &["stepId", "toolName", "arguments"])?;
        let id = text(s, "stepId", 120)?;
        text(s, "toolName", 120)?;
        let args = f(s, "arguments")?;
        args.object_len()?;
        references(args, &available)?;
        if !available.insert(id) {
            return None;
        }
    }
    let outputs = f(p, "outputs")?;
    if outputs.object_len()? > 32 {
        return None;
    }
    for (name, _) in outputs.object_entries()? {
        if !valid_trimmed(name, 120) {
            return None;
        }
    }
    references(outputs, &available)
}
