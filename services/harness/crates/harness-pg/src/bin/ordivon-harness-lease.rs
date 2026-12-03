//! Native transport for the existing PG Lease port, not another Run writer.
use ordivon_harness_pg::lease::{acquire_run_lease, LeaseError, LeaseReleaseClaim};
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
    let mut input = String::new();
    io::stdin()
        .take(64 * 1024 + 1)
        .read_to_string(&mut input)
        .map_err(|_| "INVALID_ARGUMENT")?;
    if input.len() > 64 * 1024 {
        return Err("INVALID_ARGUMENT");
    }
    let e: Envelope = serde_json::from_str(&input).map_err(|_| "INVALID_ARGUMENT")?;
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
