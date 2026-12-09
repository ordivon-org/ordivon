use super::{
    Duration, Fixture, Instant, Uuid, Value, call, json, r16_dedicated_call, r16_raw_mcp_envelope,
};

/// Cross-owner Harness dispatch fencing carries Runtime-native ForeignReference
/// correlation, not a capability or a new Runtime-owned authority. The PG Job
/// must freeze it in the exact request digest + native Runner plan. Repeating
/// the same request cannot create another Job, while changing the fence
/// generation/digest under the same idempotency key cannot replay the old Job.
/// This is true PostgreSQL + authenticated HTTP MCP + native systemd Runner,
/// not a Python fixture pretending PG accepted metadata.
#[test]
#[ignore = "launches disposable PostgreSQL18, native HTTP MCP and systemd Runner"]
fn native_pg_harness_dispatch_fence_is_frozen_identity_not_authority() {
    let mut fixture = Fixture::new();
    let repo = fixture.repo();
    let endpoint = fixture.endpoint();
    let ws = format!("ws-harness-fence-{}", Uuid::now_v7().simple());
    let opened = call(
        &endpoint,
        "workspace.open",
        json!({"workspaceId":ws,"sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let key = format!("harness-fence-{}", Uuid::now_v7().simple());
    let fence_id = format!("fence-{}", Uuid::now_v7().simple());
    let refs = json!([
        {
            "namespace":"ordivon.host",
            "type":"harness_run",
            "id":"run-source-verified-1",
            "generation":"1",
            "digest":format!("sha256:{}", "a".repeat(64))
        },
        {
            "namespace":"ordivon.harness",
            "type":"dispatch_fence",
            "id":fence_id,
            "generation":"3",
            "digest":format!("sha256:{}", "b".repeat(64))
        }
    ]);
    let mut request = json!({
        "clientRequestId":key,
        "execution":{
            "workspaceId":ws,
            "executable":"/usr/bin/printf",
            "args":["harness-fence-pg-native"],
            "cwdRelative":".",
            "timeoutMs":15000,
            "foreignReferences":refs
        },
        "waitMs":0
    });
    let first = call(&endpoint, "workspace.exec", request.clone());
    assert_ne!(
        first["isError"], true,
        "PG Runtime must accept validated identity-only Harness refs, not reject all ForeignReferences: {first}"
    );
    let job = first["structuredContent"]["jobId"]
        .as_str()
        .unwrap()
        .to_owned();
    assert!(!job.is_empty());
    let persisted = fixture
        .db
        .query_one(
            "SELECT request_digest,execution_plan_json FROM jobs WHERE job_id=$1",
            &[&job],
        )
        .unwrap();
    let frozen_identity: String = persisted.get(0);
    assert!(
        frozen_identity.starts_with("runtime-request-v2:"),
        "PG must retain the Runtime-owned canonical proposal identity, not a fabricated digest prefix"
    );
    let frozen_plan: serde_json::Value =
        serde_json::from_str(&persisted.get::<_, String>(1)).unwrap();
    assert_eq!(
        frozen_plan["foreignReferences"], request["execution"]["foreignReferences"],
        "cross-owner references must survive durable PG plan without dropping, sorting, or inventing authority"
    );
    let repeat = call(&endpoint, "workspace.exec", request.clone());
    assert_ne!(
        repeat["isError"], true,
        "exact replay must resolve committed PG identity: {repeat}"
    );
    assert_eq!(repeat["structuredContent"]["jobId"], job);
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );

    // The same key with a changed foreign Fence represents a distinct intent,
    // so it cannot quietly borrow or relaunch the original admitted Job.
    request["execution"]["foreignReferences"][1]["generation"] = json!("4");
    let wrong_generation = call(&endpoint, "workspace.exec", request.clone());
    assert_eq!(wrong_generation["isError"], true, "{wrong_generation}");
    assert_eq!(
        wrong_generation["structuredContent"]["error"]["code"], "IDEMPOTENCY_CONFLICT",
        "{wrong_generation}"
    );
    request["execution"]["foreignReferences"][1]["generation"] = json!("3");
    request["execution"]["foreignReferences"][1]["digest"] =
        json!(format!("sha256:{}", "c".repeat(64)));
    let wrong_digest = call(&endpoint, "workspace.exec", request.clone());
    assert_eq!(wrong_digest["isError"], true, "{wrong_digest}");
    assert_eq!(
        wrong_digest["structuredContent"]["error"]["code"], "IDEMPOTENCY_CONFLICT",
        "{wrong_digest}"
    );
    request["execution"]["foreignReferences"][1]["digest"] =
        json!(format!("sha256:{}", "b".repeat(64)));
    let original = request["execution"]["foreignReferences"][1].clone();
    request["clientRequestId"] = json!(format!("harness-invalid-{}", Uuid::now_v7()));
    request["execution"]["foreignReferences"]
        .as_array_mut()
        .unwrap()
        .push(original);
    let duplicate = call(&endpoint, "workspace.exec", request);
    assert_eq!(duplicate["isError"], true, "{duplicate}");
    assert_eq!(
        duplicate["structuredContent"]["error"]["code"], "INVALID_REQUEST",
        "{duplicate}"
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT count(*) FROM jobs", &[])
            .unwrap()
            .get::<_, i64>(0),
        1
    );

    let deadline = Instant::now() + Duration::from_secs(70);
    loop {
        let observed = call(
            &endpoint,
            "job.observe",
            json!({"jobId":job,"waitMs":7000,"waitUntil":"terminal",
                "stdoutTailBytes":256,"stderrTailBytes":256}),
        );
        assert_ne!(observed["isError"], true, "{observed}");
        if observed["structuredContent"]["executionTerminal"] == true {
            assert_eq!(
                observed["structuredContent"]["status"], "succeeded",
                "{observed}"
            );
            assert_eq!(
                observed["structuredContent"]["stdoutTail"],
                "harness-fence-pg-native"
            );
            break;
        }
        assert!(
            Instant::now() < deadline,
            "native fenced Job did not converge"
        );
    }
    assert_eq!(
        fixture
            .db
            .query_one(
                "SELECT count(*) FROM job_events WHERE job_id=$1 AND event_type='DISPATCH_ISSUED'",
                &[&job],
            )
            .unwrap()
            .get::<_, i64>(0),
        1,
        "replay/tamper must not launch a second native effect"
    );
    let retained: String = fixture
        .db
        .query_one(
            "SELECT execution_plan_json FROM jobs WHERE job_id=$1",
            &[&job],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&retained).unwrap()["foreignReferences"],
        frozen_plan["foreignReferences"]
    );
    assert_eq!(
        fixture
            .db
            .query_one("SELECT request_digest FROM jobs WHERE job_id=$1", &[&job])
            .unwrap()
            .get::<_, String>(0),
        frozen_identity
    );
}

#[test]
#[ignore = "real disposable PostgreSQL18, native PG MCP, dedicated Claim finalizer bearer"]
fn pg18_claim_finalizer_only_ingress_boots_without_foreign_harness_schema() {
    let mut fixture = Fixture::new();
    fixture.claim_only_profile = true;
    let repo = fixture.repo();
    let id = Uuid::now_v7().simple().to_string();
    let workspace_id = format!("r52-claimonly-{id}");
    let request_id = format!("request:r52-claimonly-{id}");
    let run_ref = format!("harness-run:r52-claimonly-{id}");
    let issuer_functions: i64 = fixture
        .db
        .query_one(
            "SELECT count(*) FROM pg_proc WHERE proname='harness_current_dispatch_cut'",
            &[],
        )
        .unwrap()
        .get(0);
    assert_eq!(
        issuer_functions, 0,
        "no foreign Harness issuer must be present"
    );

    let ordinary = fixture.endpoint();
    let dedicated = ordinary.replacen("/mcp", "/harness/mcp", 1);
    let opened = call(
        &ordinary,
        "workspace.open",
        json!({
            "workspaceId":workspace_id,"sourceRepo":repo,"sourceRevision":"HEAD",
        }),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let workspace = call(
        &ordinary,
        "workspace.get",
        json!({"workspaceId":workspace_id}),
    );
    assert_ne!(workspace["isError"], true, "{workspace}");
    let original_source_digest = workspace["structuredContent"]["sourceStateDigest"]
        .as_str()
        .expect("native Git original source digest")
        .to_owned();

    let (wrong_bearer, _) = r16_dedicated_call(
        &dedicated,
        &"p".repeat(32),
        "workspace.claim.get",
        json!({"clientRequestId":request_id}),
    );
    assert_eq!(wrong_bearer, 401);

    let (reserve_http, reserve) = r16_dedicated_call(
        &dedicated,
        &"h".repeat(48),
        "workspace.claim.reserve",
        json!({
            "schemaVersion":1,"workspaceId":workspace_id,
            "clientRequestId":request_id,"runRef":run_ref,
            "expectedSourceStateDigest":original_source_digest
        }),
    );
    assert_eq!(reserve_http, 200, "{reserve}");
    assert_ne!(reserve["isError"], true, "{reserve}");
    assert_eq!(reserve["structuredContent"]["state"], "held");
    let claim_id = reserve["structuredContent"]["claimId"]
        .as_str()
        .unwrap()
        .to_owned();
    let key = json!({"schemaVersion":1,"clientRequestId":request_id});

    // Dedicated token only carries original Claim ownership, not Runtime Job
    // execution, Workspace closure, or Root release authority. Both raw calls
    // are denied BEFORE any PG side effect, independent of advertised tools.
    for (tool, arguments) in [
        ("workspace.exec", json!({})),
        (
            "workspace.close",
            json!({"workspaceId":workspace_id,"force":true}),
        ),
        ("release.apply", json!({})),
    ] {
        let (status, result) = r16_dedicated_call(&dedicated, &"h".repeat(48), tool, arguments);
        assert_eq!(status, 200, "PG MCP protocol response: {result}");
        assert_eq!(
            result,
            Value::Null,
            "{tool} must be rejected as JSON-RPC error"
        );
    }
    let active_jobs: i64 = fixture
        .db
        .query_one("SELECT count(*) FROM jobs", &[])
        .unwrap()
        .get(0);
    assert_eq!(
        active_jobs, 0,
        "Claim-only Finalizer spawned or admitted a Job"
    );
    let held = r16_dedicated_call(
        &dedicated,
        &"h".repeat(48),
        "workspace.claim.get",
        key.clone(),
    );
    assert_eq!(held.0, 200);
    assert_eq!(held.1["structuredContent"]["state"], "held");
    assert_eq!(held.1["structuredContent"]["claimId"], claim_id);

    let denied_close = call(
        &ordinary,
        "workspace.close",
        json!({
            "workspaceId":workspace_id,"force":false,"consumerReleased":true,
            "expectedSourceStateDigest":original_source_digest,
        }),
    );
    assert_eq!(
        denied_close["isError"], true,
        "Claim HELD must block NativeClose"
    );

    // Independent Domain output acceptance and every issued native OS Job
    // have not been verified. Even this SAME original dedicated bearer and
    // SAME original immutable key may NOT release a HELD Run. Both first
    // attempt and replay must fail before opening any PG write transaction.
    for _ in 0..2 {
        let (http, response) = r16_raw_mcp_envelope(
            &dedicated,
            &"h".repeat(48),
            "workspace.claim.release",
            key.clone(),
        );
        assert_eq!(http, 200, "{response}");
        assert_eq!(response["error"]["code"], -32602, "{response}");
        assert!(
            response["error"]["message"]
                .as_str()
                .is_some_and(|message| message.contains("independently received")),
            "{response}"
        );
    }
    let (get_http, after) =
        r16_dedicated_call(&dedicated, &"h".repeat(48), "workspace.claim.get", key);
    assert_eq!(get_http, 200);
    assert_eq!(after["structuredContent"]["claimId"], claim_id);
    assert_eq!(after["structuredContent"]["state"], "held");
    let closed = call(
        &ordinary,
        "workspace.close",
        json!({
            "workspaceId":workspace_id,"force":false,"consumerReleased":true,
            "expectedSourceStateDigest":original_source_digest,
        }),
    );
    assert_eq!(closed["isError"], true, "unsafe original Close: {closed}");
    assert_eq!(
        closed["structuredContent"]["error"]["code"], "CONCURRENCY_LIMIT",
        "{closed}"
    );
    let claim_state: String = fixture
        .db
        .query_one(
            "SELECT state FROM workspace_consumer_claims WHERE claim_id=$1",
            &[&claim_id],
        )
        .unwrap()
        .get(0);
    assert_eq!(claim_state, "held", "native PG pin must not be released");

    eprintln!(
        "R65_NATIVE_PG18_DEDICATED_BEARER_NO_DOMAIN_OR_OS_FINALIZER_HELD \
         reserve/read succeed, raw release/replay DENIED before PG, \
         original Workspace nonforce Close DENIED"
    );
}

#[test]
#[ignore = "requires disposable PostgreSQL18 and isolated native Runtime MCP"]
fn pg18_mcp_claim_release_route_holds_original_legacy_claim_across_finalizer_cut() {
    // Real PG18 + two authenticated MCP routes, not a simulated Server::call.
    // This establishes only the ROUTE boundary. The external Domain ACK
    // and trusted Finalizer policy remain separate unqualified obligations.
    let mut fixture = Fixture::new();
    let original_workspace = format!("r28-ordinary-original-{}", Uuid::now_v7().simple());
    let repo = fixture.repo();
    let ordinary_url = fixture.endpoint();
    let opened = call(
        &ordinary_url,
        "workspace.open",
        json!({"workspaceId":original_workspace,"sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(opened["isError"], true, "{opened}");
    let original_state = call(
        &ordinary_url,
        "workspace.get",
        json!({"schemaVersion":1,"workspaceId":original_workspace}),
    );
    assert_ne!(original_state["isError"], true, "{original_state}");
    let original_digest = original_state["structuredContent"]["sourceStateDigest"]
        .as_str()
        .unwrap()
        .to_owned();
    let original_key = format!("r28-legacy-claim-{}", Uuid::now_v7().simple());
    let born = call(
        &ordinary_url,
        "workspace.claim.reserve",
        json!({
            "schemaVersion":1,
            "clientRequestId":original_key,
            "workspaceId":original_workspace,
            "runRef":format!("harness-run:r28-legacy-{}",Uuid::now_v7().simple()),
            "expectedSourceStateDigest":original_digest,
        }),
    );
    assert_ne!(born["isError"], true, "{born}");
    assert_eq!(born["structuredContent"]["state"], "held");

    let mut endpoint_process = fixture.endpoint.take().unwrap();
    endpoint_process.kill().unwrap();
    endpoint_process.wait().unwrap();
    // Reuse the existing issuer-shim fixture from R16, without giving
    // runtime_app SELECT/UPDATE on any private Harness Run rows.
    fixture
        .db
        .batch_execute(
            "CREATE SCHEMA r16_issuer;
         CREATE FUNCTION r16_issuer.harness_current_dispatch_cut(text,bigint,text)
         RETURNS TABLE(event_kind text,payload_digest text,payload_kind text,
             payload_len bigint,payload_content bytea,fence_kind text,
             fence_len bigint,fence_content bytea,intent_digest text,
             intent_kind text,intent_len bigint,intent_content bytea)
         LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog
         AS $issuer$ BEGIN RETURN; END $issuer$;
         REVOKE ALL ON FUNCTION
           r16_issuer.harness_current_dispatch_cut(text,bigint,text) FROM PUBLIC;
         GRANT USAGE ON SCHEMA r16_issuer TO runtime_app;
         GRANT EXECUTE ON FUNCTION
           r16_issuer.harness_current_dispatch_cut(text,bigint,text) TO runtime_app;",
        )
        .unwrap();
    fixture.harness_dispatch_test = true;
    let ordinary_url = fixture.endpoint();
    let dedicated_url = ordinary_url.replacen("/mcp", "/harness/mcp", 1);

    // The old principal remains the authoritative owner of its original
    // HELD Claim; enabling a finalizer profile must not silently rebind it.
    let preserved = call(
        &ordinary_url,
        "workspace.claim.get",
        json!({"schemaVersion":1,"clientRequestId":original_key}),
    );
    assert_ne!(preserved["isError"], true, "{preserved}");
    assert_eq!(preserved["structuredContent"]["state"], "held");

    // A direct, handcrafted JSON-RPC tools/call must be denied BEFORE PG,
    // even when the caller knows the exact old original Claim request key.
    let (status, denied) = r16_raw_mcp_envelope(
        &ordinary_url,
        &"p".repeat(32),
        "workspace.claim.release",
        json!({"schemaVersion":1,"clientRequestId":original_key}),
    );
    assert_eq!(status, 200, "{denied}");
    assert_eq!(
        denied["error"]["code"], -32602,
        "raw normal release must fail explicitly before PG, not yield ambiguous null: {denied}"
    );
    assert!(
        denied["error"]["message"]
            .as_str()
            .is_some_and(|message| message.contains("independently received")),
        "the native handler must explain its route-bound denial: {denied}"
    );
    let still_held = call(
        &ordinary_url,
        "workspace.claim.get",
        json!({"schemaVersion":1,"clientRequestId":original_key}),
    );
    assert_eq!(still_held["structuredContent"]["state"], "held");
    let original_close = call(
        &ordinary_url,
        "workspace.close",
        json!({"schemaVersion":1,"workspaceId":original_workspace,
               "force":false,"consumerReleased":true,
               "expectedSourceStateDigest":original_digest}),
    );
    assert_eq!(original_close["isError"], true, "{original_close}");
    assert_eq!(
        original_close["structuredContent"]["error"]["code"], "CONCURRENCY_LIMIT",
        "{original_close}"
    );

    // The new privileged identity is not an alias for the old holder's key.
    let (wrong_route, _) = r16_dedicated_call(
        &dedicated_url,
        &"p".repeat(32),
        "workspace.claim.get",
        json!({"schemaVersion":1,"clientRequestId":original_key}),
    );
    assert_eq!(wrong_route, 401);
    let (right_route, wrong_holder) = r16_dedicated_call(
        &dedicated_url,
        &"h".repeat(48),
        "workspace.claim.get",
        json!({"schemaVersion":1,"clientRequestId":original_key}),
    );
    assert_eq!(right_route, 200);
    assert_eq!(wrong_holder["isError"], true, "{wrong_holder}");

    // Creating a DIFFERENT dedicated-principal original Claim is allowed,
    // but does not certify any future early release as Domain-approved.
    let protected_workspace = format!("r28-dedicated-{}", Uuid::now_v7().simple());
    let second = call(
        &ordinary_url,
        "workspace.open",
        json!({"schemaVersion":1,"workspaceId":protected_workspace,
               "sourceRepo":repo,"sourceRevision":"HEAD"}),
    );
    assert_ne!(second["isError"], true, "{second}");
    let second_state = call(
        &ordinary_url,
        "workspace.get",
        json!({"schemaVersion":1,"workspaceId":protected_workspace}),
    );
    let second_digest = second_state["structuredContent"]["sourceStateDigest"]
        .as_str()
        .unwrap();
    let dedicated_key = format!("r28-dedicated-key-{}", Uuid::now_v7().simple());
    let (dedicated_status, held) = r16_dedicated_call(
        &dedicated_url,
        &"h".repeat(48),
        "workspace.claim.reserve",
        json!({
            "schemaVersion":1,"clientRequestId":dedicated_key,
            "workspaceId":protected_workspace,
            "runRef":format!("harness-run:r28-dedicated-{}", Uuid::now_v7().simple()),
            "expectedSourceStateDigest":second_digest,
        }),
    );
    assert_eq!(dedicated_status, 200);
    assert_ne!(held["isError"], true, "{held}");
    assert_eq!(held["structuredContent"]["state"], "held");
    let (dedicated_read_status, held_after) = r16_dedicated_call(
        &dedicated_url,
        &"h".repeat(48),
        "workspace.claim.get",
        json!({"schemaVersion":1,"clientRequestId":dedicated_key}),
    );
    assert_eq!(dedicated_read_status, 200);
    assert_eq!(held_after["structuredContent"]["state"], "held");

    // A fresh dedicated-principal HELD Claim must also resist the exact same
    // bearer + key before ANY original independent recipient or OS drain.
    let (same_http, protected) = r16_raw_mcp_envelope(
        &dedicated_url,
        &"h".repeat(48),
        "workspace.claim.release",
        json!({"schemaVersion":1,"clientRequestId":dedicated_key}),
    );
    assert_eq!(same_http, 200, "{protected}");
    assert_eq!(protected["error"]["code"], -32602, "{protected}");
    let (held_http, still_held) = r16_dedicated_call(
        &dedicated_url,
        &"h".repeat(48),
        "workspace.claim.get",
        json!({"schemaVersion":1,"clientRequestId":dedicated_key}),
    );
    assert_eq!(held_http, 200);
    assert_eq!(still_held["structuredContent"]["state"], "held");

    eprintln!(
        "R28_NATIVE_PG18_MCP_RAW_RELEASE_ROUTE_DENIED_OLD_CLAIM_PRESERVED_NEW_DEDICATED_HELD_PASS"
    );
}
