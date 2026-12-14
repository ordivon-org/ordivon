//! Strict source Tool v1 / Fence v2 representations and local identity primitives.
use super::ToolHeadError;
use ordivon_harness_core::source_text::valid_trimmed;
use ordivon_harness_core::{canonical_bytes, CanonicalDocument};
use serde::{de::DeserializeOwned, Deserialize};
use std::collections::BTreeSet;

// Source Python HarnessToolStepIntent/FenceV2/Receipt use strict, versioned
// exact schemas. Reuse serde's deny_unknown_fields instead of a second
// ad-hoc JSON parser or hand-coded field list validator.
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Intent {
    pub(super) schema_version: i64,
    pub(super) kind: String,
    pub(super) intent_id: String,
    pub(super) harness_run_id: String,
    pub(super) assignment_id: String,
    pub(super) assignment_generation: i64,
    pub(super) assignment_digest: String,
    pub(super) turn_id: String,
    pub(super) tool_call_id: String,
    pub(super) tool_name: String,
    pub(super) tool_call_digest: String,
    pub(super) runtime_operation: String,
    pub(super) runtime_arguments_digest: String,
    pub(super) client_request_id: String,
    pub(super) recovery_consequence: String,
    pub(super) created_at_ms: i64,
}
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Fence {
    pub(super) schema_version: i64,
    pub(super) kind: String,
    pub(super) fence_id: String,
    pub(super) harness_run_id: String,
    pub(super) run_revision: i64,
    pub(super) binding_digest: String,
    pub(super) intent_digest: String,
    pub(super) runtime_operation: String,
    pub(super) client_request_id: String,
    pub(super) issued_at_ms: i64,
    pub(super) expires_at_ms: i64,
}
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Receipt {
    pub(super) schema_version: i64,
    pub(super) kind: String,
    pub(super) receipt_id: String,
    pub(super) intent_digest: String,
    pub(super) harness_run_id: String,
    pub(super) tool_call_id: String,
    pub(super) status: String,
    pub(super) runtime_job_ref: Option<String>,
    pub(super) observation_digest: Option<String>,
    pub(super) reconciled: bool,
    pub(super) created_at_ms: i64,
    pub(super) previous_receipt_digest: Option<String>,
}
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct SourceSnapshot {
    pub(super) schema_version: i64,
    pub(super) kind: String,
    pub(super) snapshot_id: String,
    pub(super) harness_run_id: String,
    pub(super) assignment_id: String,
    pub(super) assignment_generation: i64,
    pub(super) assignment_digest: String,
    pub(super) tool_catalog_digest: String,
    pub(super) requested_model_id: String,
    pub(super) active_tool_step_intent_digests: Vec<String>,
    pub(super) pause_reason: String,
    pub(super) created_at_ms: i64,
}
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct PreparedData {
    pub(super) physical_execution_digest: Option<String>,
    pub(super) tool_step_intent_digest: String,
    pub(super) tool_step_intent_object_digest: String,
    pub(super) dispatch_fence_digest: String,
    pub(super) dispatch_fence_object_digest: String,
    pub(super) snapshot_digest: String,
    pub(super) snapshot_object_digest: String,
    pub(super) state_object_digest: String,
    pub(super) receipt_digest: Option<String>,
    pub(super) receipt_object_digest: Option<String>,
    pub(super) previous_receipt_object_digest: Option<String>,
    pub(super) observation_object_digest: Option<String>,
}
#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct ReceiptData {
    pub(super) tool_step_intent_digest: String,
    pub(super) tool_step_intent_object_digest: String,
    pub(super) dispatch_fence_digest: String,
    pub(super) dispatch_fence_object_digest: String,
    pub(super) receipt_digest: String,
    pub(super) receipt_object_digest: String,
    pub(super) previous_receipt_object_digest: Option<String>,
    pub(super) observation_object_digest: Option<String>,
}
pub(super) fn parsed<T: DeserializeOwned>(
    value: &CanonicalDocument,
    fields: &[&str],
) -> Result<T, ToolHeadError> {
    let actual: BTreeSet<_> = value
        .object_entries()
        .ok_or(ToolHeadError::Invalid("not an object"))?
        .map(|(key, _)| key)
        .collect();
    let required: BTreeSet<_> = fields.iter().copied().collect();
    if actual != required {
        return Err(ToolHeadError::Invalid("not Source exact schema"));
    }
    serde_json::from_slice(&canonical_bytes(value))
        .map_err(|_| ToolHeadError::Invalid("invalid Source typed value"))
}
pub(super) const INTENT_KEYS: &[&str] = &[
    "schemaVersion",
    "kind",
    "intentId",
    "harnessRunId",
    "assignmentId",
    "assignmentGeneration",
    "assignmentDigest",
    "turnId",
    "toolCallId",
    "toolName",
    "toolCallDigest",
    "runtimeOperation",
    "runtimeArgumentsDigest",
    "clientRequestId",
    "recoveryConsequence",
    "createdAtMs",
];
pub(super) const FENCE_KEYS: &[&str] = &[
    "schemaVersion",
    "kind",
    "fenceId",
    "harnessRunId",
    "runRevision",
    "bindingDigest",
    "intentDigest",
    "runtimeOperation",
    "clientRequestId",
    "issuedAtMs",
    "expiresAtMs",
];
pub(super) const RECEIPT_KEYS: &[&str] = &[
    "schemaVersion",
    "kind",
    "receiptId",
    "intentDigest",
    "harnessRunId",
    "toolCallId",
    "status",
    "runtimeJobRef",
    "observationDigest",
    "reconciled",
    "createdAtMs",
    "previousReceiptDigest",
];
pub(super) const SNAPSHOT_KEYS: &[&str] = &[
    "schemaVersion",
    "kind",
    "snapshotId",
    "harnessRunId",
    "assignmentId",
    "assignmentGeneration",
    "assignmentDigest",
    "toolCatalogDigest",
    "requestedModelId",
    "activeToolStepIntentDigests",
    "pauseReason",
    "createdAtMs",
];
pub(super) const PREPARED_KEYS: &[&str] = &[
    "toolStepIntentDigest",
    "toolStepIntentObjectDigest",
    "dispatchFenceDigest",
    "dispatchFenceObjectDigest",
    "snapshotDigest",
    "snapshotObjectDigest",
    "stateObjectDigest",
    "receiptDigest",
    "receiptObjectDigest",
    "previousReceiptObjectDigest",
    "observationObjectDigest",
];
pub(super) const OUTCOME_KEYS: &[&str] = &[
    "toolStepIntentDigest",
    "toolStepIntentObjectDigest",
    "dispatchFenceDigest",
    "dispatchFenceObjectDigest",
    "receiptDigest",
    "receiptObjectDigest",
    "previousReceiptObjectDigest",
    "observationObjectDigest",
];
pub(super) fn sha(value: &str) -> bool {
    value.len() == 71
        && value.starts_with("sha256:")
        && value[7..]
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
pub(super) fn valid_id(value: &str, prefix: &str, max: usize) -> bool {
    valid_trimmed(value, max) && value.starts_with(prefix)
}
pub(super) fn add_edge(edges: &mut BTreeSet<(String, String)>, kind: &str, digest: &str) {
    edges.insert((kind.to_owned(), digest.to_owned()));
}
