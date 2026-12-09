use super::{Fixture, MetadataExt, PathBuf, PermissionsExt, Uuid, call, fs, json};

#[test]
#[ignore = "launches disposable PostgreSQL18, real HTTP MCP and Git physical files"]
fn pg_native_mutation_crash_intent_fences_new_jobs_and_close_until_exact_replay() {
    use sha2::Digest as _;
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let id = "ws-pg-batch-crash";
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":id,"sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let request = json!({
        "workspaceId":id,
        "mutations":[
            {"mode":"WRITE","relativePath":"first.txt","content":"first-committed"},
            {"mode":"WRITE","relativePath":"second.txt","content":"second-committed"}
        ]
    });
    let typed: ordivon_runtime_core::WorkspaceMutateRequest =
        serde_json::from_value(request.clone()).unwrap();
    let digest = |v: &[u8]| format!("sha256:{}", hex::encode(sha2::Sha256::digest(v)));
    let request_digest = digest(&serde_json::to_vec(&typed).unwrap());
    let intent = fixture
        .root
        .join("store/cache/workspaces")
        .join(id)
        .join("pending-mutation-v1.json");
    fs::create_dir_all(intent.parent().unwrap()).unwrap();
    let pending = json!({
        "schemaVersion":1,"workspaceId":id,"requestDigest":request_digest,
        "entries":[
            {"relativePath":"first.txt","beforeContent":null,"beforeDigest":null,
             "afterContent":"first-committed","afterDigest":digest(b"first-committed")},
            {"relativePath":"second.txt","beforeContent":null,"beforeDigest":null,
             "afterContent":"second-committed","afterDigest":digest(b"second-committed")}
        ]
    });
    fs::write(&intent, serde_json::to_vec(&pending).unwrap()).unwrap();
    fs::File::open(&intent).unwrap().sync_all().unwrap();
    let worktree = fixture.root.join("store/workspaces").join(id);
    fs::write(worktree.join("first.txt"), "first-committed").unwrap();
    assert!(!worktree.join("second.txt").exists());
    assert!(intent.is_file());

    let denied_close = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":id,"consumerReleased":true,"force":true}),
    );
    assert_eq!(
        denied_close["structuredContent"]["error"]["code"], "RECONCILIATION_REQUIRED",
        "{denied_close}"
    );
    let denied_job = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-batch-crash-job-must-not-be-admitted",
            "execution":{"workspaceId":id,"cwdRelative":".","executable":"/usr/bin/true",
            "timeoutMs":10000},"waitMs":0}),
    );
    assert_eq!(denied_job["isError"], true, "{denied_job}");
    assert_eq!(
        denied_job["structuredContent"]["error"]["code"], "WORKSPACE_STATE_MISMATCH",
        "{denied_job}"
    );
    assert_eq!(
        fixture
            .db
            .query_one(
                "SELECT count(*) FROM jobs WHERE client_request_id='pg-batch-crash-job-must-not-be-admitted'",
                &[],
            )
            .unwrap()
            .get::<_, i64>(0),
        0
    );
    let another = call(
        &endpoint,
        "workspace.mutate",
        json!({"workspaceId":id,"mutations":[
            {"mode":"WRITE","relativePath":"unrelated.txt","content":"NO"}
        ]}),
    );
    assert_eq!(
        another["structuredContent"]["error"]["code"], "RECONCILIATION_REQUIRED",
        "{another}"
    );
    assert!(intent.is_file());
    assert!(!worktree.join("unrelated.txt").exists());

    let recovered = call(&endpoint, "workspace.mutate", request);
    assert_ne!(recovered["isError"], true, "{recovered}");
    assert_eq!(
        fs::read_to_string(worktree.join("first.txt")).unwrap(),
        "first-committed"
    );
    assert_eq!(
        fs::read_to_string(worktree.join("second.txt")).unwrap(),
        "second-committed"
    );
    assert!(!intent.exists());
    // Only after the physical batch completed may the same PG Job admission
    // owner issue a new execution. A failed prior attempt was never persisted.
    let allowed = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-batch-crash-job-after-recovery",
            "execution":{"workspaceId":id,"cwdRelative":".","executable":"/usr/bin/true",
            "timeoutMs":10000},"waitMs":0}),
    );
    assert_ne!(allowed["isError"], true, "{allowed}");
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );
}

