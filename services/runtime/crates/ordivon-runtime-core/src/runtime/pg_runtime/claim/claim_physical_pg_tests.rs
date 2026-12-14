//! Tests of actual Runtime Claim input and behavior, not the location of product files.
use super::*;
use std::{
    fs,
    path::Path,
    process::Command,
    sync::{Arc, Barrier},
    thread,
};
use tempfile::TempDir;

struct DisposableSqlOwner {
    admin_dsn: String,
    schema: String,
    role: String,
}
impl Drop for DisposableSqlOwner {
    fn drop(&mut self) {
        if let Ok(mut pg) = postgres::Client::connect(&self.admin_dsn, postgres::NoTls) {
            let _ = pg.batch_execute(&format!(
                "DROP SCHEMA IF EXISTS {} CASCADE; DROP ROLE IF EXISTS {}",
                self.schema, self.role
            ));
        }
    }
}

fn git(repo: &Path, args: &[&str]) -> String {
    let mut command = Command::new("/usr/bin/git");
    // Keep maintenance synchronous: as private PID 1, libtest would inherit
    // unreaped Git children whose /proc/<pid>/fd blocks a complete negative.
    command.args(["-c", "maintenance.autoDetach=false"]);
    command.arg("-C").arg(repo).args(args);
    for (key, _) in std::env::vars_os() {
        if key.to_string_lossy().starts_with("GIT_") {
            command.env_remove(key);
        }
    }
    command
        .env("GIT_AUTHOR_NAME", "Disposable Workspace Test")
        .env("GIT_AUTHOR_EMAIL", "test@localhost.invalid")
        .env("GIT_COMMITTER_NAME", "Disposable Workspace Test")
        .env("GIT_COMMITTER_EMAIL", "test@localhost.invalid");
    let out = command.output().expect("Git executable");
    assert!(
        out.status.success(),
        "git {:?} failed: {}",
        args,
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).unwrap().trim().to_string()
}

