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

#[test]
#[ignore = "launches disposable native PostgreSQL and systemd Runner; run explicitly"]
fn pg_host_dependencies_real_runner_and_committed_idempotency() {
    use sha2::Digest as _;

    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let reference = fixture.root.join("pg-host-dependency.bin");
    fs::write(&reference, b"immutable-fact-v1").unwrap();
    let digest = format!(
        "sha256:{}",
        hex::encode(sha2::Sha256::digest(fs::read(&reference).unwrap()))
    );

    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-pg-prerequisite","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");

    let proposal = |key: &str, committed_digest: &str| {
        json!({
            "clientRequestId":key,
            "execution":{
                "workspaceId":"ws-pg-prerequisite",
                "executable":"/usr/bin/printf",
                "args":["pg-prerequisite-witness"],
                "cwdRelative":".",
                "timeoutMs":10000,
                "hostDependencies":[{
                    "path":reference,
                    "expectedDigest":committed_digest,
                }]
            },
            "waitMs":12000,
            "stdoutTailBytes":256,
        })
    };
    let describe = call(&endpoint, "runtime.describe", json!({}));
    assert_eq!(
        describe["structuredContent"]["targets"][0]["hostDependencyCommitments"],
        true
    );
    let rejected = call(
        &endpoint,
        "workspace.exec",
        proposal(
            "pg-prerequisite-wrong-0001",
            &format!("sha256:{}", "0".repeat(64)),
        ),
    );
    assert_eq!(rejected["isError"], true, "{rejected}");
    let no_job: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM jobs WHERE client_request_id=$1",
            &[&"pg-prerequisite-wrong-0001"],
        )
        .unwrap()
        .get(0);
    assert_eq!(no_job, 0, "bad host bytes must not create a PostgreSQL Job");

    let admitted = call(
        &endpoint,
        "workspace.exec",
        proposal("pg-prerequisite-good-0001", &digest),
    );
    assert_ne!(admitted["isError"], true, "{admitted}");
    assert_eq!(
        admitted["structuredContent"]["executionDisposition"], "succeeded",
        "{admitted}"
    );
    assert_eq!(
        admitted["structuredContent"]["stdoutTail"],
        "pg-prerequisite-witness"
    );
    let job = admitted["structuredContent"]["jobId"].as_str().unwrap();
    let row = fixture
        .db
        .query_one(
            "SELECT execution_plan_json FROM jobs WHERE job_id=$1",
            &[&job],
        )
        .unwrap();
    let committed_plan: Value = serde_json::from_str(row.get::<_, String>(0).as_str()).unwrap();
    assert_eq!(
        committed_plan["hostDependencies"][0]["expectedDigest"],
        digest
    );
    // Exact replay resolves the original PostgreSQL Job before inspecting
    // mutable external prerequisites. A new client key cannot ignore drift.
    fs::write(&reference, b"changed-after-commit").unwrap();
    let replay = call(
        &endpoint,
        "workspace.exec",
        proposal("pg-prerequisite-good-0001", &digest),
    );
    assert_ne!(replay["isError"], true, "{replay}");
    assert_eq!(replay["structuredContent"]["jobId"], job);
    let post_drift = call(
        &endpoint,
        "workspace.exec",
        proposal("pg-prerequisite-new-0001", &digest),
    );
    assert_eq!(post_drift["isError"], true, "{post_drift}");
    let dispatched: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(dispatched, 1, "an exact replay must never launch again");
}
