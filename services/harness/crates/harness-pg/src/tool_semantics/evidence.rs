//! Borrowed Event-keyed verified evidence index. No repeated whole-cut scan or CAS copies.
use super::ToolHeadError;
use crate::{Readback, RunEvent, VerifiedToolReference};
use std::collections::{BTreeMap, BTreeSet};

pub(super) struct ToolEvidenceIndex<'a> {
    metadata: BTreeMap<(&'a str, &'a str, &'a str), &'a VerifiedToolReference>,
    edges: BTreeMap<&'a str, BTreeSet<(&'a str, &'a str)>>,
    pub(super) binding_digest: String,
    pub(super) assignment_id: String,
    pub(super) allow_tool_content: bool,
    pub(super) snapshots: BTreeMap<(&'a str, &'a str), &'a crate::VerifiedToolSnapshotMetadata>,
}

impl<'a> ToolEvidenceIndex<'a> {
    pub(super) fn new(state: &'a Readback) -> Result<Self, ToolHeadError> {
        let mut metadata = BTreeMap::new();
        for r in &state.tool_metadata_references {
            if metadata
                .insert((r.event_id(), r.kind(), r.digest()), r)
                .is_some()
            {
                return Err(ToolHeadError::Mismatch("ambiguous typed CAS edge"));
            }
        }
        let mut edges: BTreeMap<_, BTreeSet<_>> = BTreeMap::new();
        for r in &state.verified_reference_links {
            edges
                .entry(r.event_id())
                .or_default()
                .insert((r.kind(), r.digest()));
        }
        let mut snapshots = BTreeMap::new();
        for s in &state.tool_snapshot_metadata {
            if snapshots.insert((s.event_id(), s.digest()), s).is_some() {
                return Err(ToolHeadError::Mismatch("ambiguous Snapshot CAS edge"));
            }
        }
        let contract = &state.projection.contract_digest;
        let binding_digest =
            crate::original_run_binding_digest(&state.projection.harness_run_id, contract)?;
        let assignment_id = crate::run_binding::original_assignment_id(contract)?;
        let allow_tool_content = state
            .contract
            .field("privacy")
            .and_then(|v| v.field("allowToolContent"))
            .and_then(|v| v.as_bool())
            .ok_or(ToolHeadError::Invalid("original Tool privacy policy"))?;
        Ok(Self {
            binding_digest,
            assignment_id,
            allow_tool_content,
            metadata,
            edges,
            snapshots,
        })
    }
}
pub(super) fn related<'a>(
    index: &ToolEvidenceIndex<'a>,
    event: &RunEvent,
    kind: &str,
    digest: &str,
) -> Result<&'a VerifiedToolReference, ToolHeadError> {
    index
        .metadata
        .get(&(event.event_id.as_str(), kind, digest))
        .copied()
        .ok_or(ToolHeadError::Mismatch("missing typed CAS edge"))
}
pub(super) fn edges_match(
    index: &ToolEvidenceIndex<'_>,
    event: &RunEvent,
    expected: &BTreeSet<(String, String)>,
) -> Result<(), ToolHeadError> {
    let expected = expected
        .iter()
        .map(|(kind, digest)| (kind.as_str(), digest.as_str()));
    if !index
        .edges
        .get(event.event_id.as_str())
        .is_some_and(|actual| actual.iter().copied().eq(expected))
    {
        return Err(ToolHeadError::Mismatch("whole Tool CAS edge set"));
    }
    Ok(())
}
