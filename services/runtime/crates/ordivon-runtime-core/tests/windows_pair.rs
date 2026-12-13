#![cfg(feature = "postgres-registry-admission")]
use ordivon_runtime_core::release_dispatch::windows_pair::{
    Evidence,
    Obligation::{self, *},
};
use serde_json::{json, Value};
use std::{
    io::Write,
    process::{Command, Stdio},
};

const BINARY: &str = env!("CARGO_BIN_EXE_ordivon-runtime-windows-pg-preflight");

// Independent wire fixture: two service names and two births, plus the actual
// PgSession1Readback shape. The two release digests are fixed external vectors.
fn complete() -> Value {
    let runtime = json!({"service":"Runtime","pid":101,"startUtcTicks":638900000000000000u64});
    let broker = json!({"service":"Broker","pid":102,"startUtcTicks":638890000000000000u64});
    let commit = "a".repeat(40);
    let manifest = "b".repeat(64);
    json!({
        "effectId":"894245385dab9576f07e892fd5bcf87e5858f94cee711bbfea42e80d758ea4c4",
        "requestDigest":"runtime-release-v1:sha256:78a345293dde127eeb3a8af22f149f6f6ded55fb16d3667bc95cc8e873856591",
        "request":{"schemaVersion":1,"principal":"fixture","clientRequestId":"release-isolated",
          "workspaceId":"ws-iso","commit":commit,"candidateManifestDigest":format!("sha256:{manifest}"),"expectedToolCount":23},
        "effect":{"terminal":false,"dispatchIssued":true,"reservationActive":true,"receipt":{"observed":"deployed"}},
        "operator":"healthy",
        "trace":[["old_auto","old_auto"],["old_stopped","old_auto"],["old_stopped","old_stopped"],
                 ["new_stopped","old_stopped"],["new_stopped","new_stopped"],["new_stopped","new_manual"],
                 ["new_manual","new_manual"],["new_manual","new_auto"],["new_auto","new_auto"]],
        "target":{"runtimeService":"Runtime","brokerService":"Broker","nodeId":"win","jobId":"job","attemptId":"try"},
        "live":{"runtime":runtime,"broker":broker},
        "readback":{"schemaVersion":1,"mode":"PgSession1Readback","node":{"nodeId":"win","platform":"windows","native":true},
           "jobId":"job","attemptId":"try","stdoutDigest":format!("sha256:{}", "c".repeat(64)),
           "pgProjectionQualified":true,"session1ArtifactQualified":true,"uniqueWriterQualified":false,"cutoverAccepted":false,
           "servicePair":{"sourceCommit":commit,"manifestSha256":manifest,"runtime":runtime,"broker":broker}}
    })
}
fn inspect(doc: &Value) -> Obligation {
    serde_json::from_value::<Evidence>(doc.clone())
        .unwrap()
        .inspect()
}

#[test]
fn prefixes_require_distinct_ordered_observations_not_a_preexisting_canary() {
    let mut x = complete();
    x["effect"]["receipt"] = json!("unobserved");
    x["readback"] = Value::Null;
    x["live"] = Value::Null;
    // Actual canary ids do not exist until the candidate has been started.
    x["target"].as_object_mut().unwrap().remove("jobId");
    x["target"].as_object_mut().unwrap().remove("attemptId");
    let trace = x["trace"].take();
    let trace = trace.as_array().unwrap();
    let states = [
        "old_auto",
        "old_stopped",
        "new_stopped",
        "new_manual",
        "new_auto",
    ];
    let expected = [
        ObserveRuntimeStopped,
        ObserveBrokerStopped,
        ObserveRuntimeBound,
        ObserveBrokerBound,
        ObserveBrokerManual,
        ObserveRuntimeManual,
        VerifyHealth,
        ObserveRuntimeAuto,
        ReadConsumer,
    ];
    for (i, step) in expected.into_iter().enumerate() {
        x["trace"] = json!(trace[..=i]);
        x["operator"] = json!("interrupted");
        assert_eq!(inspect(&x), ReconcileOriginal);
        x["operator"] = json!(if i > 6 { "healthy" } else { "fenced" });
        for a in states {
            for b in states {
                let observed = json!([a, b]);
                x["trace"][i] = observed.clone();
                assert_eq!(
                    inspect(&x),
                    if observed == trace[i] {
                        step
                    } else {
                        RejectTrace
                    }
                );
            }
        }
        x["trace"][i] = trace[i].clone();
        if i == 6 {
            x["operator"] = json!("healthy");
            assert_eq!(inspect(&x), ObserveBrokerAuto);
        }
        if i > 0 {
            x["trace"].as_array_mut().unwrap().remove(i - 1);
            assert_eq!(inspect(&x), RejectTrace);
        }
    }
}