/// Tests the Rust Runtime source path against physical Git+Postgres with
/// the same independently qualified app-role restrictions as the server.
/// Never connect this to production: requires a disposable PG18 database.
#[test]
#[ignore = "requires explicitly disposable ORDIVON_PG_TEST_DSN with CREATE ROLE/SCHEMA"]
fn runtime_owned_pin_prevents_close_and_rejects_postclose_birth() {
    #[cfg(target_os = "linux")]
    if let Ok(raw) = std::env::var("ORDIVON_TEST_CACHE_POSTDETACH_FIXTURE") {
        let input: serde_json::Value = serde_json::from_str(&raw).unwrap();
        let get = |key: &str| input[key].as_str().unwrap();
        let schema = get("schema");
        assert!(schema.starts_with("test_claim_"));
        let store = std::path::PathBuf::from(get("store"));
        assert_eq!(store.file_name().unwrap(), "runtime-store");
        let dsn = get("dsn");
        let mut probe = postgres::Client::connect(dsn, postgres::NoTls).unwrap();
        assert!(probe
            .query_one(
                "SELECT inet_server_addr() IS NULL AND current_setting('listen_addresses') = ''",
                &[]
            )
            .unwrap()
            .get::<_, bool>(0));
        drop(probe);
        let executor = UniversalExecutorConfig {
            store_root: store.clone(),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some("/usr/bin/true".into()),
            allowed_executable_roots: vec!["/usr/bin".into()],
            max_runtime_ms: 10000,
            max_output_bytes: 1024 * 1024,
        };
        let runtime = PgRuntime::new(PgRuntimeConfig {
            contained_payload_path: Default::default(),
            dsn: dsn.into(),
            schema: schema.into(),
            source_sha256: get("source").into(),
            harness_spawn_dsn_file: None,
            harness_issuer_schema: None,
            harness_dispatch_issuer: None,
            executor,
            workspace_headroom: vec![],
        })
        .unwrap();
        let detached = runtime
            .detach_crate_for_crash_test(
                get("workspace"),
                get("head"),
                get("digest"),
                get("operation").parse().unwrap(),
                get("crate"),
                input["budget"].as_u64().unwrap(),
            )
            .unwrap();
        // This marker is a test barrier AFTER the native transaction returned.
        // It is not a product receipt or a production fault-injection option.
        fs::write(
            store.join("postdetach-test-ready"),
            detached.to_string_lossy().as_bytes(),
        )
        .unwrap();
        loop {
            thread::park();
        }
    }
    #[cfg(target_os = "linux")]
    if let Ok(expected) = std::env::var("ORDIVON_TEST_PRIVATE_PID_UID") {
        use std::os::unix::fs::MetadataExt;
        let uid: u32 = expected.parse().unwrap();
        assert_ne!(uid, 0);
        assert_eq!(std::process::id(), 1, "missing private PID namespace");
        assert_eq!(fs::metadata("/proc/self").unwrap().uid(), uid);
    }
    let dsn = std::env::var("ORDIVON_PG_TEST_DSN")
        .expect("test-only PostgreSQL DSN is explicitly required");
    let id = Uuid::now_v7().simple().to_string();
    let schema = format!("test_claim_{id}");
    let role = format!("test_claim_app_{id}");
    // A disposable Unix-only PostgreSQL test socket uses local trust;
    // the test must never invent or persist a reusable database password.
    let mut admin = postgres::Client::connect(&dsn, postgres::NoTls).unwrap();
    let disposable_unix_only: bool = admin
        .query_one(
            "SELECT inet_server_addr() IS NULL AND current_setting('listen_addresses') = ''",
            &[],
        )
        .unwrap()
        .get(0);
    assert!(
        disposable_unix_only,
        "opt-in Claim test requires an isolated Unix-only PostgreSQL server"
    );
    admin
        .batch_execute(&format!(
            "CREATE ROLE {role} LOGIN;
             CREATE SCHEMA {schema};
             SET search_path TO {schema};"
        ))
        .unwrap();
    let _cleanup = DisposableSqlOwner {
        admin_dsn: dsn.clone(),
        schema: schema.clone(),
        role: role.clone(),
    };
    admin
        .batch_execute(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/sql/pg_fresh_epoch.sql"
        )))
        .unwrap();
    // Native writer epoch has physical cluster and timeline identity.
    let epoch = admin
        .query_one(
            "SELECT (SELECT system_identifier::text FROM pg_control_system()),
                    (SELECT timeline_id FROM pg_control_checkpoint())",
            &[],
        )
        .unwrap();
    let source_sha = "a".repeat(64);
    let digest = crate::pg_admission::pg_writer_epoch_digest(
        &source_sha,
        &epoch.get::<_, String>(0),
        epoch.get::<_, i32>(1),
    );
    admin
        .execute(
            "INSERT INTO _stage_control(id,state,source_sha256,promotion_allowed)
             VALUES('source','QUALIFIED_WRITER',$1,true),
                   ('epoch','QUALIFIED_EPOCH',$2,true)",
            &[&source_sha, &digest],
        )
        .unwrap();
    admin
        .batch_execute(&format!(
            "GRANT USAGE ON SCHEMA {schema} TO {role};
             GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {schema} TO {role};
             REVOKE ALL ON TABLE _stage_control FROM {role};
             GRANT SELECT,UPDATE(id) ON TABLE _stage_control TO {role};
             GRANT pg_monitor TO {role};"
        ))
        .unwrap();
    let app_dsn = format!("{dsn} user={role}");
    let root = TempDir::new().unwrap();
    let repo = root.path().join("source");
    fs::create_dir(&repo).unwrap();
    git(&repo, &["init", "-q"]);
    fs::write(repo.join("README.md"), "workspace pin physical fixture\n").unwrap();
    fs::write(
        repo.join(".gitignore"),
        ".pytest_cache/\nignored_results/\n",
    )
    .unwrap();
    git(&repo, &["add", "README.md", ".gitignore"]);
    git(&repo, &["commit", "-qm", "origin"]);
    let head = git(&repo, &["rev-parse", "HEAD"]);
    let config = UniversalExecutorConfig {
        store_root: root.path().join("runtime-store"),
        workspace_root: None,
        workspace_uid: None,
        workspace_gid: None,
        runner_path: Some("/usr/bin/true".into()),
        allowed_executable_roots: vec!["/usr/bin".into()],
        max_runtime_ms: 10000,
        max_output_bytes: 1024 * 1024,
    };
    let rt = PgRuntime::new(PgRuntimeConfig {
        contained_payload_path: Default::default(),
        dsn: app_dsn.clone(),
        schema: schema.clone(),
        source_sha256: source_sha.clone(),
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        executor: config.clone(),
        workspace_headroom: vec![],
    })
    .expect("real qualified app role and Runtime PG epoch");
    // New combined birth: the existing native OPENING intent is not an
    // executable/closable Workspace. An ordinary open or changed claim key
    // cannot publish a crash-interrupted Claim-bound opening.
    let birth = GitWorkspaceCreateRequest {
        schema_version: 1,
        workspace_id: "ws-claim-atomic-birth".into(),
        source_repo: repo.to_string_lossy().into_owned(),
        source_revision: head.clone(),
    };
    let owner = "principal:atomic-birth";
    let key = "request:atomic-birth";
    let run = "run:atomic-birth";
    let identity = super::admission::claim_birth_identity(owner, &birth, key, run);
    let prepared = universal::prepare_git_workspace_record(&config, &birth, Some(&identity))
        .expect("physical Git effect before PG Claim commit");
    assert!(Path::new(&prepared.workspace_path).is_dir());
    assert!(universal::load_workspace_record(&config, &birth.workspace_id).is_err());
    assert!(rt.open_workspace(&birth).is_err());
    assert!(rt
        .open_workspace_with_claim(owner, &birth, "request:wrong-birth", run)
        .is_err());
    let opened = rt
        .open_workspace_with_claim(owner, &birth, key, run)
        .expect("recover original opening, commit Claim before publish");
    assert_eq!(opened.workspace_id, birth.workspace_id);
    let held = rt
        .get_workspace_claim(
            owner,
            &WorkspaceClaimKeyRequest {
                schema_version: 1,
                client_request_id: key.into(),
            },
        )
        .expect("independent PG Claim readback");
    assert_eq!(held.state, "held");
    let digest = universal::workspace_source_state_digest(&config, &birth.workspace_id).unwrap();
    assert_eq!(held.source_state_digest_at_reserve, digest);
    let close = WorkspaceCloseRequest {
        schema_version: 1,
        workspace_id: birth.workspace_id.clone(),
        force: false,
        consumer_released: true,
        expected_source_state_digest: Some(digest),
        age24_fence: None,
    };
    assert_eq!(
        rt.close_workspace(&close).unwrap_err().code,
        RuntimeErrorCode::ConcurrencyLimit
    );
    assert!(rt
        .open_workspace_with_claim(owner, &birth, key, run)
        .is_err());
    assert_eq!(
        rt.get_workspace_claim(
            owner,
            &WorkspaceClaimKeyRequest {
                schema_version: 1,
                client_request_id: key.into(),
            }
        )
        .unwrap()
        .claim_id,
        held.claim_id
    );
    // Test-only isolated core release: this does NOT qualify the production
    // MCP finalizer ingress or grant Domain/NoFutureSpawn authority.
    rt.release_workspace_claim(
        owner,
        &WorkspaceClaimKeyRequest {
            schema_version: 1,
            client_request_id: key.into(),
        },
    )
    .unwrap();
    assert!(rt.close_workspace(&close).unwrap().removed);

    // Second crash boundary: native Claim is committed, but the original
    // OPENING identity has not yet been published. Reuse that exact row.
    let pending = GitWorkspaceCreateRequest {
        schema_version: 1,
        workspace_id: "ws-claim-committed-before-open".into(),
        source_repo: repo.to_string_lossy().into_owned(),
        source_revision: head.clone(),
    };
    let pending_key = "request:committed-before-open";
    let pending_identity =
        super::admission::claim_birth_identity(owner, &pending, pending_key, run);
    let prepared =
        universal::prepare_git_workspace_record(&config, &pending, Some(&pending_identity))
            .expect("native prepared but not published");
    let physical_digest =
        universal::workspace_source_state_digest_at(Path::new(&prepared.workspace_path)).unwrap();
    let reserve = WorkspaceClaimReserveRequest {
        schema_version: 1,
        workspace_id: pending.workspace_id.clone(),
        client_request_id: pending_key.into(),
        run_ref: run.into(),
        expected_source_state_digest: physical_digest.clone(),
    };
    let mut db = rt.store().unwrap();
    let mut tx = rt.begin_workspace_effect_tx(&mut db).unwrap();
    let store_root = config
        .canonical_store_root()
        .unwrap()
        .to_string_lossy()
        .into_owned();
    let committed = super::admission::insert_held_claim(
        &mut tx,
        owner,
        &reserve,
        &store_root,
        &prepared,
        &physical_digest,
    )
    .unwrap();
    tx.commit().unwrap();
    assert!(universal::load_workspace_record(&config, &pending.workspace_id).is_err());
    assert!(rt.open_workspace(&pending).is_err());
    assert!(rt
        .open_workspace_with_claim(owner, &pending, pending_key, "run:wrong")
        .is_err());
    rt.open_workspace_with_claim(owner, &pending, pending_key, run)
        .unwrap();
    let observed = rt
        .get_workspace_claim(
            owner,
            &WorkspaceClaimKeyRequest {
                schema_version: 1,
                client_request_id: pending_key.into(),
            },
        )
        .unwrap();
    assert_eq!(observed.claim_id, committed.claim_id);
    assert_eq!(observed.state, "held");
    let pending_close = WorkspaceCloseRequest {
        schema_version: 1,
        workspace_id: pending.workspace_id.clone(),
        force: false,
        consumer_released: true,
        expected_source_state_digest: Some(physical_digest),
        age24_fence: None,
    };
    assert_eq!(
        rt.close_workspace(&pending_close).unwrap_err().code,
        RuntimeErrorCode::ConcurrencyLimit
    );
    // Isolated PG fixture only; production release remains disabled.
    rt.release_workspace_claim(
        owner,
        &WorkspaceClaimKeyRequest {
            schema_version: 1,
            client_request_id: pending_key.into(),
        },
    )
    .unwrap();
    assert!(rt.close_workspace(&pending_close).unwrap().removed);

    let workspace_id = "ws-claim-real-git";
    rt.open_workspace(&GitWorkspaceCreateRequest {
        schema_version: 1,
        workspace_id: workspace_id.to_string(),
        source_repo: repo.to_string_lossy().into_owned(),
        source_revision: head,
    })
    .expect("native OPEN record with actual Git worktree");
    let exact = universal::workspace_source_state_digest(&config, workspace_id).unwrap();
    // A source-clean worktree may still have files that non-force close protects.
    let state_request = crate::runtime::RuntimeWorkspaceGetRequest {
        schema_version: 1,
        workspace_id: workspace_id.into(),
    };
    let clean = rt.get_workspace(&state_request).unwrap();
    assert_eq!(clean["dirty"], false);
    assert_eq!(
        clean["closeObservation"],
        serde_json::json!({"kind":"recheck_at_close"})
    );
    let checkout = config.workspace_path(workspace_id);
    for name in [".pytest_cache", "ignored_results"] {
        fs::create_dir(checkout.join(name)).unwrap();
        fs::write(checkout.join(name).join("result"), "fixture data").unwrap();
    }
    let blocked = rt.get_workspace(&state_request).unwrap();
    assert_eq!(blocked["dirty"], false);
    assert_eq!(
        blocked["closeObservation"],
        serde_json::json!({
            "kind":"blocked", "blockers":["ignored_paths"], "pathsTruncated":false
        })
    );
    assert_eq!(blocked["sourceStateDigest"], clean["sourceStateDigest"]);
    let paths = blocked["closeBlockedPaths"]
        .as_array()
        .expect("exact close file blockers");
    assert!(paths.iter().any(|v| v.as_str() == Some(".pytest_cache/")));
    assert!(paths.iter().any(|v| v.as_str() == Some("ignored_results/")));
    let close_probe = WorkspaceCloseRequest {
        age24_fence: None,
        schema_version: 1,
        workspace_id: workspace_id.into(),
        force: false,
        consumer_released: true,
        expected_source_state_digest: Some(exact.clone()),
    };
    let rejected = rt.close_workspace(&close_probe).unwrap_err();
    assert!(rejected.message.contains(".pytest_cache/"));
    assert!(rejected.message.contains("ignored_results/"));
    assert!(checkout.join("ignored_results/result").is_file());
    // Exactly twenty is a full sample. An ellipsis is also a legal filename.
    for i in 0..17 {
        fs::write(checkout.join(format!("sample-{i}")), "").unwrap();
    }
    fs::write(checkout.join("…"), "").unwrap();
    let full = rt.get_workspace(&state_request).unwrap();
    assert_eq!(full["closeBlockedPaths"].as_array().unwrap().len(), 20);
    assert_eq!(
        full["closeObservation"],
        serde_json::json!({
            "kind":"blocked", "blockers":["untracked_paths","ignored_paths"], "pathsTruncated":false
        })
    );
    fs::write(checkout.join("sample-17"), "").unwrap();
    let more = rt.get_workspace(&state_request).unwrap();
    assert_eq!(more["closeBlockedPaths"].as_array().unwrap().len(), 20);
    assert_eq!(more["closeObservation"]["pathsTruncated"], true);
    for i in 0..18 {
        fs::remove_file(checkout.join(format!("sample-{i}"))).unwrap();
    }
    fs::remove_file(checkout.join("…")).unwrap();
    fs::remove_dir_all(checkout.join(".pytest_cache")).unwrap();
    fs::remove_dir_all(checkout.join("ignored_results")).unwrap();
    assert_eq!(
        rt.get_workspace(&state_request).unwrap()["closeBlockedPaths"],
        serde_json::json!([])
    );

    // Staged data can differ even when the working copy equals HEAD.
    let path = checkout.join("README.md");
    let original = fs::read(&path).unwrap();
    fs::write(&path, "index-only edit").unwrap();
    git(&checkout, &["add", "README.md"]);
    fs::write(&path, original).unwrap();
    let staged = rt.get_workspace(&state_request).unwrap();
    assert_eq!(staged["dirty"], true);
    assert_eq!(
        staged["closeObservation"]["blockers"],
        serde_json::json!(["tracked_paths"])
    );
    assert_eq!(
        staged["closeBlockedPaths"],
        serde_json::json!(["README.md"])
    );
    let staged_close = WorkspaceCloseRequest {
        expected_source_state_digest: Some(staged["sourceStateDigest"].as_str().unwrap().into()),
        ..close_probe.clone()
    };
    assert_eq!(
        rt.close_workspace(&staged_close).unwrap_err().code,
        RuntimeErrorCode::WorkspaceDirty
    );
    assert_eq!(git(&checkout, &["show", ":README.md"]), "index-only edit");
    git(&checkout, &["restore", "--staged", "--", "README.md"]);

    let req = WorkspaceClaimReserveRequest {
        schema_version: 1,
        workspace_id: workspace_id.into(),
        client_request_id: "caller-claim-1".into(),
        run_ref: "harness-run-A".into(),
        expected_source_state_digest: exact.clone(),
    };
    let claim = rt
        .reserve_workspace_claim("disposable-principal", &req)
        .unwrap();
    assert_eq!(claim.state, "held");
    let pinned = rt.get_workspace(&state_request).unwrap();
    for field in [
        "dirty",
        "sourceStateDigest",
        "activeJobIds",
        "closeBlockedPaths",
    ] {
        assert_eq!(pinned[field], clean[field]);
    }
    assert_eq!(
        pinned["closeObservation"],
        serde_json::json!({
            "kind":"blocked", "blockers":["held_claim"], "pathsTruncated":false
        })
    );
    assert!(matches!(
        rt.close_workspace(&close_probe),
        Err(RuntimeError {
            code: RuntimeErrorCode::ConcurrencyLimit,
            ..
        })
    ));
    let replay = rt
        .reserve_workspace_claim("disposable-principal", &req)
        .unwrap();
    assert_eq!(
        replay.claim_id, claim.claim_id,
        "exact request reuses durable claim"
    );
    let key = WorkspaceClaimKeyRequest {
        schema_version: 1,
        client_request_id: req.client_request_id.clone(),
    };
    assert_eq!(
        rt.get_workspace_claim("disposable-principal", &key)
            .unwrap()
            .claim_id,
        claim.claim_id,
        "response-loss readback uses same key"
    );
    let different = WorkspaceClaimReserveRequest {
        run_ref: "harness-run-B".into(),
        ..req.clone()
    };
    assert!(matches!(
        rt.reserve_workspace_claim("disposable-principal", &different),
        Err(RuntimeError {
            code: RuntimeErrorCode::IdempotencyConflict,
            ..
        })
    ));

    // A normal coding Run changes the Git source. A persistent Run claim
    // binds the original physical Workspace, NOT the mutable source hash.
    // The original source digest is only the admission-time CAS witness.
    let checkout = config.workspace_path(workspace_id);
    fs::write(
        checkout.join("README.md"),
        b"committed coding edit after HOLD\n",
    )
    .unwrap();
    git(&checkout, &["add", "README.md"]);
    git(
        &checkout,
        &["commit", "-qm", "coding result after held claim"],
    );
    let edited_digest = universal::workspace_source_state_digest(&config, workspace_id)
        .expect("current source after real native Git edit");
    assert_ne!(exact, edited_digest);
    let after_edit = rt
        .get_workspace_claim("disposable-principal", &key)
        .unwrap();
    assert_eq!(after_edit.claim_id, claim.claim_id);
    assert_eq!(after_edit.state, "held");
    assert_eq!(after_edit.source_state_digest_at_reserve, exact);
    assert!(
        matches!(
            rt.reserve_workspace_claim(
                "disposable-principal",
                &WorkspaceClaimReserveRequest {
                    expected_source_state_digest: edited_digest.clone(),
                    ..req.clone()
                }
            ),
            Err(RuntimeError {
                code: RuntimeErrorCode::IdempotencyConflict,
                ..
            })
        ),
        "same Run must GET its original claim, never re-reserve with a moving Git digest"
    );

    // Two independent logical Runs share one physical Workspace. Releasing
    // Run A may not delete Run B's still-PAUSED physical substrate.
    let other_request = WorkspaceClaimReserveRequest {
        client_request_id: "caller-claim-B".into(),
        run_ref: "harness-run-B".into(),
        expected_source_state_digest: edited_digest.clone(),
        ..req.clone()
    };
    let other_claim = rt
        .reserve_workspace_claim("disposable-principal", &other_request)
        .unwrap();
    assert_eq!(other_claim.state, "held");
    // A cache-only transaction must respect both paused Claims, even
    // when it does not touch source or artifacts. Use a real settled Job.
    #[cfg(target_os = "linux")]
    let cache_fixture = {
        let old: i64 = admin
            .query_one(
                "SELECT (EXTRACT(EPOCH FROM clock_timestamp())*1000)::bigint - 18000000",
                &[],
            )
            .unwrap()
            .get(0);
        admin.execute(
            "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,execution_plan_digest,created_at_ms,desired_state,resolution)
             VALUES('cache-job','test','cache-request','request','operation',$1,'{}','{}','plan',$2,'run','succeeded')",
            &[&workspace_id,&old],
        ).unwrap();
        admin.execute(
            "INSERT INTO attempts(attempt_id,job_id,attempt_number,state,termination_intent,launch_token_digest,bundle_path,unit_name,created_at_ms,finished_at_ms,result_digest)
             VALUES('cache-attempt','cache-job',1,'succeeded','natural','launch','test','unit',$1,$1,'result')",
            &[&old],
        ).unwrap();
        admin.execute(
            "INSERT INTO concurrency_reservations(reservation_id,attempt_id,global_limit,state,acquired_at_ms,state_observed_at_ms,released_at_ms)
             VALUES('cache-res','cache-attempt',1,'released',$1,$1,$1)",
            &[&old],
        ).unwrap();
        let live = config
            .workspace_build_cache_path(workspace_id)
            .join("cargo/debug/incremental");
        let session = live.join("fixture-123abc/s-123abc-456def-789ghi");
        fs::create_dir_all(&session).unwrap();
        fs::write(session.join("dep-graph.bin"), b"rebuildable graph").unwrap();
        let binary = live.parent().unwrap().join("keep-binary");
        fs::write(&binary, b"keep adjacent binary").unwrap();
        let operation = Uuid::now_v7();
        let edited_head = git(&checkout, &["rev-parse", "HEAD"]);
        assert!(matches!(
            rt.detach_incremental_cache(
                workspace_id,
                &edited_head,
                &edited_digest,
                operation,
                |_| panic!("held claim must block before process observation")
            ),
            Err(RuntimeError {
                code: RuntimeErrorCode::ConcurrencyLimit,
                ..
            })
        ));
        assert!(live.is_dir());
        (operation, live, binary, edited_head, edited_digest.clone())
    };

    let other_key = WorkspaceClaimKeyRequest {
        schema_version: 1,
        client_request_id: other_request.client_request_id.clone(),
    };
    let close = WorkspaceCloseRequest {
        age24_fence: None,
        schema_version: 1,
        workspace_id: workspace_id.into(),
        force: false,
        consumer_released: true,
        expected_source_state_digest: Some(edited_digest),
    };
    assert!(
        matches!(
            rt.close_workspace(&close),
            Err(RuntimeError {
                code: RuntimeErrorCode::ConcurrencyLimit,
                ..
            })
        ),
        "caller consumerReleased=true cannot override both held logical Runs"
    );
    assert_eq!(
        rt.release_workspace_claim("disposable-principal", &key)
            .unwrap()
            .state,
        "released"
    );
    assert_eq!(
        rt.release_workspace_claim("disposable-principal", &key)
            .unwrap()
            .state,
        "released",
        "release response-loss replay is idempotent"
    );
    assert!(
        matches!(
            rt.close_workspace(&close),
            Err(RuntimeError {
                code: RuntimeErrorCode::ConcurrencyLimit,
                ..
            })
        ),
        "Run B remains held even after Run A releases"
    );
    assert_eq!(
        rt.get_workspace_claim("disposable-principal", &other_key)
            .unwrap()
            .claim_id,
        other_claim.claim_id,
    );
    assert_eq!(
        rt.release_workspace_claim("disposable-principal", &other_key)
            .unwrap()
            .state,
        "released"
    );
    #[cfg(target_os = "linux")]
    {
        let (operation, live, binary, edited_head, edited_digest) = cache_fixture;
        // PG unsettled Job and external physical consumer each block effects.
        admin.execute("UPDATE concurrency_reservations SET state='held_orphaned' WHERE reservation_id='cache-res'",&[]).unwrap();
        assert!(rt
            .detach_incremental_cache(
                workspace_id,
                &edited_head,
                &edited_digest,
                operation,
                |_| panic!("held reservation must block before process observation")
            )
            .is_err());
        admin.execute("UPDATE concurrency_reservations SET state='released' WHERE reservation_id='cache-res'",&[]).unwrap();
        assert!(rt
            .detach_incremental_cache(
                workspace_id,
                &edited_head,
                &edited_digest,
                operation,
                |_| Err(io("physical consumer still present"))
            )
            .is_err());
        assert!(live.is_dir());
        // Physical observation callback is a controlled fixture. The native
        // PG, filesystem, immutable markers and rename are real.
        let detached = rt
            .detach_incremental_cache(
                workspace_id,
                &edited_head,
                &edited_digest,
                operation,
                |_| Ok(()),
            )
            .unwrap();
        assert!(!live.exists());
        assert!(detached.is_dir());
        let journal = config
            .store_root
            .join("lifecycle-receipts")
            .join(format!("native-incremental-{operation}"));
        let plan = fs::read(journal.join("plan.json")).unwrap();
        assert_eq!(fs::read(journal.join("detached.json")).unwrap(), plan);
        // Emulate crash after rename before marker publication. Recreated
        // live bytes are not part of the old operation.
        fs::remove_file(journal.join("detached.json")).unwrap();
        fs::create_dir_all(&live).unwrap();
        fs::write(live.join("new-output"), b"new independent generation").unwrap();
        assert_eq!(
            rt.detach_incremental_cache(
                workspace_id,
                &edited_head,
                &edited_digest,
                operation,
                |_| Ok(())
            )
            .unwrap(),
            detached
        );
        assert_eq!(
            fs::read(live.join("new-output")).unwrap(),
            b"new independent generation"
        );
        assert!(rt
            .dispose_detached_incremental_cache(operation, |_| Err(io(
                "retained detached consumer"
            )))
            .is_err());
        assert!(detached.is_dir());
        rt.dispose_detached_incremental_cache(operation, |_| Ok(()))
            .unwrap();
        assert!(!detached.exists());
        assert_eq!(fs::read(&binary).unwrap(), b"keep adjacent binary");
        assert_eq!(fs::read(journal.join("result.json")).unwrap(), plan);
        // Emulate loss of completion publication after disposal. Replay
        // writes the result without touching regenerated live bytes.
        fs::remove_file(journal.join("result.json")).unwrap();
        rt.dispose_detached_incremental_cache(operation, |_| {
            panic!("absent detached path must not be rescanned")
        })
        .unwrap();
        rt.dispose_detached_incremental_cache(operation, |_| {
            panic!("completed replay must not rescan")
        })
        .unwrap();
        assert_eq!(
            fs::read(live.join("new-output")).unwrap(),
            b"new independent generation"
        );
        assert_eq!(fs::read(journal.join("result.json")).unwrap(), plan);
        // Completed operation recovery cannot be rebound to another source.
        assert!(rt
            .retire_incremental_cache(workspace_id, &edited_head, "sha256:other", operation)
            .is_err());
        // A new held Job may use the regenerated live cache, but replay of
        // the old already-disposed generation has no new physical effect.
        admin.execute("UPDATE concurrency_reservations SET state='held_orphaned' WHERE reservation_id='cache-res'",&[]).unwrap();
        let replay = rt
            .retire_incremental_cache(workspace_id, &edited_head, &edited_digest, operation)
            .unwrap();
        assert_eq!(replay["effect"], "evicted");
        admin.execute("UPDATE concurrency_reservations SET state='released' WHERE reservation_id='cache-res'",&[]).unwrap();
        assert_eq!(
            fs::read(live.join("new-output")).unwrap(),
            b"new independent generation"
        );

        // Exercise the actual public local-owner path with a real kernel FD,
        // not the injected observation callback used for crash-state tests.
        fs::remove_file(live.join("new-output")).unwrap();
        let session = live.join("fixture-123abc/s-123abc-456def-789ghi");
        fs::create_dir_all(&session).unwrap();
        let graph = session.join("dep-graph.bin");
        fs::write(&graph, b"second rebuildable generation").unwrap();
        let fd = fs::File::open(&graph).unwrap();
        let next_operation = Uuid::now_v7();
        let refusal = rt
            .retire_incremental_cache(workspace_id, &edited_head, &edited_digest, next_operation)
            .unwrap_err();
        assert!(
            format!("{refusal:?}").contains("observed an active cache process consumer"),
            "actual FD must be observed: {refusal:?}"
        );
        assert!(graph.is_file());
        drop(fd);
        let effect = rt
            .retire_incremental_cache(workspace_id, &edited_head, &edited_digest, next_operation)
            .unwrap_or_else(|error| {
                let class = match error.message.as_str() {
                    "CACHE_OS_OBSERVATION_PERMISSION_DENIED" => {
                        "CACHE_OS_OBSERVATION_PERMISSION_DENIED"
                    }
                    "CACHE_OS_OBSERVATION_IO" => "CACHE_OS_OBSERVATION_IO",
                    _ => match error.code.as_str() {
                        "REGISTRY_UNAVAILABLE" => "REGISTRY_UNAVAILABLE",
                        "REGISTRY_BUSY" => "REGISTRY_BUSY",
                        "WORKSPACE_BUSY" => "WORKSPACE_BUSY",
                        "IO_ERROR" => "IO_ERROR",
                        _ => "OTHER",
                    },
                };
                panic!("PG_CACHE_RETIRE_AFTER_DROP_FAILURE: {class}");
            });
        assert_eq!(effect["effect"], "evicted");
        assert!(!live.exists());
        assert_eq!(fs::read(&binary).unwrap(), b"keep adjacent binary");
        let next_journal = config
            .store_root
            .join("lifecycle-receipts")
            .join(format!("native-incremental-{next_operation}"));
        assert_eq!(
            fs::read(next_journal.join("plan.json")).unwrap(),
            fs::read(next_journal.join("result.json")).unwrap()
        );
        eprintln!("PUBLIC_CACHE_ENTRY_REAL_FD_REFUSAL_AND_DISPOSAL_PASS");

        // Deterministic real child-process death after native crate detach,
        // before disposal. No synthetic deletion of production receipts.
        let crate_name = "crash_fixture-0123456789abc";
        let crate_path = live.join(crate_name);
        let session = crate_path.join("s-123abc-456def-789ghi");
        fs::create_dir_all(&session).unwrap();
        fs::write(session.join("dep-graph.bin"), b"original graph").unwrap();
        fs::write(session.join("work-products.bin"), b"compiler products").unwrap();
        fs::write(session.join("abcdefghijklmnop.o"), b"\x7fELF").unwrap();
        let crash_op = Uuid::now_v7();
        let budget = 2u64 * 1024 * 1024 * 1024;
        let input = serde_json::json!({"dsn":app_dsn,"schema":schema,"source":source_sha,
            "store":config.store_root,"workspace":workspace_id,"head":edited_head,
            "digest":edited_digest,"operation":crash_op,"crate":crate_name,"budget":budget});
        let ready = config.store_root.join("postdetach-test-ready");
        let mut child = Command::new(std::env::current_exe().unwrap())
            .args([
                "--ignored",
                "runtime_owned_pin_prevents_close_and_rejects_postclose_birth",
                "--nocapture",
            ])
            .env("ORDIVON_TEST_CACHE_POSTDETACH_FIXTURE", input.to_string())
            // The parent qualifies the child's physical effect and SIGKILL.
            // Do not interleave the child's libtest stdout with the parent's receipt.
            .stdout(std::process::Stdio::null())
            .spawn()
            .unwrap();
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(15);
        let observed = loop {
            if ready.is_file() {
                break true;
            }
            if child.try_wait().unwrap().is_some() || std::time::Instant::now() >= deadline {
                break false;
            }
            thread::sleep(std::time::Duration::from_millis(10));
        };
        let _ = child.kill();
        let status = child.wait().unwrap();
        use std::os::unix::process::ExitStatusExt;
        assert!(
            observed && status.signal() == Some(libc::SIGKILL),
            "child must be killed after committed native detach"
        );
        let detached = std::path::PathBuf::from(fs::read_to_string(&ready).unwrap());
        let journal = config
            .store_root
            .join("lifecycle-receipts")
            .join(format!("native-incremental-{crash_op}"));
        assert!(detached.is_dir() && !crate_path.exists());
        assert_eq!(
            fs::read(journal.join("plan.json")).unwrap(),
            fs::read(journal.join("detached.json")).unwrap()
        );
        assert!(!journal.join("result.json").exists());
        fs::create_dir_all(&crate_path).unwrap();
        fs::write(
            crate_path.join("new-generation"),
            b"preserve newly generated content",
        )
        .unwrap();
        let resumed = rt
            .retire_incremental_crate(
                workspace_id,
                &edited_head,
                &edited_digest,
                crash_op,
                crate_name,
                budget,
            )
            .unwrap();
        assert_eq!(resumed["effect"], "evicted");
        assert!(!detached.exists());
        assert_eq!(
            fs::read(crate_path.join("new-generation")).unwrap(),
            b"preserve newly generated content"
        );
        assert_eq!(
            fs::read(journal.join("plan.json")).unwrap(),
            fs::read(journal.join("result.json")).unwrap()
        );
        assert_eq!(
            rt.retire_incremental_crate(
                workspace_id,
                &edited_head,
                &edited_digest,
                crash_op,
                crate_name,
                budget
            )
            .unwrap(),
            resumed
        );
        eprintln!("REAL_SIGKILL_AFTER_COMMITTED_CRATE_DETACH_AND_REPLAY_PASS");

        assert_eq!(
            universal::workspace_source_state_digest(&config, workspace_id).unwrap(),
            edited_digest
        );
    }
    assert!(rt.close_workspace(&close).unwrap().removed);
    let after = WorkspaceClaimReserveRequest {
        client_request_id: "new-after-close".into(),
        run_ref: "new-harness-run".into(),
        ..req
    };
    assert!(
        rt.reserve_workspace_claim("disposable-principal", &after)
            .is_err(),
        "Native CLOSED tombstone must reject a born-after-close logical Run"
    );

    // Real interleaving: concurrent Reserve and NativeClose cannot BOTH
    // succeed because they share Runtime's own database advisory lock.
    let race_id = "ws-claim-race";
    rt.open_workspace(&GitWorkspaceCreateRequest {
        schema_version: 1,
        workspace_id: race_id.into(),
        source_repo: repo.to_string_lossy().into_owned(),
        source_revision: git(&repo, &["rev-parse", "HEAD"]),
    })
    .unwrap();
    let race_digest = universal::workspace_source_state_digest(&config, race_id).unwrap();
    let barrier = Arc::new(Barrier::new(3));
    let rt1 = rt.clone();
    let b1 = barrier.clone();
    let reserve = thread::spawn(move || {
        b1.wait();
        rt1.reserve_workspace_claim(
            "disposable-principal",
            &WorkspaceClaimReserveRequest {
                schema_version: 1,
                workspace_id: race_id.into(),
                client_request_id: "race-reserve".into(),
                run_ref: "race-run".into(),
                expected_source_state_digest: race_digest,
            },
        )
        .is_ok()
    });
    let rt2 = rt.clone();
    let b2 = barrier.clone();
    let close_race = thread::spawn(move || {
        b2.wait();
        rt2.close_workspace(&WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: 1,
            workspace_id: race_id.into(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        })
        .is_ok()
    });
    barrier.wait();
    let reserved = reserve.join().unwrap();
    let closed = close_race.join().unwrap();
    assert_ne!(reserved, closed, "exactly one of conflicting effects wins");
    if reserved {
        rt.release_workspace_claim(
            "disposable-principal",
            &WorkspaceClaimKeyRequest {
                schema_version: 1,
                client_request_id: "race-reserve".into(),
            },
        )
        .unwrap();
        rt.close_workspace(&WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: 1,
            workspace_id: race_id.into(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        })
        .unwrap();
    }
    // Same Runtime PostgreSQL schema, DIFFERENT physical Store roots, and
    // exactly the same bare Workspace ID. A claim in Store B must not
    // globally block Store A, and a principal cannot get/release a B
    // claim through an A Runtime handle.
    let other = UniversalExecutorConfig {
        store_root: root.path().join("other-physical-runtime-store"),
        ..config.clone()
    };
    let second = PgRuntime::new(PgRuntimeConfig {
        contained_payload_path: Default::default(),
        dsn: app_dsn,
        schema: schema.clone(),
        source_sha256: source_sha,
        harness_spawn_dsn_file: None,
        harness_issuer_schema: None,
        harness_dispatch_issuer: None,
        executor: other.clone(),
        workspace_headroom: vec![],
    })
    .unwrap();
    let shared_id = "ws-claim-scope-identical-id";
    let original = git(&repo, &["rev-parse", "HEAD"]);
    for runtime in [&rt, &second] {
        runtime
            .open_workspace(&GitWorkspaceCreateRequest {
                schema_version: 1,
                workspace_id: shared_id.to_string(),
                source_repo: repo.to_string_lossy().into_owned(),
                source_revision: original.clone(),
            })
            .unwrap();
    }
    let second_digest = universal::workspace_source_state_digest(&other, shared_id).unwrap();
    let scoped_request = WorkspaceClaimReserveRequest {
        schema_version: 1,
        workspace_id: shared_id.into(),
        client_request_id: "same-request-scope-test".into(),
        run_ref: "same-run-ref-test".into(),
        expected_source_state_digest: second_digest,
    };
    assert_eq!(
        second
            .reserve_workspace_claim("disposable-principal", &scoped_request)
            .unwrap()
            .state,
        "held"
    );
    let scoped_key = WorkspaceClaimKeyRequest {
        schema_version: 1,
        client_request_id: scoped_request.client_request_id.clone(),
    };
    assert!(
        rt.get_workspace_claim("disposable-principal", &scoped_key)
            .is_err(),
        "a foreign Store's claim must not be readable through the same PG role"
    );
    assert!(
        rt.release_workspace_claim("disposable-principal", &scoped_key)
            .is_err(),
        "a foreign Store's claim must not be released through the same PG role"
    );
    assert!(
        matches!(
            rt.reserve_workspace_claim("disposable-principal", &scoped_request),
            Err(RuntimeError {
                code: RuntimeErrorCode::IdempotencyConflict,
                ..
            })
        ),
        "same principal/request may not be replayed against a new store"
    );
    rt.close_workspace(&WorkspaceCloseRequest {
        age24_fence: None,
        schema_version: 1,
        workspace_id: shared_id.into(),
        force: false,
        consumer_released: true,
        expected_source_state_digest: None,
    })
    .unwrap();
    assert!(
        matches!(
            second.close_workspace(&WorkspaceCloseRequest {
                age24_fence: None,
                schema_version: 1,
                workspace_id: shared_id.into(),
                force: false,
                consumer_released: true,
                expected_source_state_digest: None
            }),
            Err(RuntimeError {
                code: RuntimeErrorCode::ConcurrencyLimit,
                ..
            })
        ),
        "Store B native Workspace remains protected by its own held claim"
    );
    second
        .release_workspace_claim("disposable-principal", &scoped_key)
        .unwrap();
    second
        .close_workspace(&WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: 1,
            workspace_id: shared_id.into(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        })
        .unwrap();
    drop(second);
    drop(rt);
    drop(admin);
}
