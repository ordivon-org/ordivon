//! Original Python HarnessRunStoreBinding.for_contract representation.
//! Pure content identity, not a Run lease or dispatch authority.
use crate::{corrupted, ReadError};
use ordivon_harness_core::{canonical_bytes, digest_bytes, CanonicalDocument};

pub(crate) fn original_assignment_id(contract: &str) -> Result<String, ReadError> {
    let hex = contract
        .strip_prefix("sha256:")
        .filter(|hex| {
            hex.len() == 64
                && hex
                    .bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        })
        .ok_or_else(|| corrupted("original Run binding Contract digest"))?;
    Ok(format!("assignment:external:{}", &hex[..24]))
}

/// Derive only the source-defined binding digest from the original Run and
/// verified Contract digest. Consumers must separately verify the source cut.
pub fn original_run_binding_digest(run: &str, contract: &str) -> Result<String, ReadError> {
    let assignment_id = original_assignment_id(contract)?;
    let representation = CanonicalDocument::object(vec![
        (
            "schemaVersion".into(),
            CanonicalDocument::integer_from_decimal("1")
                .map_err(|_| corrupted("binding version"))?,
        ),
        (
            "kind".into(),
            CanonicalDocument::string("ordivon.harness-run-store-binding"),
        ),
        ("harnessRunId".into(), CanonicalDocument::string(run)),
        (
            "assignmentId".into(),
            CanonicalDocument::string(assignment_id),
        ),
        (
            "assignmentGeneration".into(),
            CanonicalDocument::integer_from_decimal("1")
                .map_err(|_| corrupted("binding assignment generation"))?,
        ),
        (
            "assignmentDigest".into(),
            CanonicalDocument::string(contract),
        ),
    ])
    .map_err(|_| corrupted("binding schema"))?;
    Ok(digest_bytes(&canonical_bytes(&representation)))
}