#[test]
fn only_one_of_64_pg_snapshots_can_reach_deployed_verification() {
    let mut x = complete();
    for receipt in [
        json!("unobserved"),
        json!("ambiguous"),
        json!({"observed":"deployed"}),
        json!({"observed":"rolled_back"}),
        json!({"observed":"not_committed_before_dispatch"}),
        json!({"observed":"not_committed_after_dispatch"}),
        json!({"observed":"rollback_failed"}),
        json!({"observed":"reconciliation_required"}),
    ] {
        for flags in 0..8 {
            x["effect"] = json!({"terminal":flags&4!=0,"dispatchIssued":flags&2!=0,"reservationActive":flags&1!=0,"receipt":receipt});
            let want = match flags {
                4..=7 => Idle,
                3 if receipt == json!({"observed":"deployed"}) => VerifySettlement,
                3 if receipt == "unobserved" => ReadReceipt,
                _ => ReconcileOriginal,
            };
            assert_eq!(inspect(&x), want);
        }
    }
}

#[test]
fn no_automatic_rollback_or_reissue_across_the_durable_boundary() {
    let mut x = complete();
    x["trace"].as_array_mut().unwrap().truncate(1);
    x["readback"] = Value::Null;
    for (issued, operator, receipt, want) in [
        (false, "unclaimed", json!("unobserved"), ObserveDispatch),
        (true, "unclaimed", json!("unobserved"), ReconcileOriginal),
        (true, "draining", json!("unobserved"), WaitForFenceAndDrain),
        (true, "interrupted", json!("unobserved"), ReconcileOriginal),
        (
            false,
            "unclaimed",
            json!({"observed":"not_committed_before_dispatch"}),
            VerifyNoEffect,
        ),
        (
            true,
            "fenced",
            json!({"observed":"not_committed_after_dispatch"}),
            VerifyNoEffect,
        ),
        (
            true,
            "fenced",
            json!({"observed":"rolled_back"}),
            VerifyRestoration,
        ),
        (
            true,
            "fenced",
            json!({"observed":"rollback_failed"}),
            ReconcileOriginal,
        ),
    ] {
        x["operator"] = json!(operator);
        x["effect"]["dispatchIssued"] = json!(issued);
        x["effect"]["receipt"] = receipt;
        assert_eq!(inspect(&x), want);
    }
}

#[test]
fn one_stale_axis_blocks_the_join() {
    for (path, value) in [
        ("/live", Value::Null),
        ("/readback/node/platform", json!("linux")),
        ("/readback/stdoutDigest", json!("changed")),
        ("/live/broker/pid", json!(7)),
        ("/live/runtime/startUtcTicks", json!(1)),
        ("/readback/servicePair/runtime/service", json!("Broker")),
        ("/readback/servicePair/sourceCommit", json!("d".repeat(40))),
        (
            "/readback/servicePair/manifestSha256",
            json!("d".repeat(64)),
        ),
        ("/readback/node/native", json!(false)),
        ("/readback/node/nodeId", json!("other")),
        ("/readback/jobId", json!("other")),
        ("/readback/attemptId", json!("other")),
        ("/readback/uniqueWriterQualified", json!(true)),
        ("/readback/cutoverAccepted", json!(true)),
        ("/readback/pgProjectionQualified", json!(false)),
        ("/readback/session1ArtifactQualified", json!(false)),
    ] {
        let mut x = complete();
        *x.pointer_mut(path).unwrap() = value;
        assert_eq!(inspect(&x), RejectWitness, "{path}");
    }
    let mut x = complete();
    x["target"]["jobId"] = Value::Null;
    assert_eq!(inspect(&x), RejectBinding);
    x["target"]["attemptId"] = Value::Null;
    assert_eq!(inspect(&x), RejectWitness);
    let mut x = complete();
    for path in [
        "/target/runtimeService",
        "/live/runtime/service",
        "/readback/servicePair/runtime/service",
    ] {
        *x.pointer_mut(path).unwrap() = json!("bad\\name");
    }
    assert_eq!(inspect(&x), RejectBinding);
    for path in [
        "/request/commit",
        "/request/clientRequestId",
        "/effectId",
        "/requestDigest",
    ] {
        let mut x = complete();
        *x.pointer_mut(path).unwrap() = json!("e".repeat(40));
        assert_eq!(inspect(&x), RejectBinding, "{path}");
    }
}

#[test]
fn cli_is_offline_bounded_and_never_authorizes_cutover() {
    let schema = Command::new(BINARY)
        .arg("--pair-evidence-schema")
        .output()
        .unwrap();
    let schema: Value = serde_json::from_slice(&schema.stdout).unwrap();
    assert_eq!(schema["properties"]["trace"]["maxItems"], 9);
    let run = |input: Vec<u8>| {
        let mut p = Command::new(BINARY)
            .arg("--inspect-pair-evidence")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        p.stdin.take().unwrap().write_all(&input).unwrap();
        p.wait_with_output().unwrap()
    };
    let result = run(serde_json::to_vec(&complete()).unwrap());
    let result: Value = serde_json::from_slice(&result.stdout).unwrap();
    assert_eq!(result["obligation"], "verify_settlement");
    for key in [
        "executionReady",
        "canApply",
        "uniqueWriterQualified",
        "cutoverAccepted",
    ] {
        assert_eq!(result[key], false);
    }
    let mut padded = serde_json::to_vec(&complete()).unwrap();
    padded.resize(65537, b' ');
    for input in [padded, b"{".to_vec()] {
        let result = run(input);
        assert!(!result.status.success() && result.stdout.is_empty());
    }
}
