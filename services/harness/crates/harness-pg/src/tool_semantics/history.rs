//! Ordered fold of all qualified Tool events, keyed by immutable Intent identity.
use super::{
    qualify, IssuedToolSource, ObservedToolHead, ToolEvidenceIndex, ToolHeadError, ToolHeadStanding,
};
use crate::Readback;
use std::collections::{BTreeMap, BTreeSet};

/// Qualify ALL current strict Tool v1 / Fence v2 histories from one source cut.
/// No Provider claims, no external release, no second persistent registry.
/// Unsupported historical schemas or invalid evidence cannot prove closure.
fn fold_tool_heads(
    read: &Readback,
) -> Result<BTreeMap<String, (String, ObservedToolHead)>, ToolHeadError> {
    let index = ToolEvidenceIndex::new(read)?;
    let mut heads: BTreeMap<String, (String, ObservedToolHead)> = BTreeMap::new();
    for event in &read.events {
        if !event.event_kind.starts_with("harness.tool-step-") {
            continue;
        }
        let head = qualify(read, &index, event)?;
        let prepared_id = if head.standing == ToolHeadStanding::PreparedNeedsOwnerAdmission {
            if heads.contains_key(head.intent_digest()) {
                return Err(ToolHeadError::Mismatch(
                    "duplicate original Tool preparation",
                ));
            }
            head.event_id.clone()
        } else {
            let (prepared_id, previous) =
                heads
                    .get(head.intent_digest())
                    .ok_or(ToolHeadError::Mismatch(
                        "Receipt without original preparation",
                    ))?;
            if previous.receipt_digest != head.predecessor_digest
                || previous.fence_digest != head.fence_digest
                || previous.prepared_revision != head.prepared_revision
                || previous.standing == ToolHeadStanding::ReceiptObservedNoRedispatch
            {
                return Err(ToolHeadError::Mismatch(
                    "Receipt not successor of actual source head",
                ));
            }
            prepared_id.clone()
        };
        heads.insert(head.intent_digest.clone(), (prepared_id, head));
    }
    Ok(heads)
}

pub(crate) fn inspect_all_tools(read: &Readback) -> Result<Vec<String>, ToolHeadError> {
    Ok(fold_tool_heads(read)?
        .into_iter()
        .filter_map(|(identity, (_, head))| {
            (head.standing != ToolHeadStanding::ReceiptObservedNoRedispatch).then_some(identity)
        })
        .collect())
}

pub(super) fn issued_tool_sources(read: &Readback) -> Result<Vec<IssuedToolSource>, ToolHeadError> {
    let mut keys = BTreeSet::new();
    fold_tool_heads(read)?
        .into_values()
        .map(|(prepared_event_id, head)| {
            if !keys.insert(head.client_request_id.clone()) {
                return Err(ToolHeadError::Mismatch(
                    "issued Tool Intents reuse a clientRequestId",
                ));
            }
            Ok(IssuedToolSource {
                intent_object_digest: head.intent_digest.clone(),
                intent_digest: head.intent_digest,
                prepared_event_id,
                prepared_run_revision: head.prepared_revision,
                tool_call_id: head.tool_call_id,
                client_request_id: head.client_request_id,
                runtime_operation: head.runtime_operation,
                runtime_arguments_digest: head.runtime_arguments_digest,
                dispatch_fence_digest: head.fence_digest,
                last_recorded_status: head.recorded_status,
                source_owner_job_ref: head.source_owner_job_ref,
            })
        })
        .collect()
}
