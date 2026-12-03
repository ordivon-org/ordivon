//! Original typed UNKNOWN Run receipt qualification; no physical release.
use super::{
    compare_unsigned, digest, exact_object, invalid, nonnegative_int, required, string, trimmed,
};
use crate::{ReadError, RunProjection};
use ordivon_harness_core::{CanonicalDocument, CanonicalRef};
use std::{cmp::Ordering, collections::BTreeSet};

/// UNKNOWN terminal is quarantine evidence, not proof of external release.
/// Match the original Python Store's three explicit stop codes.
pub(crate) fn unknown_stop_code<'a>(event_kind: &str, data: CanonicalRef<'a>) -> Option<&'a str> {
    if event_kind != "harness.run-stopped" {
        return None;
    }
    data.field("stopCode")
        .and_then(|v| v.as_str())
        .filter(|code| {
            matches!(
                *code,
                "provider_state_unknown" | "runtime_unknown" | "cancel_unknown"
            )
        })
}

/// Python IndependentHarnessRunReceipt.from_dict + the original UNKNOWN
/// Store guard. The caller supplies ONLY an already CAS-verified receipt from
/// the exact Event reference edge of the expected kind. No raw content export.
pub(crate) fn validate_unknown_stop_receipt(
    current: &RunProjection,
    data: CanonicalRef<'_>,
    receipt: Option<&CanonicalDocument>,
) -> Result<(), ReadError> {
    let receipt =
        receipt.ok_or_else(|| invalid("UNKNOWN stop lacks original typed Run Receipt"))?;
    let object_digest = string(
        required(data, "runReceiptObjectDigest")?,
        "UNKNOWN receipt object",
    )?;
    let receipt_digest = string(
        required(data, "runReceiptDigest")?,
        "UNKNOWN receipt digest",
    )?;
    if object_digest != receipt_digest
        || ordivon_harness_core::digest_bytes(&receipt.as_borrowed().canonical_bytes())
            != receipt_digest
    {
        return Err(invalid("UNKNOWN receipt digest binding"));
    }
    let v = receipt.as_borrowed();
    exact_object(
        v,
        &[
            "schemaVersion",
            "kind",
            "harnessRunId",
            "callerId",
            "callerRunRef",
            "contractDigest",
            "harnessImplementationId",
            "systemManifestDigest",
            "startedAtMs",
            "finishedAtMs",
            "stopReason",
            "terminationCode",
            "traceDigest",
            "contextDigests",
            "toolCatalogDigest",
            "toolGrantDigest",
            "runtimeJobRefs",
            "artifactRefs",
            "usage",
            "conclusionDigest",
        ],
        "Independent Run Receipt complete v1 fields",
    )?;
    if required(v, "schemaVersion")?.integer_text() != Some("1")
        || string(required(v, "kind")?, "Receipt kind")?
            != "ordivon.independent-harness-run-receipt"
    {
        return Err(invalid("Independent Run Receipt version/kind"));
    }
    for (field, prefix) in [("harnessRunId", "harness-run:"), ("callerId", "caller:")] {
        if !trimmed(required(v, field)?, 500, field)?.starts_with(prefix) {
            return Err(invalid(field));
        }
    }
    trimmed(required(v, "callerRunRef")?, 1024, "callerRunRef")?;
    trimmed(
        required(v, "harnessImplementationId")?,
        300,
        "harnessImplementationId",
    )?;
    trimmed(required(v, "terminationCode")?, 300, "terminationCode")?;
    for key in [
        "contractDigest",
        "systemManifestDigest",
        "traceDigest",
        "toolCatalogDigest",
        "toolGrantDigest",
    ] {
        digest(required(v, key)?, key)?;
    }
    let started = nonnegative_int(required(v, "startedAtMs")?, "Receipt start")?;
    let finished = nonnegative_int(required(v, "finishedAtMs")?, "Receipt finish")?;
    if compare_unsigned(finished, started) == Ordering::Less {
        return Err(invalid("Receipt finish precedes start"));
    }
    if string(required(v, "harnessRunId")?, "Receipt Run ID")? != current.harness_run_id
        || string(required(v, "contractDigest")?, "Receipt Contract SHA")?
            != current.contract_digest
        || string(required(v, "stopReason")?, "Receipt stop reason")? != "unknown"
        || v.field("terminationCode").and_then(|v| v.as_str())
            != unknown_stop_code("harness.run-stopped", data)
    {
        return Err(invalid(
            "UNKNOWN receipt original Run/Contract/stop binding",
        ));
    }
    for (field, is_digest) in [("contextDigests", true), ("runtimeJobRefs", false)] {
        let list = required(v, field)?;
        let count = list.array_len().ok_or_else(|| invalid(field))?;
        if is_digest && count == 0 {
            return Err(invalid(field));
        }
        let mut seen = BTreeSet::new();
        for index in 0..count {
            let entry = list.index(index).ok_or_else(|| invalid(field))?;
            let value = if is_digest {
                digest(entry, field)?;
                string(entry, field)?
            } else {
                trimmed(entry, 1024, field)?
            };
            if !seen.insert(value) {
                return Err(invalid("duplicate Receipt reference"));
            }
        }
    }
    let artifacts = required(v, "artifactRefs")?;
    let mut seen = BTreeSet::new();
    for index in 0..artifacts
        .array_len()
        .ok_or_else(|| invalid("Receipt artifacts"))?
    {
        let artifact = artifacts
            .index(index)
            .ok_or_else(|| invalid("Receipt artifact"))?;
        exact_object(
            artifact,
            &["ref", "kind", "digest"],
            "Receipt artifact fields",
        )?;
        let name = trimmed(required(artifact, "ref")?, usize::MAX, "Artifact ref")?;
        trimmed(required(artifact, "kind")?, usize::MAX, "Artifact kind")?;
        // Preserve Python HarnessArtifactReference's historical rule:
        // prefix + 71 Unicode characters, NOT a stronger lowercase-hex rule.
        let sha = trimmed(required(artifact, "digest")?, usize::MAX, "Artifact digest")?;
        if !sha.starts_with("sha256:") || sha.chars().count() != 71 || !seen.insert(name) {
            return Err(invalid("Receipt artifact digest/identity"));
        }
    }
    if required(v, "usage")?.object_len().is_none() {
        return Err(invalid("Receipt usage must be object"));
    }
    let conclusion = required(v, "conclusionDigest")?;
    if !conclusion.is_null() {
        digest(conclusion, "Receipt conclusion digest")?;
    }
    Ok(())
}
