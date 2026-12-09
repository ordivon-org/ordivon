#[test]
#[ignore = "launches an isolated native PostgreSQL cluster"]
fn postgres_runtime_startup_requires_exact_qualified_writer() {
    use ordivon_runtime_core::{PgRuntime, PgRuntimeConfig, UniversalExecutorConfig};
    let mut fixture = Fixture::new();
    let config = PgRuntimeConfig {
        dsn: format!(
            "host={} user=runtime_app dbname=postgres",
            fixture.root.display()
        ),
        schema: "fresh".into(),
        source_sha256: "a".repeat(64),
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        workspace_headroom: Vec::new(),
        executor: UniversalExecutorConfig {
            store_root: fixture.root.join("store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: None,
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 30_000,
            max_output_bytes: 1024 * 1024,
        },
    };
    assert!(
        !config.executor.store_root.exists(),
        "an isolated candidate must begin without a Workspace store"
    );
    fixture
        .db
        .execute("DELETE FROM _stage_control", &[])
        .unwrap();
    let denied = PgRuntime::new(config.clone())
        .err()
        .expect("empty stage must reject startup");
    assert!(denied.to_string().contains("not qualified"), "{denied}");
    assert!(
        !config.executor.store_root.exists(),
        "denied startup must not create any Workspace store"
    );
    fixture
        .db
        .execute(
            "INSERT INTO _stage_control VALUES('source','QUALIFIED_WRITER',$1,true)",
            &[&"b".repeat(64)],
        )
        .unwrap();
    let mismatched = PgRuntime::new(config.clone())
        .err()
        .expect("wrong source must reject startup");
    assert!(
        mismatched.to_string().contains("not qualified"),
        "{mismatched}"
    );
    assert!(
        !config.executor.store_root.exists(),
        "a wrong SourceCut must not create a Workspace store"
    );
    fixture
        .db
        .execute(
            "UPDATE _stage_control SET source_sha256=$1",
            &[&"a".repeat(64)],
        )
        .unwrap();
    let physical = fixture.db.query_one(
        "SELECT (SELECT system_identifier::text FROM pg_control_system()),                 (SELECT timeline_id FROM pg_control_checkpoint())", &[],
    ).unwrap();
    let digest = ordivon_runtime_core::pg_admission::pg_writer_epoch_digest(
        &"a".repeat(64),
        &physical.get::<_, String>(0),
        physical.get::<_, i32>(1),
    );
    let denied_without_epoch = PgRuntime::new(config.clone())
        .err()
        .expect("source-only writer must NOT qualify without physical epoch");
    assert!(
        denied_without_epoch.to_string().contains("Unqualified"),
        "{denied_without_epoch}",
    );
    fixture
        .db
        .execute(
            "INSERT INTO _stage_control VALUES('epoch','QUALIFIED_EPOCH',$1,true)",
            &[&digest],
        )
        .unwrap();
    // A PITR fork keeps the source SHA but changes the current physical WAL
    // timeline. A stale operator epoch must not requalify that branch.
    let stale_epoch = ordivon_runtime_core::pg_admission::pg_writer_epoch_digest(
        &"a".repeat(64),
        &physical.get::<_, String>(0),
        physical.get::<_, i32>(1) + 1,
    );
    fixture
        .db
        .execute(
            "UPDATE _stage_control SET source_sha256=$1 WHERE id='epoch'",
            &[&stale_epoch],
        )
        .unwrap();
    let stale_denied = PgRuntime::new(config.clone())
        .err()
        .expect("future or stale WAL timeline must fail closed");
    assert!(
        stale_denied.to_string().contains("Unqualified"),
        "{stale_denied}"
    );
    assert!(
        !config.executor.store_root.exists(),
        "wrong timeline must not create Workspace directories",
    );
    fixture
        .db
        .execute(
            "UPDATE _stage_control SET source_sha256=$1 WHERE id='epoch'",
            &[&digest],
        )
        .unwrap();
    let running = PgRuntime::new(config.clone()).expect("exact operator-qualified source starts");
    assert!(
        config.executor.store_root.is_dir(),
        "qualified startup must initialize the existing store"
    );
    // Even with a distinct table owner, a mistaken grant on a protected
    // qualification column must fail before the Runtime advertises tools.
    fixture
        .db
        .batch_execute("GRANT UPDATE(promotion_allowed) ON fresh._stage_control TO runtime_app")
        .unwrap();
    assert!(
        PgRuntime::new(config).is_err(),
        "the application can rewrite promotion_allowed and self-authorize"
    );
    assert!(
        running.list("pg-consumer", &ordivon_runtime_core::RuntimeJobListRequest {
            limit: 1, cursor: None, client_request_id: None, workspace_id: None
        }).is_err(),
        "a long-lived Runtime must not keep accepting the app after operator grants it control mutation"
    );
}
