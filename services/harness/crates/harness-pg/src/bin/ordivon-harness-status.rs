//! Native status-only consumer of the original Harness PostgreSQL Run projection.
//! Credentials are inherited from the operator environment, never argv or output.
use ordivon_harness_core::{canonical_bytes, loads_strict};
use ordivon_harness_pg::provider_semantics::classify_same_call_claim;
use ordivon_harness_pg::{read_run_projection_readonly, read_run_readonly, ReadError};
use postgres::{Client, NoTls};
use std::io::{self, Read};
use std::{env, process::ExitCode};

fn configured(primary: &str, alternate: &str) -> Option<String> {
    env::var(primary)
        .ok()
        .filter(|v| !v.is_empty())
        .or_else(|| env::var(alternate).ok())
}

#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct ClaimRequest {
    record: serde_json::Value,
    record_digest: String,
    holder_id: String,
    now_ms: String,
}
fn provider_claim() -> ExitCode {
    let mut input = String::new();
    if io::stdin().take(65537).read_to_string(&mut input).is_err() || input.len() > 65536 {
        return ExitCode::from(2);
    }
    let Ok(request) = serde_json::from_str::<ClaimRequest>(&input) else {
        return ExitCode::from(2);
    };
    let Ok(record) = loads_strict(&request.record.to_string()) else {
        return ExitCode::from(2);
    };
    match classify_same_call_claim(
        &record,
        &request.record_digest,
        &request.holder_id,
        &request.now_ms,
    ) {
        Ok(decision) => {
            println!(
                "{}",
                serde_json::json!({
                    "recordDigest": request.record_digest,
                    "holderId": request.holder_id,
                    "nowMs": request.now_ms,
                    "disposition": decision.as_str(),
                })
            );
            ExitCode::SUCCESS
        }
        Err(_) => ExitCode::FAILURE,
    }
}
fn main() -> ExitCode {
    let args: Vec<_> = env::args().skip(1).collect();
    if args.as_slice() == ["--provider-claim"] {
        return provider_claim();
    }
    if args.as_slice() == ["--select-tools"] {
        return select_tools();
    }
    let (run_id, mode) = match args.as_slice() {
        [run_id] => (run_id, "status"),
        [mode, run_id] if mode == "--resume-events" => (run_id, "resume"),
        [mode, run_id] if mode == "--tool-fence" => (run_id, "tool-fence"),
        [mode, run_id] if mode == "--issued-tool-sources" => (run_id, "issued-tools"),
        _ => {
            eprintln!("expected one Harness Run identity");
            return ExitCode::from(2);
        }
    };
    let Some(dsn) =
        configured("ORDIVON_HARNESS_PG_DSN", "HARNESS_PG_DSN").filter(|v| !v.trim().is_empty())
    else {
        eprintln!("HARNESS_PG_DSN required; SQLite fallback prohibited");
        return ExitCode::from(2);
    };
    let schema = configured("ORDIVON_HARNESS_PG_SCHEMA", "HARNESS_PG_SCHEMA")
        .unwrap_or_else(|| "harness".into());
    let Ok(mut connection) = Client::connect(dsn.trim(), NoTls) else {
        eprintln!("Harness PostgreSQL connection failed");
        return ExitCode::FAILURE;
    };
    if mode != "status" {
        return resume_events_readback(&mut connection, &schema, run_id, mode);
    }
    match read_run_projection_readonly(&mut connection, &schema, run_id) {
        Ok(projection) => {
            // Existing Python RunProjection wire contract. No new dependency.
            println!(
                "{}",
                serde_json::json!({
                    "harnessRunId": projection.harness_run_id,
                    "contractDigest": projection.contract_digest,
                    "contractObjectDigest": projection.contract_object_digest,
                    "callerId": projection.caller_id,
                    "callerRunRef": projection.caller_run_ref,
                    "status": projection.status,
                    "revision": projection.revision,
                    "createdAtMs": projection.created_at_ms,
                    "updatedAtMs": projection.updated_at_ms,
                    "terminalEventId": projection.terminal_event_id
                })
            );
            ExitCode::SUCCESS
        }
        Err(ReadError::MissingRun(_)) => {
            eprintln!("Harness Run does not exist");
            ExitCode::from(3)
        }
        Err(_) => {
            eprintln!("Harness PostgreSQL projection rejected");
            ExitCode::FAILURE
        }
    }
}

