//! Event-local typed reference obligations; content interpretation is separate.

/// Shared original Python typed-reference obligation, used by new admission
/// and historical readback. A reference must belong to this exact Event.
/// This only checks typed edge presence, not content semantics or authority.
pub(crate) fn invalid_typed_effect_reference(
    event_kind: &str,
    data: ordivon_harness_core::CanonicalRef<'_>,
    has_reference: impl Fn(&str, &str) -> bool,
) -> Option<&'static str> {
    type FieldKinds = &'static [(&'static str, &'static str)];
    let (required, optional): (FieldKinds, FieldKinds) = match event_kind {
        "harness.provider-call-claimed"
        | "harness.provider-call-superseded"
        | "harness.provider-call-dispatching"
        | "harness.provider-call-completed"
        | "harness.provider-call-failed"
        | "harness.provider-call-unknown" => (
            &[
                (
                    "providerCallRecordObjectDigest",
                    "harness-provider-call-record",
                ),
                ("stateObjectDigest", "harness-run-state"),
            ],
            &[
                ("requestObjectDigest", "agent-turn-request"),
                ("resultObjectDigest", "agent-turn-result"),
                ("failureObjectDigest", "harness-provider-call-failure"),
            ],
        ),
        "harness.tool-step-prepared" => (
            &[
                ("toolStepIntentObjectDigest", "harness-tool-step-intent"),
                ("snapshotObjectDigest", "harness-run-snapshot"),
                ("stateObjectDigest", "harness-run-state"),
            ],
            &[("dispatchFenceObjectDigest", "harness-dispatch-fence")],
        ),
        "harness.tool-step-recorded"
        | "harness.tool-step-unknown"
        | "harness.tool-step-reconciled" => (
            &[
                ("toolStepIntentObjectDigest", "harness-tool-step-intent"),
                ("receiptObjectDigest", "harness-tool-step-receipt"),
            ],
            &[
                ("dispatchFenceObjectDigest", "harness-dispatch-fence"),
                ("previousReceiptObjectDigest", "harness-tool-step-receipt"),
                ("observationObjectDigest", "harness-tool-observation"),
            ],
        ),
        _ => return None,
    };
    for (field, kind) in required.iter().chain(
        optional
            .iter()
            .filter(|(field, _)| data.field(field).is_some_and(|v| !v.is_null())),
    ) {
        let digest = data.field(field).and_then(|v| v.as_str());
        if !digest.is_some_and(|digest| has_reference(digest, kind)) {
            return Some(field);
        }
    }
    None
}
