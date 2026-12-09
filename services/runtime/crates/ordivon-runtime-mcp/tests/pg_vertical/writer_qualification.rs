use super::{Client, Fixture, NoTls, PathBuf, call, json};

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

// Source qualification must be checked at the time of each new effect.
// A running server may outlive an operator's revocation of its PG writer.
#[test]
#[ignore = "launches a disposable native PostgreSQL cluster; run explicitly"]
fn fresh_pg_revoked_writer_refuses_new_workspace_effects() {
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let existing = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-revoke-existing","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(existing["isError"], true, "{existing}");
    let list_before = call(&endpoint, "job.list", json!({"limit": 1}));
    assert_ne!(list_before["isError"], true, "{list_before}");

    // Source remains QUALIFIED_WRITER: revoke ONLY the independently bound
    // physical epoch. A long-lived MCP must reject fresh Workspace effects.
    fixture
        .db
        .execute(
            "UPDATE _stage_control SET promotion_allowed=false WHERE id='epoch'",
            &[],
        )
        .unwrap();
    let epoch_denied = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-revoke-epoch","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_eq!(
        epoch_denied["isError"], true,
        "source-only writer accepted new work with revoked physical epoch: {epoch_denied}",
    );
    let epoch_list_denied = call(&endpoint, "job.list", json!({"limit": 1}));
    assert_eq!(
        epoch_list_denied["isError"], true,
        "revoked physical epoch falsely projected current Job list: {epoch_list_denied}",
    );
    let epoch_mutation_denied = call(
        &endpoint,
        "workspace.mutate",
        json!({"workspaceId":"ws-revoke-existing","mutations":[{
            "mode":"WRITE","relativePath":"revoked-epoch.txt","content":"must-not-write"
        }]}),
    );
    assert_eq!(
        epoch_mutation_denied["isError"], true,
        "{epoch_mutation_denied}"
    );
    fixture
        .db
        .execute(
            "UPDATE _stage_control SET promotion_allowed=true WHERE id='epoch'",
            &[],
        )
        .unwrap();

    let requalified_list = call(&endpoint, "job.list", json!({"limit": 1}));
    assert_ne!(requalified_list["isError"], true, "{requalified_list}");
    fixture
        .db
        .execute(
            "UPDATE _stage_control SET promotion_allowed=false WHERE id='source'",
            &[],
        )
        .unwrap();

    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-revoke-new","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_eq!(
        opened["isError"], true,
        "unqualified writer created a Workspace: {opened}"
    );

    let changed = call(
        &endpoint,
        "workspace.mutate",
        json!({"workspaceId":"ws-revoke-existing","mutations":[{
            "mode":"WRITE","relativePath":"revoked-writer.txt","content":"must-not-write"
        }]}),
    );
    assert_eq!(
        changed["isError"], true,
        "unqualified writer changed Workspace: {changed}"
    );

    let closed = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":"ws-revoke-existing","consumerReleased":true}),
    );
    assert_eq!(
        closed["isError"], true,
        "unqualified writer removed Workspace: {closed}"
    );

    let kept = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":"ws-revoke-existing"}),
    );
    assert_ne!(kept["isError"], true, "{kept}");
    assert_eq!(
        kept["structuredContent"]["workspaceId"],
        "ws-revoke-existing"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        0
    );
}

#[test]
#[ignore = "launches an isolated native PostgreSQL cluster"]
fn pg_startup_refuses_application_self_qualified_control_table() {
    use ordivon_runtime_core::{PgRuntime, PgRuntimeConfig, UniversalExecutorConfig};
    let fixture = Fixture::new();
    // RED: the current fixture is both the stage-control owner and the app
    // principal. That principal can promote itself without an operator.
    let candidate = PgRuntime::new(PgRuntimeConfig {
        dsn: format!(
            "host={} user=postgres dbname=postgres",
            fixture.root.display()
        ),
        schema: "fresh".into(),
        source_sha256: "a".repeat(64),
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        workspace_headroom: Vec::new(),
        executor: UniversalExecutorConfig {
            store_root: fixture.root.join("self-qualified-attempt"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: None,
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 30_000,
            max_output_bytes: 1_048_576,
        },
    });
    assert!(
        candidate.is_err(),
        "a role that owns _stage_control cannot independently qualify its own writer"
    );
    assert!(
        !fixture.root.join("self-qualified-attempt").exists(),
        "self-qualified PostgreSQL authority must not create Workspace directories"
    );
}

// A scoped current_user cannot prove separation from the authenticated
// session_user: SET ROLE NONE restores the session owner's privileges.
#[test]
#[ignore = "launches an isolated PostgreSQL cluster; explicit operator-role falsifier"]
fn pg_runtime_refuses_privileged_session_hidden_behind_app_role() {
    use ordivon_runtime_core::{PgRuntime, PgRuntimeConfig, UniversalExecutorConfig};
    let mut fixture = Fixture::new();
    fixture
        .db
        .batch_execute("ALTER ROLE postgres SET role TO runtime_app")
        .unwrap();
    let dsn = format!(
        "host={} user=postgres dbname=postgres",
        fixture.root.display()
    );
    let mut authenticated = Client::connect(&dsn, NoTls).unwrap();
    let row = authenticated
        .query_one("SELECT current_user::text, session_user::text", &[])
        .unwrap();
    let effective: String = row.get(0);
    let session: String = row.get(1);
    assert_eq!(effective, "runtime_app");
    assert_eq!(session, "postgres");
    authenticated.batch_execute("SET ROLE NONE").unwrap();
    let row = authenticated
        .query_one("SELECT current_user::text", &[])
        .unwrap();
    assert_eq!(row.get::<_, String>(0), "postgres");

    let candidate = PgRuntime::new(PgRuntimeConfig {
        dsn,
        schema: "fresh".into(),
        source_sha256: "a".repeat(64),
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        workspace_headroom: Vec::new(),
        executor: UniversalExecutorConfig {
            store_root: fixture.root.join("session-authority-candidate"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: None,
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 30_000,
            max_output_bytes: 1_048_576,
        },
    });
    assert!(
        candidate.is_err(),
        "the authenticated session owner can regain stage-control authority via SET ROLE NONE"
    );
}