// This is the existing native READ ONLY verified Run cut, not a new writer.
// Only Event payloads already returned by the original Store port cross
// the temporary compatibility ABI; referenced private CAS bodies do not.
fn resume_events_readback(
    connection: &mut Client,
    schema: &str,
    run_id: &str,
    mode: &str,
) -> ExitCode {
    let mut input = String::new();
    if io::stdin()
        .take(64 * 1024 + 1)
        .read_to_string(&mut input)
        .is_err()
        || input.len() > 64 * 1024
    {
        return ExitCode::from(2);
    }
    let Ok(origin) = serde_json::from_str::<serde_json::Value>(&input) else {
        return ExitCode::from(2);
    };
    let actual = connection.query_one(
        "SELECT json_build_array(current_database(),current_user,extract(epoch from pg_postmaster_start_time())::text,coalesce(inet_server_addr()::text,''),coalesce(inet_server_port(),0))::text",
        &[],
    );
    let Ok(actual) = actual else {
        return ExitCode::FAILURE;
    };
    let actual: String = actual.get(0);
    if serde_json::from_str::<serde_json::Value>(&actual)
        .ok()
        .as_ref()
        != Some(&origin)
    {
        eprintln!("Harness PostgreSQL origin mismatch");
        return ExitCode::FAILURE;
    }
    if mode == "issued-tools" {
        use ordivon_harness_pg::tool_semantics::{inspect_pg_issued_tool_sources, ToolHeadError};
        return match inspect_pg_issued_tool_sources(connection, schema, run_id) {
            Ok(cut) => {
                println!(
                    "{}",
                    serde_json::to_string(&cut).expect("issued source serialization")
                );
                ExitCode::SUCCESS
            }
            Err(ToolHeadError::Run(ReadError::MissingRun(_))) => ExitCode::from(3),
            Err(ToolHeadError::DuplicateClientRequestId) => ExitCode::from(4),
            Err(_) => {
                eprintln!("native issued Tool sources rejected");
                ExitCode::FAILURE
            }
        };
    }
    if mode == "tool-fence" {
        use ordivon_harness_pg::tool_semantics::{inspect_pg_tool_head, ToolHeadError};
        return match inspect_pg_tool_head(connection, schema, run_id) {
            Ok(Some(head)) => {
                println!(
                    "{}",
                    serde_json::json!({
                        "harnessRunId": head.run_id(),
                        "runRevision": head.run_revision(),
                        "preparedRevision": head.prepared_revision(),
                        "intentDigest": head.intent_digest(),
                        "fenceDigest": head.fence_digest(),
                        "fenceId": head.fence_id(),
                        "clientRequestId": head.client_request_id(),
                        "runtimeOperation": head.runtime_operation(),
                        "preparedCurrent": head.prepared_revision_is_current(),
                    })
                );
                ExitCode::SUCCESS
            }
            Ok(None) | Err(ToolHeadError::Run(ReadError::MissingRun(_))) => ExitCode::from(3),
            Err(_) => {
                eprintln!("native Tool fence Journal rejected");
                ExitCode::FAILURE
            }
        };
    }
    let readback = match read_run_readonly(connection, schema, run_id) {
        Ok(value) => value,
        Err(ReadError::MissingRun(_)) => return ExitCode::from(3),
        Err(_) => return ExitCode::FAILURE,
    };
    let mut events = Vec::with_capacity(readback.events.len());
    for event in readback.events {
        let Ok(payload) = String::from_utf8(canonical_bytes(&event.payload)) else {
            return ExitCode::FAILURE;
        };
        events.push(serde_json::json!({
            "sequence":event.sequence,"eventId":event.event_id,
            "runRevision":event.run_revision,"eventKind":event.event_kind,
            "payloadDigest":event.payload_digest,"payload":payload,
            "causedByEventId":event.caused_by_event_id,"recordedAtMs":event.recorded_at_ms
        }));
    }
    println!(
        "{}",
        serde_json::json!({
            "harnessRunId":readback.projection.harness_run_id,
            "revision":readback.projection.revision,
            "events":events
        })
    );
    ExitCode::SUCCESS
}

// Pure cognition operation in the existing native transport. No PG connection,
// credential, Tool definition body, or physical effect is involved.
fn select_tools() -> ExitCode {
    use ordivon_harness_core::tool_selection::{select_tool_indices, ToolSelectionError};
    use serde::Deserialize;
    use std::io::{self, Read};
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields, rename_all = "camelCase")]
    struct Request {
        admitted_names: Vec<String>,
        selected_names: Option<Vec<String>>,
    }
    let mut input = String::new();
    if io::stdin()
        .take(1024 * 1024 + 1)
        .read_to_string(&mut input)
        .is_err()
        || input.len() > 1024 * 1024
    {
        return ExitCode::from(2);
    }
    let Ok(request) = serde_json::from_str::<Request>(&input) else {
        return ExitCode::from(2);
    };
    let admitted: Vec<_> = request.admitted_names.iter().map(String::as_str).collect();
    let selected: Option<Vec<_>> = request
        .selected_names
        .as_ref()
        .map(|names| names.iter().map(String::as_str).collect());
    match select_tool_indices(&admitted, selected.as_deref()) {
        Ok(indices) => {
            println!("{}", serde_json::json!({"ok":true,"indices":indices}));
            ExitCode::SUCCESS
        }
        Err(ToolSelectionError::DuplicateSelectedNames) => {
            println!("{}", serde_json::json!({"ok":false,"error":"DUPLICATE"}));
            ExitCode::FAILURE
        }
        Err(ToolSelectionError::OutsideAdmittedSurface(missing)) => {
            println!(
                "{}",
                serde_json::json!({"ok":false,"error":"OUTSIDE_ADMITTED_SURFACE","missing":missing})
            );
            ExitCode::FAILURE
        }
    }
}
