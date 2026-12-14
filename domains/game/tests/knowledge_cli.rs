use serde_json::{Value, json};
use std::{collections::BTreeSet, path::Path, process::Command};

fn invoke(route: &str, args: &[&str]) -> std::process::Output {
    Command::new(env!("CARGO_BIN_EXE_ordivon-game-knowledge"))
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .arg(route)
        .args(args)
        .output()
        .expect("run native query")
}
fn query(route: &str, args: &[&str]) -> Value {
    let output = invoke(route, args);
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).expect("native JSON")
}
fn records(file: &str, key: &str) -> Vec<Value> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("knowledge")
        .join(file);
    let value: Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
    value[key].as_array().unwrap().clone()
}
fn strings(v: &Value) -> impl Iterator<Item = &str> {
    v.as_array().unwrap().iter().map(|v| v.as_str().unwrap())
}
#[test]
fn real_cli_limits_prefix_and_normalization() {
    let routes = [
        ("external", Some("sources"), 200),
        ("external", Some("teardowns"), 200),
        ("external", Some("skills"), 200),
        ("mechanisms", None, 200),
        ("relationships", Some("mechanisms"), 200),
        ("relationships", Some("edges"), 200),
        ("relationships", Some("facets"), 200),
        ("relationships", Some("conditionalities"), 200),
        ("counterexamples", None, 200),
        ("counterexample-themes", None, 100),
    ];
    for (route, kind, cap) in routes {
        let cap_str = cap.to_string();
        let mut base = vec![];
        if let Some(kind) = kind {
            base.extend(["--type", kind]);
        }
        for (canonical, variant) in [
            ("", " \t "),
            ("failure", "  FaIlUrE  "),
            ("unmatched-impossible-000", "unmatched-impossible-000"),
        ] {
            let mut full = base.clone();
            full.extend(["--q", canonical, "--limit", &cap_str]);
            let expected = query(route, &full);
            let all = expected["items"].as_array().unwrap();
            let total = expected["totalMatched"].as_u64().unwrap() as usize;
            assert_eq!(all.len(), total.min(cap));
            for (requested, limit) in [
                ("1", 1),
                ("7", 7),
                ("0", 50),
                ("NaN", 50),
                ("-1", 50),
                ("201", cap),
            ] {
                let mut options = base.clone();
                options.extend(["--q", variant, "--limit", requested]);
                let actual = query(route, &options);
                assert_eq!(actual["query"]["limit"], json!(limit));
                assert_eq!(actual["semanticAuthorityClaimed"], json!(false));
                assert_eq!(actual["totalMatched"], expected["totalMatched"]);
                assert_eq!(actual["returned"], json!(total.min(limit)));
                assert_eq!(actual["items"], json!(&all[..all.len().min(limit)]));
            }
        }
    }
}
#[test]
fn source_queries_find_real_records_without_granting_authority() {
    for (route, args, id) in [
        (
            "external",
            vec![
                "--type",
                "sources",
                "--q",
                "curiosity",
                "--authority",
                "PRIMARY_DEVELOPER_ACCOUNT",
            ],
            "gdc-outer-wilds",
        ),
        (
            "external",
            vec![
                "--type",
                "teardowns",
                "--q",
                "survival",
                "--status",
                "SOURCE_FOUND",
            ],
            "pacific-drive",
        ),
        (
            "external",
            vec!["--type", "skills", "--q", "version"],
            "gda-version-lock",
        ),
    ] {
        let actual = query(route, &args);
        assert_eq!(actual["semanticAuthorityClaimed"], false);
        assert!(
            actual["items"]
                .as_array()
                .unwrap()
                .iter()
                .any(|v| v["id"] == id)
        );
    }
    let actual = query("mechanisms", &["--mechanism", "knowledge-progression"]);
    assert!(actual["returned"].as_u64().unwrap() > 0);
    for route in [
        "mechanisms",
        "relationships",
        "counterexamples",
        "counterexample-themes",
    ] {
        let actual = query(route, &["--limit", "1"]);
        assert_eq!(actual["semanticAuthorityClaimed"], false);
        assert_eq!(actual["recommendationClaimed"], false);
        assert_eq!(actual["returned"], 1);
    }
}
#[test]
fn relationship_incidence_and_edges_match_independent_source_product() {
    let experiences = records("game_mechanism_experience_library_r1.json", "experiences");
    let mechanism_ids: BTreeSet<_> = experiences
        .iter()
        .flat_map(|e| strings(&e["mechanisms"]))
        .collect();
    let observed = query("relationships", &["--type", "mechanisms", "--limit", "200"]);
    assert_eq!(observed["totalMatched"], json!(mechanism_ids.len()));
    for node in observed["items"].as_array().unwrap() {
        let id = node["id"].as_str().unwrap();
        let witnesses: Vec<_> = experiences
            .iter()
            .filter(|e| strings(&e["mechanisms"]).any(|m| m == id))
            .collect();
        let ids: BTreeSet<_> = witnesses
            .iter()
            .map(|e| e["id"].as_str().unwrap())
            .collect();
        let games: BTreeSet<_> = witnesses
            .iter()
            .map(|e| e["referenceGame"].as_str().unwrap())
            .collect();
        assert_eq!(
            strings(&node["experienceRefs"]).collect::<BTreeSet<_>>(),
            ids
        );
        assert_eq!(
            strings(&node["referenceGames"]).collect::<BTreeSet<_>>(),
            games
        );
        assert_eq!(node["authority"], "RETRIEVAL_INDEX_ONLY");
        assert_eq!(node["closedVocabulary"], false);
    }
    let mut expected = vec![];
    for e in &experiences {
        let m: Vec<_> = strings(&e["mechanisms"]).collect();
        for i in 0..m.len() {
            for j in i + 1..m.len() {
                let (a, b) = if m[i] <= m[j] {
                    (m[i], m[j])
                } else {
                    (m[j], m[i])
                };
                expected.push(json!([e["id"], a, b, e["referenceGame"], e["kind"]]));
            }
        }
    }
    let edges = query("relationships", &["--type", "edges", "--limit", "200"]);
    assert_eq!(edges["totalMatched"], json!(expected.len()));
    let observed: Vec<_> = edges["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|e| {
            assert_eq!(e["causalRelationEstablished"], false);
            assert_eq!(e["canBlockNovelCombination"], false);
            json!([
                e["experienceRef"],
                e["a"],
                e["b"],
                e["referenceGame"],
                e["relationKind"]
            ])
        })
        .collect();
    assert_eq!(observed, &expected[..expected.len().min(200)]);
    for (kind, field, authority) in [
        ("facets", "retrievalFacets", "ADVISORY_RETRIEVAL_ALIAS"),
        (
            "conditionalities",
            "conditionalities",
            "ADVISORY_CONDITIONAL_HYPOTHESIS",
        ),
    ] {
        let authored = records("game_mechanism_relationship_spec_r1.json", field);
        let actual = query("relationships", &["--type", kind, "--limit", "200"]);
        assert_eq!(actual["totalMatched"], json!(authored.len()));
        for (item, source) in actual["items"]
            .as_array()
            .unwrap()
            .iter()
            .zip(authored.iter())
        {
            assert_eq!(item["id"], source["id"]);
            assert_eq!(item["authority"], authority);
            let expected_sources: BTreeSet<_> = strings(&source["experienceRefs"])
                .flat_map(|id| {
                    let e = experiences.iter().find(|e| e["id"] == id).unwrap();
                    strings(&e["sourceRefs"])
                })
                .collect();
            assert_eq!(
                strings(&item["sourceRefs"]).collect::<BTreeSet<_>>(),
                expected_sources
            );
        }
    }
}
#[test]
fn invalid_route_type_or_missing_dataset_fails_closed() {
    let wrong = invoke("external", &["--type", "not-a-query"]);
    assert!(!wrong.status.success());
    assert!(wrong.stdout.is_empty());
    let missing = invoke("external", &["--root", "nonexistent-knowledge-root"]);
    assert!(!missing.status.success());
    assert!(missing.stdout.is_empty());
}

#[test]
fn numeric_radix_limit_preserves_existing_cli_contract() {
    for (input, count) in [("0x10", 16), ("0B11", 3), ("0o7", 7)] {
        let result = query("external", &["--limit", input]);
        assert_eq!(result["query"]["limit"], json!(count));
    }
}
