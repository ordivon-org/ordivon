//! Private source-content qualification; only semantic witnesses escape.
mod request;
mod result;
mod state;
use ordivon_harness_core::CanonicalDocument as Doc;
use request::{request, RequestWitness};
use result::result;
use state::state;
pub(super) use state::StateWitness;
#[derive(Clone, Debug)]
pub(crate) enum ContentWitness {
    State(StateWitness),
    Request(RequestWitness),
    Result(String),
}
pub(crate) fn witness(kind: &str, value: &Doc, run: &str) -> Option<ContentWitness> {
    match kind {
        "harness-run-state" => state(value, run).map(ContentWitness::State),
        "agent-turn-request" => request(value).map(ContentWitness::Request),
        "agent-turn-result" => result(value).map(ContentWitness::Result),
        _ => None,
    }
}

#[cfg(test)]
mod source_oracle {
    use super::*;
    use ordivon_harness_core::loads_strict;
    use std::{path::Path, process::Command};

    #[test]
    fn original_agent_turn_extension_source_corpus() {
        let crate_path = Path::new(env!("CARGO_MANIFEST_DIR"));
        let oracle = crate_path.join("tests/turn_source_oracle.py");
        let output = Command::new("uv")
            .args(["run", "--offline", "--locked", "python"])
            .arg(oracle)
            .current_dir(crate_path.join("../.."))
            .output()
            .expect("locked Python source oracle");
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        let lines = String::from_utf8(output.stdout).unwrap();
        let mut counts = [0, 0];
        for line in lines.lines() {
            let case: serde_json::Value = serde_json::from_str(line).unwrap();
            let kind = case["kind"].as_str().unwrap();
            let label = case["label"].as_str().unwrap();
            let wire = loads_strict(case["wire"].as_str().unwrap()).unwrap();
            let got = match kind {
                "request" => request(&wire).map(|w| w.dispatch_digest),
                "result" => result(&wire),
                _ => panic!("unknown source case"),
            };
            let expected = case["digest"].as_str();
            assert_eq!(got.as_deref(), expected, "{kind}:{label}");
            counts[usize::from(expected.is_some())] += 1;
        }
        assert!(
            counts[0] >= 30 && counts[1] >= 45,
            "insufficient source corpus {counts:?}"
        );
        println!(
            "AGENT_TURN_SOURCE_ORACLE valid={} invalid={}",
            counts[1], counts[0]
        );
    }
}
