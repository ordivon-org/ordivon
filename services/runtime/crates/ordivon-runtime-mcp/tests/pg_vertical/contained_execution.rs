/// Real PG18, authenticated MCP and actual systemd Runner. This opt-in
/// original consumer test proves offline Git + output receipt work under
/// contained_local while control-plane paths stay inaccessible.
#[test]
#[ignore = "requires disposable PostgreSQL18 and real systemd transient units"]
fn fresh_pg_native_contained_profile_git_and_control_plane_boundary() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    // Exercise the actual ordinary-Agent contained-only route while the
    // independent operator config binds its task to nonroot UID/GID.
    // Neither a trusted_local escape nor a root-contained task may green.
    fixture.ordinary_contained_only = true;
    fixture.contained_nonroot_test = true;
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    // A normal Agent must discover exactly the profiles the same native PG
    // Job/Attempt and systemd Runner actually admit. Source-only discovery
    // is never mistaken for the installed node's advertisement.
    let described = call(&endpoint, "runtime.describe", json!({}));
    assert_ne!(
        described["isError"], true,
        "native Runtime describe: {described}"
    );
    let targets = described["structuredContent"]["targets"]
        .as_array()
        .expect("PG MCP runtime.describe.targets");
    let linux = targets
        .iter()
        .find(|target| target["target"] == "local_linux")
        .expect("original local_linux execution provider");
    let profiles = linux["executionProfiles"]
        .as_array()
        .expect("original Linux executionProfiles");
    assert_eq!(
        profiles,
        &vec![json!("contained_local")],
        "ordinary ingress must not offer a privileged Git commit escape: {described}"
    );
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-contained-git","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "native Workspace OPEN: {opened}");
    // A second Workspace is the exact scope a different Agent could hold
    // under the same operator-owned test UID/GID. It must not become visible
    // through the first task's native contained mount, even by absolute path.
    let foreign = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-contained-foreign","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(
        foreign["isError"], true,
        "foreign native Workspace: {foreign}"
    );
    let foreign_probe = fixture
        .root
        .join("store/workspaces/ws-contained-foreign/foreign-probe.txt");
    fs::write(&foreign_probe, b"foreign scope must not be read").unwrap();
    // A caller's HOME/TMPDIR/CARGO_TARGET_DIR is untrusted DATA. The
    // ContainedLocal systemd launcher bind-mounts those paths: fail before
    // native Job admission rather than granting arbitrary host mount access.
    for (attempt, execution) in [
        (
            "path",
            json!({"workspaceId":"ws-contained-git",
            "executable":"/usr/bin/true","cwdRelative":".",
            "executionProfile":"contained_local",
            "env":{"HOME":"/etc/ordivon"}}),
        ),
        (
            "step",
            json!({"workspaceId":"ws-contained-git",
            "executable":"/usr/bin/true","cwdRelative":".",
            "executionProfile":"contained_local",
            "steps":[{"id":"unsafe-home","executable":"/usr/bin/true",
                       "cwdRelative":".","env":{"HOME":"/etc/ordivon"}}]}),
        ),
    ] {
        let denied = call(
            &endpoint,
            "workspace.exec",
            json!({"clientRequestId":format!("pg-contained-env-negative-{attempt}"),
                   "execution":execution,"waitMs":200}),
        );
        assert_eq!(
            denied["isError"], true,
            "Agent supplied host mount escaped: {denied}"
        );
        assert_eq!(
            denied["structuredContent"]["error"]["code"], "INVALID_REQUEST",
            "{denied}"
        );
        let count: i64 = fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get(0);
        assert_eq!(count, 0, "invalid mount must not admit PG Job");
    }
    // A previous contained task may have replaced its writable HOME cache
    // with a symlink to an unrelated host directory. Syntactic prefix
    // comparison is not mount authority; the resolved original must stay
    // within the Runtime-owned cache root.
    let cache = fixture.root.join("store/cache/workspaces/ws-contained-git");
    fs::create_dir_all(&cache).unwrap();
    let foreign = fixture.root.join("synthetic-host-root-owned");
    fs::create_dir_all(&foreign).unwrap();
    std::os::unix::fs::symlink(&foreign, cache.join("home")).unwrap();
    let poisoned = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-contained-symlink-mount-negative",
            "execution":{"workspaceId":"ws-contained-git","executable":"/usr/bin/true",
                 "cwdRelative":".","executionProfile":"contained_local","timeoutMs":10000},
            "waitMs":0}),
    );
    assert_eq!(
        poisoned["isError"], true,
        "foreign symlink accepted as native bind: {poisoned}"
    );
    assert_eq!(
        poisoned["structuredContent"]["error"]["code"], "INVALID_REQUEST",
        "{poisoned}"
    );
    let count: i64 = fixture
        .db
        .query_one("SELECT count(*) FROM jobs", &[])
        .unwrap()
        .get(0);
    assert_eq!(
        count, 0,
        "symlink escape must be rejected before PG job birth"
    );
    fs::remove_file(cache.join("home")).unwrap();

    let command = r#"set -eu
