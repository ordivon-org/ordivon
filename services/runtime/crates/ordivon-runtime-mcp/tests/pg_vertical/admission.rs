use super::{
    Child, Command, Duration, Fixture, Instant, PathBuf, PermissionsExt, Stdio, Uuid, Value, call,
    fs, json, rpc, thread,
};

#[test]
#[ignore = "launches a disposable native PostgreSQL cluster; run explicitly"]
fn fresh_pg_mcp_real_database_and_no_false_launch_success() {
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let tools = rpc(&endpoint, "tools/list", json!({}));
    let names = tools["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap())
        .collect::<Vec<_>>();
    // Original D #2333 adds exactly the three native physical Claim tools to
    // the already qualified PG-only catalog; a stale 20-tool test must not
    // reject the legitimate exact 23-tool source without inspecting names.
    assert_eq!(names.len(), 23, "{names:?}");
    for claim_tool in [
        "workspace.claim.reserve",
        "workspace.claim.get",
        "workspace.claim.release",
    ] {
        assert!(names.contains(&claim_tool), "{names:?}");
    }
    // Operator startup receipt must describe the *same* catalog advertised
    // by the mature MCP SDK; it cannot silently retain an obsolete count.
    let startup = fs::read_to_string(fixture.root.join("endpoint.log")).unwrap();
    assert!(
        startup.contains(&format!("({} tools)", names.len())),
        "startup catalog differs from actual MCP tools/list: {startup}"
    );
    assert!(names.contains(&"runtime.describe"));
    assert!(names.contains(&"job.list"));
    let describe = call(&endpoint, "runtime.describe", json!({}));
    assert_ne!(describe["isError"], true, "{describe}");
    assert_eq!(describe["structuredContent"]["node"]["nodeId"], "linux-pg");
    // A real MCP client can send an invalid tool argument even if the
    // advertised schema says schemaVersion is an integer. The server must
    // reject, rather than silently treating a malformed version as v1.
    for invalid in [json!("1"), Value::Null, json!(true), json!(1.5)] {
        let malformed_version = call(
            &endpoint,
            "runtime.describe",
            json!({"schemaVersion": invalid}),
        );
        assert_eq!(malformed_version["isError"], true, "{malformed_version}");
    }
    // ECC real MCP schema: the shared RuntimeDescribeRequest contract uses
    // deny_unknown_fields. PG must not silently accept fields the tool schema
    // does not admit (including when schemaVersion itself is omitted).
    for invalid in [
        json!({"schemaVersion": 1, "unexpected": true}),
        json!({"unexpected": "field"}),
    ] {
        let result = call(&endpoint, "runtime.describe", invalid);
        assert_eq!(
            result["isError"], true,
            "PG bypassed shared input contract: {result}"
        );
    }
    let explicit_v1 = call(&endpoint, "runtime.describe", json!({"schemaVersion":1}));
    assert_ne!(explicit_v1["isError"], true, "{explicit_v1}");
    assert_eq!(
        describe["structuredContent"]["targets"][0]["immutableInputs"],
        false
    );
    let empty = call(&endpoint, "job.list", json!({}));
    assert_ne!(empty["isError"], true, "{empty}");
    assert_eq!(
        empty["structuredContent"]["jobs"].as_array().unwrap().len(),
        0
    );
    // ECC / M1->M3: Universal Workspace errors are not MCP adapter outages.
    // Preserve existing ToolError::from(UniversalExecError) public contract.
    for (tool, args) in [
        (
            "workspace.read",
            json!({"workspaceId":"ws-absent-semantic",
            "relativePath":"proof.txt","maxBytes":256,"mode":"FULL"}),
        ),
        (
            "workspace.read",
            json!({"workspaceId":"ws-absent-semantic",
            "relativePath":"proof.txt","maxBytes":256,"mode":"SLICE","offset":0}),
        ),
        (
            "workspace.diff",
            json!({"workspaceId":"ws-absent-semantic","maxBytes":4096}),
        ),
        (
            "workspace.changes",
            json!({"workspaceId":"ws-absent-semantic","limit":10,"maxBytes":2048}),
        ),
    ] {
        let result = call(&endpoint, tool, args);
        assert_eq!(result["isError"], true, "{tool}: {result}");
        assert_eq!(
            result["structuredContent"]["error"]["code"], "WORKSPACE_NOT_FOUND",
            "{tool} reported false internal outage: {result}"
        );
        assert_eq!(
            result["structuredContent"]["error"]["origin"], "workspace_executor",
            "{tool}: {result}"
        );
        assert_eq!(
            result["structuredContent"]["error"]["retryClass"], "never",
            "{tool}: {result}"
        );
        assert_eq!(
            result["structuredContent"]["error"]["commitState"], "not_committed",
            "{tool}: {result}"
        );
    }
    assert!(names.contains(&"workspace.execPlan"));
    assert!(names.contains(&"job.get"));
    fs::write(repo.join("proof.txt"), "PG Workspace proof\n").unwrap();
    use base64::Engine as _;
    let png=base64::engine::general_purpose::STANDARD.decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/wwAAAABJRU5ErkJggg=="
    ).unwrap();
    fs::write(repo.join("tiny.png"), &png).unwrap();
    let png_digest = format!("sha256:{}", hex::encode(sha2::Sha256::digest(&png)));
    assert!(Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args(["add", "proof.txt", "tiny.png"])
        .output()
        .unwrap()
        .status
        .success());
    assert!(Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args([
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "proof"
        ])
        .output()
        .unwrap()
        .status
        .success());
    let open = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-pg-consumer","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(open["isError"], true, "{open}");
    let duplicate = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-pg-consumer","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_eq!(duplicate["isError"], true, "{duplicate}");
    assert_eq!(
        duplicate["structuredContent"]["error"]["code"], "WORKSPACE_EXISTS",
        "M3 duplicate Workspace identity must be preserved across PG M5/M8: {duplicate}"
    );
    let found = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":"ws-pg-consumer"}),
    );
    assert_ne!(found["isError"], true, "{found}");
    assert_eq!(found["structuredContent"]["workspaceId"], "ws-pg-consumer");
    assert_eq!(found["structuredContent"]["headMode"], "detached");
    // Real MCP consumer must reflect Git state after Workspace creation.
    // A user can legitimately attach a branch using an execution command;
    // the original PG projection incorrectly hard-coded "detached".
    let physical_workspace = fixture.root.join("store/workspaces/ws-pg-consumer");
    let switch = Command::new("git")
        .arg("-C")
        .arg(&physical_workspace)
        .args(["switch", "-c", "runtime-live-branch"])
        .output()
        .unwrap();
    assert!(switch.status.success(), "{switch:?}");
    let branch = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":"ws-pg-consumer"}),
    );
    assert_ne!(branch["isError"], true, "{branch}");
    assert_eq!(
        branch["structuredContent"]["headMode"], "branch",
        "PG workspace.get must report actual Git branch mode"
    );
    let detach = Command::new("git")
        .arg("-C")
        .arg(&physical_workspace)
        .args(["switch", "--detach"])
        .output()
        .unwrap();
    assert!(detach.status.success(), "{detach:?}");
    let missing = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":"ws-pg-does-not-exist"}),
    );
    assert_eq!(missing["isError"], true, "{missing}");
    assert_eq!(
        missing["structuredContent"]["error"]["code"], "WORKSPACE_NOT_FOUND",
        "PG Workspace read must preserve M3's precise missing-identity error: {missing}"
    );
    let inventoried = call(&endpoint, "workspace.list", json!({"limit":10}));
    assert_ne!(inventoried["isError"], true, "{inventoried}");
    assert_eq!(
        inventoried["structuredContent"]["workspaces"][0]["workspaceId"],
        "ws-pg-consumer"
    );
    assert!(
        inventoried["structuredContent"]["workspaces"][0]
            .get("sourceStateDigest")
            .is_none(),
        "lightweight list must omit the optional digest: {inventoried}"
    );
    let exact = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":"ws-pg-consumer"}),
    );
    let inventoried_with_digest = call(
        &endpoint,
        "workspace.list",
        json!({"limit":10, "includeSourceStateDigest":true}),
    );
    assert_ne!(
        inventoried_with_digest["isError"], true,
        "{inventoried_with_digest}"
    );
    assert_eq!(
        inventoried_with_digest["structuredContent"]["workspaces"][0]["sourceStateDigest"],
        exact["structuredContent"]["sourceStateDigest"],
        "opt-in list digest must use the same canonical workspace source observation"
    );
    // PG must preserve the existing native Runtime inventory uncertainty contract:
    // an invalid physical Workspace must not vanish as if it never existed.
    fs::create_dir(fixture.root.join("store/workspaces/invalid current id")).unwrap();
    let inventory_with_issue = call(&endpoint, "workspace.list", json!({"limit":10}));
    assert_ne!(
        inventory_with_issue["isError"], true,
        "{inventory_with_issue}"
    );
    assert!(
        inventory_with_issue["structuredContent"]["issues"]
            .as_array()
            .is_some_and(|issues| issues.iter().any(|issue| {
                issue["workspaceId"] == "invalid current id"
                    && issue["stage"] == "inventory"
                    && issue["code"] == "INVALID_REQUEST"
            })),
        "PG Workspace inventory falsely hid an invalid physical candidate: {inventory_with_issue}"
    );
    // Real PG MCP regression: list(limit=1) must not inspect every older
    // Workspace or fail the entire page because one Git checkout is corrupt.
    // Its physical cursor must still advance past an unprojectable record.
    let broken_open = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-00-corrupt-list","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(broken_open["isError"], true, "{broken_open}");
    let broken_git = fixture
        .root
        .join("store/workspaces/ws-00-corrupt-list/.git");
    let original_git = fs::read(&broken_git).expect("Git worktree metadata file");
    fs::write(&broken_git, "gitdir: /nonexistent/broken-workspace-list\n").unwrap();
    let broken_page = call(&endpoint, "workspace.list", json!({"limit":1}));
    assert_ne!(broken_page["isError"], true, "{broken_page}");
    assert_eq!(
        broken_page["structuredContent"]["workspaces"]
            .as_array()
            .unwrap()
            .len(),
        0,
        "invalid page must not silently claim a healthy Workspace: {broken_page}"
    );
    assert!(
        broken_page["structuredContent"]["issues"]
            .as_array()
            .is_some_and(|issues| issues.iter().any(|issue| {
                issue["workspaceId"] == "ws-00-corrupt-list" && issue["stage"] == "projection"
            })),
        "PG list must explicitly report a local projection failure: {broken_page}"
    );
    let page_cursor = broken_page["structuredContent"]["nextCursor"].clone();
    assert!(
        page_cursor.is_object(),
        "broken page must advance: {broken_page}"
    );
    let healthy_page = call(
        &endpoint,
        "workspace.list",
        json!({"limit":1, "cursor":page_cursor}),
    );
    assert_ne!(healthy_page["isError"], true, "{healthy_page}");
    assert_eq!(
        healthy_page["structuredContent"]["workspaces"][0]["workspaceId"], "ws-pg-consumer",
        "next page must remain visible after a corrupt earlier Workspace"
    );
    fs::write(&broken_git, original_git).unwrap();
    let broken_close = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":"ws-00-corrupt-list","consumerReleased":true}),
    );
    assert_ne!(broken_close["isError"], true, "{broken_close}");
    let text = call(
        &endpoint,
        "workspace.read",
        json!({"workspaceId":"ws-pg-consumer","relativePath":"proof.txt","maxBytes":200,"mode":"FULL"}),
    );
    assert_ne!(text["isError"], true, "{text}");
    assert_eq!(text["structuredContent"]["content"], "PG Workspace proof\n");
    let file_digest = text["structuredContent"]["digest"]
        .as_str()
        .unwrap()
        .to_string();
    let file = call(
        &endpoint,
        "workspace.file",
        json!({"workspaceId":"ws-pg-consumer",
        "relativePath":"proof.txt","expectedDigest":file_digest,"maxBytes":200}),
    );
    assert_ne!(file["isError"], true, "{file}");
    assert_eq!(file["content"][0]["type"], "resource", "{file}");
    assert_eq!(
        file["structuredContent"]["mediaType"],
        "application/octet-stream"
    );
    let image = call(
        &endpoint,
        "workspace.content",
        json!({"workspaceId":"ws-pg-consumer",
        "relativePath":"tiny.png","expectedDigest":png_digest,"maxBytes":4000}),
    );
    assert_ne!(image["isError"], true, "{image}");
    assert_eq!(image["content"][0]["type"], "image", "{image}");
    assert_eq!(image["structuredContent"]["mediaType"], "image/png");
    let image_wrong = call(
        &endpoint,
        "workspace.content",
        json!({"workspaceId":"ws-pg-consumer",
        "relativePath":"tiny.png","expectedDigest":"sha256:".to_string()+&"0".repeat(64),"maxBytes":4000}),
    );
    assert_eq!(image_wrong["isError"], true, "{image_wrong}");
    let diff = call(
        &endpoint,
        "workspace.diff",
        json!({"workspaceId":"ws-pg-consumer","maxBytes":4096}),
    );
    assert_ne!(diff["isError"], true, "{diff}");
    let changes = call(
        &endpoint,
        "workspace.changes",
        json!({"workspaceId":"ws-pg-consumer","limit":10,"maxBytes":2048}),
    );
    assert_ne!(changes["isError"], true, "{changes}");
    // Native M3 Universal Workspace preflight must cross M5/PG and M1 MCP
    // without losing its typed contract. A prior revision is not a
    // PostgreSQL outage; it has not changed any file or committed any effect.
    let stale_revision = call(
        &endpoint,
        "workspace.mutate",
        json!({"workspaceId":"ws-pg-consumer","mutations":[{
            "mode":"WRITE","relativePath":"proof.txt","content":"must-not-write"
        }]}),
    );
    assert_eq!(stale_revision["isError"], true, "{stale_revision}");
    assert_eq!(
        stale_revision["structuredContent"]["error"]["code"], "REVISION_MISMATCH",
        "PG->MCP must preserve native Universal Workspace revision errors: {stale_revision}"
    );
    assert_eq!(
        stale_revision["structuredContent"]["error"]["commitState"], "not_committed",
        "preflight failure must not be an ambiguous filesystem effect: {stale_revision}"
    );
    assert_eq!(
        fs::read_to_string(
            fixture
                .root
                .join("store")
                .join("workspaces")
                .join("ws-pg-consumer")
                .join("proof.txt")
        )
        .unwrap(),
        "PG Workspace proof\n",
        "a stale expectedDigest must not mutate a physical Workspace"
    );
    let modified = call(
        &endpoint,
        "workspace.mutate",
        json!({"workspaceId":"ws-pg-consumer","mutations":[{"mode":"WRITE","relativePath":"fresh-only.txt","content":"new-pg-file"}]}),
    );
    assert_ne!(modified["isError"], true, "{modified}");
    let after = call(
        &endpoint,
        "workspace.read",
        json!({"workspaceId":"ws-pg-consumer","relativePath":"fresh-only.txt","maxBytes":100,"mode":"FULL"}),
    );
    assert_eq!(after["structuredContent"]["content"], "new-pg-file");
    let open2 = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-pg-close","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(open2["isError"], true, "{open2}");
    let dirty_path = fixture
        .root
        .join("store")
        .join("workspaces")
        .join("ws-pg-close")
        .join("user-note.txt");
    fs::write(&dirty_path, "protect uncommitted consumer data").unwrap();
    let dirty_close = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":"ws-pg-close","consumerReleased":true}),
    );
    assert_eq!(dirty_close["isError"], true, "{dirty_close}");
    assert_eq!(
        dirty_close["structuredContent"]["error"]["code"], "WORKSPACE_DIRTY",
        "M3 must not lose dirty Workspace protection through M8: {dirty_close}"
    );
    assert!(
        dirty_path.is_file(),
        "preflight failure cannot delete an uncommitted file"
    );
    fs::remove_file(&dirty_path).unwrap();
    let closed = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":"ws-pg-close","consumerReleased":true}),
    );
    assert_ne!(closed["isError"], true, "{closed}");
    assert_eq!(closed["structuredContent"]["removed"], true);
    // M4 admission must preserve M3 missing-Workspace semantics to the
    // Gateway's actual workspace.exec consumer. No Job should be admitted.
    let missing_execution = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-mcp-missing-workspace-0001",
            "execution":{"workspaceId":"ws-pg-does-not-exist",
            "executable":"/usr/bin/printf","args":["should-not-start"],
            "cwdRelative":".","timeoutMs":5000},"waitMs":0}),
    );
    assert_eq!(missing_execution["isError"], true, "{missing_execution}");
    assert_eq!(
        missing_execution["structuredContent"]["error"]["code"], "WORKSPACE_NOT_FOUND",
        "M4 preflight cannot collapse M3 error into PG outage: {missing_execution}"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        0,
        "invalid admission cannot create a durable Job"
    );
    let request = json!({"clientRequestId":"pg-mcp-real-command-0001","execution":{"workspaceId":"ws-pg-consumer","executable":"/usr/bin/printf","args":["real-pg-runner-output"],"cwdRelative":".","timeoutMs":5000},"waitMs":0});
    let exec = call(&endpoint, "workspace.exec", request.clone());
    let job = fixture
        .db
        .query_one("SELECT job_id FROM jobs", &[])
        .unwrap()
        .get::<_, String>(0);
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );
    assert_eq!(
        fixture
            .db
            .query_one(
                "SELECT count(*) FROM job_events WHERE event_type='DISPATCH_ISSUED'",
                &[]
            )
            .unwrap()
            .get::<_, i64>(0),
        1
    );
    if exec["isError"] == true {
        assert_eq!(
            exec["structuredContent"]["error"]["code"], "DISPATCH_OUTCOME_UNKNOWN",
            "{exec}"
        );
    }
    let get = call(&endpoint, "job.get", json!({"jobId":job}));
    assert_ne!(get["isError"], true, "{get}");
    assert_eq!(
        get["structuredContent"]["job"]["semanticCompletionEvaluated"],
        false
    );
    // Gateway's live execution_get consumer always supplies change_or_terminal.
    let gateway_observe = call(
        &endpoint,
        "job.observe",
        json!({"jobId":job,"waitMs":0,"waitUntil":"change_or_terminal",
               "stdoutTailBytes":0,"stderrTailBytes":0}),
    );
    assert_ne!(gateway_observe["isError"], true, "{gateway_observe}");
    assert_eq!(gateway_observe["structuredContent"]["jobId"], job);
    let gateway_wait = call(
        &endpoint,
        "job.observe",
        json!({"jobId":job,"waitMs":100,"waitUntil":"change_or_terminal",
               "stdoutTailBytes":0,"stderrTailBytes":0}),
    );
    assert_ne!(gateway_wait["isError"], true, "{gateway_wait}");
    assert_eq!(gateway_wait["structuredContent"]["jobId"], job);
    let listed = call(&endpoint, "job.list", json!({"limit":5}));
    assert_ne!(listed["isError"], true, "{listed}");
    assert_eq!(listed["structuredContent"]["jobs"][0]["jobId"], job);
    assert_eq!(
        listed["structuredContent"]["jobs"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    let replay = call(&endpoint, "workspace.exec", request);
    assert_ne!(replay["isError"], true, "{replay}");
    assert_eq!(replay["structuredContent"]["jobId"], job);
    assert_eq!(
        fixture
            .db
            .query_one(
                "SELECT count(*) FROM job_events WHERE event_type='DISPATCH_ISSUED'",
                &[]
            )
            .unwrap()
            .get::<_, i64>(0),
        1
    );
    let conflict = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-mcp-real-command-0001","execution":{"workspaceId":"ws-pg-consumer","executable":"/usr/bin/false","cwdRelative":"."},"waitMs":0}),
    );
    assert_eq!(
        conflict["structuredContent"]["error"]["code"],
        "IDEMPOTENCY_CONFLICT"
    );
    // Byte-projection fixture, explicitly not a Runner success/terminal fixture.
    let row = fixture
        .db
        .query_one("SELECT attempt_id,bundle_path FROM attempts", &[])
        .unwrap();
    let attempt: String = row.get(0);
    let bundle: String = row.get(1);
    fs::write(
        PathBuf::from(&bundle).join("fixture.txt"),
        b"verified PG artifact",
    )
    .unwrap();
    use sha2::{Digest, Sha256};
    let digest = format!(
        "sha256:{}",
        hex::encode(Sha256::digest(b"verified PG artifact"))
    );
    fixture.db.execute("INSERT INTO artifacts(artifact_id,job_id,attempt_id,kind,relative_path,digest,media_type,byte_length) VALUES('fixture',$1,$2,'test_fixture','fixture.txt',$3,'text/plain',20)",&[&job,&attempt,&digest]).unwrap();
    let artifact = call(
        &endpoint,
        "artifact.read",
        json!({"jobId":job,"artifactId":"fixture","offset":0,"maxBytes":100}),
    );
    assert_eq!(
        artifact["structuredContent"]["content"], "verified PG artifact",
        "{artifact}"
    );
    let raw_artifact = call(
        &endpoint,
        "artifact.content",
        json!({"jobId":job,"artifactId":"fixture","maxBytes":200}),
    );
    assert_ne!(raw_artifact["isError"], true, "{raw_artifact}");
    assert_eq!(
        raw_artifact["content"][0]["type"], "resource",
        "{raw_artifact}"
    );
    assert_eq!(raw_artifact["structuredContent"]["byteLength"], 20);
    fs::write(PathBuf::from(&bundle).join("fixture.txt"), b"corrupt").unwrap();
    let corrupt = call(
        &endpoint,
        "artifact.read",
        json!({"jobId":job,"artifactId":"fixture","offset":0,"maxBytes":100}),
    );
    assert_eq!(corrupt["isError"], true);
    assert!(!fixture.root.join("store/registry.sqlite").exists());
    eprintln!("real PostgreSQL + HTTP MCP verified; native initial launch outcome: {exec}");
}

