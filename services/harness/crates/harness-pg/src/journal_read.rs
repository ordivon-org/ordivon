//! Original PG Journal/CAS read capability. A single qualified source cut
//! feeds the read-only observer and locked terminal admission. No writes.
use super::{
    contract_semantics, corrupted, decode_cas, read_event, run_projection, valid_schema,
    validate_chain, ReadError, Readback, RunEvent, RunProjection, VerifiedProviderFailureReference,
    VerifiedProviderReference, VerifiedReferenceLink, VerifiedToolReference,
    VerifiedToolSnapshotMetadata, CONTRACT_KIND,
};
use ordivon_harness_core::CanonicalDocument;
use postgres::{Client, IsolationLevel, Transaction};
use std::collections::{BTreeMap, BTreeSet};

/// Observe a complete Harness Run from one database snapshot. This never
/// calls any write API; the read-only transaction also fails closed on writes.
pub fn read_run_readonly(
    connection: &mut Client,
    schema: &str,
    run_id: &str,
) -> Result<Readback, ReadError> {
    let mut tx = projection_transaction(connection, schema)?;
    let projection = query_projection(&mut tx, run_id)?;
    let readback = read_original_cut(&mut tx, projection, CutMode::Committed)?;
    tx.commit()?;
    Ok(readback)
}

/// Observe only the existing Run projection, not Journal or physical effects.
pub fn read_run_projection_readonly(
    connection: &mut Client,
    schema: &str,
    run_id: &str,
) -> Result<RunProjection, ReadError> {
    let mut tx = projection_transaction(connection, schema)?;
    let projection = query_projection(&mut tx, run_id)?;
    tx.commit()?;
    Ok(projection)
}

fn projection_transaction<'a>(
    connection: &'a mut Client,
    schema: &str,
) -> Result<Transaction<'a>, ReadError> {
    if !valid_schema(schema) {
        return Err(ReadError::InvalidSchema);
    }
    let mut tx = connection
        .build_transaction()
        .isolation_level(IsolationLevel::RepeatableRead)
        .read_only(true)
        .start()?;
    tx.batch_execute(&format!("SET LOCAL search_path TO {schema}"))?;
    let version: Option<String> = tx
        .query_opt(
            "SELECT value FROM schema_info WHERE key='schema_version'",
            &[],
        )?
        .map(|r| r.get(0));
    if version.as_deref() != Some("1") {
        return Err(corrupted("PG Harness schema_version is not v1"));
    }
    Ok(tx)
}