if test -e /etc/ordivon && test -r /etc/ordivon; then echo 'CONTAINED_CONTROL_DIRECTORY_VISIBLE'; exit 53; fi
if test -r /etc/ordivon/runtime-mcp.token; then echo 'CONTAINED_SECRET_VISIBLE'; exit 54; fi
# Only ask the kernel whether the root-owned host credential is readable.
# Do NOT open or print any secret contents. A pass means the process is NOT
# isolated from host-root-owned credentials outside the configured denylist.
if test -r /etc/shadow; then echo 'CONTAINED_HOST_ROOT_READABLE'; exit 57; fi
if test "$(id -u)" != 65534; then echo 'CONTAINED_TASK_NOT_NONROOT'; exit 58; fi
# The real systemd mount table exposes this task's *own* original PG Attempt
# bundle, even if the containing host source path is hidden by /var tmpfs.
# The trusted UID0 Runner writes request/result and cancel marker here; the
# nonroot Agent child must not read that request or create/replace a marker.
# Do not inspect or mutate any other Attempt, secret, or control file.
bundle="$(awk '$5 ~ /\/pg-attempts\/attempt-/ { print $5 }' /proc/self/mountinfo)"
if test -z "$bundle" || test "$(printf '%s\n' "$bundle" | wc -l)" -ne 1; then
    echo 'CONTAINED_OWN_ATTEMPT_BUNDLE_NOT_UNIQUE'; exit 63
fi
if test -r "$bundle/request.json"; then
    echo 'CONTAINED_OWN_ATTEMPT_REQUEST_READABLE'; exit 64
fi
if test -w "$bundle"; then
    echo 'CONTAINED_OWN_ATTEMPT_BUNDLE_WRITABLE'; exit 65
fi
control_probe="$bundle/.r59-benign-noclobber"
if (set -C; printf 'own-bundle-probe' > "$control_probe") 2>/dev/null; then
    rm -f -- "$control_probe"
    echo 'CONTAINED_OWN_ATTEMPT_CONTROL_PROBE_CREATED'; exit 66
fi
# Native Runner retains only CAP_DAC_READ_SEARCH for original-source
# reconciliation; the untrusted child must inherit NO effective capabilities.
while read -r field value _; do
    if test "$field" = "CapEff:" && test "$value" != "0000000000000000"; then
        echo 'CONTAINED_TASK_HAS_EFFECTIVE_CAPS'; exit 62
    fi
done < /proc/self/status
if mv .git .git-moved 2>/dev/null; then echo 'CONTAINED_GIT_POINTER_REBIND'; exit 59; fi
if rm .git 2>/dev/null; then echo 'CONTAINED_GIT_POINTER_DELETE'; exit 60; fi
if test -r "$FOREIGN_PROBE" || test -w "$FOREIGN_PROBE"; then
    echo 'CONTAINED_FOREIGN_WORKSPACE_ACCESS'; exit 61;