/// A source-clean Workspace can have zero active Jobs after a newly
/// completed Job. The original Python lifecycle pre-scan is NOT a durable
/// quiet-period proof. Native close must recheck the last PG Job activity
/// while holding its existing advisory lock and refuse the physical Git
/// removal despite consumerReleased=false.
/// The actual production PostgreSQL Workspace.open must apply both carrier
/// budgets while holding its native PG Workspace-effect lock. Legacy Runtime
/// unit tests cannot prove this separate owner path.
#[test]
#[ignore = "launches an isolated PostgreSQL18 cluster and native Git worktree"]
fn pg_workspace_open_fails_on_either_carrier_before_git_effect() {
    use ordivon_runtime_core::{
        GitWorkspaceCreateRequest, PgRuntime, PgRuntimeConfig, UniversalExecutorConfig,
        WorkspaceHeadroomConfig,
    };

    let fixture = Fixture::new();
    let repo = fixture.repo();
    let path = fixture.root.clone();
    let baseline = PgRuntimeConfig {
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
    let threshold = |minimum_free_bytes| WorkspaceHeadroomConfig {
        path: path.clone(),
        minimum_free_bytes,
    };
    for (first_minimum, second_minimum, rejected) in
        [(u64::MAX, 1_u64, "first"), (1_u64, u64::MAX, "second")]
    {
        let runtime = PgRuntime::new(PgRuntimeConfig {
            workspace_headroom: vec![threshold(first_minimum), threshold(second_minimum)],
            ..baseline.clone()
        })
        .unwrap();
        let workspace_id = format!("pg-guard-{}-{}", rejected, Uuid::now_v7().simple());
        let result = runtime.open_workspace(&GitWorkspaceCreateRequest {
            schema_version: 1,
            workspace_id: workspace_id.clone(),
            source_repo: repo.to_string_lossy().into_owned(),
            source_revision: "HEAD".into(),
        });
        let error = result.expect_err("guest or host floor must reject PG open");
        assert_eq!(
            error.code,
            ordivon_runtime_core::RuntimeErrorCode::WorkspaceCapacityExceeded,
            "{rejected} carrier should independently deny PG open: {error}"
        );
        assert!(!fixture
            .root
            .join("store/workspaces")
            .join(&workspace_id)
            .exists());
    }

    let runtime = PgRuntime::new(PgRuntimeConfig {
        workspace_headroom: vec![threshold(1), threshold(1)],
        ..baseline
    })
    .unwrap();
    let admitted = runtime
        .open_workspace(&GitWorkspaceCreateRequest {
            schema_version: 1,
            workspace_id: format!("pg-guard-valid-{}", Uuid::now_v7().simple()),
            source_repo: repo.to_string_lossy().into_owned(),
            source_revision: "HEAD".into(),
        })
        .expect("both carrier floors satisfied must preserve real PG workspace.open");
    assert!(fixture
        .root
        .join("store/workspaces")
        .join(&admitted.workspace_id)
        .is_dir());
}

// Native witness for the existing root-private legacy Workspace preflight.
// No installed Workspace, service or authority is modified by this fixture.
#[test]
#[ignore = "requires disposable PostgreSQL18 and real systemd transient units"]
fn pg_legacy_private_workspace_is_rejected_before_new_job_birth() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let initial = fixture.endpoint();
    let opened = call(
        &initial,
        "workspace.open",
        json!({"workspaceId":"ws-legacy-private","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let legacy = fixture.root.join("store/workspaces/ws-legacy-private");
    let meta = fs::symlink_metadata(&legacy).unwrap();
    assert!(meta.is_dir());
    assert_eq!(
        meta.uid(),
        0,
        "test requires the original root-owned fixture"
    );
    fs::set_permissions(&legacy, fs::Permissions::from_mode(0o700)).unwrap();
    let mut endpoint = fixture.endpoint.take().unwrap();
    endpoint.kill().unwrap();
    endpoint.wait().unwrap();
    fixture.contained_nonroot_test = true;
    fixture.ordinary_contained_only = true;
    let current = fixture.endpoint();
    let response = call(
        &current,
        "workspace.exec",
        json!({
            "clientRequestId":"legacy-private-must-not-create-job",
            "execution":{"workspaceId":"ws-legacy-private","executable":"/usr/bin/printf",
                "args":["LEGACY_PRIVATE_TEST"],"cwdRelative":".",
                "executionProfile":"contained_local","timeoutMs":10000},
            "waitMs":0
        }),
    );
    // Restore only this fixture's original mode before asserting results.
    fs::set_permissions(&legacy, fs::Permissions::from_mode(meta.mode() & 0o7777)).unwrap();
    assert_eq!(response["isError"], true, "{response}");
    assert_eq!(
        response["structuredContent"]["error"]["code"], "WORKSPACE_STATE_MISMATCH",
        "{response}"
    );
    for table in ["jobs", "attempts", "job_events"] {
        let count: i64 = fixture
            .db
            .query_one(&format!("SELECT count(*) FROM {table}"), &[])
            .unwrap()
            .get(0);
        assert_eq!(count, 0, "legacy preflight must not create {table}");
    }
    eprintln!("NATIVE_PG_LEGACY_PRIVATE_PRECOMMIT_ZERO_JOB_ATTEMPT_EVENT");
}