fn query_projection(tx: &mut Transaction<'_>, run_id: &str) -> Result<RunProjection, ReadError> {
    match tx.query_opt("SELECT * FROM runs WHERE harness_run_id=$1", &[&run_id])? {
        Some(row) => run_projection(&row),
        None => Err(ReadError::MissingRun(run_id.to_owned())),
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum CutMode {
    Committed,
    ProspectiveTerminal,
}

/// Caller must hold a REPEATABLE READ snapshot or the original Run row lock
/// (all normal Journal writers serialize on that row). No commit, schema
/// changes or effect dispatch. Reuses exactly the readback validation path.
pub(crate) fn read_original_cut(
    tx: &mut Transaction<'_>,
    projection: RunProjection,
    mode: CutMode,
) -> Result<Readback, ReadError> {
    let run_id = projection.harness_run_id.clone();
    let contract = match tx.query_opt(
        "SELECT kind,byte_length,content FROM objects WHERE digest=$1",
        &[&projection.contract_object_digest],
    )? {
        Some(row) => decode_cas(
            &projection.contract_object_digest,
            CONTRACT_KIND,
            &row.get::<_, String>("kind"),
            row.get::<_, i64>("byte_length"),
            &row.get::<_, Vec<u8>>("content"),
        )?,
        None => return Err(corrupted("Run Contract object missing")),
    };
    let rows = tx.query(
        "SELECT e.sequence,e.event_id,e.run_revision,e.event_kind,e.payload_digest, \
         e.caused_by_event_id,e.recorded_at_ms, \
         o.kind AS object_kind,o.byte_length AS object_byte_length, \
         o.content AS object_content \
         FROM run_events e LEFT JOIN objects o ON o.digest=e.payload_digest \
         WHERE e.harness_run_id=$1 ORDER BY e.sequence",
        &[&run_id],
    )?;
    let events: Vec<RunEvent> = rows.iter().map(read_event).collect::<Result<_, _>>()?;
    drop(rows);
    let legacy_boolean = validate_chain(&projection, &contract, &events)?;
    // The original Store checks referenced objects during write, and each
    // event's payload reference is a persisted edge. Qualify the relationship
    // without interpreting any effect/Provider-specific referenced content.
    // Independent foreign keys on Run and Event allow an inconsistent
    // edge. Check inbound foreign ownership using the Event-indexed path,
    // in the same snapshot, before decoding any foreign CAS content.
    if tx
        .query_opt(
            "SELECT 1 FROM run_events e JOIN run_object_refs r ON r.event_id=e.event_id \
         WHERE e.harness_run_id=$1 AND r.harness_run_id<>e.harness_run_id LIMIT 1",
            &[&run_id],
        )?
        .is_some()
    {
        return Err(corrupted("Event reference belongs to another Run"));
    }
    // One body per immutable digest, all original edge identities retained.
    // Group only lightweight refs before joining CAS: no content group/sort.
    // A state/request shared by N events is transferred and decoded once.
    let objects = tx.query(
        "SELECT r.digest,r.event_ids,r.roles,o.kind AS object_kind, \
         o.byte_length AS object_byte_length,o.content AS object_content \
         FROM (SELECT digest,array_agg(event_id ORDER BY event_id,role) AS event_ids, \
               array_agg(role ORDER BY event_id,role) AS roles \
               FROM run_object_refs WHERE harness_run_id=$1 GROUP BY digest) r \
         LEFT JOIN objects o ON o.digest=r.digest ORDER BY r.digest",
        &[&run_id],
    )?;
    let known: BTreeMap<&str, &str> = events
        .iter()
        .map(|e| (e.event_id.as_str(), e.payload_digest.as_str()))
        .collect();
    let tool_events: BTreeSet<_> = events
        .iter()
        .filter(|e| {
            matches!(
                e.event_kind.as_str(),
                "harness.tool-step-prepared"
                    | "harness.tool-step-recorded"
                    | "harness.tool-step-unknown"
                    | "harness.tool-step-reconciled"
            )
        })
        .map(|e| e.event_id.as_str())
        .collect();
    let unknown_terminal = events.last().filter(|event| {
        event.payload.field("data").is_some_and(|data| {
            contract_semantics::unknown_stop_code(&event.event_kind, data).is_some()
        })
    });
    let mut unknown_receipt = None;
    let mut payload_edges = BTreeSet::new();
    let mut provider_record_references = Vec::new();
    let mut provider_failure_references = Vec::new();
    let mut verified_reference_links = Vec::new();
    let mut tool_metadata_references = Vec::new();
    let mut tool_snapshot_metadata = Vec::new();
    let mut tool_observation_objects = BTreeSet::new();
    let provider_events: BTreeSet<_> = events
        .iter()
        .filter(|e| e.event_kind.starts_with("harness.provider-call-"))
        .map(|e| e.event_id.as_str())
        .collect();
    let mut provider_content_witnesses = BTreeMap::new();
    for row in objects {
        let digest: String = row.get("digest");
        let event_ids: Vec<String> = row.get("event_ids");
        let roles: Vec<String> = row.get("roles");
        if event_ids.is_empty() || event_ids.len() != roles.len() {
            return Err(corrupted("CAS grouped reference coordinates differ"));
        }
        let kind: Option<String> = row.get("object_kind");
        let len: Option<i64> = row.get("object_byte_length");
        let content: Option<Vec<u8>> = row.get("object_content");
        let (Some(kind), Some(len), Some(bytes)) = (kind, len, content) else {
            return Err(corrupted("CAS reference edge target missing"));
        };
        let decoded = decode_cas(&digest, &kind, &kind, len, &bytes)?;
        drop(bytes);
        for (event_id, role) in event_ids.into_iter().zip(roles) {
            let expected = known
                .get(event_id.as_str())
                .ok_or_else(|| corrupted("CAS edge references another Run or unknown Event"))?;
            if role == "payload" {
                if *expected != digest || !payload_edges.insert(event_id.clone()) {
                    return Err(corrupted("event CAS payload edge differs"));
                }
            } else if role != "reference" || *expected == digest {
                return Err(corrupted("invalid CAS reference edge role/digest"));
            }
            if role == "reference" {
                verified_reference_links.push(VerifiedReferenceLink {
                    event_id: event_id.clone(),
                    digest: digest.clone(),
                    kind: kind.clone(),
                    byte_length: len,
                });
                if kind == "independent-harness-run-receipt"
                    && unknown_terminal.is_some_and(|event| {
                        event.event_id == event_id
                            && event
                                .payload
                                .field("data")
                                .and_then(|data| data.field("runReceiptObjectDigest"))
                                .and_then(|value| value.as_str())
                                == Some(digest.as_str())
                    })
                {
                    unknown_receipt = Some(decoded.clone());
                } else if provider_events.contains(event_id.as_str())
                    && matches!(
                        kind.as_str(),
                        "harness-run-state" | "agent-turn-request" | "agent-turn-result"
                    )
                {
                    // Each immutable source object is interpreted once
                    // per Run cut; the event qualifier separately checks
                    // the exact same-Event authenticated edge set.
                    provider_content_witnesses
                        .entry(digest.clone())
                        .or_insert_with(|| {
                            super::provider_semantics::witness(&kind, &decoded, &run_id)
                        });
                } else if kind == "harness-provider-call-record" {
                    provider_record_references.push(VerifiedProviderReference {
                        event_id,
                        digest: digest.clone(),
                        value: decoded.clone(),
                    });
                } else if tool_events.contains(event_id.as_str())
                    && kind == "harness-tool-observation"
                {
                    // Retain only a shape witness, never private content.
                    if decoded.object_len().is_some() {
                        tool_observation_objects.insert((event_id, digest.clone()));
                    }
                } else if tool_events.contains(event_id.as_str()) && kind == "harness-run-snapshot"
                {
                    // CAS integrity does not establish the full official
                    // HarnessRunSnapshot v1 protocol. Verify SOURCE
                    // semantics before discarding private Snapshot fields.
                    // Semantic source rejection affects the typed Tool
                    // consumer, NOT the fact that the generic CAS/Journal
                    // exists. Preserve two independent truth boundaries.
                    let source_contract_valid =
                        contract_semantics::validate_run_snapshot(&decoded).is_ok();
                    // The full Snapshot may include arbitrary JSON budget
                    // metadata. Return only these source identity fields.
                    const FIELDS: &[&str] = &[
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
                    let fields = CanonicalDocument::object(
                        FIELDS
                            .iter()
                            .map(|key| {
                                (
                                    (*key).to_owned(),
                                    decoded.get(key).unwrap_or_else(CanonicalDocument::null),
                                )
                            })
                            .collect(),
                    )
                    .map_err(|_| corrupted("invalid Snapshot projection"))?;
                    // The Source HarnessRunSnapshot.from_dict rejects
                    // missing/extra keys. Keep that structural witness
                    // without returning private discarded field values.
                    tool_snapshot_metadata.push(VerifiedToolSnapshotMetadata {
                        event_id,
                        digest: digest.clone(),
                        fields,
                        source_contract_valid,
                    });
                } else if tool_events.contains(event_id.as_str())
                    && matches!(
                        kind.as_str(),
                        "harness-tool-step-intent"
                            | "harness-dispatch-fence"
                            | "harness-tool-step-receipt"
                    )
                {
                    tool_metadata_references.push(VerifiedToolReference {
                        event_id,
                        digest: digest.clone(),
                        kind: kind.clone(),
                        value: decoded.clone(),
                    });
                } else if kind == "harness-provider-call-failure" {
                    provider_failure_references.push(VerifiedProviderFailureReference {
                        event_id,
                        digest: digest.clone(),

                        value: decoded.clone(),
                    });
                }
            }
        }
    }
    // Preserve the historical stable public ordering despite digest-first IO.
    provider_record_references
        .sort_by(|a, b| (&a.event_id, &a.digest).cmp(&(&b.event_id, &b.digest)));
    provider_failure_references
        .sort_by(|a, b| (&a.event_id, &a.digest).cmp(&(&b.event_id, &b.digest)));
    verified_reference_links
        .sort_by(|a, b| (&a.event_id, &a.digest).cmp(&(&b.event_id, &b.digest)));
    tool_metadata_references
        .sort_by(|a, b| (&a.event_id, &a.digest).cmp(&(&b.event_id, &b.digest)));
    tool_snapshot_metadata.sort_by(|a, b| (&a.event_id, &a.digest).cmp(&(&b.event_id, &b.digest)));
    if payload_edges.len() != events.len() {
        return Err(corrupted("Run Event lacks CAS payload reference edge"));
    }
    if legacy_boolean {
        return Err(ReadError::UnsupportedLegacyRepresentation(
            projection.contract_object_digest,
        ));
    }
    // Index only verified same-Event reference edges (not payload edges).
    // Do not infer required references from a global CAS hit or another Event.
    let mut typed_edges: BTreeMap<&str, BTreeMap<&str, &str>> = BTreeMap::new();
    for link in &verified_reference_links {
        typed_edges
            .entry(&link.event_id)
            .or_default()
            .insert(&link.digest, &link.kind);
    }
    // Original Run creation is exactly one payload plus one original
    // Contract reference. A globally present Contract is not an Event edge.
    let creation_refs = typed_edges.get(events[0].event_id.as_str());
    if !creation_refs.is_some_and(|refs| {
        refs.len() == 1
            && refs.get(projection.contract_object_digest.as_str()) == Some(&CONTRACT_KIND)
    }) {
        return Err(corrupted("Run creation Contract reference differs"));
    }
    if mode == CutMode::ProspectiveTerminal {
        for event in &events {
            let data = event
                .payload
                .field("data")
                .ok_or_else(|| corrupted("event data missing"))?;
            if let Some(field) = contract_semantics::invalid_typed_effect_reference(
                &event.event_kind,
                data,
                |digest, kind| {
                    typed_edges
                        .get(event.event_id.as_str())
                        .and_then(|refs| refs.get(digest))
                        .is_some_and(|actual| *actual == kind)
                },
            ) {
                return Err(corrupted(format!(
                    "missing or mismatched typed effect reference: {field}"
                )));
            }
        }
    }
    if let Some(event) = unknown_terminal {
        contract_semantics::validate_unknown_stop_receipt(
            &projection,
            event
                .payload
                .field("data")
                .ok_or_else(|| corrupted("UNKNOWN stop data missing"))?,
            unknown_receipt.as_ref(),
        )
        .map_err(|error| match mode {
            CutMode::Committed => error,
            CutMode::ProspectiveTerminal => ReadError::UnqualifiedProspectiveTerminal,
        })?;
    }
    let mut read = Readback {
        terminal_standing: super::terminal_policy::standing(&projection.status, &events),
        pending_tool_intents: Vec::new(),
        pending_provider_calls: Vec::new(),
        provider_content_witnesses,
        tool_observation_objects,
        projection,
        contract,
        events,
        provider_record_references,
        provider_failure_references,
        verified_reference_links,
        tool_metadata_references,
        tool_snapshot_metadata,
    };
    (
        read.terminal_standing,
        read.pending_tool_intents,
        read.pending_provider_calls,
    ) = super::terminal_policy::qualify_standing(&read);
    Ok(read)
}
