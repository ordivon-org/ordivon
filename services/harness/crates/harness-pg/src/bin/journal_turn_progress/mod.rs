//! Bounded temporary ABI for the shared native pure turn operator.
use ordivon_harness_core::turn_progress::{
    evidence::{evaluate_turn_exact, EvidenceState, Observation, SearchUnit},
    GateLimits, ProgressCounters,
};
use serde::Deserialize;
use serde_json::{json, Number, Value};
use std::str::FromStr;
use std::{
    collections::{BTreeMap, BTreeSet},
    io::{self, Read},
};
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Unit {
    query: String,
    path: String,
    matches: Vec<String>,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Observed {
    name: String,
    status: String,
    counts_activity: bool,
    signature: String,
    search_units: Option<Vec<Unit>>,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Input {
    signatures: Vec<String>,
    search: Vec<Unit>,
    observations: Vec<Observed>,
    observation_only_names: Vec<String>,
    no_progress_turns: Number,
    observation_only_turns: Number,
    max_no_progress_turns: Number,
    max_observation_only_turns: Number,
}
pub(super) fn run() -> Result<Value, &'static str> {
    const LIMIT: usize = 16 * 1024 * 1024;
    let mut input = String::new();
    io::stdin()
        .take((LIMIT + 1) as u64)
        .read_to_string(&mut input)
        .map_err(|_| "INVALID_ARGUMENT")?;
    if input.len() > LIMIT {
        return Err("INVALID_ARGUMENT");
    }
    ordivon_harness_core::loads_strict(&input).map_err(|_| "INVALID_ARGUMENT")?;
    let i: Input = serde_json::from_str(&input).map_err(|_| "INVALID_ARGUMENT")?;
    let mut prior = EvidenceState::default();
    prior.signatures.extend(i.signatures);
    for u in i.search {
        if prior
            .search
            .insert((u.query, u.path), u.matches.into_iter().collect())
            .is_some()
        {
            return Err("INVALID_ARGUMENT");
        }
    }
    let obs: Vec<_> = i
        .observations
        .iter()
        .map(|o| Observation {
            tool_name: &o.name,
            status: &o.status,
            counts_activity: o.counts_activity,
            evidence_signature: &o.signature,
            search_units: o.search_units.as_ref().map(|units| {
                units
                    .iter()
                    .map(|u| SearchUnit {
                        query: &u.query,
                        relative_path: &u.path,
                        matches: u.matches.iter().map(String::as_str).collect(),
                    })
                    .collect()
            }),
        })
        .collect();
    let names: Vec<_> = i
        .observation_only_names
        .iter()
        .map(String::as_str)
        .collect();
    let out = evaluate_turn_exact(
        &prior,
        &obs,
        &names,
        ProgressCounters {
            no_progress_turns: i
                .no_progress_turns
                .to_string()
                .parse()
                .map_err(|_| "INVALID_ARGUMENT")?,
            observation_only_turns: i
                .observation_only_turns
                .to_string()
                .parse()
                .map_err(|_| "INVALID_ARGUMENT")?,
        },
        GateLimits {
            max_no_progress_turns: i
                .max_no_progress_turns
                .to_string()
                .parse()
                .map_err(|_| "INVALID_ARGUMENT")?,
            max_observation_only_turns: i
                .max_observation_only_turns
                .to_string()
                .parse()
                .map_err(|_| "INVALID_ARGUMENT")?,
        },
    )
    .map_err(|_| "INVALID_ARGUMENT")?;
    let signatures: BTreeSet<_> = out.state.signatures.into_iter().collect();
    let search: BTreeMap<_, _> = out
        .state
        .search
        .into_iter()
        .map(|(k, v)| (k, v.into_iter().collect::<BTreeSet<_>>()))
        .collect();
    let search: Vec<_> = search
        .into_iter()
        .map(|((query, path), matches)| json!({"query":query,"path":path,"matches":matches}))
        .collect();
    let wire_count = |count: &num_bigint::BigUint| {
        Number::from_str(&count.to_string()).map_err(|_| "INVALID_COUNTER")
    };
    let (observation_only, action_progress) = out.progress.activity.flags();
    Ok(
        json!({"signatures":signatures,"search":search,"observationOnly":observation_only,
        "actionProgress":action_progress,"newEvidence":out.progress.new_evidence,
        "observationOnlyTurns":wire_count(&out.progress.counters.observation_only_turns)?,"noProgressTurns":wire_count(&out.progress.counters.no_progress_turns)?,
        "gateReason":out.progress.gate.map(|g|g.reason())}),
    )
}
