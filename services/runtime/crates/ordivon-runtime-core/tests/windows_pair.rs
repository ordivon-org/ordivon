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

fn fix_release_commitment(doc: &mut Value) {
    use ordivon_runtime_core::{
        runtime_release_effect_id, runtime_release_request_identity_digest,
    };
    use sha2::{Digest, Sha256};
    let bytes = doc["windowsSourceEvidence"]["deploymentManifestJson"]
        .as_str()
        .unwrap();
    doc["request"]["candidateManifestDigest"] =
        json!(format!("sha256:{}", hex::encode(Sha256::digest(bytes))));
    let request = serde_json::from_value(doc["request"].clone()).unwrap();
    doc["effectId"] = json!(runtime_release_effect_id(&request));
    doc["requestDigest"] = json!(runtime_release_request_identity_digest(&request).unwrap());
}

fn with_windows_source() -> Value {
    let mut doc = complete();
    let (repo, owner, tree, archive, builder) = (
        "c".repeat(40),
        "a".repeat(40),
        "d".repeat(40),
        "e".repeat(64),
        "b".repeat(64),
    );
    let manifest = json!({
        "schemaVersion":1, "kind":"ordivon.windows-pg-deployment-manifest",
        "repositoryCommit":repo, "commit":owner, "runtimeTree":tree,
        "windowsArchiveSha256":archive, "windowsBuilderManifestSha256":builder
    });
    doc["readback"]["servicePair"]["sourceCommit"] = json!(repo);
    doc["windowsSourceEvidence"] = json!({
        "workspaceSourceRevision":repo, "deploymentManifestJson":manifest.to_string(),
        "observedArchiveSha256":archive,
        "stagedSourceBinding":{
            "schemaVersion":1, "repositoryCommit":repo, "ownerCommit":owner, "runtimeTree":tree,
            "builderManifestSha256":builder, "dispatchAuthorized":false
        }
    });
    fix_release_commitment(&mut doc);
    doc
}

#[test]
fn windows_cross_manifest_checks_separate_identities_and_generations() {
    let doc = with_windows_source();
    assert_eq!(inspect(&doc), VerifySettlement);
    for (path, new, expected) in [
        (
            "/windowsSourceEvidence/workspaceSourceRevision",
            json!("f".repeat(40)),
            RejectBinding,
        ),
        (
            "/windowsSourceEvidence/stagedSourceBinding/repositoryCommit",
            json!("f".repeat(40)),
            RejectBinding,
        ),
        (
            "/windowsSourceEvidence/stagedSourceBinding/ownerCommit",
            json!("f".repeat(40)),
            RejectBinding,
        ),
        (
            "/windowsSourceEvidence/stagedSourceBinding/runtimeTree",
            json!("f".repeat(40)),
            RejectBinding,
        ),
        (
            "/windowsSourceEvidence/stagedSourceBinding/builderManifestSha256",
            json!("f".repeat(64)),
            RejectBinding,
        ),
        (
            "/windowsSourceEvidence/stagedSourceBinding/dispatchAuthorized",
            json!(true),
            RejectBinding,
        ),
        (
            "/windowsSourceEvidence/observedArchiveSha256",
            json!("f".repeat(64)),
            RejectBinding,
        ),
        (
            "/readback/servicePair/sourceCommit",
            json!("a".repeat(40)),
            RejectWitness,
        ),
        (
            "/readback/servicePair/manifestSha256",
            json!("f".repeat(64)),
            RejectWitness,
        ),
        (
            "/readback/servicePair/broker/startUtcTicks",
            json!(1),
            RejectWitness,
        ),
    ] {
        let mut next = doc.clone();
        *next.pointer_mut(path).unwrap() = new;
        assert_eq!(inspect(&next), expected, "{path}");
    }
    let mut missing = doc.clone();
    missing
        .as_object_mut()
        .unwrap()
        .remove("windowsSourceEvidence");
    assert_eq!(inspect(&missing), RejectWitness);
}

#[test]
fn windows_cross_manifest_checks_raw_bytes_even_when_the_json_is_equivalent() {
    let doc = with_windows_source();
    let raw = doc["windowsSourceEvidence"]["deploymentManifestJson"]
        .as_str()
        .unwrap();
    let mut changed = doc.clone();
    changed["windowsSourceEvidence"]["deploymentManifestJson"] = json!(format!("{raw} "));
    assert_eq!(inspect(&changed), RejectBinding);
    let mut malformed = doc.clone();
    malformed["windowsSourceEvidence"]["deploymentManifestJson"] =
        json!(format!("{{\"schemaVersion\":1,{}", &raw[1..]));
    fix_release_commitment(&mut malformed);
    assert_eq!(inspect(&malformed), RejectBinding);
    let mut new_owner = doc.clone();
    let mut parsed: Value = serde_json::from_str(raw).unwrap();
    parsed["commit"] = json!("f".repeat(40));
    new_owner["windowsSourceEvidence"]["deploymentManifestJson"] = json!(parsed.to_string());
    fix_release_commitment(&mut new_owner);
    assert_eq!(inspect(&new_owner), RejectBinding);
}

#[test]
fn windows_cross_manifest_real_cli_never_reports_signature_or_scm_authority() {
    let mut child = Command::new(BINARY)
        .arg("--inspect-pair-evidence")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(&serde_json::to_vec(&with_windows_source()).unwrap())
        .unwrap();
    let result = child.wait_with_output().unwrap();
    assert!(result.status.success());
    let output: Value = serde_json::from_slice(&result.stdout).unwrap();
    assert_eq!(output["obligation"], "verify_settlement");
    for field in [
        "executionReady",
        "canApply",
        "uniqueWriterQualified",
        "cutoverAccepted",
        "archiveAttestationVerified",
    ] {
        assert_eq!(output[field], false);
    }
}