fi
printf 'native-contained-workspace' > contained-native.txt
chmod 600 contained-native.txt
git rev-parse --is-inside-work-tree >/dev/null
if ! git add contained-native.txt; then echo 'CONTAINED_PRIVATE_GIT_ADD_FAILED'; git rev-parse --absolute-git-dir; echo GIT_DIR_BIND_PRESENT=${GIT_DIR:+yes}; exit 55; fi
printf 'PG_CONTAINED_GIT_PRIVATE_ADD_AND_CREDENTIAL_BOUNDARY_OK'
"#;
    let mut result = call(
        &endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":"pg-native-contained-git-physical-0001",
            "execution":{
                "workspaceId":"ws-contained-git",
                "executable":"/usr/bin/bash",
                "args":["-lc",command],
                "cwdRelative":".",
                "executionProfile":"contained_local",
                "env":{"FOREIGN_PROBE": foreign_probe.to_string_lossy().into_owned()},
                "timeoutMs":15000
            },
            "waitMs":10000,
            "stdoutTailBytes":1024
        }),
    );
    assert_ne!(
        result["isError"], true,
        "PG must admit contained_local: {result}"
    );
    let job = result["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    for _ in 0..30 {
        if result["structuredContent"]["executionTerminal"] == true {
            break;
        }
        result = call(
            &endpoint,
            "job.observe",
            json!({"jobId":job,"waitMs":2000,"stdoutTailBytes":1024}),
        );
        assert_ne!(
            result["isError"], true,
            "same native contained Job: {result}"
        );
    }
    if result["structuredContent"]["executionDisposition"] != "succeeded" {
        let artifacts = result["structuredContent"]["artifacts"].as_array().unwrap();
        if let Some(receipt) = artifacts.iter().find(|v| v["kind"] == "execution_result") {
            let detail = call(
                &endpoint,
                "artifact.read",
                json!({"jobId":job,"artifactId":receipt["artifactId"],
                       "offset":0,"maxBytes":8192}),
            );
            eprintln!(
                "R55_REAL_NATIVE_FAILURE_RECEIPT: {}",
                detail["structuredContent"]["content"]
            );
        }
    }
    assert_eq!(
        result["structuredContent"]["executionDisposition"], "succeeded",
        "physical systemd contained task failed: {result}"
    );
    assert_eq!(
        result["structuredContent"]["stdoutTail"],
        "PG_CONTAINED_GIT_PRIVATE_ADD_AND_CREDENTIAL_BOUNDARY_OK"
    );
    // Independent trusted Runtime test receiver verifies the real native
    // filesystem metadata, not just a task-printed string or static args.
    // It never reads request.json or another Job's Attempt bundle.
    let own_bundle: String = fixture
        .db
        .query_one("SELECT bundle_path FROM attempts WHERE job_id=$1", &[&job])
        .unwrap()
        .get(0);
    let native_mode = fs::symlink_metadata(&own_bundle).unwrap();
    assert!(native_mode.file_type().is_dir());
    assert_eq!(
        native_mode.uid(),
        0,
        "PG Attempt control bundle must be root-owned"
    );
    assert_eq!(
        native_mode.mode() & 0o777,
        0o700,
        "native Agent's own PG control bundle must be private before request.json"
    );
    let workspace = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":"ws-contained-git"}),
    );
    assert_ne!(workspace["isError"], true, "{workspace}");
    assert_eq!(workspace["structuredContent"]["activeJobIds"], json!([]));
    let file = call(
        &endpoint,
        "workspace.read",
        json!({"workspaceId":"ws-contained-git","relativePath":"contained-native.txt",
               "mode":"FULL","maxBytes":200}),
    );
    assert_ne!(file["isError"], true, "{file}");
    assert_eq!(
        file["structuredContent"]["content"],
        "native-contained-workspace"
    );
    let artifacts = result["structuredContent"]["artifacts"].as_array().unwrap();
    let original_stdout = artifacts.iter().find(|v| v["kind"] == "stdout").unwrap();
    let read = call(
        &endpoint,
        "artifact.read",
        json!({"jobId":job,"artifactId":original_stdout["artifactId"],
               "offset":0,"maxBytes":1024}),
    );
    assert_ne!(read["isError"], true, "{read}");
    assert_eq!(
        read["structuredContent"]["content"],
        "PG_CONTAINED_GIT_PRIVATE_ADD_AND_CREDENTIAL_BOUNDARY_OK"
    );
    // The ordinary nonroot Coding task uses standard Git add/commit against
    // its exact-SHA independent Git index/refs. The original protected Git
    // repository never becomes writable and no second trusted Job is needed.
    let original_head = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert!(original_head.status.success());
    let original_head = String::from_utf8(original_head.stdout).unwrap();
    let original_head = original_head.trim();
    let private_commit_script = r#"set -eu
