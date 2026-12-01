//! Native status-only consumer of the original Harness PostgreSQL Run projection.
//! Credentials are inherited from the operator environment, never argv or output.
use ordivon_harness_pg::{read_run_projection_readonly, ReadError};
use postgres::{Client, NoTls};
use std::{env, process::ExitCode};

fn configured(primary: &str, alternate: &str) -> Option<String> {
    env::var(primary)
        .ok()
        .filter(|v| !v.is_empty())
        .or_else(|| env::var(alternate).ok())
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args().skip(1).collect();
    let [run_id] = args.as_slice() else {
        eprintln!("expected one Harness Run identity");
        return ExitCode::from(2);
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
