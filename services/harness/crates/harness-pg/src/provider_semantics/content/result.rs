use super::super::wire::*;
use ordivon_harness_core::{canonical_bytes, digest_bytes, CanonicalDocument as Doc};
use std::collections::BTreeSet;
/// Original AgentTurnResult with precisely one action. Historical explicit
/// null optional fields normalize away before computing the semantic digest.
pub(super) fn result(value: &Doc) -> Check<String> {
    let v = value.as_borrowed();
    let mut keys = vec![
        "schemaVersion",
        "kind",
        "modelCallId",
        "modelId",
        "content",
        "toolCalls",
        "conclusion",
        "usage",
        "finishReason",
        "rawResponseDigest",
    ];
    let optional = [
        "effectiveModelId",
        "workingSetTransition",
        "callerIngressPromotion",
        "toolProgramAction",
    ];
    keys.extend(optional.into_iter().filter(|key| f(v, key).is_some()));
    if f(v, "effectiveModelId").is_some_and(|x| !x.is_null()) {
        text(v, "effectiveModelId", 300)?;
    }

    exact(v, &keys)?;
    if f(v, "schemaVersion")?.integer_text() != Some("1")
        || f(v, "kind")?.as_str() != Some("ordivon.agent-turn-result")
    {
        return None;
    }
    for k in ["modelCallId", "modelId", "finishReason"] {
        text(v, k, 300)?;
    }
    sha(v, "rawResponseDigest")?;
    f(v, "usage")?.object_len()?;
    let content = f(v, "content")?;
    if !content.is_null() && content.as_str()?.len() > 1_048_576 {
        return None;
    }
    let calls = f(v, "toolCalls")?;
    let c = f(v, "conclusion")?;
    let transition = f(v, "workingSetTransition").filter(|x| !x.is_null());
    let promotion = f(v, "callerIngressPromotion").filter(|x| !x.is_null());
    let program = f(v, "toolProgramAction").filter(|x| !x.is_null());
    let has_calls = calls.array_len()? != 0;
    let actions = [
        has_calls,
        !c.is_null(),
        transition.is_some(),
        promotion.is_some(),
        program.is_some(),
    ];
    if actions.into_iter().filter(|x| *x).count() != 1 {
        return None;
    }
    if let Some(x) = transition {
        super::super::turn_extensions::transition(x)?;
    }
    if let Some(x) = promotion {
        super::super::turn_extensions::promotion(x)?;
    }
    if let Some(x) = program {
        super::super::turn_extensions::program_action(x)?;
    }
    let mut replacements = Vec::new();
    if has_calls {
        let mut ids = BTreeSet::new();
        for i in 0..calls.array_len()? {
            let (model, replacement) =
                ordivon_harness_core::source_tool_call::normalize_model_tool_call(calls.index(i)?)
                    .ok()?;
            if !ids.insert(model.tool_call_id().to_owned()) {
                return None;
            }
            if let Some(doc) = replacement {
                replacements.push((i, doc));
            }
        }
    } else if !c.is_null() {
        let mut keys = vec![
            "status",
            "summary",
            "artifactRefs",
            "evidenceRefs",
            "unresolvedUnknowns",
        ];
        if let Some(structured) = f(c, "structuredResult") {
            keys.push("structuredResult");
            exact(structured, &["schemaVersion", "kind", "value"])?;
            if f(structured, "schemaVersion")?.integer_text() != Some("1")
                || f(structured, "kind")?.as_str() != Some("ordivon.agent-structured-result")
                || f(structured, "value")?.canonical_bytes().len() > 1_048_576
            {
                return None;
            }
        }
        exact(c, &keys)?;
        if !matches!(
            f(c, "status")?.as_str()?,
            "candidate_completed" | "needs_input"
        ) {
            return None;
        }
        text(c, "summary", 8000)?;
        for k in ["artifactRefs", "evidenceRefs", "unresolvedUnknowns"] {
            unique_text(f(c, k)?, 500)?;
        }
    }
    // Current canonical results need no reconstruction. Only historical
    // normalization creates replacement Tool Calls and omits null fields.
    let has_null = optional
        .iter()
        .any(|key| f(v, key).is_some_and(|x| x.is_null()));
    if replacements.is_empty() && !has_null {
        return Some(hash(v));
    }
    let normalized_calls = if replacements.is_empty() {
        None
    } else {
        let mut replacements = replacements.into_iter().peekable();
        let mut out = Vec::new();
        for i in 0..calls.array_len()? {
            if replacements.peek().is_some_and(|(j, _)| *j == i) {
                out.push(replacements.next()?.1);
            } else {
                out.push(calls.index(i)?.to_document());
            }
        }
        Some(Doc::array(out).ok()?)
    };
    let normalized = Doc::object(
        value
            .object_entries()?
            .filter(|(k, x)| !(optional.contains(k) && x.is_null()))
            .map(|(k, _)| {
                Some((
                    k.to_owned(),
                    if k == "toolCalls" {
                        normalized_calls.clone().or_else(|| value.get(k))?
                    } else {
                        value.get(k)?
                    },
                ))
            })
            .collect::<Option<Vec<_>>>()?,
    )
    .ok()?;
    Some(digest_bytes(&canonical_bytes(&normalized)))
}
