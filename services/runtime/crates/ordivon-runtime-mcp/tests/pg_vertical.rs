#![cfg(all(feature = "postgres-runtime", target_os = "linux"))]
use postgres::{Client, NoTls};
use serde_json::{json, Value};
use std::{
    fs,
    os::unix::{
        fs::{MetadataExt, PermissionsExt},
        process::CommandExt,
    },
    path::PathBuf,
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant},
};
use uuid::Uuid;

// A native PostgreSQL disposable cluster, Unix socket only. No production DSN is accepted.
struct Fixture {
    root: PathBuf,
    pg: Child,
    endpoint: Option<Child>,
    db: Client,
    /// Opt in only for an E2E test that executes a sibling native systemd Unit
    /// across Cargo's private sandbox mount. Other fixtures are unchanged.
    host_visible_test_runner: bool,
    /// Opt in only for disposable Harness-issuer dispatch tests.
    harness_dispatch_test: bool,
    /// Permit only the original Run's native Runtime Workspace Claim. There
    /// is intentionally no foreign Harness Schema or issuer SQL function.
    claim_only_profile: bool,
    harness_schema_override: Option<String>,
    // Only the contained-native tests install disposable nonroot payload ownership.
    // Original other PostgreSQL18 fixtures preserve historical owner behavior.
    contained_nonroot_test: bool,
    ordinary_contained_only: bool,
}
impl Fixture {
    fn new() -> Self {
        Self::new_with_fsync(false)
    }