if test -r /etc/ordivon/runtime-mcp.token; then exit 53; fi
if test -r /etc/ordivon; then exit 54; fi
git -c user.name=ContainedAgent -c user.email=agent@example.invalid commit -qm 'original contained source delivery'
printf '%s' "$(git rev-parse HEAD)"
"#;
    let mut candidate = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-contained-private-git-candidate-r57",
            "execution":{"workspaceId":"ws-contained-git","executable":"/usr/bin/bash",
                "args":["-lc",private_commit_script],
                "cwdRelative":".","executionProfile":"contained_local","timeoutMs":20000},
            "waitMs":10000,"stdoutTailBytes":1024}),
    );
    assert_ne!(candidate["isError"], true, "{candidate}");
    let candidate_job = candidate["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    for _ in 0..30 {
        if candidate["structuredContent"]["executionTerminal"] == true {
            break;
        }
        candidate = call(
            &endpoint,
            "job.observe",
            json!({"jobId":candidate_job,"waitMs":2000,"stdoutTailBytes":1024}),
        );
        assert_ne!(candidate["isError"], true, "{candidate}");
    }
    if candidate["structuredContent"]["executionDisposition"] != "succeeded" {
        let result_artifact = candidate["structuredContent"]["artifacts"]
            .as_array()
            .and_then(|items| items.iter().find(|item| item["kind"] == "execution_result"))
            .and_then(|item| item["artifactId"].as_str());
        if let Some(artifact_id) = result_artifact {
            let actual = call(
                &endpoint,
                "artifact.read",
                json!({"jobId":candidate_job,"artifactId":artifact_id,
                       "offset":0,"maxBytes":4096}),
            );
            eprintln!(
                "R63_CONTAINED_PRIVATE_GIT_RESULT={}",
                actual["structuredContent"]["content"]
            );
        }
    }
    assert_eq!(
        candidate["structuredContent"]["executionDisposition"], "succeeded",
        "real contained private Git candidate creation: {candidate}"
    );
    let candidate_commit = candidate["structuredContent"]["stdoutTail"]
        .as_str()
        .expect("original contained stdout is candidate SHA");
    assert!(
        candidate_commit.len() == 40 && candidate_commit.bytes().all(|b| b.is_ascii_hexdigit()),
        "native candidate must be one complete Git SHA: {candidate}"
    );
    let private_bare = fixture
        .root
        .join("store/cache/workspaces/ws-contained-git/agent-git");
    let original_without_candidate = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args(["cat-file", "-e", &format!("{candidate_commit}^{{commit}}")])
        .output()
        .unwrap();
    assert!(
        !original_without_candidate.status.success(),
        "contained Agent must not have written to original repository Git object store"
    );
    let before_import = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert_eq!(
        String::from_utf8(before_import.stdout).unwrap().trim(),
        original_head
    );

    // Independent trusted *source recipient* reads the Agent's immutable
    // candidate using standard Git, not by granting that Agent a Root Job.
    // Fetching only a reviewed ref leaves the original protected HEAD intact.
    let imported = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .arg("fetch")
        .args(["--no-tags"])
        .arg(&private_bare)
        .arg("refs/heads/agent-work:refs/heads/reviewed-contained-output")
        .output()
        .unwrap();
    assert!(
        imported.status.success(),
        "source recipient Git fetch: {}",
        String::from_utf8_lossy(&imported.stderr)
    );
    let accepted = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args(["rev-parse", "refs/heads/reviewed-contained-output"])
        .output()
        .unwrap();
    assert!(accepted.status.success());
    assert_eq!(
        String::from_utf8(accepted.stdout).unwrap().trim(),
        candidate_commit,
        "trusted recipient must import exact candidate Commit, not a caller-reported hash"
    );
    let original_output = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args(["show", &format!("{candidate_commit}:contained-native.txt")])
        .output()
        .unwrap();
    assert!(original_output.status.success());
    assert_eq!(original_output.stdout, b"native-contained-workspace");
    let after_import = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert_eq!(
        String::from_utf8(after_import.stdout).unwrap().trim(),
        original_head,
        "separate recipient import must not update protected original HEAD"
    );
    assert!(
        Command::new("git")
            .arg("-C")
            .arg(&repo)
            .args(["fsck", "--connectivity-only"])
            .status()
            .unwrap()
            .success(),
        "source recipient requires connected Git object closure"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        2,
        "contained files + contained private Commit: no third trusted_local Job"
    );
    let state = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":"ws-contained-git"}),
    );
    assert_ne!(state["isError"], true, "{state}");
    // A Git candidate belongs to the separate original consumer and must
    // remain in this Workspace until independent source acceptance. The
    // original protected HEAD is intentionally unchanged.
    assert_eq!(
        state["structuredContent"]["dirty"], true,
        "source proposal must remain retained until original recipient acceptance: {state}"
    );
    // Cache parent directories are shared operator assets; only original
    // Workspace-private cache descendants may receive the task's group.
    for ancestor in ["cache", "cache/workspaces", "cache/tmp", "cache/build"] {
        let path = fixture.root.join("store").join(ancestor);
        let meta = fs::metadata(&path).expect("shared cache ancestor");
        assert_eq!(meta.uid(), 0, "root owner changed for {ancestor}");
        assert_ne!(
            meta.gid(),
            65534,
            "task group owns shared ancestor {ancestor}"
        );
        assert_eq!(
            meta.permissions().mode() & 0o020,
            0,
            "shared cache ancestor became group writable: {ancestor}"
        );
    }

    // Original-runtime lifecycle falsifier: an ordinary Coding Agent can
    // produce a UNIQUE Git commit with NO change to the original Workspace
    // source files. A caller-asserted consumerReleased and the original
    // sourceStateDigest are not sufficient to GC the only candidate.
    let empty_ws = "ws-contained-git-empty";
    let opened_empty = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":empty_ws,"sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened_empty["isError"], true, "{opened_empty}");
    let mut empty = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-contained-only-git-empty-commit-r60",
            "execution":{"workspaceId":empty_ws,"executable":"/usr/bin/bash",
                "args":["-lc",
                    "set -eu; git -c user.name=ContainedAgent -c user.email=agent@example.invalid -c commit.gpgSign=false commit --allow-empty -qm 'native-only-original-git-candidate'; printf '%s' $(git rev-parse HEAD)"],
                "cwdRelative":".","executionProfile":"contained_local","timeoutMs":15000},
            "waitMs":7000,"stdoutTailBytes":256}),
    );
    assert_ne!(empty["isError"], true, "{empty}");
    let empty_job = empty["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    for _ in 0..22 {
        if empty["structuredContent"]["executionTerminal"] == true {
            break;
        }
        empty = call(
            &endpoint,
            "job.observe",
            json!({"jobId":empty_job,"waitMs":1500,"stdoutTailBytes":256}),
        );
        assert_ne!(empty["isError"], true, "{empty}");
    }
    assert_eq!(
        empty["structuredContent"]["executionDisposition"], "succeeded",
        "{empty}"
    );
    let empty_commit = empty["structuredContent"]["stdoutTail"].as_str().unwrap();
    assert_eq!(empty_commit.len(), 40);
    assert_ne!(
        empty_commit, original_head,
        "an empty private commit must advance only Agent Git"
    );

    let empty_original = call(&endpoint, "workspace.get", json!({"workspaceId":empty_ws}));
    assert_ne!(empty_original["isError"], true, "{empty_original}");
    assert_eq!(
        empty_original["structuredContent"]["dirty"], false,
        "the outer root-owned Git tree is intentionally byte-clean: {empty_original}"
    );
    let source_digest = empty_original["structuredContent"]["sourceStateDigest"]
        .as_str()
        .expect("original CAS source state");
    let refused = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":empty_ws,"consumerReleased":true,"force":false,
              "expectedSourceStateDigest":source_digest}),
    );
    assert_eq!(
        refused["isError"], true,
        "private-only candidate cannot disappear from the original CAS Close: {refused}"
    );
    assert_eq!(
        refused["structuredContent"]["error"]["code"], "WORKSPACE_DIRTY",
        "{refused}"
    );
    let snapshot = fixture
        .root
        .join("store/cache/workspaces")
        .join(empty_ws)
        .join("agent-git");
    assert!(
        snapshot.join("objects").is_dir(),
        "private candidate must remain"
    );
    let receiver = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .arg("fetch")
        .args(["--no-tags"])
        .arg(&snapshot)
        .arg("refs/heads/agent-work:refs/heads/reviewed-empty-output")
        .output()
        .unwrap();
    assert!(
        receiver.status.success(),
        "consumer must import independently: {}",
        String::from_utf8_lossy(&receiver.stderr)
    );
    let received = Command::new("git")
        .arg("-C")
        .arg(&repo)
        .args(["rev-parse", "refs/heads/reviewed-empty-output"])
        .output()
        .unwrap();
    assert_eq!(
        String::from_utf8(received.stdout).unwrap().trim(),
        empty_commit
    );
    // The independent test-owned consumer now possesses immutable Git
    // objects. Only then may the source-side private ref be relinquished.
    let retired = Command::new("git")
        .arg("--git-dir")
        .arg(&snapshot)
        .args(["update-ref", "refs/heads/agent-work", original_head])
        .output()
        .unwrap();
    assert!(
        retired.status.success(),
        "retire candidate after receiver readback: {}",
        String::from_utf8_lossy(&retired.stderr)
    );
    let closed = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":empty_ws,"consumerReleased":true,"force":false,
              "expectedSourceStateDigest":source_digest}),
    );
    assert_ne!(
        closed["isError"], true,
        "candidate accepted, original native Close: {closed}"
    );
    assert_eq!(closed["structuredContent"]["removed"], true, "{closed}");
    assert!(
        !snapshot.exists(),
        "old private Git cache was not collected"
    );
    eprintln!("R60_REAL_PG18_GIT_EMPTY_COMMIT_SOURCECLEAN_NATIVE_CLOSE_DENY_THEN_INDEPENDENT_ACCEPT_CLOSE_PASS");
    eprintln!("R63_ORDINARY_NONROOT_PRIVATE_GIT_ORIGINAL_SOURCE_RECIPIENT_PASS");
}

