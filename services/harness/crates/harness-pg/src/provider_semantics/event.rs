//! One original Provider Event qualification and borrowed source index.
//! Only same-event authenticated edges may supply a typed content witness.
use super::{
    inspect_record, validate_provider_failure_receipt, ContentWitness, ProviderRecordHead,
    ProviderStatus,
};
use crate::{
    original_run_binding_digest, Readback, RunEvent, VerifiedProviderFailureReference,
    VerifiedProviderReference,
};
use ordivon_harness_core::CanonicalRef;
use std::collections::{BTreeMap, BTreeSet};

pub fn event_status(kind: &str) -> Option<ProviderStatus> {
    Some(match kind {
        "harness.provider-call-claimed" | "harness.provider-call-superseded" => {
            ProviderStatus::Claimed
        }
        "harness.provider-call-dispatching" => ProviderStatus::Dispatching,
        "harness.provider-call-completed" => ProviderStatus::Completed,
        "harness.provider-call-failed" => ProviderStatus::Failed,
        "harness.provider-call-unknown" => ProviderStatus::Unknown,
        _ => return None,
    })
}
pub(super) struct Index<'a> {
    records: BTreeMap<(&'a str, &'a str), &'a VerifiedProviderReference>,
    failures: BTreeMap<(&'a str, &'a str), &'a VerifiedProviderFailureReference>,
    edges: BTreeMap<&'a str, BTreeSet<(&'a str, &'a str)>>,
    binding: String,
}
impl<'a> Index<'a> {
    pub(super) fn new(read: &'a Readback) -> Option<Self> {
        let mut records = BTreeMap::new();
        for r in &read.provider_record_references {
            if records.insert((r.event_id(), r.digest()), r).is_some() {
                return None;
            }
        }
        let mut failures = BTreeMap::new();
        for r in &read.provider_failure_references {
            if failures.insert((r.event_id(), r.digest()), r).is_some() {
                return None;
            }
        }
        let mut edges: BTreeMap<_, BTreeSet<_>> = BTreeMap::new();
        for r in &read.verified_reference_links {
            edges
                .entry(r.event_id())
                .or_default()
                .insert((r.kind(), r.digest()));
        }
        Some(Self {
            records,
            failures,
            edges,
            binding: original_run_binding_digest(
                &read.projection.harness_run_id,
                &read.projection.contract_digest,
            )
            .ok()?,
        })
    }
    pub(super) fn record(&self, event: &RunEvent) -> Option<CanonicalRef<'a>> {
        let digest = text(
            event.payload.field("data")?,
            "providerCallRecordObjectDigest",
        )?;
        Some(
            self.records
                .get(&(event.event_id.as_str(), digest))?
                .value()
                .as_borrowed(),
        )
    }
    pub(super) fn failure_safety(&self, event: &RunEvent) -> Option<&'a str> {
        let digest = text(event.payload.field("data")?, "failureObjectDigest")?;
        self.failures
            .get(&(event.event_id.as_str(), digest))?
            .source_text_field(crate::ProviderFailureTextField::DispatchSafety)
    }
}
fn text<'a>(v: CanonicalRef<'a>, k: &str) -> Option<&'a str> {
    v.field(k)?.as_str()
}
/// A qualified event is not a complete history settlement, a physical
/// dispatch permit or a live claim. Errors intentionally contain no content.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProviderEventError {
    MissingOrAmbiguousReference,
    InvalidRecord,
    UnsupportedHistoricalV3,
    EventMismatch(&'static str),
    ContentQualificationRequired,
    Failure(super::ProviderFailureError),
}

