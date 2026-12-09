use super::super::wire::*;
use ordivon_harness_core::{canonical_bytes, digest_bytes, CanonicalDocument as Doc};
use std::collections::BTreeSet;
#[derive(Clone, Debug)]
pub(crate) struct RequestWitness {
    pub(in crate::provider_semantics) run: String,
    pub(in crate::provider_semantics) turn: String,
    pub(in crate::provider_semantics) sequence: String,
    pub(in crate::provider_semantics) dispatch_digest: String,
}
/// Validate original AgentTurnRequest and normalize historical optional fields.
/// Recreate the original dispatch projection, not the raw retained CAS SHA.
pub(super) fn request(value: &Doc) -> Check<RequestWitness> {
    let v = value.as_borrowed();
    let base = [
        "schemaVersion",
        "kind",
        "harnessRunId",
        "turnId",
        "sequence",
        "assignmentId",
        "contextDigest",
        "toolCatalogDigest",
        "messages",
        "tools",
        "remainingBudget",
    ];
    let optional = ["capabilities", "callerIngressRefs", "workingSetRefs"];
    let mut keys = base.to_vec();
    keys.extend(optional.into_iter().filter(|key| f(v, key).is_some()));
    exact(v, &keys)?;
    if f(v, "schemaVersion")?.integer_text() != Some("1")
        || f(v, "kind")?.as_str() != Some("ordivon.agent-turn-request")
    {
        return None;
    }
    let run = text(v, "harnessRunId", 300)?.to_owned();
    let turn = text(v, "turnId", 300)?.to_owned();
    let sequence = f(v, "sequence")?.integer_text()?.to_owned();
    if sequence == "0" || sequence.starts_with('-') {
        return None;
    }
    text(v, "assignmentId", 300)?;
    sha(v, "contextDigest")?;
    sha(v, "toolCatalogDigest")?;
    objects(f(v, "messages")?)?;
    let tools = f(v, "tools")?;
    let mut names = BTreeSet::new();
    for i in 0..tools.array_len()? {
        let tool = tools.index(i)?;
        exact(tool, &["name", "description", "inputSchema"])?;
        if !names.insert(text(tool, "name", 120)?) {
            return None;
        }
        text(tool, "description", 1000)?;
        f(tool, "inputSchema")?.object_len()?;
    }
    let budget = value.get("remainingBudget")?;
    let stripped = Doc::object(
        budget
            .object_entries()?
            .filter(|(k, _)| !matches!(*k, "wallTimeMs" | "modelRetries"))
            .map(|(k, _)| Some((k.to_owned(), budget.get(k)?)))
            .collect::<Option<Vec<_>>>()?,
    )
    .ok()?;
    let mut normalized =
        super::super::turn_extensions::request_extensions(value, f(v, "messages")?.array_len()?)?;
    for key in base {
        let field = if key == "remainingBudget" {
            stripped.clone()
        } else {
            value.get(key)?
        };
        normalized.push((key.to_owned(), field));
    }
    let dispatch = Doc::object(normalized).ok()?;
    Some(RequestWitness {
        run,
        turn,
        sequence,
        dispatch_digest: digest_bytes(&canonical_bytes(&dispatch)),
    })
}
