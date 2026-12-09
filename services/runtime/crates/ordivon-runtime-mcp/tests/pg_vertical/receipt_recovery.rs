use super::{
    Command, Duration, Fixture, Instant, MetadataExt, PathBuf, Value, call, committed_40001_job_id,
    fs, json, rpc, thread,
};

#[test]
fn committed_observation_retry_never_reclassifies_uncommitted_effect() {
    let value = json!({"isError":true,"structuredContent":{"error":{
        "commitState":"committed","retryClass":"reconcile_first",
        "code":"REGISTRY_UNAVAILABLE","operationId":"job-known",
        "message":"PostgreSQL: SqlState(E40001)"
    }}});
    // Current PostgreSQL 40001 is REGISTRY_BUSY; historical adapters may
    // project REGISTRY_UNAVAILABLE. Only committed E40001 is safe to observe.
    for code in ["REGISTRY_BUSY", "REGISTRY_UNAVAILABLE"] {
        let mut variant = value.clone();
        variant["structuredContent"]["error"]["code"] = json!(code);
        assert_eq!(committed_40001_job_id(&variant), Some("job-known"));
    }
    for replacement in [
        json!({"commitState":"not_committed"}),
        json!({"retryClass":"safe_same_request"}),
        json!({"code":"INVALID_ARGUMENT"}),
        json!({"message":"other database failure"}),
        json!({"operationId":null}),
    ] {
        let mut mutant = value.clone();
        for (key, value) in replacement.as_object().unwrap() {
            mutant["structuredContent"]["error"][key] = value.clone();
        }
        assert_eq!(committed_40001_job_id(&mutant), None, "{mutant}");
    }
}