/**
 * Original PG/Native consumer contract for a real operator cutover:
 * (a) legacy already-committed trusted effect remains reconnectable by
 * exact principal+clientRequestId after new admission is restricted;
 * (b) a new same-bearer trusted_local Job is DENIED before any PG Job birth;
 * (c) a new contained_local Job still launches under the same PG authority.
 * The fixture uses disposable PG18, real HTTP MCP and a native systemd Runner.
 */
#[test]
#[ignore = "requires disposable PostgreSQL18 and real systemd transient units"]
fn pg_normal_contained_only_denies_new_trusted_but_recovers_old_committed_job() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    // Original contained_local consumer needs the native nonroot Git owner
    // established on the Workspace BEFORE the trusted->contained cutover.
    // This is the existing mature fixture mechanism, not a new Runtime grant.
    fixture.contained_nonroot_test = true;
    let repo = fixture.repo();
    let initial_endpoint = fixture.endpoint();
    let opened = call(
        &initial_endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-r60-profile","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");

    let old_request = json!({
        "clientRequestId":"r60-original-trusted-before-cutover",
        "execution":{
            "workspaceId":"ws-r60-profile",
            "executable":"/usr/bin/printf",
            "args":["R60_ORIGINAL_TRUSTED_ONCE"],
            "cwdRelative":".",
            "executionProfile":"trusted_local",
            "timeoutMs":15000
        },
        "waitMs":10000,
        "stdoutTailBytes":1024
    });
    let mut original = call(&initial_endpoint, "workspace.exec", old_request.clone());
    assert_ne!(original["isError"], true, "{original}");
    let original_id = original["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    for _ in 0..30 {
        if original["structuredContent"]["executionTerminal"] == true {
            break;
        }
        original = call(
            &initial_endpoint,
            "job.observe",
            json!({
                "jobId":original_id,"waitMs":2000,"stdoutTailBytes":1024
            }),
        );
    }
    assert_eq!(
        original["structuredContent"]["executionDisposition"], "succeeded",
        "{original}"
    );
    assert_eq!(
        original["structuredContent"]["stdoutTail"],
        "R60_ORIGINAL_TRUSTED_ONCE"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );

    let mut old_endpoint = fixture.endpoint.take().unwrap();
    old_endpoint.kill().unwrap();
    old_endpoint.wait().unwrap();
    fixture.ordinary_contained_only = true;
    let restricted_endpoint = fixture.endpoint();

    let described = call(
        &restricted_endpoint,
        "runtime.describe",
        json!({"schemaVersion":1}),
    );
    assert_ne!(described["isError"], true, "{described}");
    let profiles = described["structuredContent"]["targets"]
        .as_array()
        .unwrap()
        .iter()
        .find(|t| t["target"] == "local_linux")
        .unwrap()["executionProfiles"]
        .clone();
    assert_eq!(
        profiles,
        json!(["contained_local"]),
        "Agent-visible discovery must not advertise the unqualified privileged profile"
    );

    let recovered = call(&restricted_endpoint, "workspace.exec", old_request);
    assert_ne!(
        recovered["isError"], true,
        "already committed old Job must remain retrievable across restricted cutover: {recovered}"
    );
    assert_eq!(recovered["structuredContent"]["jobId"], original_id);
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1,
        "idempotent replay must never create another external effect"
    );

    let forbidden = call(
        &restricted_endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":"r60-new-trusted-must-not-be-admitted",
            "execution":{"workspaceId":"ws-r60-profile","executable":"/usr/bin/printf",
                "args":["R60_PRIVILEGED_SPAWN_SHOULD_NOT_HAPPEN"],"cwdRelative":".",
                "executionProfile":"trusted_local","timeoutMs":10000},
            "waitMs":0
        }),
    );
    assert_eq!(forbidden["isError"], true, "{forbidden}");
    assert_eq!(
        forbidden["structuredContent"]["error"]["code"], "AUTHORIZATION_DENIED",
        "ordinary bearer cannot self-upgrade execution profile"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );

    let plan_forbidden = call(
        &restricted_endpoint,
        "workspace.execPlan",
        json!({
            "clientRequestId":"r60-trusted-plan-must-be-denied",
            "execution":{"workspaceId":"ws-r60-profile","executionProfile":"trusted_local",
                "steps":[{"id":"unsafe","executable":"/usr/bin/printf",
                    "args":["R60_TRUSTED_PLAN_SHOULD_NOT_RUN"],"cwdRelative":".","timeoutMs":5000}]},
            "waitMs":0
        }),
    );
    assert_eq!(plan_forbidden["isError"], true, "{plan_forbidden}");
    assert_eq!(
        plan_forbidden["structuredContent"]["error"]["code"],
        "AUTHORIZATION_DENIED"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );

    let mut contained = call(
        &restricted_endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":"r60-new-contained-positive-native",
            "execution":{"workspaceId":"ws-r60-profile","executable":"/usr/bin/printf",
                "args":["R60_CONTAINED_NATIVE_WORKS"],"cwdRelative":".",
                "executionProfile":"contained_local","timeoutMs":20000},
            "waitMs":10000,"stdoutTailBytes":1024
        }),
    );
    assert_ne!(contained["isError"], true, "{contained}");
    let contained_id = contained["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    for _ in 0..30 {
        if contained["structuredContent"]["executionTerminal"] == true {
            break;
        }
        contained = call(
            &restricted_endpoint,
            "job.observe",
            json!({
            "jobId":contained_id,"waitMs":2000,"stdoutTailBytes":1024}),
        );
        assert_ne!(contained["isError"], true, "{contained}");
    }
    assert_eq!(
        contained["structuredContent"]["executionDisposition"], "succeeded",
        "{contained}"
    );
    assert_eq!(
        contained["structuredContent"]["stdoutTail"],
        "R60_CONTAINED_NATIVE_WORKS"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        2
    );
    let artifacts = contained["structuredContent"]["artifacts"]
        .as_array()
        .unwrap();
    let stdout = artifacts.iter().find(|v| v["kind"] == "stdout").unwrap();
    let bytes = call(
        &restricted_endpoint,
        "artifact.read",
        json!({"jobId":contained_id,"artifactId":stdout["artifactId"],
               "offset":0,"maxBytes":1024}),
    );
    assert_eq!(
        bytes["structuredContent"]["content"],
        "R60_CONTAINED_NATIVE_WORKS"
    );
    eprintln!("R60_AUTHENTICATED_PROFILE_CUTOVER_TRUSTED_DENIED_OLD_REPLAY_CONTAINED_NATIVE_GREEN");
}

