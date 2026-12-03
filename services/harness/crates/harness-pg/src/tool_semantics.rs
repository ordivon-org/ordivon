//! One A-owned verified PostgreSQL CAS/Journal snapshot -> typed Tool
//! Intent/Fence/Receipt HEAD. No second SQL reader, Store, codec, Registry,
//! Owner dispatch identity or physical execution permission.
//!
//! Mature serde's exact typed decoding is ONLY semantic interpretation
//! of A's already verified canonical JSON. Do not use serde to recompute CAS
//! hashes, infer currentness after transaction, or dispatch a Runtime Job.
use crate::{read_run_readonly, ReadError, Readback, RunEvent};
use ordivon_harness_core::{canonical_bytes, digest_bytes};
use postgres::Client;
use serde::Serialize;
use std::collections::BTreeSet;
mod evidence;
mod history;
mod protocol;
use evidence::{edges_match, related, ToolEvidenceIndex};
pub(crate) use history::inspect_all_tools;
use protocol::*;

#[derive(Debug)]
pub enum ToolHeadError {
    Run(ReadError),
    Invalid(&'static str),
    Mismatch(&'static str),
    UnsupportedHistoricalFence,
    DuplicateClientRequestId,
}
impl From<ReadError> for ToolHeadError {
    fn from(error: ReadError) -> Self {
        Self::Run(error)
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ToolHeadStanding {
    PreparedNeedsOwnerAdmission,
    UnknownRequiresOwnerReconciliation,
    ReceiptObservedNoRedispatch,
    PendingCancellationRequiresOwnerReconciliation,
}
/// Provenanced *observation* of one Run. Does not contain a Dispatch Permit
/// or a method that can call the Runtime/Provider/Gateway Owner.
#[derive(Debug)]
pub struct ObservedToolHead {
    event_id: String,
    run_id: String,
    run_revision: i64,
    prepared_revision: i64,
    intent_digest: String,
    fence_digest: String,
    client_request_id: String,
    tool_call_id: String,
    consequence: String,
    runtime_operation: String,
    runtime_arguments_digest: String,
    fence_id: String,
    standing: ToolHeadStanding,
    receipt_digest: Option<String>,
    predecessor_digest: Option<String>,
    recorded_status: Option<String>,
    source_owner_job_ref: Option<String>,
}
impl ObservedToolHead {
    pub fn event_id(&self) -> &str {
        &self.event_id
    }
    pub fn run_id(&self) -> &str {
        &self.run_id
    }
    pub fn run_revision(&self) -> i64 {
        self.run_revision
    }
    pub fn prepared_revision(&self) -> i64 {
        self.prepared_revision
    }
    pub fn intent_digest(&self) -> &str {
        &self.intent_digest
    }
    pub fn fence_digest(&self) -> &str {
        &self.fence_digest
    }
    pub fn client_request_id(&self) -> &str {
        &self.client_request_id
    }
    pub fn tool_call_id(&self) -> &str {
        &self.tool_call_id
    }
    pub fn recovery_consequence(&self) -> &str {
        &self.consequence
    }
    /// Frozen original request SHA from Python HarnessToolStepIntent.
    /// It is NOT the digest of a Runtime-admitted normalized Job.
    pub fn original_runtime_request_digest(&self) -> &str {
        &self.runtime_arguments_digest
    }
    pub fn runtime_operation(&self) -> &str {
        &self.runtime_operation
    }
    pub fn fence_id(&self) -> &str {
        &self.fence_id
    }
    pub fn standing(&self) -> ToolHeadStanding {
        self.standing
    }
    /// This test compares two historical revisions in a snapshot only.
    /// Even "true" does NOT authorize any physical Tool execution.
    pub fn prepared_revision_is_current(&self) -> bool {
        self.standing == ToolHeadStanding::PreparedNeedsOwnerAdmission
            && self.prepared_revision == self.run_revision
    }
}

fn qualify(
    read: &Readback,
    index: &ToolEvidenceIndex<'_>,
    event: &RunEvent,
) -> Result<ObservedToolHead, ToolHeadError> {
    let event_kind = event.event_kind.as_str();
    let prepared = event_kind == "harness.tool-step-prepared";
    if !prepared
        && !matches!(
            event_kind,
            "harness.tool-step-recorded"
                | "harness.tool-step-unknown"
                | "harness.tool-step-reconciled"
        )
    {
        return Err(ToolHeadError::Invalid("not Tool Event"));
    }
    let data = event
        .payload
        .get("data")
        .ok_or(ToolHeadError::Invalid("Event data"))?;
    // Event schema is exact: null and missing are not interchangeable, even
    // though serde Option alone would accept an omitted field.
    let mut receipt_digest = None;
    let mut predecessor_digest = None;
    let mut recorded_status = None;
    let mut source_owner_job_ref = None;
    let (intent_digest, intent_ref, fence_digest, standing, prepared_revision, fence_id) = {
        let intent_ref_raw = data
            .field("toolStepIntentObjectDigest")
            .and_then(|v| v.as_str())
            .ok_or(ToolHeadError::Invalid("Intent ref"))?;
        let intent_semantic = data
            .field("toolStepIntentDigest")
            .and_then(|v| v.as_str())
            .ok_or(ToolHeadError::Invalid("Intent SHA"))?;
        let intent_value = related(index, event, "harness-tool-step-intent", intent_ref_raw)?;
        let intent: Intent = parsed(intent_value.value(), INTENT_KEYS)?;
        let canonical_intent = digest_bytes(&canonical_bytes(intent_value.value()));
        if !sha(intent_ref_raw)
            || canonical_intent != intent_ref_raw
            || canonical_intent != intent_semantic
            || intent.schema_version != 1
            || intent.kind != "ordivon.harness-tool-step-intent"
        {
            return Err(ToolHeadError::Mismatch("Intent value/digest/schema"));
        }
        let contract = &read.projection.contract_digest;
        let run = &read.projection.harness_run_id;
        if !valid_id(&intent.intent_id, "harness-tool-step-intent:", 512)
            || intent.harness_run_id != *run
            || intent.assignment_id != index.assignment_id
            || intent.assignment_generation != 1
            || intent.assignment_digest != *contract
            || !valid_id(&intent.turn_id, "turn:", 512)
            || !valid_id(&intent.tool_call_id, "", 300)
            || !valid_id(&intent.tool_name, "", 120)
            || !valid_id(&intent.runtime_operation, "", 160)
            || !valid_id(&intent.client_request_id, "", 300)
            || !sha(&intent.tool_call_digest)
            || !sha(&intent.runtime_arguments_digest)
            || intent.created_at_ms < 0
            || intent.created_at_ms > event.recorded_at_ms
            || !matches!(
                intent.recovery_consequence.as_str(),
                "observation-only"
                    | "workspace-change-possible"
                    | "process-or-external-effect-possible"
            )
        {
            return Err(ToolHeadError::Mismatch("Intent vs Run binding/source"));
        }
        let fence_ref_raw = data
            .field("dispatchFenceObjectDigest")
            .and_then(|v| v.as_str())
            .ok_or(ToolHeadError::UnsupportedHistoricalFence)?;
        let fence_semantic = data
            .field("dispatchFenceDigest")
            .and_then(|v| v.as_str())
            .ok_or(ToolHeadError::UnsupportedHistoricalFence)?;
        let fence_value = related(index, event, "harness-dispatch-fence", fence_ref_raw)?;
        let fence: Fence = parsed(fence_value.value(), FENCE_KEYS)?;
        let canonical_fence = digest_bytes(&canonical_bytes(fence_value.value()));
        if fence.schema_version != 2 {
            return Err(ToolHeadError::UnsupportedHistoricalFence);
        }
        if fence.kind != "ordivon.harness-dispatch-fence"
            || !sha(fence_ref_raw)
            || canonical_fence != fence_ref_raw
            || canonical_fence != fence_semantic
            || !valid_id(&fence.fence_id, "harness-dispatch-fence:", 512)
            || fence.harness_run_id != *run
            || fence.binding_digest != index.binding_digest
            || fence.intent_digest != canonical_intent
            || fence.runtime_operation != intent.runtime_operation
            || fence.client_request_id != intent.client_request_id
            || fence.run_revision < 1
            || fence.issued_at_ms < 0
            || fence.issued_at_ms < intent.created_at_ms
            || fence.expires_at_ms <= fence.issued_at_ms
        {
            return Err(ToolHeadError::Mismatch("Fence vs Intent/Run/source"));
        }

        let mut expected = BTreeSet::from([
            (
                "harness-tool-step-intent".to_owned(),
                canonical_intent.clone(),
            ),
            ("harness-dispatch-fence".to_owned(), canonical_fence.clone()),
        ]);
        let standing = if prepared {
            let mut fields = PREPARED_KEYS.to_vec();
            if data.field("physicalExecutionDigest").is_some() {
                fields.push("physicalExecutionDigest");
            }
            let prepared_data: PreparedData = parsed(&data, &fields)?;
            if prepared_data
                .physical_execution_digest
                .as_ref()
                .is_some_and(|digest| intent.runtime_operation != "workspace.exec" || !sha(digest))
            {
                return Err(ToolHeadError::Mismatch("physical execution commitment"));
            }
            if prepared_data.tool_step_intent_digest != canonical_intent
                || prepared_data.tool_step_intent_object_digest != canonical_intent
                || prepared_data.dispatch_fence_digest != canonical_fence
                || prepared_data.dispatch_fence_object_digest != canonical_fence
                || prepared_data.snapshot_digest != prepared_data.snapshot_object_digest
                || !sha(&prepared_data.snapshot_digest)
                || !sha(&prepared_data.state_object_digest)
                || prepared_data.receipt_digest.is_some()
                || prepared_data.receipt_object_digest.is_some()
                || prepared_data.previous_receipt_object_digest.is_some()
                || prepared_data.observation_object_digest.is_some()
                || fence.run_revision != event.run_revision
            {
                return Err(ToolHeadError::Mismatch(
                    "prepared Tool Event/Fence metadata",
                ));
            }
            add_edge(
                &mut expected,
                "harness-run-snapshot",
                &prepared_data.snapshot_digest,
            );
            add_edge(
                &mut expected,
                "harness-run-state",
                &prepared_data.state_object_digest,
            );
            let meta = index
                .snapshots
                .get(&(
                    event.event_id.as_str(),
                    prepared_data.snapshot_digest.as_str(),
                ))
                .ok_or(ToolHeadError::Mismatch("Tool Snapshot CAS missing"))?;
            if !meta.source_contract_valid() {
                return Err(ToolHeadError::Mismatch("Tool Snapshot source field set"));
            }
            let source: SourceSnapshot = parsed(meta.fields(), SNAPSHOT_KEYS)?;
            let catalog = read
                .contract
                .field("toolCatalogDigest")
                .and_then(|v| v.as_str())
                .ok_or(ToolHeadError::Invalid("Tool Catalog Contract"))?;
            let model = read
                .contract
                .field("requestedModelId")
                .and_then(|v| v.as_str())
                .ok_or(ToolHeadError::Invalid("Provider model Contract"))?;
            if source.schema_version != 1
                || source.kind != "ordivon.harness-run-snapshot"
                || !valid_id(&source.snapshot_id, "harness-run-snapshot:", 512)
                || source.harness_run_id != *run
                || source.assignment_id != intent.assignment_id
                || source.assignment_generation != 1
                || source.assignment_digest != *contract
                || source.tool_catalog_digest != catalog
                || source.requested_model_id != model
                || source.pause_reason != "effect-dispatch-pending"
                || source.created_at_ms != event.recorded_at_ms
                || source.active_tool_step_intent_digests != vec![canonical_intent.clone()]
            {
                return Err(ToolHeadError::Mismatch(
                    "Source Snapshot lacks active Intent",
                ));
            }
            ToolHeadStanding::PreparedNeedsOwnerAdmission
        } else {
            let recorded: ReceiptData = parsed(&data, OUTCOME_KEYS)?;
            if recorded.tool_step_intent_digest != canonical_intent
                || recorded.tool_step_intent_object_digest != canonical_intent
                || recorded.dispatch_fence_digest != canonical_fence
                || recorded.dispatch_fence_object_digest != canonical_fence
                || fence.run_revision >= event.run_revision
                || !sha(&recorded.receipt_digest)
                || !sha(&recorded.receipt_object_digest)
                || recorded.receipt_digest != recorded.receipt_object_digest
            {
                return Err(ToolHeadError::Mismatch("Receipt Event/Fence binding"));
            }
            let record = related(
                index,
                event,
                "harness-tool-step-receipt",
                &recorded.receipt_object_digest,
            )?;
            let receipt: Receipt = parsed(record.value(), RECEIPT_KEYS)?;
            if digest_bytes(&canonical_bytes(record.value())) != recorded.receipt_digest
                || receipt.schema_version != 1
                || receipt.kind != "ordivon.harness-tool-step-receipt"
                || !valid_id(&receipt.receipt_id, "harness-tool-step-receipt:", 512)
                || receipt.intent_digest != canonical_intent
                || receipt.harness_run_id != *run
                || receipt.tool_call_id != intent.tool_call_id
                || receipt.created_at_ms < 0
                || receipt.created_at_ms > event.recorded_at_ms
                || receipt.previous_receipt_digest != recorded.previous_receipt_object_digest
                || !matches!(
                    receipt.status.as_str(),
                    "observed" | "rejected" | "unknown" | "cancel-requested" | "cancelled"
                )
                || receipt
                    .runtime_job_ref
                    .as_ref()
                    .is_some_and(|id| !valid_id(id, "", 512))
                || receipt
                    .observation_digest
                    .as_ref()
                    .is_some_and(|id| !sha(id))
                || receipt
                    .previous_receipt_digest
                    .as_ref()
                    .is_some_and(|id| !sha(id))
            {
                return Err(ToolHeadError::Mismatch("Receipt vs Intent/Run/source"));
            }
            if matches!(
                receipt.status.as_str(),
                "observed" | "rejected" | "unknown" | "cancelled"
            ) && receipt.observation_digest.is_none()
            {
                return Err(ToolHeadError::Mismatch(
                    "terminal receipt missing observation",
                ));
            }
            if receipt.status == "rejected" && receipt.runtime_job_ref.is_some()
                || receipt.status == "cancel-requested" && receipt.runtime_job_ref.is_none()
            {
                return Err(ToolHeadError::Mismatch("Receipt Runtime Job requirement"));
            }
            if event_kind == "harness.tool-step-unknown" && receipt.status != "unknown"
                || event_kind == "harness.tool-step-recorded"
                    && (receipt.status == "unknown" || receipt.reconciled)
                || event_kind == "harness.tool-step-reconciled"
                    && (receipt.status == "unknown" || !receipt.reconciled)
            {
                return Err(ToolHeadError::Mismatch("Event/Receipt status mismatch"));
            }
            add_edge(
                &mut expected,
                "harness-tool-step-receipt",
                &recorded.receipt_object_digest,
            );
            if let Some(ref prior_sha) = recorded.previous_receipt_object_digest {
                let prior = related(index, event, "harness-tool-step-receipt", prior_sha)?;
                let previous: Receipt = parsed(prior.value(), RECEIPT_KEYS)?;
                let unknown_owner_reconciled = previous.status == "unknown"
                    && receipt.reconciled
                    && matches!(
                        receipt.status.as_str(),
                        "observed" | "rejected" | "cancelled"
                    )
                    && previous
                        .runtime_job_ref
                        .as_ref()
                        .is_none_or(|id| receipt.runtime_job_ref.as_ref() == Some(id))
                    && previous.created_at_ms <= receipt.created_at_ms;
                if digest_bytes(&canonical_bytes(prior.value())) != *prior_sha
                    || previous.intent_digest != canonical_intent
                    || previous.harness_run_id != *run
                    || previous.tool_call_id != intent.tool_call_id
                    || matches!(
                        previous.status.as_str(),
                        "observed" | "rejected" | "cancelled"
                    )
                    || (previous.status == "unknown" && !unknown_owner_reconciled)
                    || previous.created_at_ms > receipt.created_at_ms
                {
                    return Err(ToolHeadError::Mismatch("previous Receipt binding/terminal"));
                }
                add_edge(&mut expected, "harness-tool-step-receipt", prior_sha);
            }
            // Python's complete scanner requires an actual object when
            // retained, and requires retention if the original policy allows it.
            if recorded.observation_object_digest.is_none()
                && index.allow_tool_content
                && receipt.observation_digest.is_some()
            {
                return Err(ToolHeadError::Mismatch("authorized Observation missing"));
            }
            if let Some(ref observation_sha) = recorded.observation_object_digest {
                if receipt.observation_digest.as_ref() != Some(observation_sha)
                    || !sha(observation_sha)
                    || !read
                        .tool_observation_objects
                        .contains(&(event.event_id.clone(), observation_sha.clone()))
                {
                    return Err(ToolHeadError::Mismatch("retained Observation vs Receipt"));
                }
                add_edge(&mut expected, "harness-tool-observation", observation_sha);
            }
            receipt_digest = Some(recorded.receipt_digest);
            predecessor_digest = receipt.previous_receipt_digest;
            recorded_status = Some(receipt.status.clone());
            source_owner_job_ref = receipt.runtime_job_ref.clone();
            match receipt.status.as_str() {
                "unknown" => ToolHeadStanding::UnknownRequiresOwnerReconciliation,
                "cancel-requested" => {
                    ToolHeadStanding::PendingCancellationRequiresOwnerReconciliation
                }
                _ => ToolHeadStanding::ReceiptObservedNoRedispatch,
            }
        };
        edges_match(index, event, &expected)?;
        (
            canonical_intent,
            intent,
            canonical_fence,
            standing,
            fence.run_revision,
            fence.fence_id,
        )
    };
    // Keep only useful typed facts and no CAS/Tool arguments or authority token.
    Ok(ObservedToolHead {
        event_id: event.event_id.clone(),
        run_id: read.projection.harness_run_id.clone(),
        run_revision: read.projection.revision,
        prepared_revision,
        intent_digest,
        fence_digest,
        client_request_id: intent_ref.client_request_id.clone(),
        tool_call_id: intent_ref.tool_call_id.clone(),
        consequence: intent_ref.recovery_consequence.clone(),
        runtime_operation: intent_ref.runtime_operation.clone(),
        runtime_arguments_digest: intent_ref.runtime_arguments_digest.clone(),
        fence_id,
        standing,
        receipt_digest,
        predecessor_digest,
        recorded_status,
        source_owner_job_ref,
    })
}
pub fn inspect_pg_tool_head(
    db: &mut Client,
    schema: &str,
    run: &str,
) -> Result<Option<ObservedToolHead>, ToolHeadError> {
    let read = read_run_readonly(db, schema, run)?;
    let index = ToolEvidenceIndex::new(&read)?;
    read.events
        .iter()
        .rev()
        .find(|event| {
            matches!(
                event.event_kind.as_str(),
                "harness.tool-step-prepared"
                    | "harness.tool-step-recorded"
                    | "harness.tool-step-unknown"
                    | "harness.tool-step-reconciled"
            )
        })
        .map(|event| qualify(&read, &index, event))
        .transpose()
}

/// The exact original source identity, not a Runtime Job or physical receipt.
#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct IssuedToolSource {
    intent_digest: String,
    intent_object_digest: String,
    prepared_event_id: String,
    prepared_run_revision: i64,
    tool_call_id: String,
    client_request_id: String,
    runtime_operation: String,
    runtime_arguments_digest: String,
    dispatch_fence_digest: String,
    last_recorded_status: Option<String>,
    source_owner_job_ref: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct IssuedToolCut {
    harness_run_id: String,
    contract_digest: String,
    tool_grant_digest: String,
    run_revision: i64,
    issued_intents: Vec<IssuedToolSource>,
}

/// One read-only original PG source cut. Include settled intents; no physical
/// settlement, release or future-spawn claim can be inferred from this result.
pub fn inspect_pg_issued_tool_sources(
    db: &mut Client,
    schema: &str,
    run: &str,
) -> Result<IssuedToolCut, ToolHeadError> {
    let read = read_run_readonly(db, schema, run)?;
    if crate::provider_semantics::inspect_all_providers(&read).is_none() {
        return Err(ToolHeadError::Mismatch("original Provider history"));
    }
    let tool_grant_digest = read
        .contract
        .field("toolGrantDigest")
        .and_then(|value| value.as_str())
        .ok_or(ToolHeadError::Invalid("Tool grant Contract"))?
        .to_owned();
    let issued_intents = history::issued_tool_sources(&read)?;
    Ok(IssuedToolCut {
        harness_run_id: read.projection.harness_run_id,
        contract_digest: read.projection.contract_digest,
        tool_grant_digest,
        run_revision: read.projection.revision,
        issued_intents,
    })
}
