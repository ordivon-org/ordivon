#[test]
#[ignore = "requires disposable PostgreSQL 18 and native systemd Runner"]
fn pg_workspace_exec_reuses_trusted_uv_download_cache() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let source = fixture.repo();
    let endpoint = fixture.endpoint();
    let ids = ["ws-uv-cache-a", "ws-uv-cache-b"];
    for id in ids {
        let opened = call(
            &endpoint,
            "workspace.open",
            json!({"workspaceId":id,"sourceRepo":source,"sourceRevision":"HEAD"}),
        );
        assert_ne!(opened["isError"], true, "{opened}");
    }
    let expected = fixture.root.join("store/cache/shared/uv");
    let run = |id: &str, request: &str, script: &str| {
        let result = call(
            &endpoint,
            "workspace.exec",
            json!({"clientRequestId":request,"execution":{"workspaceId":id,
                "executable":"/usr/bin/python3","args":["-c",script],"cwdRelative":".",
                "timeoutMs":10000},"waitMs":15000,"stdoutTailBytes":2048}),
        );
        assert_ne!(result["isError"], true, "{result}");
        assert_eq!(
            result["structuredContent"]["executionDisposition"], "succeeded",
            "{result}"
        );
        let stdout = result["structuredContent"]["stdoutTail"].as_str().unwrap();
        let parts: Vec<_> = stdout.lines().collect();
        assert_eq!(parts.len(), 2, "{stdout}");
        assert_eq!(parts[0], expected.to_str().unwrap());
        assert_eq!(
            parts[1],
            fixture
                .root
                .join("store/cache/workspaces")
                .join(id)
                .to_str()
                .unwrap()
        );
    };
    run(
        ids[0],
        "pg-uv-cache-a",
        r#"import os
from pathlib import Path
p = Path(os.environ["UV_CACHE_DIR"])
p.mkdir(parents=True, exist_ok=True)
(p / "fixture-marker").write_text("SHARED")
print(p)
print(os.environ["XDG_CACHE_HOME"])
"#,
    );
    let close = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":ids[0],"force":false,"consumerReleased":true}),
    );
    assert_eq!(close["structuredContent"]["removed"], true, "{close}");
    assert_eq!(
        fs::read_to_string(expected.join("fixture-marker")).unwrap(),
        "SHARED"
    );
    run(
        ids[1],
        "pg-uv-cache-b",
        r#"import os
from pathlib import Path
p = Path(os.environ["UV_CACHE_DIR"])
assert (p / "fixture-marker").read_text() == "SHARED"
print(p)
print(os.environ["XDG_CACHE_HOME"])
"#,
    );
    let close = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":ids[1],"force":false,"consumerReleased":true}),
    );
    assert_eq!(close["structuredContent"]["removed"], true, "{close}");
    assert_eq!(
        fs::read_to_string(expected.join("fixture-marker")).unwrap(),
        "SHARED"
    );
}

#[test]
#[ignore = "requires disposable PostgreSQL 18 and native systemd Runner"]
fn pg_workspace_exec_routes_cargo_target_to_private_reclaimable_cache() {
    let mut fixture = Fixture::new();
    let source = fixture.repo();
    let endpoint = fixture.endpoint();
    let id = "ws-pg-private-cargo";
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":id,"sourceRepo":source,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");

    // Exercise the real PG admission -> systemd Runner -> physical filesystem,
    // not a mock plan or a pre-set CARGO_TARGET_DIR from the caller.
    let script = r#"import os, subprocess