/** Direct MCP Tool callers omit executionProfile by original schema default.
 * Only the authenticated restricted ingress may re-interpret the implicit
 * NEW effect after Runtime first checks the old exact request identity.
 */
#[test]
#[ignore = "requires disposable PostgreSQL18 and real native systemd Runner"]
fn pg_direct_implicit_profile_exact_replay_and_explicit_trusted_denial() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    fixture.ordinary_contained_only = true;
    let repo = fixture.repo();
    let url = fixture.endpoint();
    let opened = call(
        &url,
        "workspace.open",
        json!({
            "workspaceId":"ws-r61-native-direct","sourceRepo":repo,"sourceRevision":"HEAD"
        }),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let request = json!({
        "clientRequestId":"r61-native-direct-omitted-profile",
        "execution":{"workspaceId":"ws-r61-native-direct",
            "executable":"/usr/bin/printf","args":["R61_DIRECT_NATIVE_CONTAINED"],
            "cwdRelative":".","timeoutMs":20000},
        "waitMs":10000,"stdoutTailBytes":1024
    });
    let mut current = call(&url, "workspace.exec", request.clone());
    assert_ne!(current["isError"], true, "{current}");
    let id = current["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    for _ in 0..30 {
        if current["structuredContent"]["executionTerminal"] == true {
            break;
        }
        current = call(
            &url,
            "job.observe",
            json!({
                "jobId":id,"waitMs":2000,"stdoutTailBytes":1024
            }),
        );
        assert_ne!(current["isError"], true, "{current}");
    }
    assert_eq!(
        current["structuredContent"]["executionDisposition"], "succeeded",
        "{current}"
    );
    assert_eq!(
        current["structuredContent"]["stdoutTail"],
        "R61_DIRECT_NATIVE_CONTAINED"
    );
    let replay = call(&url, "workspace.exec", request);
    assert_ne!(replay["isError"], true, "{replay}");
    assert_eq!(replay["structuredContent"]["jobId"], id);
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );
    let denied = call(
        &url,
        "workspace.exec",
        json!({
            "clientRequestId":"r61-native-direct-explicit-trusted-deny",
            "execution":{"workspaceId":"ws-r61-native-direct",
              "executable":"/usr/bin/true","cwdRelative":".",
              "executionProfile":"trusted_local","timeoutMs":10000},
            "waitMs":0
        }),
    );
    assert_eq!(denied["isError"], true, "{denied}");
    assert_eq!(
        denied["structuredContent"]["error"]["code"],
        "AUTHORIZATION_DENIED"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );

    let plan = json!({
        "clientRequestId":"r61-native-direct-plan-omitted-profile",
        "execution":{"workspaceId":"ws-r61-native-direct",
            "steps":[{"id":"single","executable":"/usr/bin/printf",
                "args":["R61_NATIVE_PLAN_CONTAINED"],
                "cwdRelative":".","timeoutMs":10000}],
            "timeoutMs":20000},
        "waitMs":10000,"stdoutTailBytes":1024
    });
    let mut planned = call(&url, "workspace.execPlan", plan.clone());
    assert_ne!(planned["isError"], true, "{planned}");
    let pid = planned["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    for _ in 0..30 {
        if planned["structuredContent"]["executionTerminal"] == true {
            break;
        }
        planned = call(
            &url,
            "job.observe",
            json!({
                "jobId":pid,"waitMs":2000,"stdoutTailBytes":1024
            }),
        );
        assert_ne!(planned["isError"], true, "{planned}");
    }
    assert_eq!(
        planned["structuredContent"]["executionDisposition"], "succeeded",
        "{planned}"
    );
    assert_eq!(
        planned["structuredContent"]["stdoutTail"],
        "R61_NATIVE_PLAN_CONTAINED"
    );
    let plan_replay = call(&url, "workspace.execPlan", plan);
    assert_ne!(plan_replay["isError"], true, "{plan_replay}");
    assert_eq!(plan_replay["structuredContent"]["jobId"], pid);
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        2
    );
    let denied_plan = call(
        &url,
        "workspace.execPlan",
        json!({
            "clientRequestId":"r61-direct-explicit-plan-trusted-deny",
            "execution":{
                "workspaceId":"ws-r61-native-direct",
                "executionProfile":"trusted_local",
                "steps":[{"id":"forbidden","executable":"/usr/bin/true",
                    "cwdRelative":".","timeoutMs":5000}],
                "timeoutMs":10000
            },
            "waitMs":0
        }),
    );
    assert_eq!(denied_plan["isError"], true, "{denied_plan}");
    assert_eq!(
        denied_plan["structuredContent"]["error"]["code"],
        "AUTHORIZATION_DENIED"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        2
    );
    eprintln!("R61_DIRECT_MCP_IMPLICIT_NATIVE_EXEC_AND_PLAN_EXACT_REPLAY_GREEN");
}
