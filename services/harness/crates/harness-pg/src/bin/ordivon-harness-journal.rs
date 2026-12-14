//! Transport for the existing atomic PG Journal Writer; no second authority.
use ordivon_harness_core::loads_strict;
use ordivon_harness_pg::{
    journal_write::{Admission, EventWrite, StoredRef, WriteError},
    lease::{JournalLeaseClaim, LeaseError},
    ReadError,
};
use postgres::{Client, NoTls};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    env,
    io::{self, Read},
    process::ExitCode,
};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Reference {
    digest: String,
    kind: String,
    byte_length: i64,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Event {
    event_id: String,
    event_kind: String,
    data: Value,
    recorded_at_ms: i64,
    caused_by_event_id: Option<String>,
    referenced_objects: Vec<Reference>,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Request {
    run_id: String,
    expected_revision: i64,
    lease: JournalLeaseClaim,
    lease_checked_at_ms: i64,
    events: Vec<Event>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope {
    origin: Value,
    request: Request,
}

fn code(e: WriteError) -> &'static str {
    match e {
        WriteError::Db(_)
        | WriteError::Lease(LeaseError::Database(_))
        | WriteError::Read(ReadError::Database(_)) => "DATABASE_OUTCOME_UNKNOWN",
        WriteError::Read(ReadError::Corruption(_)) => "JOURNAL_CORRUPTION",
        WriteError::Revision => "REVISION_CONFLICT",
        WriteError::Fenced => "LEASE_CONFLICT",
        WriteError::MissingRun(_) => "RUN_NOT_FOUND",
        WriteError::Terminal => "TERMINAL_CONFLICT",
        WriteError::TypedReference(_) | WriteError::Conflict(_) => "EVENT_CONFLICT",
        WriteError::Invalid(_) | WriteError::Codec(_) | WriteError::Overflow => "INVALID_ARGUMENT",
        // Unsupported representation/effect qualification is not corruption.
        _ => "JOURNAL_UNQUALIFIED",
    }
}
fn run() -> Result<Value, &'static str> {
    let mut input = String::new();
    const LIMIT: usize = 16 * 1024 * 1024;
    io::stdin()
        .take((LIMIT + 1) as u64)
        .read_to_string(&mut input)
        .map_err(|_| "INVALID_ARGUMENT")?;
    if input.len() > LIMIT {
        return Err("INVALID_ARGUMENT");
    }
    // Reject duplicate keys / ambiguous canonical inputs before serde projection.
    let canonical = loads_strict(&input).map_err(|_| "INVALID_ARGUMENT")?;
    let wire: Value = serde_json::from_str(&input).map_err(|_| "INVALID_ARGUMENT")?;
    let projected = loads_strict(&wire.to_string()).map_err(|_| "INVALID_ARGUMENT")?;
    if ordivon_harness_core::canonical_bytes(&canonical)
        != ordivon_harness_core::canonical_bytes(&projected)
    {
        return Err("INVALID_ARGUMENT");
    }
    let envelope: Envelope = serde_json::from_str(&input).map_err(|_| "INVALID_ARGUMENT")?;
    let r = envelope.request;
    let events = r
        .events
        .into_iter()
        .map(|e| {
            Ok(EventWrite {
                event_id: e.event_id,
                event_kind: e.event_kind,
                data: loads_strict(&e.data.to_string()).map_err(|_| "INVALID_ARGUMENT")?,
                recorded_at_ms: e.recorded_at_ms,
                caused_by_event_id: e.caused_by_event_id,
                referenced_objects: e
                    .referenced_objects
                    .into_iter()
                    .map(|r| StoredRef {
                        digest: r.digest,
                        kind: r.kind,
                        byte_length: r.byte_length,
                    })
                    .collect(),
            })
        })
        .collect::<Result<Vec<_>, &'static str>>()?;
    let dsn = env::var("ORDIVON_HARNESS_PG_DSN").map_err(|_| "INVALID_CONFIGURATION")?;
    let schema = env::var("ORDIVON_HARNESS_PG_SCHEMA").map_err(|_| "INVALID_CONFIGURATION")?;
    let mut db = Client::connect(&dsn, NoTls).map_err(|_| "DATABASE_OUTCOME_UNKNOWN")?;
    let actual:String = db.query_one(
        "SELECT json_build_array(current_database(),current_user,extract(epoch from pg_postmaster_start_time())::text,coalesce(inet_server_addr()::text,''),coalesce(inet_server_port(),0))::text", &[]
    ).map_err(|_| "DATABASE_OUTCOME_UNKNOWN")?.get(0);
    if serde_json::from_str::<Value>(&actual).map_err(|_| "ORIGIN_MISMATCH")? != envelope.origin {
        return Err("ORIGIN_MISMATCH");
    }
    let result = r
        .lease
        .append(
            &mut db,
            &schema,
            &r.run_id,
            &events,
            r.expected_revision,
            r.lease_checked_at_ms,
        )
        .map_err(code)?;
    Ok(json!(match result {
        Admission::Created => "created",
        Admission::Existing => "existing",
    }))
}
#[path = "journal_turn_progress/mod.rs"]
mod turn_progress;

fn main() -> ExitCode {
    let args: Vec<_> = env::args().skip(1).collect();
    let result = match args.as_slice() {
        [] => run(),
        [flag] if flag == "--turn-progress" => turn_progress::run(),
        _ => Err("INVALID_ARGUMENT"),
    };
    match result {
        Ok(value) => {
            println!("{}", json!({"ok":true,"value":value}));
            ExitCode::SUCCESS
        }
        Err(error) => {
            println!("{}", json!({"ok":false,"error":error}));
            ExitCode::FAILURE
        }
    }
}
