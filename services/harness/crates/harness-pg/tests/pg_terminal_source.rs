//! Cross-language terminal admission against real Python Tool history.
use ordivon_harness_core::loads_strict;
use ordivon_harness_pg::journal_write::{append_events, Admission, EventWrite, WriteError};
use ordivon_harness_pg::lease::acquire_run_lease;
use ordivon_harness_pg::read_run_readonly;
use postgres::{Client, NoTls};

#[test]
#[ignore = "requires original Python Tool fixtures in disposable PostgreSQL"]
fn normal_terminal_rejects_unresolved_original_tool_but_accepts_reconciled_tool() {
    let dsn = std::env::var("HARNESS_RUST_TEST_PG_WRITER_DSN").expect("isolated writer");
    let schema = std::env::var("HARNESS_RUST_TEST_SCHEMA").unwrap();
    assert!(schema.starts_with("hpg_rust_isolated_a_"));
    let file = std::env::var("HARNESS_RUST_TEST_FIXTURE_PATH").unwrap();
    let fixture: serde_json::Value = serde_json::from_slice(&std::fs::read(file).unwrap()).unwrap();
    let mut db = Client::connect(&dsn, NoTls).unwrap();
    for (label, allowed) in [("unknown_redacted", false), ("unknown_reconciled", true)] {
        let id = fixture["rust_tool_heads"][label]["runId"].as_str().unwrap();
        let before = read_run_readonly(&mut db, &schema, id).unwrap();
        let rev = before.projection.revision;
        let at = before.projection.updated_at_ms + 1;
        let lease = acquire_run_lease(&mut db, &schema, id, "writer:terminal", 1000, at, Some(rev))
            .unwrap();
        let event = EventWrite {
            event_id: format!("event:rust-native-terminal-{label}"),
            event_kind: "harness.run-stopped".into(),
            data: loads_strict(r#"{"stopReason":"stopped"}"#).unwrap(),
            recorded_at_ms: at,
            caused_by_event_id: None,
            referenced_objects: vec![],
        };
        let result = append_events(&mut db, &schema, id, &[event], rev, &lease, at);
        if allowed {
            assert!(
                matches!(result, Ok(Admission::Created)),
                "{label}: {result:?}"
            );
        } else {
            assert!(
                matches!(result, Err(WriteError::Terminal)),
                "unresolved Tool must not become a normal terminal: {result:?}"
            );
        }
        let after = read_run_readonly(&mut db, &schema, id).unwrap();
        assert_eq!(after.projection.revision, rev + i64::from(allowed));
        assert_eq!(after.projection.terminal_event_id.is_some(), allowed);
    }
}

#[test]
#[ignore = "requires original Python Tool fixtures in disposable PostgreSQL"]
fn native_effect_event_requires_its_own_typed_cas_references() {
    let dsn = std::env::var("HARNESS_RUST_TEST_PG_WRITER_DSN").expect("isolated writer");
    let schema = std::env::var("HARNESS_RUST_TEST_SCHEMA").unwrap();
    assert!(schema.starts_with("hpg_rust_isolated_a_"));
    let file = std::env::var("HARNESS_RUST_TEST_FIXTURE_PATH").unwrap();
    let fixture: serde_json::Value = serde_json::from_slice(&std::fs::read(file).unwrap()).unwrap();
    let id = fixture["rust_tool_heads"]["owner_exec_prepared"]["runId"]
        .as_str()
        .unwrap();
    let mut db = Client::connect(&dsn, NoTls).unwrap();
    let before = read_run_readonly(&mut db, &schema, id).unwrap();
    let rev = before.projection.revision;
    let at = before.projection.updated_at_ms + 1;
    let lease = acquire_run_lease(
        &mut db,
        &schema,
        id,
        "writer:typed-edge",
        1000,
        at,
        Some(rev),
    )
    .unwrap();
    let malformed_receipt = EventWrite {
        event_id: "event:rust-native-unknown-missing-receipt".into(),
        event_kind: "harness.tool-step-unknown".into(),
        data: loads_strict("{}").unwrap(),
        recorded_at_ms: at,
        caused_by_event_id: None,
        referenced_objects: vec![],
    };
    let result = append_events(&mut db, &schema, id, &[malformed_receipt], rev, &lease, at);
    assert!(
        result.is_err(),
        "an effect Event without its own typed CAS refs must not commit: {result:?}"
    );
    let after = read_run_readonly(&mut db, &schema, id).unwrap();
    assert_eq!(after.projection.revision, rev);
}
