//! Shared failure receipt semantic predicate. No raw detail output.
use super::{is_digest, ProviderRecordHead};
use crate::VerifiedProviderFailureReference;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ProviderFailureError {
    InvalidProviderFailureReceipt,
    FailureReceiptBindingMismatch,
}
pub fn validate_provider_failure_receipt(
    receipt: &VerifiedProviderFailureReference,
    record: &ProviderRecordHead,
) -> Result<(), ProviderFailureError> {
    use crate::ProviderFailureTextField as Field;
    use ProviderFailureError as Error;
    // A exposes exactly the six non-sensitive textual source fields,
    // schema identity, field cardinality and a yes/no detail text check.
    // The raw failure detail cannot escape through this consumer.
    if receipt.field_count() != Some(8)
        || !receipt.version_is_one()
        || receipt.source_text_field(Field::Kind) != Some("ordivon.harness-provider-call-failure")
        || !receipt.detail_is_source_valid(2048)
    {
        return Err(Error::InvalidProviderFailureReceipt);
    }
    let required = |field: Field, max_bytes: usize| -> Result<&str, ProviderFailureError> {
        let value = receipt
            .source_text_field(field)
            .ok_or(Error::InvalidProviderFailureReceipt)?;
        if !ordivon_harness_core::source_text::valid_trimmed(value, max_bytes) {
            return Err(Error::InvalidProviderFailureReceipt);
        }
        Ok(value)
    };
    let call_id = required(Field::ProviderCallId, 512)?;
    if !call_id.starts_with("provider-call:") {
        return Err(Error::InvalidProviderFailureReceipt);
    }
    let request = required(Field::RequestDigest, 512)?;
    let provider_request = required(Field::ProviderRequestDigest, 512)?;
    let failure_code = required(Field::FailureCode, 512)?;
    let dispatch_safety = required(Field::DispatchSafety, 512)?;

    if !is_digest(request)
        || !is_digest(provider_request)
        || !matches!(
            failure_code,
            "provider_failed"
                | "provider_timeout"
                | "provider_transport_failed"
                | "provider_rejected"
                | "provider_unavailable"
        )
        || !matches!(
            dispatch_safety,
            "pre_dispatch_safe" | "provider_rejected" | "dispatch_ambiguous"
        )
    {
        return Err(Error::InvalidProviderFailureReceipt);
    }
    // The canonical digest is A-authenticated. B verifies source-level
    // receipt identity AND exact Request/ProviderRequest binding, beyond
    // CAS kind/edge presence. UNKNOWN remains UNKNOWN, never a retry token.
    if record.failure_digest.as_deref() != Some(receipt.digest())
        || call_id != record.provider_call_id
        || request != record.request_digest
        || provider_request != record.provider_request_digest
    {
        return Err(Error::FailureReceiptBindingMismatch);
    }
    Ok(())
}