pub(super) fn qualify(
    read: &Readback,
    index: &Index<'_>,
    event: &RunEvent,
    current_v4_only: bool,
) -> Result<ProviderRecordHead, ProviderEventError> {
    use ProviderEventError as Error;
    let missing = Error::MissingOrAmbiguousReference;
    let mismatch = Error::EventMismatch("Provider Event vs original record or typed edge set");
    let content_error = Error::ContentQualificationRequired;
    let id = event.event_id.as_str();
    let data = event.payload.field("data").ok_or(mismatch)?;
    let record_digest = text(data, "providerCallRecordObjectDigest").ok_or(mismatch)?;
    let value = index
        .records
        .get(&(id, record_digest))
        .ok_or(missing)?
        .value();
    let record = value.as_borrowed();
    if current_v4_only && record.field("schemaVersion").and_then(|v| v.integer_text()) == Some("3")
    {
        return Err(Error::UnsupportedHistoricalV3);
    }
    let parsed = inspect_record(value).map_err(|_| Error::InvalidRecord)?;
    if parsed.status != event_status(&event.event_kind).ok_or(mismatch)?
        || parsed.canonical_digest != record_digest
        || text(data, "providerCallRecordDigest") != Some(record_digest)
        || text(record, "harnessRunId") != Some(read.projection.harness_run_id.as_str())
        || text(record, "bindingDigest") != Some(index.binding.as_str())
        || text(record, "adapterId") != read.contract.field("adapterId").and_then(|v| v.as_str())
        || text(record, "requestedModelId")
            != read
                .contract
                .field("requestedModelId")
                .and_then(|v| v.as_str())
        || record.field("recordedAtMs").and_then(|v| v.integer_text())
            != Some(event.recorded_at_ms.to_string().as_str())
    {
        return Err(mismatch);
    }
    let mut expected = BTreeSet::from([("harness-provider-call-record", record_digest)]);
    for (field, kind) in [
        ("stateObjectDigest", "harness-run-state"),
        ("requestObjectDigest", "agent-turn-request"),
        ("resultObjectDigest", "agent-turn-result"),
        ("failureObjectDigest", "harness-provider-call-failure"),
    ] {
        let v = record.field(field).ok_or(Error::InvalidRecord)?;
        if data.field(field).ok_or(mismatch)?.canonical_bytes() != v.canonical_bytes() {
            return Err(mismatch);
        }
        if v.is_null() {
            continue;
        }
        let digest = v.as_str().ok_or(mismatch)?;
        expected.insert((kind, digest));
        if kind == "harness-provider-call-failure" {
            let failure = index.failures.get(&(id, digest)).ok_or(missing)?;
            validate_provider_failure_receipt(failure, &parsed).map_err(Error::Failure)?;
            use crate::ProviderFailureTextField as F;
            if (failure
                .source_text_field(F::DispatchSafety)
                .ok_or(mismatch)?
                == "dispatch_ambiguous")
                != (parsed.status == ProviderStatus::Unknown)
            {
                return Err(mismatch);
            }
        } else {
            match (
                kind,
                read.provider_content_witnesses
                    .get(digest)
                    .and_then(Option::as_ref)
                    .ok_or(content_error)?,
            ) {
                ("harness-run-state", ContentWitness::State(_)) => (),
                ("agent-turn-result", ContentWitness::Result(semantic_digest))
                    if parsed.result_digest.as_deref() == Some(semantic_digest.as_str()) => {}
                ("agent-turn-request", ContentWitness::Request(req))
                    if req.run == read.projection.harness_run_id
                        && req.turn == parsed.turn_id
                        && req.sequence == parsed.turn_sequence.as_str()
                        && req.dispatch_digest == parsed.request_digest => {}
                _ => return Err(content_error),
            }
        }
    }
    if index.edges.get(id) != Some(&expected) {
        return Err(mismatch);
    }
    Ok(parsed)
}

/// Current V4 continuation observation on an already verified source cut.
/// The all-history terminal fold also uses the same event qualifier but
/// supports historical V3. This interface carries no effect authority.
pub fn inspect_current_provider_event_v4(
    read: &Readback,
    event_id: &str,
) -> Result<ProviderRecordHead, ProviderEventError> {
    let index = Index::new(read).ok_or(ProviderEventError::MissingOrAmbiguousReference)?;
    let event = read
        .events
        .iter()
        .find(|e| e.event_id == event_id)
        .ok_or(ProviderEventError::MissingOrAmbiguousReference)?;
    qualify(read, &index, event, true)
}