/// A real native MCP process can snapshot a Git Workspace before entering PG
/// admission, while another MCP process closes the Workspace in between.
/// The Git wrapper pauses AFTER the last source-state Git ls-files --others
/// finishes, so it does not fake source contents or alter the git operation.
/// Only the exact PG admission linearization guard can prevent an orphaned Job.
#[test]
#[ignore = "launches disposable PostgreSQL18, two native HTTP MCP services and real Git"]
fn fresh_pg_mcp_run_rejects_workspace_closed_after_source_plan_before_admit() {
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let normal_endpoint = fixture.endpoint();
    let id = format!("ws-prelock-{}", Uuid::now_v7().simple());
    let opened = call(
        &normal_endpoint,
        "workspace.open",
        json!({
            "workspaceId":id,
            "sourceRepo":repo,
            "sourceRevision":"HEAD"
        }),
    );
    assert_ne!(opened["isError"], true, "{opened}");

    let shim_dir = fixture.root.join("shim");
    let barrier = fixture.root.join("prelock_barrier");
    fs::create_dir_all(&shim_dir).unwrap();
    fs::create_dir_all(&barrier).unwrap();
    // A second MCP process alone inherits this PATH; the normal MCP and Git
    // close operation continue to use the actual installed git executable.
    let shim = shim_dir.join("git");
    fs::write(
        &shim,
        r#"#!/bin/sh
printf '%s\n' "$*" >> "$ORDIVON_TEST_GIT_BARRIER/invocations"
if [ "$4" = "ls-files" ] && [ "$5" = "--others" ]; then
    /usr/bin/git "$@" > "$ORDIVON_TEST_GIT_BARRIER/real-git-output"
    result=$?
    if [ "$result" -ne 0 ]; then exit "$result"; fi
    : > "$ORDIVON_TEST_GIT_BARRIER/entered"
    n=0
    while [ ! -f "$ORDIVON_TEST_GIT_BARRIER/release" ]; do
      if [ "$n" -gt 300 ]; then exit 73; fi
      n=$((n + 1))
      sleep 0.05
    done
    cat "$ORDIVON_TEST_GIT_BARRIER/real-git-output"
    exit 0
fi
exec /usr/bin/git "$@"
"#,
    )
    .unwrap();
    fs::set_permissions(&shim, fs::Permissions::from_mode(0o755)).unwrap();
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    drop(listener);
    let runner = std::env::current_exe()
        .unwrap()
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .join("ordivon-runtime-runner");
    assert!(runner.is_file(), "native Runner binary required");
    let path = format!("{}:{}", shim_dir.display(), std::env::var("PATH").unwrap());
    let log = fs::File::create(fixture.root.join("barrier-endpoint.log")).unwrap();
    let child = Command::new(env!("CARGO_BIN_EXE_ordivon-runtime-pg"))
        .env(
            "ORDIVON_PG_DSN",
            format!(
                "host={} user=runtime_app dbname=postgres",
                fixture.root.display()
            ),
        )
        .env("ORDIVON_PG_SCHEMA", "fresh")
        .env("ORDIVON_PG_SOURCE_SHA256", "a".repeat(64))
        .env("ORDIVON_PG_STORE_ROOT", fixture.root.join("store"))
        .env("ORDIVON_PG_RUNNER", runner)
        .env("ORDIVON_PG_EXECUTABLE_ROOTS_JSON", r#"["/usr/bin","/bin"]"#)
        .env("ORDIVON_PG_BIND", addr.to_string())
        .env("ORDIVON_PG_TOKEN", "p".repeat(32))
        .env("ORDIVON_PG_PRINCIPAL", "pg-consumer")
        .env("ORDIVON_TEST_GIT_BARRIER", &barrier)
        .env("PATH", path)
        .stdout(Stdio::null())
        .stderr(log)
        .spawn()
        .unwrap();
    struct EndpointGuard(Child);
    impl Drop for EndpointGuard {
        fn drop(&mut self) {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
    let _endpoint_guard = EndpointGuard(child);
    let deadline = Instant::now() + Duration::from_secs(12);
    while std::net::TcpStream::connect(addr).is_err() {
        assert!(
            Instant::now() < deadline,
            "2nd native MCP service failed to start: {}",
            fs::read_to_string(fixture.root.join("barrier-endpoint.log")).unwrap()
        );
        thread::sleep(Duration::from_millis(25));
    }
    let isolated_endpoint = format!("http://{addr}/mcp");
    let request_id = format!("pg-source-prelock-{}", Uuid::now_v7());
    let id_for_job = id.clone();
    let thread = thread::spawn(move || {
        call(
            &isolated_endpoint,
            "workspace.exec",
            json!({
                "clientRequestId":request_id,
                "execution":{
                    "workspaceId":id_for_job,"cwdRelative":".",
                    "executable":"/usr/bin/true","args":[],
                    "timeoutMs":10000
                },
                "waitMs":0
            }),
        )
    });
    let entered = barrier.join("entered");
    let wait_until = Instant::now() + Duration::from_secs(12);
    while !entered.exists() {
        if thread.is_finished() {
            panic!(
                "Job finished before physical source barrier: {}; shim invocations: {}",
                thread.join().unwrap(),
                fs::read_to_string(barrier.join("invocations")).unwrap_or_default()
            );
        }
        assert!(
            Instant::now() < wait_until,
            "Job did not reach Git barrier: {}\nShim invocations: {}",
            fs::read_to_string(fixture.root.join("barrier-endpoint.log")).unwrap(),
            fs::read_to_string(barrier.join("invocations")).unwrap_or_default()
        );
        thread::sleep(Duration::from_millis(25));
    }

    let closed = call(
        &normal_endpoint,
        "workspace.close",
        json!({
            "workspaceId":id,"consumerReleased":true
        }),
    );
    assert_ne!(
        closed["isError"], true,
        "close must be physically permitted before the Job obtains PG admission: {closed}"
    );
    assert_eq!(closed["structuredContent"]["removed"], true, "{closed}");
    // The historical plan's complete Git observations are now returned, and
    // control proceeds to its actual PostgreSQL admission stage.
    fs::write(barrier.join("release"), b"resume").unwrap();
    let result = thread.join().unwrap();
    let count: i64 = fixture
        .db
        .query_one("SELECT count(*) FROM jobs WHERE workspace_id=$1", &[&id])
        .unwrap()
        .get(0);
    assert_eq!(
        count, 0,
        "Job must not be durably admitted for the physically closed Workspace; result={result}"
    );
    assert_eq!(
        result["isError"], true,
        "closed Workspace must fail admission: {result}"
    );
    assert!(
        result.to_string().contains("WORKSPACE_STATE_MISMATCH"),
        "post-lock physical identity mismatch needs exact error, not a successful launch: {result}"
    );
}