    fn new_with_fsync(durable: bool) -> Self {
        let root =
            PathBuf::from("/var/tmp").join(format!("runtime-pg-mcp-{}", Uuid::now_v7().simple()));
        fs::create_dir(&root).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o777)).unwrap();
        let unprivileged = |c: &mut Command| {
            if fs::metadata("/proc/self").unwrap().uid() == 0 {
                c.uid(65534).gid(65534);
            }
        };
        let mut init = Command::new("initdb");
        init.args([
            "-A",
            "trust",
            "-U",
            "postgres",
            "--no-locale",
            "--encoding=UTF8",
            "-D",
        ])
        .arg(root.join("data"));
        unprivileged(&mut init);
        let output = init.output().expect("native initdb installed");
        assert!(
            output.status.success(),
            "initdb: {}",
            String::from_utf8_lossy(&output.stderr)
        );
        let mut launch = Command::new("postgres");
        launch
            .arg("-D")
            .arg(root.join("data"))
            .arg("-k")
            .arg(&root)
            .args([
                "-h",
                "",
                "-p",
                "5432",
                "-c",
                if durable { "fsync=on" } else { "fsync=off" },
                "-c",
                "dynamic_shared_memory_type=mmap",
            ]);
        unprivileged(&mut launch);
        let log = fs::File::create(root.join("postgres.log")).unwrap();
        launch.stdout(log.try_clone().unwrap()).stderr(log);
        let mut pg = launch.spawn().unwrap();
        let dsn = format!("host={} user=postgres dbname=postgres", root.display());
        let deadline = Instant::now() + Duration::from_secs(10);
        let mut db = loop {
            match Client::connect(&dsn, NoTls) {
                Ok(c) => break c,
                Err(e) => {
                    assert!(
                        Instant::now() < deadline,
                        "PG startup: {e}; {:?}",
                        pg.try_wait()
                    );
                    thread::sleep(Duration::from_millis(50));
                }
            }
        };
        // Multiple isolated PG fixtures run as the same disposable nobody
        // identity. POSIX dynamic shared-memory segments can be removed by
        // unrelated fixture teardown; only this test-owned PostgreSQL process
        // must choose the mature mmap debugging carrier.
        let dsm: String = db
            .query_one("SHOW dynamic_shared_memory_type", &[])
            .unwrap()
            .get(0);
        assert_eq!(
            dsm, "mmap",
            "disposable PG must not share POSIX DSM lifetime"
        );
        db.batch_execute("CREATE SCHEMA fresh; SET search_path TO fresh")
            .unwrap();
        db.batch_execute(include_str!(
            "../../ordivon-runtime-core/sql/pg_fresh_epoch.sql"
        ))
        .unwrap();
        db.execute(
            "INSERT INTO _stage_control VALUES('source','QUALIFIED_WRITER',$1,true)",
            &[&"a".repeat(64)],
        )
        .unwrap();
        let physical = db.query_one(
            "SELECT (SELECT system_identifier::text FROM pg_control_system()),                     (SELECT timeline_id FROM pg_control_checkpoint())", &[],
        ).unwrap();
        let digest = ordivon_runtime_core::pg_admission::pg_writer_epoch_digest(
            &"a".repeat(64),
            &physical.get::<_, String>(0),
            physical.get::<_, i32>(1),
        );
        db.execute(
            "INSERT INTO _stage_control VALUES('epoch','QUALIFIED_EPOCH',$1,true)",
            &[&digest],
        )
        .unwrap();
        // A disposable native PG operator owns this schema, while the
        // application role may lock the control row but not promote itself.
        db.batch_execute(
            "CREATE ROLE runtime_app LOGIN;
             GRANT USAGE ON SCHEMA fresh TO runtime_app;
             GRANT ALL ON ALL TABLES IN SCHEMA fresh TO runtime_app;
             REVOKE ALL ON fresh._stage_control FROM runtime_app;
             GRANT SELECT, UPDATE(id) ON fresh._stage_control TO runtime_app;",
        )
        .unwrap();
        let can_promote: bool = db.query_one(
            "SELECT has_column_privilege('runtime_app','fresh._stage_control','promotion_allowed','UPDATE')",
            &[],
        ).unwrap().get(0);
        assert!(!can_promote, "test app role has operator writer authority");
        assert_eq!(
            db.query_one("SELECT count(*) FROM jobs", &[])
                .unwrap()
                .get::<_, i64>(0),
            0
        );
        Self {
            root,
            pg,
            endpoint: None,
            db,
            host_visible_test_runner: false,
            harness_dispatch_test: false,
            claim_only_profile: false,
            harness_schema_override: None,
            contained_nonroot_test: false,
            ordinary_contained_only: false,
        }
    }
    fn endpoint(&mut self) -> String {
        self.endpoint_for_principal("pg-consumer")
    }
    fn endpoint_for_principal(&mut self, principal: &str) -> String {
        self.endpoint_with_release(principal, false)
    }
    fn endpoint_with_release(&mut self, principal: &str, qualified_release: bool) -> String {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let bind = listener.local_addr().unwrap();
        drop(listener);
        // Cargo builds the existing Core runner when this test is run with --workspace.
        let runner = std::env::current_exe()
            .unwrap()
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .join("ordivon-runtime-runner");
        assert!(
            runner.is_file(),
            "run cargo test --workspace to build the native runner: {}",
            runner.display()
        );
        let runner = if self.host_visible_test_runner {
            // An actual sibling systemd unit cannot execute through Cargo's
            // private source mount. Copy only this disposable Fixture binary
            // into the same private PG test root; never touch installed units.
            let test_runner = self.root.join("ordivon-runtime-runner");
            // This fixture may restart its PG endpoint while the previous
            // native Runner still owns the disposable executable. Re-copying
            // that same executing inode would fail with ETXTBSY, so reuse its
            // exact verified bytes instead of attempting an unsafe overwrite.
            match fs::symlink_metadata(&test_runner) {
                Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
                    fs::copy(&runner, &test_runner).unwrap();
                    fs::set_permissions(&test_runner, fs::Permissions::from_mode(0o755)).unwrap();
                }
                Ok(meta) if meta.file_type().is_file() => {
                    assert_eq!(
                        fs::read(&test_runner).unwrap(),
                        fs::read(&runner).unwrap(),
                        "restarted PG endpoint cannot substitute a different Runner image"
                    );
                }
                other => panic!("disposable Runner copy path changed: {other:?}"),
            }
            test_runner
        } else {
            runner
        };
        let output = fs::File::create(self.root.join("endpoint.log")).unwrap();
        let mut endpoint = Command::new(env!("CARGO_BIN_EXE_ordivon-runtime-pg"));
        endpoint
            .env(
                "ORDIVON_PG_DSN",
                format!(
                    "host={} user=runtime_app dbname=postgres",
                    self.root.display()
                ),
            )
            .env("ORDIVON_PG_SCHEMA", "fresh")
            .env("ORDIVON_PG_SOURCE_SHA256", "a".repeat(64))
            .env("ORDIVON_PG_STORE_ROOT", self.root.join("store"))
            .env("ORDIVON_PG_RUNNER", runner)
            .env("ORDIVON_PG_EXECUTABLE_ROOTS_JSON", r#"["/usr/bin","/bin"]"#)
            .env("ORDIVON_PG_BIND", bind.to_string())
            .env("ORDIVON_PG_TOKEN", "p".repeat(32))
            .env("ORDIVON_PG_PRINCIPAL", principal)
            .stdout(Stdio::null())
            .stderr(output);
        if self.contained_nonroot_test || self.ordinary_contained_only {
            endpoint
                .env("ORDIVON_PG_WORKSPACE_UID", "65534")
                .env("ORDIVON_PG_WORKSPACE_GID", "65534");
        }
        if self.ordinary_contained_only {
            endpoint.env("ORDIVON_PG_ORDINARY_EXECUTION_PROFILE", "contained_local");
        } else {
            endpoint.env_remove("ORDIVON_PG_ORDINARY_EXECUTION_PROFILE");
        }
        if self.harness_dispatch_test || self.claim_only_profile {
            let token_file = self.root.join("r16-dedicated-harness-token");
            fs::write(&token_file, "h".repeat(48)).unwrap();
            fs::set_permissions(&token_file, fs::Permissions::from_mode(0o600)).unwrap();
            endpoint
                .env("ORDIVON_PG_HARNESS_TOKEN_FILE", token_file)
                .env("ORDIVON_PG_HARNESS_PRINCIPAL", "harness-dispatch-r16");
            if self.harness_dispatch_test {
                let private = self.root.join("issuer-receiver-private");
                fs::create_dir_all(&private).unwrap();
                fs::set_permissions(&private, fs::Permissions::from_mode(0o700)).unwrap();
                let dsn_file = private.join("dsn");
                fs::write(
                    &dsn_file,
                    format!(
                        "host={} user=runtime_app dbname=postgres",
                        self.root.display()
                    ),
                )
                .unwrap();
                fs::set_permissions(&dsn_file, fs::Permissions::from_mode(0o600)).unwrap();
                endpoint.env("ORDIVON_PG_DSN_FILE", dsn_file);
                endpoint.env(
                    "ORDIVON_PG_HARNESS_ISSUER_SCHEMA",
                    self.harness_schema_override
                        .as_deref()
                        .unwrap_or("r16_issuer"),
                );
            } else {
                // The explicit opposite of original Harness JobIssuer mode:
                // only Release/Reserve/GET, no cross-database issuer fixture.
                endpoint.env_remove("ORDIVON_PG_HARNESS_ISSUER_SCHEMA");
            }
        }
        if qualified_release {
            let source = self.root.join("release-source");
            let receipts = self.root.join("receipts");
            fs::create_dir(&source).unwrap();
            fs::create_dir(&receipts).unwrap();
            let operator = self.root.join("operator");
            fs::write(
                &operator,
                "#!/bin/sh
exit 0
",
            )
            .unwrap();
            self.db
                .execute(
                    "INSERT INTO fresh._stage_control VALUES ('release','QUALIFIED_RELEASE',$1,true)",
                    &[&"a".repeat(64)],
                )
                .unwrap();
            endpoint
                .env("ORDIVON_PG_RELEASE_SOURCE_REPO", &source)
                .env("ORDIVON_PG_RELEASE_OPERATOR_BIN", &operator)
                .env("ORDIVON_PG_RELEASE_RECEIPT_ROOT", &receipts)
                .env(
                    "ORDIVON_PG_RELEASE_DISPATCH_TIMER",
                    "ordivon-pg-disposable-test.timer",
                );
        }
        self.endpoint = Some(endpoint.spawn().unwrap());
        let deadline = Instant::now() + Duration::from_secs(10);
        while std::net::TcpStream::connect(bind).is_err() {
            assert!(
                Instant::now() < deadline,
                "endpoint startup failed: {}",
                fs::read_to_string(self.root.join("endpoint.log")).unwrap()
            );
            thread::sleep(Duration::from_millis(25));
        }
        format!("http://{bind}/mcp")
    }
    fn repo(&self) -> PathBuf {
        let repo = self.root.join("source");
        fs::create_dir(&repo).unwrap();
        for args in [
            vec!["init"],
            vec![
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "--allow-empty",
                "-m",
                "fresh",
            ],
        ] {
            assert!(Command::new("git")
                .arg("-C")
                .arg(&repo)
                .args(args)
                .output()
                .unwrap()
                .status
                .success());
        }
        repo
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        if let Some(child) = &mut self.endpoint {
            let _ = child.kill();
            let _ = child.wait();
        }
        let _ = self.pg.kill();
        let _ = self.pg.wait();
        let _ = fs::remove_dir_all(&self.root);
    }
}
fn rpc(url: &str, method: &str, params: Value) -> Value {
    tokio::runtime::Runtime::new().unwrap().block_on(async {
    let client=reqwest::Client::new();
    let mut request=client.post(url).bearer_auth("p".repeat(32)).header("Accept","application/json, text/event-stream").header("MCP-Protocol-Version","2026-07-28").header("Mcp-Method",method);
    if let Some(name)=params.get("name").and_then(Value::as_str) {request=request.header("Mcp-Name",name);}
    let mut params=params;
    if let Value::Object(ref mut object)=params {
        object.insert("_meta".into(),json!({"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{}}));
    }
    let response=request.json(&json!({"jsonrpc":"2.0","id":1,"method":method,"params":params})).send().await.unwrap();
    let status=response.status(); let body=response.text().await.unwrap();
    assert!(status.is_success(),"HTTP {status}: {body}");
    let message:Value=if body.starts_with("event:") || body.starts_with("data:") {serde_json::from_str(body.lines().find_map(|line|line.strip_prefix("data: ")).expect("SSE data")).unwrap()} else {serde_json::from_str(&body).unwrap()};
    assert!(message.get("error").is_none(),"{message}");
    message["result"].clone()
    })
}
fn call(url: &str, name: &str, args: Value) -> Value {
    let response = rpc(url, "tools/call", json!({"name":name,"arguments":args}));
    // This integration client consumes the committed identity, not a
    // transport success boolean. Only read/reconcile the SAME Job after
    // a qualified post-COMMIT 40001; no duplicate workspace.exec submission.
    if name == "workspace.exec" || name == "workspace.execPlan" {
        observe_committed_40001(url, response)
    } else {
        response
    }
}

/// An admitted Job's MCP response can encounter a *later* database
/// serialization abort while reconciling its native result. The consumer
/// must use the committed operationId to re-observe the SAME Job, never
/// resubmit the executable as a new request.
fn committed_40001_job_id(result: &Value) -> Option<&str> {
    let error = result.get("structuredContent")?.get("error")?;
    if result.get("isError")?.as_bool() != Some(true)
        || error.get("commitState")?.as_str() != Some("committed")
        || error.get("retryClass")?.as_str() != Some("reconcile_first")
        || !matches!(
            error.get("code")?.as_str()?,
            "REGISTRY_BUSY" | "REGISTRY_UNAVAILABLE"
        )
        || !error.get("message")?.as_str()?.contains("E40001")
    {
        return None;
    }
    error
        .get("operationId")?
        .as_str()
        .filter(|id| id.starts_with("job-") && id.len() > "job-".len())
}

fn observe_committed_40001(url: &str, original: Value) -> Value {
    let Some(job_id) = committed_40001_job_id(&original) else {
        return original;
    };
    let deadline = Instant::now() + Duration::from_secs(25);
    loop {
        // This is a different *read/observe* MCP operation. Do not invoke
        // workspace.exec again after its admission has already committed.
        let observed = call(
            url,
            "job.observe",
            json!({"jobId": job_id, "waitMs": 4000,
                "stdoutTailBytes":8192,"stderrTailBytes":8192}),
        );
        if observed["isError"] == true {
            assert_eq!(
                committed_40001_job_id(&observed),
                Some(job_id),
                "new or unqualified observation error: {observed}"
            );
        } else {
            assert_eq!(
                observed["structuredContent"]["jobId"], job_id,
                "readback must bind the original committed Job"
            );
            if observed["structuredContent"]["executionTerminal"] == true {
                return observed;
            }
        }
        assert!(
            Instant::now() < deadline,
            "committed 40001 Job did not converge: {observed}"
        );
        thread::sleep(Duration::from_millis(20));
    }
}


fn r16_raw_mcp_envelope(url: &str, bearer: &str, name: &str, args: Value) -> (u16, Value) {
    tokio::runtime::Runtime::new().unwrap().block_on(async {
        let client = reqwest::Client::new();
        let response = client
            .post(url)
            .bearer_auth(bearer)
            .header("Accept", "application/json, text/event-stream")
            .header("MCP-Protocol-Version", "2026-07-28")
            .header("Mcp-Method", "tools/call")
            .header("Mcp-Name", name)
            .json(&json!({
                "jsonrpc":"2.0","id":1,"method":"tools/call",
                "params":{"name":name,"arguments":args,
                    "_meta":{
                        "io.modelcontextprotocol/protocolVersion":"2026-07-28",
                        "io.modelcontextprotocol/clientCapabilities":{}
                    }
                }
            }))
            .send()
            .await
            .unwrap();
        let status = response.status().as_u16();
        let body = response.text().await.unwrap();
        if status != 200 {
            return (status, json!({"body":body}));
        }
        let message: Value = if body.starts_with("event:") || body.starts_with("data:") {
            serde_json::from_str(body.lines().find_map(|s| s.strip_prefix("data: ")).unwrap())
                .unwrap()
        } else {
            serde_json::from_str(&body).unwrap()
        };
        (status, message)
    })
}

fn r16_dedicated_call(url: &str, bearer: &str, name: &str, args: Value) -> (u16, Value) {
    let (status, envelope) = r16_raw_mcp_envelope(url, bearer, name, args);
    if status == 200 {
        (status, envelope["result"].clone())
    } else {
        (status, envelope)
    }
}


/// One test-only carrier for the original Harness issuer consumer.
fn original_harness_fixture_command() -> Command {
    let repo_root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../../");
    let script = repo_root.join("services/harness/tests/original_pg_issuer_native_fixture.py");
    let python = std::env::var("HARNESS_PG_PYTHON").unwrap_or_else(|_| "python3".into());
    let pythonpath = format!(
        "{}:{}",
        repo_root.join("services/harness/src").display(),
        repo_root.join("services/harness").display()
    );
    let mut command = Command::new(python);
    command.arg(script).env("PYTHONPATH", pythonpath);
    command
}


/**
 * Original PG/Native consumer contract for a real operator cutover:
 * (a) legacy already-committed trusted effect remains reconnectable by
 * exact principal+clientRequestId after new admission is restricted;
 * (b) a new same-bearer trusted_local Job is DENIED before any PG Job birth;
 * (c) a new contained_local Job still launches under the same PG authority.
 * The fixture uses disposable PG18, real HTTP MCP and a native systemd Runner.
 */

/** Direct MCP Tool callers omit executionProfile by original schema default.
 * Only the authenticated restricted ingress may re-interpret the implicit
 * NEW effect after Runtime first checks the old exact request identity.
 */

#[path = "pg_vertical/receipt_recovery.rs"]
mod receipt_recovery;
#[path = "pg_vertical/release.rs"]
mod release;
#[path = "pg_vertical/workspace_mutation.rs"]
mod workspace_mutation;
#[path = "pg_vertical/admission.rs"]
mod admission;
#[path = "pg_vertical/artifact_readback.rs"]
mod artifact_readback;
#[path = "pg_vertical/workspace_lifecycle.rs"]
mod workspace_lifecycle;
#[path = "pg_vertical/writer_qualification.rs"]
mod writer_qualification;
#[path = "pg_vertical/execution_cache.rs"]
mod execution_cache;
#[path = "pg_vertical/runner_lifecycle.rs"]
mod runner_lifecycle;
#[path = "pg_vertical/scheduling.rs"]
mod scheduling;
#[path = "pg_vertical/fault_isolation.rs"]
mod fault_isolation;
#[path = "pg_vertical/harness_claim.rs"]
mod harness_claim;
#[path = "pg_vertical/harness_dispatch.rs"]
mod harness_dispatch;
#[path = "pg_vertical/execution_profiles.rs"]
mod execution_profiles;