from pathlib import Path
p = Path(os.environ["CARGO_TARGET_DIR"])
assert p.is_dir()
(p / "pg-private-marker").write_text("PRIVATE_ONLY")
subprocess.run(
    ["/usr/bin/python3", "-c",
     "import os,pathlib; p=pathlib.Path(os.environ['CARGO_TARGET_DIR']); (p/'pg-private-child-marker').write_text('NESTED')"],
    check=True, close_fds=True,
)
print(os.environ["CARGO_TARGET_DIR"])
"#;
    let result = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-private-cargo-physical",
              "execution":{"workspaceId":id,"executable":"/usr/bin/python3",
                           "args":["-c",script],"cwdRelative":".","timeoutMs":10000},
              "waitMs":15000,"stdoutTailBytes":1024}),
    );
    assert_ne!(result["isError"], true, "{result}");
    assert_eq!(
        result["structuredContent"]["executionDisposition"], "succeeded",
        "private build target must be a physically usable native Runner FD: {result}"
    );
    assert_eq!(
        result["structuredContent"]["stdoutTail"]
            .as_str()
            .map(str::trim),
        Some("/run/ordivon/cargo-target"),
    );
    let cache = fixture
        .root
        .join("store/cache/build")
        .join(id)
        .join("cargo");
    assert_eq!(
        fs::read_to_string(cache.join("pg-private-marker")).unwrap(),
        "PRIVATE_ONLY"
    );
    assert_eq!(
        fs::read_to_string(cache.join("pg-private-child-marker")).unwrap(),
        "NESTED",
        "nested native subprocess must not lose its private Cargo target"
    );
    assert!(
        !fixture
            .root
            .join("store/workspaces")
            .join(id)
            .join("target")
            .exists(),
        "tool output must not land in Git-ignored source worktree target/"
    );

    // Two live Jobs share the stable lexical Cargo path but NOT physical
    // backing bytes. The systemd mount namespace is the native isolation.
    let other_id = "ws-pg-private-cargo-other";
    let other_open = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":other_id,"sourceRepo":source,"sourceRevision":"HEAD"}),
    );
    assert_ne!(other_open["isError"], true, "{other_open}");
    let other_script = script
        .replace("PRIVATE_ONLY", "OTHER_ONLY")
        .replace("NESTED", "NESTED_OTHER");
    let other_result = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-private-cargo-other-physical",
              "execution":{"workspaceId":other_id,"executable":"/usr/bin/python3",
                           "args":["-c",other_script],"cwdRelative":".","timeoutMs":10000},
              "waitMs":15000,"stdoutTailBytes":1024}),
    );
    assert_ne!(other_result["isError"], true, "{other_result}");
    assert_eq!(
        other_result["structuredContent"]["executionDisposition"], "succeeded",
        "{other_result}"
    );
    assert_eq!(
        other_result["structuredContent"]["stdoutTail"]
            .as_str()
            .map(str::trim),
        Some("/run/ordivon/cargo-target"),
    );
    let other_cache = fixture
        .root
        .join("store/cache/build")
        .join(other_id)
        .join("cargo");
    assert_eq!(
        fs::read_to_string(other_cache.join("pg-private-marker")).unwrap(),
        "OTHER_ONLY"
    );
    assert_eq!(
        fs::read_to_string(other_cache.join("pg-private-child-marker")).unwrap(),
        "NESTED_OTHER"
    );
    assert_eq!(
        fs::read_to_string(cache.join("pg-private-marker")).unwrap(),
        "PRIVATE_ONLY"
    );
    assert_eq!(
        fs::read_to_string(cache.join("pg-private-child-marker")).unwrap(),
        "NESTED"
    );
    let other_close = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":other_id,"force":false,"consumerReleased":true}),
    );
    assert_ne!(other_close["isError"], true, "{other_close}");
    assert!(
        !other_cache.exists(),
        "secondary private backing must be reclaimed"
    );

    // A multi-step PG plan must project the same private target into each
    // Runner step, not only into its job-wide environment.
    let plan_result = call(
        &endpoint,
        "workspace.execPlan",
        json!({"clientRequestId":"pg-private-cargo-multi-step",
              "execution":{"workspaceId":id,"steps":[
                  {"id":"first","executable":"/usr/bin/python3","cwdRelative":".",
                   "args":["-c","import os; from pathlib import Path; (Path(os.environ['CARGO_TARGET_DIR'])/'multi-first').write_text('FIRST')"],
                   "timeoutMs":10000},
                  {"id":"second","executable":"/usr/bin/python3","cwdRelative":".",
                   "args":["-c","import os; from pathlib import Path; (Path(os.environ['CARGO_TARGET_DIR'])/'multi-second').write_text('SECOND')"],
                   "timeoutMs":10000}
              ]},"waitMs":25000}),
    );
    assert_ne!(plan_result["isError"], true, "{plan_result}");
    assert_eq!(
        plan_result["structuredContent"]["executionDisposition"], "succeeded",
        "{plan_result}"
    );
    assert_eq!(
        fs::read_to_string(cache.join("multi-first")).unwrap(),
        "FIRST"
    );
    assert_eq!(
        fs::read_to_string(cache.join("multi-second")).unwrap(),
        "SECOND"
    );
    let plan_id = plan_result["structuredContent"]["jobId"].as_str().unwrap();
    let frozen: String = fixture
        .db
        .query_one(
            "SELECT execution_plan_json FROM jobs WHERE job_id=$1",
            &[&plan_id],
        )
        .unwrap()
        .get(0);
    let plan: Value = serde_json::from_str(&frozen).unwrap();
    for step in plan["steps"].as_array().unwrap() {
        assert_eq!(step["env"]["CARGO_TARGET_DIR"], "/run/ordivon/cargo-target");
    }
    // An explicitly authored path is a real execution input, not a default
    // the Runtime may silently replace.
    let overridden = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-private-cargo-custom-explicit",
              "execution":{"workspaceId":id,"executable":"/usr/bin/python3",
                           "args":["-c","import os; print(os.environ['CARGO_TARGET_DIR'])"],
                           "env":{"CARGO_TARGET_DIR":"EXPLICIT_AGENT_VALUE"},
                           "cwdRelative":".","timeoutMs":10000},
              "waitMs":15000}),
    );
    assert_ne!(overridden["isError"], true, "{overridden}");
    assert_eq!(
        overridden["structuredContent"]["executionDisposition"], "succeeded",
        "{overridden}"
    );
    assert_eq!(
        overridden["structuredContent"]["stdoutTail"]
            .as_str()
            .map(str::trim),
        Some("EXPLICIT_AGENT_VALUE")
    );

    // The pre-existing native close already owns private-cache reclamation.
    let closed = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":id,"force":false,"consumerReleased":true}),
    );
    assert_ne!(closed["isError"], true, "{closed}");
    assert_eq!(closed["structuredContent"]["removed"], true);
    assert!(
        !cache.exists(),
        "native close must reclaim workspace-private build cache"
    );
}