#[test]
#[ignore = "requires disposable PostgreSQL, systemd Runner and kernel lock observation"]
fn pg_native_late_result_wins_at_stop_receipt_lock() {
    use sha2::{Digest, Sha256};
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({
            "workspaceId":"ws-late-result","sourceRepo":repo,"sourceRevision":"HEAD"
        }),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let finish = fixture.root.join("allow-original-runner-finish");
    let submitted = call(
        &endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":"native-late-result-original",
            "execution":{"workspaceId":"ws-late-result","executable":"/bin/bash",
            "args":["-c","while [ ! -f \"$1\" ]; do sleep 0.1; done; printf late-result-native","fixture",finish],"cwdRelative":".","timeoutMs":60000},
            "waitMs":1000
        }),
    );
    assert_ne!(submitted["isError"], true, "{submitted}");
    let job = submitted["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    let attempt = submitted["structuredContent"]["attemptId"]
        .as_str()
        .unwrap()
        .to_owned();
    let row = fixture
        .db
        .query_one(
            "SELECT bundle_path,unit_name FROM attempts WHERE attempt_id=$1 AND job_id=$2",
            &[&attempt, &job],
        )
        .unwrap();
    let bundle = PathBuf::from(row.get::<_, String>(0));
    let unit: String = row.get(1);
    assert_eq!(unit, format!("ordivon-pg-{attempt}.service"));
    struct UnitCleanup(String);
    impl Drop for UnitCleanup {
        fn drop(&mut self) {
            let _ = Command::new("systemctl").args(["stop", &self.0]).output();
            let _ = Command::new("systemctl")
                .args(["reset-failed", &self.0])
                .output();
        }
    }
    let _unit = UnitCleanup(unit.clone());
    let deadline = Instant::now() + Duration::from_secs(35);
    loop {
        let running = call(
            &endpoint,
            "job.observe",
            json!({
                "jobId":job,"waitMs":1000,"stdoutTailBytes":0,"stderrTailBytes":0
            }),
        );
        assert_ne!(running["isError"], true, "{running}");
        if running["structuredContent"]["attemptState"] == "running" {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "original Runner not bound: {running}; endpoint log: {}",
            fs::read_to_string(fixture.root.join("endpoint.log")).unwrap_or_default()
        );
        thread::sleep(Duration::from_millis(30));
    }
    // Only this fixture's MCP process stops. The actual native Runner
    // completes, independently publishing its original verified result.
    let mut old = fixture.endpoint.take().unwrap();
    old.kill().unwrap();
    old.wait().unwrap();
    fs::write(&finish, b"finish").unwrap();
    let result = bundle.join("result.json");
    let deadline = Instant::now() + Duration::from_secs(20);
    loop {
        let status = Command::new("systemctl")
            .args(["show", &unit, "--property=LoadState", "--value"])
            .output()
            .unwrap();
        if result.is_file()
            && status.status.success()
            && String::from_utf8_lossy(&status.stdout).trim() == "not-found"
        {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "original Runner result/quiescence missing"
        );
        thread::sleep(Duration::from_millis(50));
    }
    let bytes = fs::read(&result).unwrap();
    let original: Value = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(original["jobId"], job);
    assert_eq!(original["attemptId"], attempt);
    assert_eq!(original["status"], "COMPLETED");
    assert_eq!(original["exitCode"], 0);
    let digest = format!("sha256:{}", hex::encode(Sha256::digest(&bytes)));
    let resolution: Option<String> = fixture
        .db
        .query_one("SELECT resolution FROM jobs WHERE job_id=$1", &[&job])
        .unwrap()
        .get(0);
    assert!(resolution.is_none(), "old endpoint already reconciled");
    // Controlled observation-order injection in the disposable bundle only.
    // No invented result or changed bytes: delay visibility of the real,
    // completed Runner receipt until the native stop writer is at its lock.
    let withheld = bundle.join("test-withheld-original-result.json");
    fs::rename(&result, &withheld).unwrap();
    let path = bundle.join("native-stop-evidence.lock");
    let lock = fs::OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(&path)
        .unwrap();
    lock.lock().unwrap();
    let inode = lock.metadata().unwrap().ino();
    let endpoint = fixture.endpoint();
    let endpoint_pid = fixture.endpoint.as_ref().unwrap().id();
    let observer_url = endpoint.clone();
    let observer_job = job.clone();
    let observer = thread::spawn(move || {
        call(
            &observer_url,
            "job.observe",
            json!({
                "jobId":observer_job,"waitMs":0,"stdoutTailBytes":0,"stderrTailBytes":0
            }),
        )
    });
    let deadline = Instant::now() + Duration::from_secs(10);
    let waiter = loop {
        let locks = fs::read_to_string("/proc/locks").unwrap();
        let own_tasks: Vec<u32> = fs::read_dir(format!("/proc/{endpoint_pid}/task"))
            .unwrap()
            .filter_map(|entry| entry.ok()?.file_name().to_str()?.parse().ok())
            .collect();
        if let Some(line) = locks.lines().find(|line| {
            let fields: Vec<_> = line.split_whitespace().collect();
            fields.len() >= 9
                && fields[1] == "->"
                && fields[2] == "FLOCK"
                && fields[5]
                    .parse::<u32>()
                    .is_ok_and(|pid| own_tasks.contains(&pid))
                && fields[6]
                    .rsplit(':')
                    .next()
                    .and_then(|x| x.parse::<u64>().ok())
                    == Some(inode)
        }) {
            break Some(line.to_owned());
        }
        if Instant::now() >= deadline {
            break None;
        }
        thread::sleep(Duration::from_millis(20));
    };
    // Restore the immutable original bytes before releasing our guard, even
    // if the lock witness is unavailable, so no fixture can stay blocked.
    assert!(!result.exists());
    fs::rename(&withheld, &result).unwrap();
    drop(lock);
    let observed = observer.join().unwrap();
    assert!(
        waiter.is_some(),
        "no actual native-stop lock waiter: {observed}"
    );
    println!("NATIVE_STOP_LOCK_WAITER_OBSERVED=1");
    assert_eq!(fs::read(&result).unwrap(), bytes);
    let deadline = Instant::now() + Duration::from_secs(15);
    let terminal = loop {
        let value = call(
            &endpoint,
            "job.observe",
            json!({
                "jobId":job,"waitMs":1000,"stdoutTailBytes":100,"stderrTailBytes":0
            }),
        );
        assert_ne!(value["isError"], true, "{value}");
        if value["structuredContent"]["executionTerminal"] == true {
            break value;
        }
        assert!(Instant::now() < deadline, "receipt not reconciled: {value}");
    };
    let view = &terminal["structuredContent"];
    assert_eq!(view["executionDisposition"], "succeeded", "{terminal}");
    assert_eq!(view["attemptId"], attempt);
    assert_eq!(view["resultAvailable"], true);
    assert_eq!(view["stdoutTail"], "late-result-native");
    assert!(!bundle.join("native-stop-evidence.json").exists());
    let counters=fixture.db.query_one(
        "SELECT COUNT(*) FILTER(WHERE event_type='DISPATCH_ISSUED'),COUNT(*) FILTER(WHERE event_type='JOB_TERMINAL'),COUNT(*) FILTER(WHERE reason_code='NATIVE_CGROUP_QUIESCENT_NO_TERMINAL_RESULT') FROM job_events WHERE job_id=$1",
        &[&job],
    ).unwrap();
    assert_eq!(counters.get::<_, i64>(0), 1);
    assert_eq!(counters.get::<_, i64>(1), 1);
    assert_eq!(counters.get::<_, i64>(2), 0);
    let stored=fixture.db.query_one(
        "SELECT a.result_digest,r.state FROM attempts a JOIN concurrency_reservations r ON r.attempt_id=a.attempt_id WHERE a.attempt_id=$1",
        &[&attempt],
    ).unwrap();
    assert_eq!(stored.get::<_, String>(0), digest);
    assert_eq!(stored.get::<_, String>(1), "released");
    let artifact = view["artifacts"]
        .as_array()
        .unwrap()
        .iter()
        .find(|a| a["kind"] == "stdout")
        .unwrap();
    let read = call(
        &endpoint,
        "artifact.read",
        json!({
            "jobId":job,"artifactId":artifact["artifactId"],"offset":0,"maxBytes":100
        }),
    );
    assert_eq!(read["structuredContent"]["content"], "late-result-native");
    assert_eq!(read["structuredContent"]["eof"], true);
    println!("ORIGINAL_RUNNER_RESULT={digest}; DISPATCH=1 TERMINAL=1 LOST=0; RETAINED_STDOUT=PASS");
    let workspace = call(
        &endpoint,
        "workspace.get",
        json!({"workspaceId":"ws-late-result"}),
    );
    let closed = call(
        &endpoint,
        "workspace.close",
        json!({"workspaceId":"ws-late-result","force":false,
        "consumerReleased":true,"expectedSourceStateDigest":workspace["structuredContent"]["sourceStateDigest"]}),
    );
    assert_eq!(closed["structuredContent"]["removed"], true, "{closed}");
}

