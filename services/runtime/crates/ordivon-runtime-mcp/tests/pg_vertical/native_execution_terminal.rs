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

#[test]
#[ignore = "requires PostgreSQL binaries and authorized systemd/cgroup execution"]
fn fresh_pg_mcp_native_runner_success_and_cancel() {
    let mut fixture = Fixture::new();
    // Cargo's per-Job /run/ordivon/cargo-target is private to the test's
    // own native Unit. A sibling transient PG Runner must use the existing
    // disposable host-visible fixture copy rather than this private mount.
    fixture.host_visible_test_runner = true;
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let open = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":"ws-physical","sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(open["isError"], true, "{open}");
    let mut exec = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-native-physical-0001","execution":{"workspaceId":"ws-physical","executable":"/usr/bin/printf","args":["native-proof"],"cwdRelative":".","timeoutMs":5000},"waitMs":10000}),
    );
    assert_ne!(
        exec["isError"], true,
        "physical native launch required: {exec}"
    );
    // Resource-aware PG admission can return STARTING while the current
    // physical Job is still queued. Observe the SAME committed Job rather
    // than redispatching a second external effect.
    let admitted_id = exec["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    for _ in 0..30 {
        if exec["structuredContent"]["executionTerminal"] == true {
            break;
        }
        exec = call(
            &endpoint,
            "job.observe",
            json!({"jobId":admitted_id,"waitMs":1000,"stdoutTailBytes":256}),
        );
        assert_ne!(
            exec["isError"], true,
            "existing PG Job observation failed: {exec}"
        );
    }
    assert_eq!(
        exec["structuredContent"]["executionDisposition"], "succeeded",
        "{exec}"
    );
    assert_eq!(exec["structuredContent"]["stdoutTail"], "native-proof");
    // A terminal PostgreSQL Job intentionally has no current_attempt_id.
    // Cancelling a completed effect must return its existing Owner observation,
    // never require a current native Runner or mutate terminal truth.
    let completed_job = exec["structuredContent"]["jobId"].as_str().unwrap();
    let times = fixture
        .db
        .query_one(
            "SELECT started_at_ms,finished_at_ms FROM attempts WHERE job_id=$1",
            &[&completed_job],
        )
        .unwrap();
    let started: i64 = times.get::<_, Option<i64>>(0).expect("native Runner bound");
    let finished: i64 = times.get::<_, Option<i64>>(1).expect("terminal witness");
    let inspection = call(&endpoint, "job.get", json!({"jobId":completed_job}));
    assert_ne!(inspection["isError"], true, "{inspection}");
    // Independent direct SQL oracle for the fused artifact projection:
    // compare the actual durable native Job's full totals and kind counts.
    let expected = fixture
        .db
        .query_one(
            "SELECT count(*),COALESCE(sum(byte_length),0)::bigint,
                count(*) FILTER(WHERE truncated)
         FROM artifacts WHERE job_id=$1",
            &[&completed_job],
        )
        .unwrap();
    let mut expected_kinds = serde_json::Map::new();
    for row in fixture
        .db
        .query(
            "SELECT kind,count(*) FROM artifacts WHERE job_id=$1 GROUP BY kind",
            &[&completed_job],
        )
        .unwrap()
    {
        expected_kinds.insert(row.get::<_, String>(0), json!(row.get::<_, i64>(1)));
    }
    let expected_summary = json!({
        "count":expected.get::<_,i64>(0),
        "bytes":expected.get::<_,i64>(1),
        "truncated":expected.get::<_,i64>(2),
        "byKind":expected_kinds,
    });
    assert!(
        expected.get::<_, i64>(0) > 0,
        "actual native artifact witness required"
    );
    assert_eq!(
        inspection["structuredContent"]["artifacts"],
        expected_summary
    );
    let observed_attempt = &inspection["structuredContent"]["attempts"][0];
    assert_eq!(observed_attempt["artifactCount"], expected_summary["count"]);
    assert_eq!(observed_attempt["artifactBytes"], expected_summary["bytes"]);
    assert_eq!(
        observed_attempt["truncatedArtifacts"],
        expected_summary["truncated"]
    );
    assert_eq!(observed_attempt["resultAvailable"], true);
    println!(
        "FUSED_ARTIFACT_NATIVE_RECIPIENT_MATCH=1 COUNT={}",
        expected.get::<_, i64>(0)
    );
    // The public MCP projection must agree with the real native Job journal,
    // independently of how many timeline events the caller requests.
    let dispatch_count: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&completed_job],
        )
        .unwrap()
        .get(0);
    assert_eq!(dispatch_count, 1);
    for event_limit in [0, 1, 100] {
        let projected = call(
            &endpoint,
            "job.get",
            json!({"jobId":completed_job,"eventLimit":event_limit}),
        );
        assert_ne!(projected["isError"], true, "{projected}");
        let body = &projected["structuredContent"];
        assert_eq!(body["episodes"]["dispatches"], dispatch_count);
        assert_eq!(body["episodes"]["duplicateDispatches"], 0);
        let events = body["timeline"].as_array().unwrap();
        assert!(events.len() <= event_limit as usize);
        if event_limit == 100 {
            let issued = events
                .iter()
                .find(|e| e["eventType"] == "DISPATCH_ISSUED")
                .unwrap();
            assert_eq!(issued["attemptId"], body["attempts"][0]["attemptId"]);
        }
    }
    let attempt = &inspection["structuredContent"]["attempts"][0];
    assert_eq!(attempt["exitCode"], 0);
    assert_eq!(exec["structuredContent"]["exitCode"], attempt["exitCode"]);
    assert_eq!(attempt["startedAtMs"], started);
    assert_eq!(attempt["finishedAtMs"], finished);
    assert!(
        attempt.get("durationMs").is_none(),
        "mixed clock duration is not a physical measurement"
    );
    let listed = call(
        &endpoint,
        "job.list",
        json!({"clientRequestId":"pg-native-physical-0001","limit":1}),
    );
    assert_ne!(listed["isError"], true, "{listed}");
    assert_eq!(
        listed["structuredContent"]["jobs"][0]["startedAtMs"],
        started
    );
    let post_terminal_cancel = call(&endpoint, "job.cancel", json!({"jobId":completed_job}));
    assert_ne!(
        post_terminal_cancel["isError"], true,
        "terminal Job cancel must return the existing observation: {post_terminal_cancel}"
    );
    assert_eq!(
        post_terminal_cancel["structuredContent"]["executionDisposition"],
        "succeeded"
    );
    assert_eq!(
        post_terminal_cancel["structuredContent"]["executionTerminal"],
        true
    );
    let (desired, resolution, current_attempt): (String, Option<String>, Option<String>) = {
        let row = fixture
            .db
            .query_one(
                "SELECT desired_state,resolution,current_attempt_id FROM jobs WHERE job_id=$1",
                &[&completed_job],
            )
            .unwrap();
        (row.get(0), row.get(1), row.get(2))
    };
    assert_eq!(
        desired, "run",
        "terminal cancel must not persist a new stop intent"
    );
    assert_eq!(resolution.as_deref(), Some("succeeded"));
    assert!(
        current_attempt.is_none(),
        "terminal Job current Attempt is released by design"
    );
    let artifacts = exec["structuredContent"]["artifacts"].as_array().unwrap();
    let stdout = artifacts.iter().find(|v| v["kind"] == "stdout").unwrap();
    let read = call(
        &endpoint,
        "artifact.read",
        json!({"jobId":exec["structuredContent"]["jobId"],"artifactId":stdout["artifactId"],"offset":0,"maxBytes":100}),
    );
    assert_eq!(read["structuredContent"]["content"], "native-proof");
    // M6->M7 evidence continuity: a completed stdout Artifact is immutable
    // evidence. The tail in job.observe must not silently bypass the same
    // PostgreSQL digest check that artifact.read enforces.
    let stdout_path: String = fixture
        .db
        .query_one(
            "SELECT a.bundle_path || '/' || r.relative_path FROM artifacts r JOIN attempts a \
         ON a.attempt_id=r.attempt_id WHERE r.artifact_id=$1",
            &[&stdout["artifactId"].as_str().unwrap()],
        )
        .unwrap()
        .get(0);
    // Published stdout must be a separate verified byte carrier from the
    // Runner's mutable source, so a delayed producer append cannot erase an
    // already-received Artifact. This is a genuine PG/Native consumer check.
    let original_stdout = PathBuf::from(&stdout_path).with_file_name("stdout.log");
    assert_ne!(
        PathBuf::from(&stdout_path),
        original_stdout,
        "registered bytes still alias the mutable Runner source"
    );
    fs::write(&original_stdout, b"late-producer-append-after-terminal").unwrap();
    let published_artifact = call(
        &endpoint,
        "artifact.read",
        json!({"jobId":completed_job,"artifactId":stdout["artifactId"],"offset":0,"maxBytes":100}),
    );
    assert_eq!(
        published_artifact["structuredContent"]["content"], "native-proof",
        "a mutable Runner source must not invalidate an already published Artifact"
    );
    // Only the disposable, already terminal fixture may retire its raw log.
    // The public readback must depend on the committed Artifact, not the preview.
    fs::remove_file(&original_stdout).unwrap();
    let retired_raw = call(
        &endpoint,
        "job.observe",
        json!({"jobId":completed_job,"waitMs":0,"stdoutTailBytes":4,"stderrTailBytes":0}),
    );
    assert_ne!(retired_raw["isError"], true, "{retired_raw}");
    assert_eq!(retired_raw["structuredContent"]["stdoutTail"], "roof");
    assert_eq!(retired_raw["structuredContent"]["stdoutOffset"], 8);
    assert_eq!(retired_raw["structuredContent"]["stdoutNextOffset"], 12);
    assert_eq!(retired_raw["structuredContent"]["stdoutAvailableBytes"], 12);
    let after_raw_retire = call(
        &endpoint,
        "artifact.read",
        json!({"jobId":completed_job,"artifactId":stdout["artifactId"],"offset":0,"maxBytes":100}),
    );
    assert_eq!(
        after_raw_retire["structuredContent"]["content"],
        "native-proof"
    );
    fs::write(&stdout_path, b"forged-stdout-after-terminal").unwrap();
    let forged_artifact = call(
        &endpoint,
        "artifact.read",
        json!({
            "jobId":exec["structuredContent"]["jobId"],
            "artifactId":stdout["artifactId"],"offset":0,"maxBytes":100
        }),
    );
    assert_eq!(forged_artifact["isError"], true, "{forged_artifact}");
    let forged_observation = call(
        &endpoint,
        "job.observe",
        json!({
            "jobId":exec["structuredContent"]["jobId"],
            "waitMs":0,"waitUntil":"change_or_terminal",
            "stdoutTailBytes":200,"stderrTailBytes":0
        }),
    );
    assert_eq!(
        forged_observation["isError"], true,
        "terminal stdoutTail bypassed Artifact digest while artifact.read rejected it: {forged_observation}"
    );
    let forged_zero_tail = call(
        &endpoint,
        "job.observe",
        json!({"jobId":completed_job,"waitMs":0,"stdoutTailBytes":0,"stderrTailBytes":0}),
    );
    assert_eq!(forged_zero_tail["isError"], true, "{forged_zero_tail}");
    fs::write(&stdout_path, b"native-proof").unwrap();
    let restored = call(
        &endpoint,
        "job.observe",
        json!({
            "jobId":exec["structuredContent"]["jobId"],"waitMs":0,
            "stdoutTailBytes":200,"stderrTailBytes":0
        }),
    );
    assert_ne!(restored["isError"], true, "{restored}");
    assert_eq!(restored["structuredContent"]["stdoutTail"], "native-proof");
    // The same committed-evidence law must cover stderr, including an
    // originally empty stderr Artifact, not just the nonempty stdout.
    let stderr_artifact = artifacts.iter().find(|v| v["kind"] == "stderr").unwrap();
    let stderr_path: String = fixture
        .db
        .query_one(
            "SELECT a.bundle_path || '/' || r.relative_path FROM artifacts r JOIN attempts a \
         ON a.attempt_id=r.attempt_id WHERE r.artifact_id=$1",
            &[&stderr_artifact["artifactId"].as_str().unwrap()],
        )
        .unwrap()
        .get(0);
    let original_stderr = PathBuf::from(&stderr_path).with_file_name("stderr.log");
    assert_ne!(PathBuf::from(&stderr_path), original_stderr);
    fs::write(&original_stderr, b"late-stderr-after-terminal").unwrap();
    let still_empty_stderr = call(
        &endpoint,
        "job.observe",
        json!({"jobId":completed_job,"waitMs":0,"stdoutTailBytes":0,"stderrTailBytes":200}),
    );
    assert_ne!(still_empty_stderr["isError"], true, "{still_empty_stderr}");
    assert!(
        still_empty_stderr["structuredContent"]["stderrTail"].is_null()
            || still_empty_stderr["structuredContent"]["stderrTail"] == "",
        "empty stderr must not gain bytes from its mutable Runner source: {still_empty_stderr}"
    );
    let still_empty_artifact = call(
        &endpoint,
        "artifact.read",
        json!({"jobId":completed_job,"artifactId":stderr_artifact["artifactId"],"offset":0,"maxBytes":100}),
    );
    assert_ne!(
        still_empty_artifact["isError"], true,
        "{still_empty_artifact}"
    );
    assert_eq!(still_empty_artifact["structuredContent"]["content"], "");
    fs::write(&stderr_path, b"forged-stderr-after-terminal").unwrap();
    let forged_stderr = call(
        &endpoint,
        "job.observe",
        json!({
            "jobId":exec["structuredContent"]["jobId"],
            "waitMs":0,"stdoutTailBytes":0,"stderrTailBytes":200
        }),
    );
    assert_eq!(
        forged_stderr["isError"], true,
        "completed stderrTail cannot bypass Artifact digest: {forged_stderr}"
    );
    fs::write(&stderr_path, b"").unwrap();
    // Cross-module M4/M8 identity must separate the replay-stable request
    // from the world-bound committed Operation. Different new client keys
    // with the same proposal and changed Workspace content should preserve
    // request identity but bind different immutable execution plans.
    let first_id: String = exec["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    let first_digests = fixture.db.query_one(
        "SELECT request_digest,operation_digest,execution_plan_digest FROM jobs WHERE job_id=$1",
        &[&first_id],
    ).unwrap();
    let first_request: String = first_digests.get(0);
    let first_operation: String = first_digests.get(1);
    let first_plan: String = first_digests.get(2);
    let changed = call(
        &endpoint,
        "workspace.mutate",
        json!({
            "workspaceId":"ws-physical",
            "mutations":[{"mode":"WRITE","relativePath":"new-state.txt","content":"new-source"}]
        }),
    );
    assert_ne!(changed["isError"], true, "{changed}");
    // Reusing the committed clientRequestId must not re-interpret the now
    // changed Workspace, compute a fresh operation, or launch twice.
    let replay_after_drift = call(
        &endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":"pg-native-physical-0001",
            "execution":{"workspaceId":"ws-physical","executable":"/usr/bin/printf",
                         "args":["native-proof"],"cwdRelative":".","timeoutMs":5000},
            "waitMs":10000
        }),
    );
    assert_ne!(replay_after_drift["isError"], true, "{replay_after_drift}");
    assert_eq!(replay_after_drift["structuredContent"]["jobId"], first_id);
    let dispatch_count: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&first_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        dispatch_count, 1,
        "exact replay must never redispatch the first Attempt"
    );
    let second = call(
        &endpoint,
        "workspace.exec",
        json!({
            "clientRequestId":"pg-native-physical-0002",
            "execution":{"workspaceId":"ws-physical","executable":"/usr/bin/printf",
                         "args":["native-proof"],"cwdRelative":".","timeoutMs":5000},
            "waitMs":10000
        }),
    );
    assert_ne!(second["isError"], true, "{second}");
    assert_eq!(
        second["structuredContent"]["executionDisposition"], "succeeded",
        "{second}"
    );
    let second_id = second["structuredContent"]["jobId"].as_str().unwrap();
    let second_digests = fixture.db.query_one(
        "SELECT request_digest,operation_digest,execution_plan_digest FROM jobs WHERE job_id=$1",
        &[&second_id],
    ).unwrap();
    let second_request: String = second_digests.get(0);
    let second_operation: String = second_digests.get(1);
    let second_plan: String = second_digests.get(2);
    assert_eq!(
        first_request, second_request,
        "clientRequestId is not part of request identity"
    );
    assert_ne!(
        first_plan, second_plan,
        "Workspace source drift must change frozen plan"
    );
    assert_ne!(
        first_operation, second_operation,
        "M4/M8 Operation identity must bind the frozen world, not merely the proposal"
    );
    // Native multi-step plan is one PG Job/Attempt and one Runner launch.
    let plan_request = json!({
        "clientRequestId":"pg-native-plan-0001",
        "execution":{"workspaceId":"ws-physical","steps":[
            {"id":"first","executable":"/usr/bin/printf","args":["pg-plan-first"],"cwdRelative":".","timeoutMs":4000},
            {"id":"second","executable":"/usr/bin/printf","args":["pg-plan-second"],"cwdRelative":".","timeoutMs":4000}
        ]},
        "waitMs":12000,"stdoutTailBytes":8192
    });
    let planned_first = call(&endpoint, "workspace.execPlan", plan_request.clone());
    // The physical Job can already be committed when a later PostgreSQL
    // reconciliation/observation snapshot reports 40001. In that case do
    // NOT resubmit the effect: retain the exact committed operation identity
    // and reconcile by Job ID, as the public MCP retry contract requires.
    let planned = if planned_first["isError"] == true {
        assert_eq!(
            planned_first["structuredContent"]["error"]["commitState"], "committed",
            "{planned_first}"
        );
        assert_eq!(
            planned_first["structuredContent"]["error"]["retryClass"], "reconcile_first",
            "{planned_first}"
        );
        let committed = planned_first["structuredContent"]["error"]["operationId"]
            .as_str()
            .expect("known committed operationId")
            .to_string();
        let mut observed = serde_json::Value::Null;
        for _ in 0..5 {
            observed = call(
                &endpoint,
                "job.observe",
                json!({"jobId":committed,"waitMs":12000,"stdoutTailBytes":8192}),
            );
            if observed["isError"] != true {
                break;
            }
            assert_eq!(
                observed["structuredContent"]["error"]["commitState"], "committed",
                "{observed}"
            );
            assert_eq!(
                observed["structuredContent"]["error"]["operationId"], committed,
                "{observed}"
            );
        }
        observed
    } else {
        planned_first
    };
    assert_ne!(planned["isError"], true, "{planned}");
    assert_eq!(
        planned["structuredContent"]["executionDisposition"], "succeeded",
        "{planned}"
    );
    let plan_output = planned["structuredContent"]["stdoutTail"]
        .as_str()
        .unwrap_or("");
    assert!(plan_output.contains("pg-plan-first"), "{planned}");
    assert!(plan_output.contains("pg-plan-second"), "{planned}");
    let plan_id = planned["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_string();
    let plan_replay = call(&endpoint, "workspace.execPlan", plan_request);
    assert_ne!(plan_replay["isError"], true, "{plan_replay}");
    assert_eq!(plan_replay["structuredContent"]["jobId"], plan_id);
    let issued: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&plan_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(issued, 1, "idempotent plan replay cannot launch again");

    // Fail-fast is proven by exact Runner output, not simulated by MCP.
    let stopped = call(
        &endpoint,
        "workspace.execPlan",
        json!({
            "clientRequestId":"pg-native-plan-failfast-0001",
            "execution":{"workspaceId":"ws-physical","steps":[
                {"id":"fail","executable":"/usr/bin/false","cwdRelative":".","timeoutMs":3000},
                {"id":"must-not-run","executable":"/usr/bin/printf","args":["FAILFAST_BROKEN"],"cwdRelative":".","timeoutMs":3000}
            ]},"waitMs":12000,"stdoutTailBytes":8192
        }),
    );
    assert_ne!(stopped["isError"], true, "{stopped}");
    assert_eq!(
        stopped["structuredContent"]["executionDisposition"], "failed",
        "{stopped}"
    );
    assert!(
        !stopped["structuredContent"]["stdoutTail"]
            .as_str()
            .unwrap_or("")
            .contains("FAILFAST_BROKEN"),
        "{stopped}"
    );
    // The actual Gateway/Agent job.list consumer must retain the terminal
    // Attempt after jobs.current_attempt_id is cleared on completion.
    let finished_list = call(
        &endpoint,
        "job.list",
        json!({"clientRequestId":"pg-native-plan-failfast-0001","limit":2}),
    );
    assert_ne!(finished_list["isError"], true, "{finished_list}");
    let listed_attempt = &finished_list["structuredContent"]["jobs"][0];
    assert_eq!(listed_attempt["executionTerminal"], true, "{finished_list}");
    assert_eq!(
        listed_attempt["attemptId"], stopped["structuredContent"]["attemptId"],
        "terminal list lost the last Attempt: {finished_list}"
    );
    assert_eq!(
        listed_attempt["exitCode"], stopped["structuredContent"]["exitCode"],
        "terminal list lost the final process exit: {finished_list}"
    );
    assert_eq!(listed_attempt["resultAvailable"], true, "{finished_list}");
    assert_eq!(
        listed_attempt["deliveryDisposition"], "committed",
        "{finished_list}"
    );
    let sleep = call(
        &endpoint,
        "workspace.exec",
        json!({"clientRequestId":"pg-native-cancel-0001","execution":{"workspaceId":"ws-physical","executable":"/usr/bin/sleep","args":["30"],"cwdRelative":".","timeoutMs":40000},"waitMs":500}),
    );
    assert_ne!(sleep["isError"], true, "{sleep}");
    let job = &sleep["structuredContent"]["jobId"];
    // Establish the physical launch identity before requesting systemd stop.
    // Otherwise an absent transient Unit could race with dispatch and cannot
    // justify an OS-only LOST terminal transition.
    let bundle: String = fixture
        .db
        .query_one(
            "SELECT a.bundle_path FROM attempts a WHERE a.job_id=$1",
            &[&job.as_str().unwrap()],
        )
        .unwrap()
        .get(0);
    let start_path = PathBuf::from(bundle).join("runner-start.json");
    let start_deadline = Instant::now() + Duration::from_secs(8);
    while !start_path.exists() && Instant::now() < start_deadline {
        thread::sleep(Duration::from_millis(50));
    }
    assert!(
        start_path.exists(),
        "physical cancellation test requires bound Runner start evidence"
    );
    // Genuine PG→systemd→Runner acceptance: the original long-lived Job must
    // become RUNNING only after the native bound receipt exists, not merely
    // because DISPATCH_ISSUED was committed or stdout was produced.
    let bound_deadline = Instant::now() + Duration::from_secs(8);
    loop {
        let running = call(
            &endpoint,
            "job.observe",
            json!({
                "jobId":job,"waitMs":0,"stdoutTailBytes":0,"stderrTailBytes":0
            }),
        );
        assert_ne!(
            running["isError"], true,
            "native Runner observation failed: {running}"
        );
        if running["structuredContent"]["attemptState"] == "running" {
            break;
        }
        assert!(
            Instant::now() < bound_deadline,
            "native start receipt failed to advance PG Attempt: {running}"
        );
        thread::sleep(Duration::from_millis(70));
    }
    let bound = fixture.db.query_one(
        "SELECT a.state,a.started_at_ms,COUNT(e.event_id) FILTER(WHERE e.event_type='RUNNER_BOUND') \
            FROM jobs j JOIN attempts a ON a.attempt_id=j.current_attempt_id AND a.job_id=j.job_id \
            LEFT JOIN job_events e ON e.job_id=j.job_id AND e.attempt_id=a.attempt_id \
            WHERE j.job_id=$1 GROUP BY a.state,a.started_at_ms",
        &[&job.as_str().unwrap()],
    ).unwrap();
    assert_eq!(bound.get::<_, String>(0), "running");
    assert!(bound.get::<_, Option<i64>>(1).is_some());
    assert_eq!(
        bound.get::<_, i64>(2),
        1,
        "RUNNER_BOUND must be recorded exactly once"
    );
    let unsafe_write = call(
        &endpoint,
        "workspace.mutate",
        json!({"workspaceId":"ws-physical","mutations":[{"mode":"WRITE","relativePath":"during-job.txt","content":"not allowed"}]}),
    );
    assert_eq!(unsafe_write["isError"], true, "{unsafe_write}");
    assert_eq!(
        unsafe_write["structuredContent"]["error"]["code"], "CONCURRENCY_LIMIT",
        "{unsafe_write}"
    );
    let cancelled = call(&endpoint, "job.cancel", json!({"jobId":job}));
    assert_ne!(cancelled["isError"], true, "{cancelled}");
    // Recovery must converge even after the client stops observing.
    let recovery_deadline = Instant::now() + Duration::from_secs(12);
    loop {
        let resolution: Option<String> = fixture
            .db
            .query_one(
                "SELECT resolution FROM jobs WHERE job_id=$1",
                &[&job.as_str().unwrap()],
            )
            .unwrap()
            .get(0);
        if resolution.is_some() {
            break;
        }
        assert!(
            Instant::now() < recovery_deadline,
            "background cancellation recovery did not converge"
        );
        thread::sleep(Duration::from_millis(100));
    }
    let mut observed = call(&endpoint, "job.observe", json!({"jobId":job,"waitMs":3000}));
    for _ in 0..10 {
        if observed["structuredContent"]["executionTerminal"] == true {
            break;
        }
        observed = call(&endpoint, "job.observe", json!({"jobId":job,"waitMs":3000}));
    }
    // A submitted stop alone was never proof of termination. This physical
    // test first observed a bound native Runner start, then requires the
    // installed provider to converge after systemd's cgroup shutdown.
    assert_eq!(
        observed["structuredContent"]["terminationIntent"], "stop_requested",
        "{observed}"
    );
    assert_eq!(
        observed["structuredContent"]["executionTerminal"], true,
        "native stop failed to converge: {observed}"
    );
    assert_ne!(
        observed["structuredContent"]["executionDisposition"], "succeeded",
        "a requested native stop cannot fabricate successful effect: {observed}"
    );
    let reservation: String = fixture
        .db
        .query_one(
            "SELECT r.state FROM concurrency_reservations r JOIN attempts a ON a.attempt_id=r.attempt_id WHERE a.job_id=$1",
            &[&job.as_str().unwrap()],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        reservation, "released",
        "native quiescence did not release capacity"
    );
    if observed["structuredContent"]["executionDisposition"] == "lost" {
        assert_eq!(
            observed["structuredContent"]["resultAvailable"], false,
            "OS-only LOST terminal must not advertise a Runner result: {observed}"
        );
        assert_eq!(
            observed["structuredContent"]["deliveryDisposition"], "unknown",
            "a native-stop Artifact cannot convert LOST into a delivered Runner result: {observed}"
        );
        assert!(
            observed["structuredContent"]["artifacts"]
                .as_array()
                .is_some_and(|items| items.iter().any(|v| v["kind"] == "native_stop_evidence")),
            "LOST terminal must retain digest-bound native stop evidence: {observed}"
        );
    }
    let count: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&job.as_str().unwrap()],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        count, 1,
        "cancellation must not cause a second physical launch"
    );
    // A genuinely admitted Attempt that never crossed dispatch can cancel
    // without any invented native-process evidence. Use the public admission
    // store and an existing valid plan, never hand-edit live lifecycle rows.
    let record = fixture.db.query_one(
        "SELECT workspace_id,workspace_snapshot_json,execution_plan_json,execution_plan_digest FROM jobs WHERE job_id=$1",
        &[&job.as_str().unwrap()],
    ).unwrap();
    let pending_job = format!("job-{}", Uuid::now_v7());
    let pending_attempt = format!("attempt-{}", Uuid::now_v7());
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis() as i64;
    let input = ordivon_runtime_core::pg_admission::PgAdmissionInput {
        job_id: pending_job.clone(),
        attempt_id: pending_attempt.clone(),
        reservation_id: format!("reservation-{}", Uuid::now_v7()),
        principal: "pg-consumer".into(),
        client_request_id: "cancel-before-dispatch-native".into(),
        request_digest: format!("sha256:{}", "b".repeat(64)),
        operation_digest: format!("sha256:{}", "c".repeat(64)),
        workspace_id: record.get(0),
        workspace_snapshot_json: record.get(1),
        execution_plan_json: record.get(2),
        execution_plan_digest: record.get(3),
        launch_token_digest: format!("sha256:{}", "d".repeat(64)),
        bundle_path: fixture
            .root
            .join("store/pg-attempts")
            .join(&pending_attempt)
            .to_string_lossy()
            .into_owned(),
        unit_name: format!("ordivon-pg-{pending_attempt}.service"),
        global_limit: 4,
        created_at_ms: now,
        expected_source_sha256: "a".repeat(64),
    };
    let dsn = format!(
        "host={} user=runtime_app dbname=postgres",
        fixture.root.display()
    );
    ordivon_runtime_core::pg_admission::PgAdmissionStore::connect(&dsn, "fresh")
        .unwrap()
        .admit(&input)
        .unwrap();
    let cancelled = call(&endpoint, "job.cancel", json!({"jobId":pending_job}));
    assert_ne!(cancelled["isError"], true, "{cancelled}");
    assert_eq!(
        cancelled["structuredContent"]["executionDisposition"],
        "cancelled"
    );
    assert_eq!(cancelled["structuredContent"]["resultAvailable"], false);
    let never_bound = call(&endpoint, "job.get", json!({"jobId":pending_job}));
    assert_ne!(never_bound["isError"], true, "{never_bound}");
    let attempt = &never_bound["structuredContent"]["attempts"][0];
    assert!(
        attempt.get("startedAtMs").is_none(),
        "pre-dispatch cancel has no Runner bound observation"
    );
    assert!(attempt.get("durationMs").is_none());
    let dispatched: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&pending_job],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        dispatched, 0,
        "cancelled pre-dispatch Attempt was physically launched"
    );
    // Restart only the MCP control process while its independent native Unit
    // runs. Recovery must consume the existing result, never launch again.
    let running = call(
        &endpoint,
        "workspace.exec",
        json!({
        "clientRequestId":"native-control-restart", "execution":{
            "workspaceId":input.workspace_id,"executable":"/usr/bin/sleep",
            "args":["2"],"cwdRelative":".","timeoutMs":15000},"waitMs":0}),
    );
    assert_ne!(running["isError"], true, "{running}");
    let running_job = running["structuredContent"]["jobId"].as_str().unwrap();
    let old_control = fixture.endpoint.as_mut().unwrap();
    old_control.kill().unwrap();
    old_control.wait().unwrap();
    let restarted_endpoint = fixture.endpoint();
    let deadline = Instant::now() + Duration::from_secs(12);
    loop {
        let resolution: Option<String> = fixture
            .db
            .query_one(
                "SELECT resolution FROM jobs WHERE job_id=$1",
                &[&running_job],
            )
            .unwrap()
            .get(0);
        if resolution.as_deref() == Some("succeeded") {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "native result did not converge after control-plane restart"
        );
        thread::sleep(Duration::from_millis(100));
    }
    let after_restart = call(&restarted_endpoint, "job.get", json!({"jobId":running_job}));
    assert_eq!(
        after_restart["structuredContent"]["job"]["mechanicallyConverged"],
        true
    );
    let dispatches: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
            &[&running_job],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        dispatches, 1,
        "control-plane restart duplicated physical execution"
    );
}
