//! Native transport for lease, birth and CAS operations of the existing PG Store.
use ordivon_harness_core::loads_strict;
use ordivon_harness_pg::journal_write::{create_run, put_object, Admission, WriteError};
use ordivon_harness_pg::lease::{acquire_run_lease, LeaseError, LeaseReleaseClaim};
use ordivon_harness_pg::ReadError;
use postgres::{Client, NoTls};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    env,
    io::{self, Read},
    process::ExitCode,
};

#[derive(Deserialize)]
#[serde(tag = "operation", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    CreateRun {
        contract: String,
    },
    PutObject {
        document: String,
        kind: String,
    },
    Acquire {
        #[serde(rename = "runId")]
        run_id: String,
        #[serde(rename = "ownerId")]
        owner_id: String,
        #[serde(rename = "ttlMs")]
        ttl_ms: i64,
        #[serde(rename = "nowMs")]
        now_ms: i64,
        #[serde(rename = "expectedRunRevision")]
        expected_run_revision: Option<i64>,
    },
    Release {
        lease: LeaseReleaseClaim,
    },
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope {
    origin: Value,
    request: Request,
}
fn code(e: LeaseError) -> &'static str {
    match e {
        LeaseError::Held => "LEASE_HELD",
        LeaseError::RevisionConflict => "REVISION_CONFLICT",
        LeaseError::TerminalConflict => "TERMINAL_CONFLICT",
        LeaseError::MissingRun(_) => "RUN_NOT_FOUND",
        LeaseError::InvalidArguments
        | LeaseError::InvalidSchema
        | LeaseError::ClockOrGenerationOverflow => "INVALID_ARGUMENT",
        LeaseError::UnsupportedSchema | LeaseError::Store(_) => "JOURNAL_UNQUALIFIED",
        // A failed COMMIT response is not a proof of no write.
        LeaseError::Database(_) => "DATABASE_OUTCOME_UNKNOWN",
    }
}
fn run() -> Result<Value, &'static str> {
    const CAS_LIMIT: usize = 16 * 1024 * 1024;
    let mut input = String::new();
    io::stdin()
        .take((CAS_LIMIT + 1) as u64)
        .read_to_string(&mut input)
        .map_err(|_| "INVALID_ARGUMENT")?;
    if input.len() > CAS_LIMIT {
        return Err("INVALID_ARGUMENT");
    }
    let e: Envelope = serde_json::from_str(&input).map_err(|_| "INVALID_ARGUMENT")?;
    let limit = match &e.request {
        Request::PutObject { .. } => CAS_LIMIT,
        Request::CreateRun { .. } => 4 * 1024 * 1024,
        _ => 64 * 1024,
    };
    if input.len() > limit {
        return Err("INVALID_ARGUMENT");
    }
    let dsn = env::var("ORDIVON_HARNESS_PG_DSN").map_err(|_| "INVALID_CONFIGURATION")?;
    let schema = env::var("ORDIVON_HARNESS_PG_SCHEMA").map_err(|_| "INVALID_CONFIGURATION")?;
    let mut c = Client::connect(&dsn, NoTls).map_err(|_| "DATABASE_OUTCOME_UNKNOWN")?;
    // Correlate the actual existing Python connection, rather than trusting a
    // separately supplied routing alias. This is an observed same-server cut,
    // not an atomic guarantee across operator failover.
    let actual: String = c.query_one(
        "SELECT json_build_array(current_database(),current_user,extract(epoch from pg_postmaster_start_time())::text,coalesce(inet_server_addr()::text,''),coalesce(inet_server_port(),0))::text",
        &[],
    ).map_err(|_| "DATABASE_OUTCOME_UNKNOWN")?.get(0);
    if serde_json::from_str::<Value>(&actual).map_err(|_| "ORIGIN_MISMATCH")? != e.origin {
        return Err("ORIGIN_MISMATCH");
    }
    match e.request {
        Request::CreateRun { contract } => {
            let doc = loads_strict(&contract).map_err(|_| "INVALID_ARGUMENT")?;
            let outcome = create_run(&mut c, &schema, &doc).map_err(|e| match e {
                WriteError::Conflict(_) => "EVENT_CONFLICT",
                WriteError::Invalid(_) | WriteError::Codec(_) | WriteError::Overflow => {
                    "INVALID_ARGUMENT"
                }
                WriteError::Read(ReadError::Database(_))
                | WriteError::Lease(LeaseError::Database(_)) => "DATABASE_OUTCOME_UNKNOWN",
                WriteError::Read(_) | WriteError::Lease(_) => "JOURNAL_UNQUALIFIED",
                _ => "DATABASE_OUTCOME_UNKNOWN",
            })?;
            Ok(json!(match outcome {
                Admission::Created => "created",
                Admission::Existing => "existing",
            }))
        }
        Request::PutObject { document, kind } => {
            let doc = loads_strict(&document).map_err(|_| "INVALID_ARGUMENT")?;
            let object = put_object(&mut c, &schema, &doc, &kind).map_err(|e| match e {
                WriteError::Conflict(_) | WriteError::Read(ReadError::Corruption(_)) => {
                    "OBJECT_CORRUPT"
                }
                WriteError::Invalid(_) | WriteError::Codec(_) | WriteError::Overflow => {
                    "INVALID_ARGUMENT"
                }
                _ => "DATABASE_OUTCOME_UNKNOWN",
            })?;
            Ok(json!({"digest":object.digest,"byteLength":object.byte_length,"kind":object.kind}))
        }
        Request::Acquire {
            run_id,
            owner_id,
            ttl_ms,
            now_ms,
            expected_run_revision,
        } => {
            let l = acquire_run_lease(
                &mut c,
                &schema,
                &run_id,
                &owner_id,
                ttl_ms,
                now_ms,
                expected_run_revision,
            )
            .map_err(code)?;
            Ok(
                json!({"harnessRunId":l.harness_run_id(),"ownerId":l.owner_id(),"leaseRevision":l.lease_revision(),"runRevision":l.run_revision(),"expiresAtMs":l.expires_at_ms()}),
            )
        }
        Request::Release { lease } => Ok(json!(lease.release(&mut c, &schema).map_err(code)?)),
    }
}
fn main() -> ExitCode {
    match run() {
        Ok(value) => {
            println!("{}", json!({"ok":true,"value":value}));
            ExitCode::SUCCESS
        }
        Err(code) => {
            println!("{}", json!({"ok":false,"error":code}));
            ExitCode::FAILURE
        }
    }
}
