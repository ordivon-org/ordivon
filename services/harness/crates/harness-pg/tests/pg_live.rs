use ordivon_harness_pg::{read_run_readonly, ReadError};

fn required_fixture(name: &str) -> String {
    std::env::var(name).unwrap_or_else(|_| {
        panic!("Missing {name}; run crates/harness-pg/tests/run_isolated_pg18.sh")
    })
}

fn fixture() -> (String, String, String, String, String, String) {
    (
        required_fixture("HARNESS_RUST_TEST_PG_DSN"),
        required_fixture("HARNESS_RUST_TEST_SCHEMA"),
        required_fixture("HARNESS_RUST_TEST_RUN_ID"),
        required_fixture("HARNESS_RUST_TEST_CORRUPT_RUN_ID"),
        required_fixture("HARNESS_RUST_TEST_BAD_REVISION_RUN_ID"),
        required_fixture("HARNESS_RUST_TEST_BAD_EDGE_RUN_ID"),
    )
}

#[test]
#[ignore = "requires private PostgreSQL fixture; run the isolated PG18 script"]
fn read_real_python_pg_store_journal_without_writes() {
    let (dsn, schema, valid, _, _, _) = fixture();
    let mut connection = postgres::Client::connect(&dsn, postgres::NoTls).expect("fixture PG");
    let readback = read_run_readonly(&mut connection, &schema, &valid).expect("valid Python store");
    assert_eq!(readback.projection.harness_run_id, valid);
    assert_eq!(readback.projection.status, "completed");
    assert!(readback.projection.revision >= 3);
    assert_eq!(readback.events.len() as i64, readback.projection.revision);
    assert_eq!(readback.events[0].event_kind, "harness.run-created");
    assert_eq!(readback.events[1].event_kind, "harness.trace-recorded");
    assert_eq!(
        readback.events.last().unwrap().event_kind,
        "harness.run-completed"
    );
    assert_eq!(
        readback
            .contract
            .field("harnessRunId")
            .and_then(|v| v.as_str()),
        Some(valid.as_str())
    );
    println!(
        "RUST_PG_READ_SUCCESS revision={} event_count={}",
        readback.projection.revision,
        readback.events.len()
    );
}

#[test]
#[ignore = "requires private PostgreSQL fixture; run the isolated PG18 script"]
fn actual_typed_provider_unknown_remains_unsettled_in_pg_readback() {
    let dsn = required_fixture("HARNESS_RUST_TEST_PG_DSN");
    let schema = std::env::var("HARNESS_RUST_TEST_SCHEMA").expect("test schema");
    let run_id = std::env::var("HARNESS_RUST_TEST_UNKNOWN_RUN_ID").expect("UNKNOWN Run");
    let mut connection = postgres::Client::connect(&dsn, postgres::NoTls).expect("PG");
    let readback = read_run_readonly(&mut connection, &schema, &run_id)
        .expect("real typed UNKNOWN Provider history");
    assert_eq!(readback.projection.status, "active");
    assert!(readback.projection.terminal_event_id.is_none());
    assert_eq!(
        readback.events.last().unwrap().event_kind,
        "harness.provider-call-unknown"
    );
    println!("RUST_PG_TYPED_PROVIDER_UNKNOWN_RETAINED_WITHOUT_COMPLETION");
}

#[test]
#[ignore = "requires private PostgreSQL fixture; run the isolated PG18 script"]
fn reject_corrupted_python_pg_object() {
    let (dsn, schema, _, corrupt, _, _) = fixture();
    let mut connection = postgres::Client::connect(&dsn, postgres::NoTls).expect("fixture PG");
    let error = read_run_readonly(&mut connection, &schema, &corrupt)
        .expect_err("deliberately modified CAS BYTEA must fail closed");
    let description = error.to_string();
    assert!(
        description.contains("CAS"),
        "unexpected error: {description}"
    );
    println!("RUST_PG_CORRUPTION_DETECTED");
}

#[test]
#[ignore = "requires private PostgreSQL fixture; run the isolated PG18 script"]
fn reject_projection_revision_divergence() {
    let (dsn, schema, _, _, bad_revision, _) = fixture();
    let mut connection = postgres::Client::connect(&dsn, postgres::NoTls).expect("fixture PG");
    let error = read_run_readonly(&mut connection, &schema, &bad_revision)
        .expect_err("tampered PG projection revision must be rejected");
    assert!(error.to_string().contains("projection"), "{error}");
    println!("RUST_PG_REVISION_DIVERGENCE_DETECTED");
}

#[test]
#[ignore = "requires private PostgreSQL fixture; run the isolated PG18 script"]
fn reject_missing_payload_edge() {
    let (dsn, schema, _, _, _, bad_edge) = fixture();
    let mut connection = postgres::Client::connect(&dsn, postgres::NoTls).expect("fixture PG");
    let error = read_run_readonly(&mut connection, &schema, &bad_edge)
        .expect_err("missing CAS payload edge must be rejected");
    assert!(error.to_string().contains("payload reference"), "{error}");
    println!("RUST_PG_CAS_EDGE_MISSING_DETECTED");
}

#[test]
#[ignore = "requires private PostgreSQL fixture; run the isolated PG18 script"]
fn historical_boolean_contract_is_not_current_executable_readback() {
    let dsn = required_fixture("HARNESS_RUST_TEST_PG_DSN");
    let schema = std::env::var("HARNESS_RUST_TEST_SCHEMA").expect("test schema");
    let legacy = std::env::var("HARNESS_RUST_TEST_LEGACY_BOOLEAN_RUN_ID").expect("legacy Run");
    let bad = std::env::var("HARNESS_RUST_TEST_LEGACY_BAD_EDGE_RUN_ID").expect("bad legacy Run");
    let mut connection = postgres::Client::connect(&dsn, postgres::NoTls).expect("PG");
    let error = read_run_readonly(&mut connection, &schema, &legacy)
        .expect_err("historical alias must not become current typed readback");
    assert!(
        matches!(error, ReadError::UnsupportedLegacyRepresentation(_)),
        "{error}"
    );
    let error = read_run_readonly(&mut connection, &schema, &bad)
        .expect_err("legacy status must not conceal an inconsistent CAS edge");
    assert!(matches!(error, ReadError::Corruption(_)), "{error}");
    println!("RUST_PG_LEGACY_BOOLEAN_READBACK_BLOCKED_AND_CORRUPTION_DISTINCT");
}

#[test]
#[ignore = "requires private PostgreSQL fixture; run the isolated PG18 script"]
fn valid_legacy_python_depth_is_not_corrupt() {
    let dsn = required_fixture("HARNESS_RUST_TEST_PG_DSN");
    let schema = std::env::var("HARNESS_RUST_TEST_SCHEMA").expect("test schema");
    let run_id = std::env::var("HARNESS_RUST_TEST_DEEP_RUN_ID").expect("deep Run");
    let mut connection = postgres::Client::connect(&dsn, postgres::NoTls).expect("PG");
    let error = read_run_readonly(&mut connection, &schema, &run_id)
        .expect_err("Rust cannot silently certify this Python-legitimate deep Run");
    assert!(
        matches!(error, ReadError::UnsupportedLegacyRepresentation(_)),
        "valid legacy CAS outside the current codec domain must be UNKNOWN, not corruption: {error}"
    );
}