#[test]
#[ignore = "real PostgreSQL18 + transient systemd timeout; verified LOST without reset-failed"]
fn failed_retained_pg_transient_auto_converges_to_lost_and_releases_capacity() {
    struct TestUnitCleanup(String);
    impl Drop for TestUnitCleanup {
        fn drop(&mut self) {
            // Only clean the disposable UUID-scoped unit created by this test.
            // A RED test must not leave a stopped failed unit behind.
            let _ = Command::new("systemctl").args(["stop", &self.0]).output();
            let _ = Command::new("systemctl")
                .args(["reset-failed", &self.0])
                .output();
        }
    }

    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-pg-failed-transient","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");

    // Force a *systemd* timeout while Runner is unable to write result.json.
    // This is the exact production counterexample: CollectMode=inactive keeps
    // a failed Unit loaded even though its kernel cgroup has been removed.
    let admitted = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-failed-transient-exact-runner",
               "execution":{"workspaceId":"ws-pg-failed-transient",
                            "executable":"/usr/bin/sleep","args":["60"],
                            "cwdRelative":".","timeoutMs":9000},
               "waitMs":0}),
    );
    assert_ne!(admitted["isError"], true, "{admitted}");
    let job_id = admitted["structuredContent"]["jobId"]
        .as_str()
        .expect("exact committed PG Job")
        .to_owned();
    let (bundle, unit): (String, String) = {
        let row = fixture
            .db
            .query_one(
                "SELECT bundle_path,unit_name FROM attempts WHERE job_id=$1",
                &[&job_id],
            )
            .unwrap();
        (row.get(0), row.get(1))
    };
    assert!(
        unit.starts_with("ordivon-pg-attempt-") && unit.ends_with(".service"),
        "only UUID-scoped disposable PG unit may be stopped: {unit}"
    );
    let _cleanup = TestUnitCleanup(unit.clone());
    let start_file = PathBuf::from(&bundle).join("runner-start.json");
    let start_deadline = Instant::now() + Duration::from_secs(8);
    while !start_file.is_file() && Instant::now() < start_deadline {
        thread::sleep(Duration::from_millis(30));
    }
    assert!(
        start_file.is_file(),
        "real Runner start witness is required"
    );
    let start: Value = serde_json::from_slice(&fs::read(&start_file).unwrap()).unwrap();
    assert_eq!(start["jobId"], job_id);
    assert_eq!(start["unitName"], unit);
    assert_eq!(
        start["controlGroup"],
        format!("/system.slice/{unit}"),
        "exact cgroup identity required"
    );

    // Freeze only this test Runner's main PID. systemd RuntimeMaxSec then
    // terminates its whole cgroup; no user command is restarted or reissued.
    let frozen = Command::new("systemctl")
        .args(["kill", "--signal=STOP", "--kill-whom=main", &unit])
        .output()
        .unwrap();
    assert!(
        frozen.status.success(),
        "freeze only the disposable Runner: {}",
        String::from_utf8_lossy(&frozen.stderr)
    );

    let deadline = Instant::now() + Duration::from_secs(42);
    let final_observation = loop {
        let observed = call(
            &endpoint,
            "job.observe",
            json!({"jobId": job_id, "waitMs": 2000, "stdoutTailBytes":500}),
        );
        assert_ne!(observed["isError"], true, "{observed}");
        if observed["structuredContent"]["executionTerminal"] == true {
            break observed;
        }
        assert!(
            Instant::now() < deadline,
            "failed retained systemd Unit left PG Job running: {observed}"
        );
        thread::sleep(Duration::from_millis(150));
    };
    assert_eq!(
        final_observation["structuredContent"]["executionDisposition"],
        "lost",
        "a dead Runner without result.json can only become LOST, never success: {final_observation}"
    );
    assert_eq!(
        final_observation["structuredContent"]["resultAvailable"],
        false
    );
    // Real systemd Runner death produces a durable PG control terminal but
    // no Runner result. This is the native R4 counterexample consumed by
    // Gateway and Harness: this test qualifies Runtime's projection only.
    assert_eq!(
        final_observation["structuredContent"]["deliveryDisposition"], "unknown",
        "mechanical PG convergence is not execution result delivery: {final_observation}"
    );
    assert_eq!(
        final_observation["structuredContent"]["recoveryRequired"], false,
        "the native cgroup is quiescent; result uncertainty is independent of control recovery"
    );
    let listed = call(
        &endpoint,
        "job.list",
        json!({"clientRequestId":"pg-failed-transient-exact-runner","limit":2}),
    );
    assert_ne!(listed["isError"], true, "{listed}");
    let rows = listed["structuredContent"]["jobs"].as_array().unwrap();
    assert_eq!(
        rows.len(),
        1,
        "the original Job must have one exact owner identity"
    );
    assert_eq!(rows[0]["jobId"], job_id);
    assert_eq!(rows[0]["executionDisposition"], "lost");
    assert_eq!(rows[0]["deliveryDisposition"], "unknown", "{listed}");
    assert_eq!(rows[0]["resultAvailable"], false, "{listed}");
    assert!(
        !PathBuf::from(&bundle).join("result.json").exists(),
        "this case specifically requires OS-only recovery"
    );
    let receipt: Value = serde_json::from_slice(
        &fs::read(PathBuf::from(&bundle).join("native-stop-evidence.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(receipt["terminalState"], "lost");
    assert_eq!(
        receipt["failedUnitInvocationBound"], true,
        "identity-bound failed retained systemd Unit must be the actual reason for convergence: {receipt}"
    );
    assert_eq!(receipt["activeState"], "failed");
    assert_eq!(receipt["loadState"], "loaded");
    assert_eq!(receipt["nativeCgroupState"], "removed");
    assert_eq!(receipt["kernelCgroupRemoved"], true);
    let reservation: String = fixture
        .db
        .query_one(
            "SELECT r.state FROM concurrency_reservations r JOIN attempts a ON a.attempt_id=r.attempt_id WHERE a.job_id=$1",
            &[&job_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(reservation, "released");
    let count: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&job_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(count, 1, "native recovery must not relaunch the attempt");
    // #1191: the terminal OS-only receipt is immutable; raw stream files
    // have no qualified Artifact identity. A separate fixture-owned writer
    // after the real LOST transition cannot change that distinction.
    let terminal = &final_observation["structuredContent"];
    let attempt = terminal["attemptId"].as_str().unwrap();
    let inventory = terminal["artifacts"].as_array().unwrap();
    assert_eq!(inventory.len(), 1, "{terminal}");
    assert_eq!(inventory[0]["kind"], "native_stop_evidence");
    let evidence_id = inventory[0]["artifactId"].as_str().unwrap();
    let read_evidence = || {
        let result = call(
            &endpoint,
            "artifact.read",
            json!({"jobId":job_id,"artifactId":evidence_id,"offset":0,"maxBytes":4096}),
        );
        assert_ne!(result["isError"], true, "{result}");
        let value = result["structuredContent"].clone();
        assert_eq!(value["eof"], true);
        assert_eq!(value["digest"], inventory[0]["digest"]);
        value
    };
    let original_evidence = read_evidence();
    let raw_stdout = PathBuf::from(&bundle).join("stdout.log");
    let raw_stderr = PathBuf::from(&bundle).join("stderr.log");
    // Actual child process, not the original Runner (which is already
    // quiescent). All paths are confined to this disposable native fixture.
    assert!(PathBuf::from(&bundle).starts_with(&fixture.root));
    let writer = Command::new("/usr/bin/sh")
        .args([
            "-c",
            "printf late-stdout >> \"$1\"; printf late-stderr >> \"$2\"",
            "fixture-writer",
        ])
        .arg(&raw_stdout)
        .arg(&raw_stderr)
        .status()
        .unwrap();
    assert!(writer.success());
    assert!(fs::read(&raw_stdout).unwrap().ends_with(b"late-stdout"));
    assert!(fs::read(&raw_stderr).unwrap().ends_with(b"late-stderr"));
    let observed = call(
        &endpoint,
        "job.observe",
        json!({"jobId":job_id,"waitMs":0,"stdoutTailBytes":500,"stderrTailBytes":500}),
    );
    assert_ne!(observed["isError"], true, "{observed}");
    let after = &observed["structuredContent"];
    assert_eq!(after["attemptId"], attempt);
    assert_eq!(after["executionDisposition"], "lost");
    assert_eq!(after["deliveryDisposition"], "unknown");
    assert_eq!(after["resultAvailable"], false);
    assert_eq!(after["artifacts"], terminal["artifacts"]);
    assert!(!after["stdoutTail"]
        .as_str()
        .unwrap_or("")
        .contains("late-stdout"));
    assert!(!after["stderrTail"]
        .as_str()
        .unwrap_or("")
        .contains("late-stderr"));
    assert_eq!(read_evidence(), original_evidence);
    let exact = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-failed-transient-exact-runner",
               "execution":{"workspaceId":"ws-pg-failed-transient",
                            "executable":"/usr/bin/sleep","args":["60"],
                            "cwdRelative":".","timeoutMs":9000},
               "waitMs":0}),
    );
    assert_ne!(exact["isError"], true, "{exact}");
    assert_eq!(exact["structuredContent"]["jobId"], job_id);
    assert_eq!(exact["structuredContent"]["attemptId"], attempt);
    assert_eq!(exact["structuredContent"]["executionDisposition"], "lost");
    let row = fixture
        .db
        .query_one(
            "SELECT (SELECT count(*) FROM attempts WHERE job_id=$1),
                (SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'),
                (SELECT count(*) FROM artifacts WHERE job_id=$1)",
            &[&job_id],
        )
        .unwrap();
    assert_eq!(
        (
            row.get::<_, i64>(0),
            row.get::<_, i64>(1),
            row.get::<_, i64>(2)
        ),
        (1, 1, 1)
    );
    assert_eq!(read_evidence(), original_evidence);
    println!("LOST_LATE_WRITER_RAW_MUTATED=2 IMMUTABLE_RECEIPT_UNCHANGED=1 DISPATCHES=1");

    // The systemd failed Unit must be retained until the PG terminal commit,
    // then unloaded by the EXISTING terminal-only cleanup, not by the
    // disposable test's Drop guard. Otherwise the root incident is merely
    // shifted from leaked PG reservations to leaked supervisor failed units.
    let unloaded_deadline = Instant::now() + Duration::from_secs(4);
    loop {
        let unit_state = Command::new("systemctl")
            .args(["show", &unit, "--property=LoadState"])
            .output()
            .unwrap();
        assert!(unit_state.status.success());
        let state = String::from_utf8_lossy(&unit_state.stdout);
        if state.trim() == "LoadState=not-found" {
            break;
        }
        assert!(
            Instant::now() < unloaded_deadline,
            "committed LOST must release the failed transient Unit too: {state}"
        );
        thread::sleep(Duration::from_millis(50));
    }
}

#[test]
#[ignore = "requires disposable PostgreSQL binaries and authorized native Runner execution"]
fn fresh_pg_mcp_terminal_serialization_abort_preserves_physical_effect() {
    let mut fixture = Fixture::new();
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-terminal-abort","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    // This cluster belongs exclusively to Fixture. An ordinary native command
    // finishes first; the terminal journal transaction then receives one real
    // server SQLSTATE 40001. The sequence persists across transaction rollback.
    fixture
        .db
        .batch_execute(
            "CREATE SEQUENCE terminal_abort_once;
         GRANT USAGE ON SEQUENCE terminal_abort_once TO runtime_app;
         CREATE FUNCTION terminal_abort_once_fn() RETURNS trigger LANGUAGE plpgsql AS $$
         BEGIN
           IF NEW.event_type = 'JOB_TERMINAL' THEN
             IF nextval('fresh.terminal_abort_once') = 1 THEN
               RAISE EXCEPTION SQLSTATE '40001' USING MESSAGE = 'disposable terminal abort';
             END IF;
           END IF;
           RETURN NEW;
         END $$;
         CREATE TRIGGER terminal_abort_once_trigger BEFORE INSERT ON job_events
         FOR EACH ROW EXECUTE FUNCTION terminal_abort_once_fn();",
        )
        .unwrap();
    let key = "pg-terminal-abort-physical-0001";
    let request = json!({
        "clientRequestId":key,
        "execution":{"workspaceId":"ws-terminal-abort","executable":"/bin/bash",
        "args":["-c","printf 'physical-once\n' >> effect-marker"],"cwdRelative":".","timeoutMs":5000},
        "waitMs":0
    });
    let admitted = rpc(
        &endpoint,
        "tools/call",
        json!({"name":"workspace.exec","arguments":request}),
    );
    let job_id: String = if admitted["isError"] == true {
        assert_eq!(
            admitted["structuredContent"]["error"]["commitState"], "committed",
            "{admitted}"
        );
        assert_eq!(
            admitted["structuredContent"]["error"]["retryClass"], "reconcile_first",
            "{admitted}"
        );
        admitted["structuredContent"]["error"]["operationId"]
            .as_str()
            .unwrap()
            .to_owned()
    } else {
        admitted["structuredContent"]["jobId"]
            .as_str()
            .unwrap()
            .to_owned()
    };
    let deadline = Instant::now() + Duration::from_secs(25);
    let mut returned_error = false;
    let terminal = loop {
        let observed = call(
            &endpoint,
            "job.observe",
            json!({"jobId":job_id,"waitMs":1000}),
        );
        if observed["isError"] == true {
            assert_eq!(
                observed["structuredContent"]["error"]["commitState"], "committed",
                "{observed}"
            );
            assert_eq!(
                observed["structuredContent"]["error"]["operationId"], job_id,
                "{observed}"
            );
            assert_eq!(
                observed["structuredContent"]["error"]["retryClass"], "reconcile_first",
                "{observed}"
            );
            returned_error = true;
        } else {
            assert_eq!(observed["structuredContent"]["jobId"], job_id, "{observed}");
            if observed["structuredContent"]["executionTerminal"] == true {
                break observed;
            }
        }
        assert!(
            Instant::now() < deadline,
            "same-job convergence timed out: {observed}"
        );
    };
    assert_eq!(
        terminal["structuredContent"]["executionDisposition"], "succeeded",
        "{terminal}"
    );
    let marker = fixture
        .root
        .join("store")
        .join("workspaces")
        .join("ws-terminal-abort")
        .join("effect-marker");
    assert_eq!(fs::read(&marker).unwrap(), b"physical-once\n");
    let faults: i64 = fixture
        .db
        .query_one("SELECT last_value FROM terminal_abort_once", &[])
        .unwrap()
        .get(0);
    assert!(
        faults >= 2,
        "must observe injected abort and later terminal retry"
    );
    let counts = fixture
        .db
        .query_one(
            "SELECT (SELECT count(*) FROM jobs WHERE client_request_id=$1),
                (SELECT count(*) FROM attempts WHERE job_id=$2),
                (SELECT count(*) FROM job_events WHERE job_id=$2 AND event_type='DISPATCH_ISSUED'),
                (SELECT count(*) FROM job_events WHERE job_id=$2 AND event_type='JOB_TERMINAL')",
            &[&key, &job_id],
        )
        .unwrap();
    assert_eq!(
        [
            counts.get::<_, i64>(0),
            counts.get(1),
            counts.get(2),
            counts.get(3)
        ],
        [1, 1, 1, 1]
    );
    println!("TERMINAL_40001_INJECTED=1 PHYSICAL_APPEND_COUNT=1 DISPATCH_COUNT=1 TERMINAL_COUNT=1 OBSERVE_ERROR_EXPOSED={returned_error}");
}
