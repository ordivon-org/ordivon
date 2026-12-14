use clap::{Parser, ValueEnum};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::{Path, PathBuf},
};

type Result<T> = std::result::Result<T, String>;
const LIB: &str = "game_mechanism_experience_library_r1.json";
const SPEC: &str = "game_mechanism_relationship_spec_r1.json";
const MEMORY: &str = "game_design_counterexample_memory_r1.json";
const THEMES: &str = "game_counterexample_synthesis_r1.json";

#[derive(Clone, Copy, Debug, ValueEnum)]
enum Route {
    External,
    Mechanisms,
    Relationships,
    Counterexamples,
    CounterexampleThemes,
}

#[derive(Parser, Debug)]
struct Args {
    #[arg(value_enum)]
    route: Route,
    #[arg(long = "type")]
    kind_of_query: Option<String>,
    #[arg(long)]
    q: Option<String>,
    #[arg(long)]
    category: Option<String>,
    #[arg(long)]
    authority: Option<String>,
    #[arg(long)]
    status: Option<String>,
    #[arg(long)]
    mechanism: Option<String>,
    #[arg(long)]
    reference: Option<String>,
    #[arg(long)]
    kind: Option<String>,
    #[arg(long)]
    tag: Option<String>,
    #[arg(long)]
    game: Option<String>,
    #[arg(long)]
    facet: Option<String>,
    #[arg(long)]
    theme: Option<String>,
    #[arg(long)]
    counterexample: Option<String>,
    #[arg(long, allow_hyphen_values = true)]
    limit: Option<String>,
    #[arg(long, default_value = ".")]
    root: PathBuf,
}
fn load(root: &Path, file: &str, key: &str) -> Result<Vec<Value>> {
    let path = root.join("knowledge").join(file);
    let raw = fs::read(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let mut value: Value =
        serde_json::from_slice(&raw).map_err(|e| format!("{}: {e}", path.display()))?;
    match value[key].take() {
        Value::Array(items) => Ok(items),
        _ => Err(format!("{}: missing array {key}", path.display())),
    }
}
fn strings(value: &Value) -> impl Iterator<Item = &str> {
    value
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
}
fn str_field<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or_default()
}
fn sorted_unique<'a>(values: impl IntoIterator<Item = &'a str>) -> Vec<String> {
    values
        .into_iter()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .map(str::to_owned)
        .collect()
}
fn index(items: &[Value]) -> BTreeMap<&str, &Value> {
    items.iter().map(|v| (str_field(v, "id"), v)).collect()
}
fn resolve<'a>(
    by_id: &BTreeMap<&str, &'a Value>,
    item: &Value,
    field: &str,
    label: &str,
) -> Result<Vec<&'a Value>> {
    strings(&item[field])
        .map(|id| {
            by_id
                .get(id)
                .copied()
                .ok_or_else(|| format!("{} references unknown {label} {id}", str_field(item, "id")))
        })
        .collect()
}
fn gather<'a>(items: &[&'a Value], field: &str) -> Vec<String> {
    sorted_unique(items.iter().flat_map(|v| strings(&v[field])))
}
fn gather_scalar<'a>(items: &[&'a Value], field: &str) -> Vec<String> {
    sorted_unique(items.iter().map(|v| str_field(v, field)))
}
fn project_counterexamples(memory: Vec<Value>, experiences: &[Value]) -> Result<Vec<Value>> {
    let by_id = index(experiences);
    memory
        .into_iter()
        .map(|mut item| {
            let resolved = resolve(&by_id, &item, "experienceRefs", "Experience")?;
            item["mechanisms"] = json!(gather(&resolved, "mechanisms"));
            Ok(item)
        })
        .collect()
}
fn project_themes(themes: Vec<Value>, memory: &[Value]) -> Result<Vec<Value>> {
    let by_id = index(memory);
    themes
        .into_iter()
        .map(|mut item| {
            let resolved = resolve(&by_id, &item, "counterexampleRefs", "Counterexample")?;
            let per_counterexample: Vec<_> = resolved
                .iter()
                .map(|v| json!({"counterexampleRef":v["id"],"mechanisms":v["mechanisms"]}))
                .collect();
            item["mechanisms"] = json!(gather(&resolved, "mechanisms"));
            item["referenceGames"] = json!(gather(&resolved, "referenceGames"));
            item["sourceRefs"] = json!(gather(&resolved, "sourceRefs"));
            item["counterexampleMechanisms"] = json!(per_counterexample);
            Ok(item)
        })
        .collect()
}
fn enrich_relations(
    items: Vec<Value>,
    experiences: &[Value],
    facets: Option<&BTreeSet<String>>,
) -> Result<Vec<Value>> {
    let by_id = index(experiences);
    items
        .into_iter()
        .map(|mut item| {
            let resolved = resolve(&by_id, &item, "experienceRefs", "experience")?;
            let mechanisms = gather(&resolved, "mechanisms");
            let tag_field = if facets.is_some() {
                "triggerMechanisms"
            } else {
                "mechanismTags"
            };
            if let Some(facet_ids) = facets {
                for id in strings(&item["facetIds"]) {
                    if !facet_ids.contains(id) {
                        return Err(format!("{} references unknown facet {id}", item["id"]));
                    }
                }
            }
            for tag in strings(&item[tag_field]) {
                if !mechanisms.iter().any(|m| m == tag) {
                    return Err(format!(
                        "{} mechanism {tag} is not present in its experience refs",
                        item["id"]
                    ));
                }
            }
            item["referenceGames"] = json!(gather_scalar(&resolved, "referenceGame"));
            item["relationKinds"] = json!(gather_scalar(&resolved, "kind"));
            item["sourceRefs"] = json!(gather(&resolved, "sourceRefs"));
            if facets.is_some() {
                item["authority"] = json!("ADVISORY_CONDITIONAL_HYPOTHESIS");
                item["inferenceLevel"] = json!("CROSS_GAME_SOURCE_GROUNDED_CONDITIONAL");
                item["humanOutcomeEstablished"] = json!(false);
                item["canBlockNovelCombination"] = json!(false);
            } else {
                item["authority"] = json!("ADVISORY_RETRIEVAL_ALIAS");
                item["exhaustive"] = json!(false);
                item["canRejectUnmatchedMechanism"] = json!(false);
            }
            Ok(item)
        })
        .collect()
}
fn relationship_items(root: &Path, kind: &str, experiences: &[Value]) -> Result<Vec<Value>> {
    match kind {
        "mechanisms" => {
            let mut incidence: BTreeMap<&str, Vec<&Value>> = BTreeMap::new();
            for experience in experiences {
                for mechanism in strings(&experience["mechanisms"]) {
                    incidence.entry(mechanism).or_default().push(experience);
                }
            }
            Ok(incidence.into_iter().map(|(id, witnesses)| json!({
                "id":id,"experienceRefs":gather_scalar(&witnesses,"id"),
                "referenceGames":gather_scalar(&witnesses,"referenceGame"),
                "relationKinds":gather_scalar(&witnesses,"kind"),"appearanceCount":witnesses.len(),
                "authority":"RETRIEVAL_INDEX_ONLY","closedVocabulary":false
            })).collect())
        }
        "edges" => {
            let mut result = Vec::new();
            for e in experiences {
                let mechanisms: Vec<_> = strings(&e["mechanisms"]).collect();
                for (i, first) in mechanisms.iter().enumerate() {
                    for second in &mechanisms[i + 1..] {
                        let (a, b) = if first <= second {
                            (first, second)
                        } else {
                            (second, first)
                        };
                        let id = str_field(e, "id");
                        result.push(json!({"id":format!("edge.{id}.{a}::{b}"),"a":a,"b":b,
                            "experienceRef":id,"referenceGame":e["referenceGame"],"relationKind":e["kind"],
                            "authority":"OBSERVED_WITHIN_SOURCE_GROUNDED_EXPERIENCE",
                            "causalRelationEstablished":false,"canBlockNovelCombination":false}));
                    }
                }
            }
            Ok(result)
        }
        "facets" | "conditionalities" => {
            let facets = enrich_relations(load(root, SPEC, "retrievalFacets")?, experiences, None)?;
            if kind == "facets" {
                return Ok(facets);
            }
            let ids = facets
                .iter()
                .map(|v| str_field(v, "id").to_owned())
                .collect();
            enrich_relations(
                load(root, SPEC, "conditionalities")?,
                experiences,
                Some(&ids),
            )
        }
        _ => Err(format!("Unknown relationship query type: {kind}")),
    }
}
fn norm(s: &str) -> String {
    s.trim().to_lowercase()
}
fn optional_match(query: &Value, key: &str, test: impl FnOnce(&str) -> bool) -> bool {
    let needle = norm(str_field(query, key));
    needle.is_empty() || test(&needle)
}
fn scalar_match(query: &Value, key: &str, item: &Value, field: &str) -> bool {
    optional_match(query, key, |s| str_field(item, field).to_lowercase() == s)
}
fn array_match(query: &Value, key: &str, item: &Value, field: &str) -> bool {
    optional_match(query, key, |s| {
        strings(&item[field]).any(|v| v.to_lowercase() == s)
    })
}
fn matches_text(query: &Value, item: &Value) -> bool {
    optional_match(query, "q", |s| item.to_string().to_lowercase().contains(s))
}
fn limit(raw: Option<&str>, cap: usize) -> usize {
    raw.and_then(|s| {
        let s = s.trim();
        for (prefix, radix) in [("0x", 16), ("0b", 2), ("0o", 8)] {
            if let Some(digits) = s
                .strip_prefix(prefix)
                .or_else(|| s.strip_prefix(&prefix.to_ascii_uppercase()))
            {
                return u64::from_str_radix(digits, radix).ok().map(|n| n as f64);
            }
        }
        s.parse::<f64>().ok()
    })
    .filter(|v| v.is_finite() && *v > 0.0 && v.fract() == 0.0)
    .map(|v| (v as usize).min(cap))
    .unwrap_or(50)
}
impl Args {
    fn query(
        &self,
        default_kind: Option<&str>,
        fields: &[(&str, &Option<String>)],
        cap: usize,
    ) -> Value {
        let mut q = json!({});
        if let Some(kind) = default_kind {
            q["type"] = json!(self.kind_of_query.as_deref().unwrap_or(kind));
        }
        for (key, value) in fields {
            if let Some(value) = value {
                q[*key] = json!(value);
            }
        }
        q["limit"] = json!(limit(self.limit.as_deref(), cap));
        q
    }
}
fn result(
    kind: &str,
    query: Value,
    mut items: Vec<Value>,
    flags: &[&str],
    notes: &[&str],
) -> Value {
    let total = items.len();
    items.truncate(query["limit"].as_u64().unwrap_or(50) as usize);
    let mut out = json!({"schemaVersion":1,"kind":format!("ordivon.game.{kind}"),"query":query,
        "totalMatched":total,"returned":items.len(),"items":items,"semanticAuthorityClaimed":false});
    for flag in flags {
        out[*flag] = json!(false);
    }
    out["notes"] = json!(notes);
    out
}
fn run(a: &Args) -> Result<Value> {
    let root = &a.root;
    match a.route {
        Route::External => {
            let q = a.query(
                Some("sources"),
                &[
                    ("q", &a.q),
                    ("category", &a.category),
                    ("authority", &a.authority),
                    ("status", &a.status),
                ],
                200,
            );
            let (file, key) = match str_field(&q, "type") {
                "sources" => ("game_external_knowledge_base_r1.json", "sources"),
                "teardowns" => ("game_teardown_queue_r1.json", "targets"),
                "skills" => ("game_external_skill_watchlist_r1.json", "skills"),
                kind => return Err(format!("Unknown knowledge query type: {kind}")),
            };
            let items = load(root, file, key)?
                .into_iter()
                .filter(|v| {
                    matches_text(&q, v)
                        && scalar_match(&q, "category", v, "category")
                        && optional_match(&q, "authority", |s| {
                            v["authorityClass"]
                                .as_str()
                                .or(v["instructionAuthority"].as_str())
                                .unwrap_or_default()
                                .to_lowercase()
                                == s
                        })
                        && scalar_match(&q, "status", v, "status")
                })
                .collect();
            Ok(result(
                "external-knowledge-query",
                q,
                items,
                &[],
                &[
                    "This surface retrieves source-grounded knowledge; it does not rank, recommend, approve, reject, or select game ideas.",
                    "Source authority remains bounded to each record's declared native scope and evidence limit.",
                ],
            ))
        }
        Route::Mechanisms => {
            let q = a.query(
                None,
                &[
                    ("q", &a.q),
                    ("mechanism", &a.mechanism),
                    ("reference", &a.reference),
                    ("kind", &a.kind),
                    ("tag", &a.tag),
                ],
                200,
            );
            let items = load(root, LIB, "experiences")?
                .into_iter()
                .filter(|v| {
                    matches_text(&q, v)
                        && array_match(&q, "mechanism", v, "mechanisms")
                        && scalar_match(&q, "reference", v, "referenceGame")
                        && scalar_match(&q, "kind", v, "kind")
                        && array_match(&q, "tag", v, "tags")
                })
                .collect();
            Ok(result(
                "mechanism-experience-query",
                q,
                items,
                &["recommendationClaimed"],
                &[
                    "Matches are source-grounded advisory hypotheses, not scores, recipes, recommendations, or rejection rules.",
                    "Use each record's confounds, transfer risks, falsifier, and cheap probe before transferring a relationship.",
                    "No Human outcome evidence transfers from a reference project into a new composition.",
                ],
            ))
        }
        Route::Relationships => {
            let q = a.query(
                Some("conditionalities"),
                &[
                    ("q", &a.q),
                    ("mechanism", &a.mechanism),
                    ("game", &a.game),
                    ("facet", &a.facet),
                ],
                200,
            );
            let kind = str_field(&q, "type");
            let experiences = load(root, LIB, "experiences")?;
            let items = relationship_items(root, kind, &experiences)?
                .into_iter()
                .filter(|v| {
                    matches_text(&q, v)
                        && match kind {
                            "mechanisms" => scalar_match(&q, "mechanism", v, "id"),
                            "edges" => optional_match(&q, "mechanism", |s| {
                                ["a", "b"]
                                    .iter()
                                    .any(|key| str_field(v, key).to_lowercase() == s)
                            }),
                            "facets" => array_match(&q, "mechanism", v, "mechanismTags"),
                            _ => array_match(&q, "mechanism", v, "triggerMechanisms"),
                        }
                        && if kind == "edges" {
                            scalar_match(&q, "game", v, "referenceGame")
                        } else {
                            array_match(&q, "game", v, "referenceGames")
                        }
                        && match kind {
                            "facets" => scalar_match(&q, "facet", v, "id"),
                            "conditionalities" => array_match(&q, "facet", v, "facetIds"),
                            _ => optional_match(&q, "facet", |_| false),
                        }
                })
                .collect();
            Ok(result(
                "mechanism-relationship-query",
                q,
                items,
                &["recommendationClaimed", "compatibilityVerdictClaimed"],
                &[
                    "Within-experience edges are co-occurrence evidence only, not causal or compatibility proof.",
                    "Retrieval facets are incomplete semantic aliases, not an ontology or exhaustive mechanism classification.",
                    "Conditionalities preserve apparent conflicts and transfer conditions; they suggest discriminating probes rather than verdicts.",
                ],
            ))
        }
        Route::Counterexamples => {
            let q = a.query(
                None,
                &[
                    ("q", &a.q),
                    ("mechanism", &a.mechanism),
                    ("game", &a.game),
                    ("kind", &a.kind),
                ],
                200,
            );
            let items = project_counterexamples(
                load(root, MEMORY, "counterexamples")?,
                &load(root, LIB, "experiences")?,
            )?
            .into_iter()
            .filter(|v| {
                matches_text(&q, v)
                    && array_match(&q, "mechanism", v, "mechanisms")
                    && array_match(&q, "game", v, "referenceGames")
                    && scalar_match(&q, "kind", v, "kind")
            })
            .collect();
            Ok(result(
                "design-counterexample-query",
                q,
                items,
                &["recommendationClaimed", "blacklistClaimed"],
                &[
                    "A counterexample weakens an over-broad assumption under named conditions; it does not become an inverse universal rule.",
                    "Mechanisms are resolved through referenced Experience records rather than duplicated into a second ontology.",
                    "Matches suggest attack surfaces and cheap discriminators, never rejection, recommendation, ranking, or Human outcome evidence.",
                ],
            ))
        }
        Route::CounterexampleThemes => {
            let q = a.query(
                None,
                &[
                    ("q", &a.q),
                    ("theme", &a.theme),
                    ("mechanism", &a.mechanism),
                    ("counterexample", &a.counterexample),
                ],
                100,
            );
            let memory = project_counterexamples(
                load(root, MEMORY, "counterexamples")?,
                &load(root, LIB, "experiences")?,
            )?;
            let mechanism = norm(str_field(&q, "mechanism"));
            let counterexample = norm(str_field(&q, "counterexample"));
            let items = project_themes(load(root, THEMES, "themes")?, &memory)?
                .into_iter()
                .map(|mut v| {
                    let matched: Vec<_> = strings(&v["mechanisms"])
                        .filter(|s| !mechanism.is_empty() && s.to_lowercase() == mechanism)
                        .map(str::to_owned)
                        .collect();
                    let refs: Vec<String> = if !counterexample.is_empty() {
                        strings(&v["counterexampleRefs"])
                            .filter(|s| s.to_lowercase() == counterexample)
                            .map(str::to_owned)
                            .collect()
                    } else if !mechanism.is_empty() {
                        v["counterexampleMechanisms"]
                            .as_array()
                            .into_iter()
                            .flatten()
                            .filter(|item| {
                                strings(&item["mechanisms"]).any(|s| s.to_lowercase() == mechanism)
                            })
                            .map(|item| str_field(item, "counterexampleRef").to_owned())
                            .collect()
                    } else {
                        vec![]
                    };
                    v["matchedMechanisms"] = json!(matched);
                    v["matchedCounterexampleRefs"] = json!(refs);
                    v
                })
                .filter(|v| {
                    matches_text(&q, v)
                        && scalar_match(&q, "theme", v, "id")
                        && (mechanism.is_empty()
                            || strings(&v["matchedMechanisms"]).next().is_some())
                        && (counterexample.is_empty()
                            || strings(&v["matchedCounterexampleRefs"]).next().is_some())
                })
                .collect();
            Ok(result(
                "counterexample-synthesis-query",
                q,
                items,
                &[
                    "recommendationClaimed",
                    "rankingClaimed",
                    "blacklistClaimed",
                ],
                &[
                    "Counterexample themes are overlapping retrieval aliases over source-grounded Counterexamples, not a failure ontology or exhaustive taxonomy.",
                    "Theme membership does not rank severity, probability, design quality, or transferability.",
                    "A theme match suggests related attack surfaces and retrieval questions only; it cannot reject, recommend, rank, or block a novel composition.",
                ],
            ))
        }
    }
}
fn main() -> std::process::ExitCode {
    match run(&Args::parse()) {
        Ok(value) => {
            println!(
                "{}",
                serde_json::to_string_pretty(&value).expect("JSON Value serializes")
            );
            std::process::ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("{error}");
            std::process::ExitCode::FAILURE
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unknown_reference_is_not_silently_projected() {
        let memory = vec![json!({"id":"c","experienceRefs":["missing"]})];
        assert!(
            project_counterexamples(memory, &[])
                .unwrap_err()
                .contains("unknown Experience missing")
        );
        let themes = vec![json!({"id":"t","counterexampleRefs":["missing"]})];
        assert!(
            project_themes(themes, &[])
                .unwrap_err()
                .contains("unknown Counterexample missing")
        );
    }
    #[test]
    fn limit_defaults_and_caps() {
        for cap in [100, 200] {
            for bad in [
                None,
                Some("0"),
                Some("-1"),
                Some("1.5"),
                Some("NaN"),
                Some("inf"),
            ] {
                assert_eq!(limit(bad, cap), 50);
            }
            for n in 1..=250 {
                assert_eq!(limit(Some(&n.to_string()), cap), n.min(cap));
            }
        }
    }
    #[test]
    fn projection_is_source_grounded() {
        let experiences = vec![
            json!({"id":"e1","mechanisms":["trade","craft"]}),
            json!({"id":"e2","mechanisms":["craft","risk"]}),
        ];
        let memory = vec![
            json!({"id":"c1","experienceRefs":["e1","e2"],"referenceGames":["g1"],"sourceRefs":["source-a"]}),
        ];
        let projected = project_counterexamples(memory.clone(), &experiences).unwrap();
        assert_eq!(
            projected[0]["mechanisms"],
            json!(["craft", "risk", "trade"])
        );
        assert!(memory[0].get("mechanisms").is_none());
        let themes = project_themes(
            vec![json!({"id":"t","counterexampleRefs":["c1"]})],
            &projected,
        )
        .unwrap();
        assert_eq!(
            themes[0]["counterexampleMechanisms"],
            json!([{"counterexampleRef":"c1","mechanisms":["craft","risk","trade"]}])
        );
    }
}
