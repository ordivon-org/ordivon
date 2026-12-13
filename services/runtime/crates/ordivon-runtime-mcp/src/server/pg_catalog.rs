// One typed MCP PG catalog over the existing portable Serde/JsonSchema contracts.
// No legacy Registry or RuntimeServer is constructed or linked by this catalog.
//
// The legacy SDK ToolRouter is checked against this exact typed catalog in
// contract tests. Tool names and flags are not independent JSON snapshots.

// Bounds describe PG domain/control effects, including delegated work. Opaque is
// an open tail: no finite budget certifies an arbitrary command. These are
// discovery facts, never a caller's authority or evidence an effect occurred.
#[derive(
    Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Serialize, Deserialize, JsonSchema,
)]
#[serde(rename_all = "camelCase")]
enum PgEffect {
    Read,
    Write,
    Reconcile,
    AdmitJob,
    SchedulePending,
    MayDispatch,
    MayExecute,
    Opaque,
    MayStop,
    CreateWorkspace,
    RemoveWorkspace,
    ReserveWorkspace,
    ReleaseResource,
    AdmitRelease,
    MayDeploy,
}

const PG_OPERATION: &str = "org.ordivon/operation";

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq, Deserialize, Serialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
enum PgDescribeProjection {
    #[default]
    Full,
    Selection,
}

#[derive(Debug, PartialEq, Eq, Serialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct PgInputKeyCompletion<'a> {
    #[schemars(length(min = 1))]
    add_input_keys: std::collections::BTreeSet<&'a str>,
    #[schemars(length(min = 1))]
    matching_tools: std::collections::BTreeSet<&'a str>,
}

impl<'a> PgInputKeyCompletion<'a> {
    // With effects and output requirements fixed, adding S covers exactly the
    // rows whose missing keys are subsets of S. Keep the minimal sets and
    // preserve ties: no extension of a tied set can yield a unique match.
    fn alternatives(matches: &'a [PgEffectMatch]) -> Option<Vec<Self>> {
        use std::collections::{BTreeMap, BTreeSet};
        let mut groups = BTreeMap::<BTreeSet<&str>, BTreeSet<&str>>::new();
        for row in matches {
            let missing = row.missing_inputs.as_ref()?;
            if missing.is_empty() {
                return None;
            }
            groups
                .entry(missing.iter().map(String::as_str).collect())
                .or_default()
                .insert(row.tool.as_str());
        }
        if groups.is_empty() {
            return None;
        }
        Some(
            groups
                .iter()
                .filter(|(keys, _)| {
                    !groups
                        .keys()
                        .any(|other| other.len() < keys.len() && other.is_subset(keys))
                })
                .map(|(keys, tools)| Self {
                    add_input_keys: keys.clone(),
                    matching_tools: tools.clone(),
                })
                .collect(),
        )
    }
}

#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
#[schemars(extend("anyOf" = [
    {"required":["effectBudget"], "properties":{"effectBudget":{"type":"array"}}},
    {"properties":{"requiredEffects":{"type":"null"},"availableInputKeys":{"type":"null"},"requiredSuccessKeys":{"type":"null"},"goalSuccessKeys":{"type":"null"},"projection":{"const":"full"}}}
]))]
struct PgDescribeRequest {
    #[serde(flatten)]
    base: RuntimeDescribeRequest,
    #[serde(default)]
    projection: PgDescribeProjection,
    #[serde(default, deserialize_with = "pg_unique_set")]
    effect_budget: Option<std::collections::BTreeSet<PgEffect>>,
    #[serde(default, deserialize_with = "pg_unique_set")]
    required_effects: Option<std::collections::BTreeSet<PgEffect>>,
    #[serde(default, deserialize_with = "pg_unique_set")]
    available_input_keys: Option<std::collections::BTreeSet<String>>,
    #[serde(default, deserialize_with = "pg_unique_set")]
    required_success_keys: Option<std::collections::BTreeSet<String>>,
    #[serde(default, deserialize_with = "pg_unique_set")]
    goal_success_keys: Option<std::collections::BTreeSet<String>>,
}

// BTreeSet's default decoder silently discards duplicates despite uniqueItems.
fn pg_unique_set<'de, D: serde::Deserializer<'de>, T: Ord + serde::Deserialize<'de>>(
    decoder: D,
) -> Result<Option<std::collections::BTreeSet<T>>, D::Error> {
    let Some(values) = Option::<Vec<T>>::deserialize(decoder)? else {
        return Ok(None);
    };
    let count = values.len();
    let budget = values
        .into_iter()
        .collect::<std::collections::BTreeSet<_>>();
    if budget.len() != count {
        return Err(serde::de::Error::custom("duplicate query set entry"));
    }
    Ok(Some(budget))
}

#[derive(Serialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
struct PgEffectMatch {
    tool: String,
    effects: Vec<PgEffect>,
    required_inputs: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    non_null_input_by_success_key: Option<BTreeMap<String, String>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    missing_inputs: Option<Vec<String>>,
}

// This is evidence about required input names on the visible route only.
// Neither values nor authorization are evaluated by discovery.
#[derive(Debug, PartialEq, Eq, Serialize, JsonSchema)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum PgInputKeySelection<'a> {
    NoVisibleMatch,
    KeysUnspecified,
    MissingKeys,
    UniqueKeyMatch {
        tool: &'a str,
    },
    AmbiguousKeyMatches {
        #[schemars(length(min = 2), extend("uniqueItems" = true))]
        tools: Vec<&'a str>,
    },
}

impl<'a> PgInputKeySelection<'a> {
    fn from_matches(matches: &'a [PgEffectMatch]) -> Self {
        if matches.is_empty() {
            return Self::NoVisibleMatch;
        }
        let mut tools = Vec::new();
        for row in matches {
            match row.missing_inputs.as_deref() {
                None => return Self::KeysUnspecified,
                Some([]) => tools.push(row.tool.as_str()),
                Some(_) => {}
            }
        }
        match tools.as_slice() {
            [] => Self::MissingKeys,
            [tool] => Self::UniqueKeyMatch { tool },
            _ => {
                tools.sort_unstable();
                Self::AmbiguousKeyMatches { tools }
            }
        }
    }

    // Hold route, budget and input keys fixed. An additional output obligation
    // can only shrink the key-covered set. Shared keys cannot resolve a tie.
    fn unique_by_additional_success_key<'t>(
        &self,
        visible: &'t [Tool],
    ) -> Option<std::collections::BTreeMap<&'t str, &'t str>> {
        let Self::AmbiguousKeyMatches { tools } = self else {
            return None;
        };
        let mut witnesses = std::collections::BTreeMap::new();
        for tool in visible {
            let name = tool.name.as_ref();
            if tools.binary_search(&name).is_err() {
                continue;
            }
            for key in pg_success_keys(tool)
                .unwrap_or_default()
                .iter()
                .filter_map(|key| key.as_str())
            {
                witnesses
                    .entry(key)
                    .and_modify(|owner| *owner = None)
                    .or_insert(Some(name));
            }
        }
        Some(
            witnesses
                .into_iter()
                .filter_map(|(key, owner)| Some((key, owner?)))
                .collect(),
        )
    }
}

// Inspect only the direct required keys in the final PG ToolOutcome.
// Do not infer guarantees from optional properties, nested types or errors.
fn pg_success_keys(tool: &Tool) -> Option<&[serde_json::Value]> {
    let Some(keys) = pg_success_object(tool)?.get("required") else {
        return Some(&[]);
    };
    let keys = keys.as_array()?;
    for (i, key) in keys.iter().enumerate() {
        if !key.is_string() || keys[..i].contains(key) {
            return None;
        }
    }
    Some(keys)
}

fn pg_success_object(tool: &Tool) -> Option<&serde_json::Value> {
    let schema = tool.output_schema.as_deref()?;
    let [a, b] = schema.get("oneOf")?.as_array()?.as_slice() else {
        return None;
    };
    let is_error = |branch: &serde_json::Value| branch["$ref"] == "#/$defs/ToolErrorEnvelope";
    let success = match (is_error(a), is_error(b)) {
        (true, false) => b,
        (false, true) => a,
        _ => return None,
    };
    let object = match success.get("$ref") {
        Some(reference) => {
            let name = reference.as_str()?.strip_prefix("#/$defs/")?;
            schema.get("$defs")?.get(name)?
        }
        None => success,
    };
    if object["type"] != "object" {
        return None;
    }
    Some(object)
}

// A ceiling can only narrow a server-owned, authenticated ingress. It cannot
// authorize a call or certify the effects of an arbitrary program.
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema)]
pub struct PgEffectCeiling(
    #[serde(deserialize_with = "pg_explicit_ceiling")] std::collections::BTreeSet<PgEffect>,
);

fn pg_explicit_ceiling<'de, D: serde::Deserializer<'de>>(
    decoder: D,
) -> Result<std::collections::BTreeSet<PgEffect>, D::Error> {
    pg_unique_set(decoder)?
        .ok_or_else(|| serde::de::Error::custom("expected an explicit array of effects"))
}

#[derive(Debug, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum EffectRefusal {
    UnknownContract,
    OpaqueEffect,
    OutsideCeiling { missing: Vec<PgEffect> },
}

// Consume only the in-process registration. Neither request metadata nor
// a client-supplied effect budget can contribute a declaration.
fn pg_bounded_effects(
    tool: &Tool,
    limit: &std::collections::BTreeSet<PgEffect>,
) -> Result<Vec<PgEffect>, EffectRefusal> {
    use EffectRefusal::*;
    let claim = tool
        .meta
        .as_ref()
        .and_then(|m| m.0.get(PG_OPERATION))
        .ok_or(UnknownContract)?;
    if claim["version"] != 1 || claim["backend"] != "postgres" {
        return Err(UnknownContract);
    }
    let effects: Vec<PgEffect> =
        serde_json::from_value(claim["effects"].clone()).map_err(|_| UnknownContract)?;
    if effects.is_empty()
        || effects
            .iter()
            .enumerate()
            .any(|(i, e)| effects[..i].contains(e))
    {
        return Err(UnknownContract);
    }
    if effects.contains(&PgEffect::Opaque) {
        return Err(OpaqueEffect);
    }
    let missing: Vec<_> = effects
        .iter()
        .copied()
        .filter(|e| !limit.contains(e))
        .collect();
    if !missing.is_empty() {
        return Err(OutsideCeiling { missing });
    }
    Ok(effects)
}

fn pg_effect_matches(
    tools: &[Tool],
    budget: &std::collections::BTreeSet<PgEffect>,
    required: Option<&std::collections::BTreeSet<PgEffect>>,
    available: Option<&std::collections::BTreeSet<String>>,
    success: Option<&std::collections::BTreeSet<String>>,
    goals: Option<&std::collections::BTreeSet<String>>,
) -> Vec<PgEffectMatch> {
    tools
        .iter()
        .filter_map(|tool| {
            let effects = pg_bounded_effects(tool, budget).ok()?;
            // The lower bound selects declared capabilities. A match does
            // not promise the effect will occur on this particular call.
            if required.is_some_and(|goal| !goal.iter().all(|effect| effects.contains(effect))) {
                return None;
            }
            if let Some(keys) = success.filter(|keys| !keys.is_empty()) {
                let guaranteed = pg_success_keys(tool)?;
                if !keys
                    .iter()
                    .all(|key| guaranteed.iter().any(|v| v == key.as_str()))
                {
                    return None;
                }
            }
            let mut required_inputs: Vec<String> = match tool.input_schema.get("required") {
                None => Vec::new(),
                Some(keys) => serde_json::from_value(keys.clone()).ok()?,
            };
            // Success goals add key obligations, never facts about supplied values.
            let mut non_null_input_by_success_key = BTreeMap::new();
            if let Some(keys) = goals.filter(|keys| !keys.is_empty()) {
                let object = pg_success_object(tool)?;
                let guaranteed = pg_success_keys(tool)?;
                for key in keys {
                    if guaranteed.iter().any(|field| field == key.as_str()) {
                        continue;
                    }
                    let input = object.get("properties")?.get(key)?
                        .get("x-ordivon-if-non-null-input")?.as_str()?;
                    tool.input_schema.get("properties")?.get(input)?;
                    if !required_inputs.iter().any(|name| name == input) {
                        required_inputs.push(input.to_owned());
                    }
                    non_null_input_by_success_key.insert(key.clone(), input.to_owned());
                }
            }
            Some(PgEffectMatch {
                non_null_input_by_success_key: (!non_null_input_by_success_key.is_empty())
                    .then_some(non_null_input_by_success_key),
                tool: tool.name.to_string(),
                effects,
                missing_inputs: available.map(|keys| {
                    required_inputs
                        .iter()
                        .filter(|key| !keys.contains(*key))
                        .cloned()
                        .collect()
                }),
                required_inputs,
            })
        })
        .collect()
}

fn pg_entry<Input: JsonSchema + 'static, Output: JsonSchema + 'static>(
    name: &'static str,
    title: &'static str,
    effects: &[PgEffect],
    destructive: bool,
    idempotent: bool,
    open_world: bool,
) -> Tool {
    let input = rmcp::handler::server::common::schema_for_input::<Input>()
        .expect("PG MCP input must be a typed object");
    let output = rmcp::handler::server::common::schema_for_output::<ToolOutcome<Output>>();
    let mut tool = Tool::new(name, "", input)
        .with_raw_output_schema(output)
        .with_annotations(ToolAnnotations::from_raw(
            Some(title.to_owned()),
            Some(effects == [PgEffect::Read]),
            Some(destructive),
            Some(idempotent),
            Some(open_world),
        ));
    tool.meta.get_or_insert_default().0.insert(
        PG_OPERATION.into(),
        json!({"version":1,"backend":"postgres","effects":effects}),
    );
    tool
}

fn pg_portable_tool_catalog() -> Vec<Tool> {
    use PgEffect::*;
    // Admission schedules pending jobs across the queue. Replaying an existing
    // identity may only reconcile it. Both branches belong to this bound.
    const EXEC: &[PgEffect] = &[Read, Write, AdmitJob, SchedulePending, MayDispatch, MayExecute, Reconcile, ReleaseResource, Opaque];
    vec![
        pg_entry::<RuntimeDescribeRequest, RuntimeDescribeResult>("runtime.describe", "Describe runtime affordances", &[Read], false, true, false),
        pg_entry::<RuntimeReleaseApplyToolRequest, RuntimeReleaseAdmission>("release.apply", "Apply structured Runtime release", &[Read, Write, AdmitRelease, MayDeploy], true, true, true),
        pg_entry::<RuntimeReleaseGetToolRequest, RuntimeReleaseProjection>("release.get", "Get structured Runtime release", &[Read], false, true, false),
        pg_entry::<WorkspaceOpenRequest, CompactWorkspaceOpenResult>("workspace.open", "Open isolated workspace", &[Read, Write, CreateWorkspace, ReserveWorkspace], false, false, false),
        pg_entry::<WorkspaceCloseRequest, WorkspaceCloseResult>("workspace.close", "Close workspace", &[Read, Write, ReleaseResource, RemoveWorkspace], true, true, false),
        pg_entry::<RuntimeWorkspaceGetRequest, RuntimeWorkspaceSummary>("workspace.get", "Get workspace state", &[Read], false, true, false),
        pg_entry::<RuntimeWorkspaceListRequest, RuntimeWorkspaceListResult>("workspace.list", "List open workspaces", &[Read], false, true, false),
        pg_entry::<WorkspaceReadRequest, WorkspaceReadResult>("workspace.read", "Read workspace content", &[Read], false, true, false),
        pg_entry::<WorkspaceFileToolRequest, WorkspaceFileProjectionMetadata>("workspace.file", "Read verified workspace file", &[Read], false, true, false),
        pg_entry::<WorkspaceContentRequest, WorkspaceContentMetadata>("workspace.content", "Read verified workspace media content", &[Read], false, true, false),
        pg_entry::<WorkspaceMutateRequest, WorkspaceMutateResult>("workspace.mutate", "Mutate workspace files", &[Read, Write], true, false, false),
        pg_entry::<WorkspaceChangesRequest, WorkspaceChangePageResult>("workspace.changes", "Page workspace changes", &[Read], false, true, false),
        pg_entry::<WorkspaceDiffRequest, CompactWorkspaceDiffResult>("workspace.diff", "Inspect workspace diff", &[Read], false, true, false),
        pg_entry::<WorkspaceExecRequest, JobObservation>("workspace.exec", "Execute transactional workspace job", EXEC, true, false, true),
        pg_entry::<WorkspaceExecPlanRequest, JobObservation>("workspace.execPlan", "Execute ordered workspace plan (fail-fast by default)", EXEC, true, false, true),
        pg_entry::<JobGetRequest, RuntimeJobInspection>("job.get", "Get transactional job", &[Read], false, true, false),
        pg_entry::<JobObserveRequest, JobObservation>("job.observe", "Observe transactional job", &[Read, Write, Reconcile, ReleaseResource], true, true, true),
        pg_entry::<JobCancelRequest, JobObservation>("job.cancel", "Cancel transactional job", &[Read, Write, Reconcile, MayStop, ReleaseResource], true, true, false),
        pg_entry::<RuntimeJobListRequest, RuntimeJobListResult>("job.list", "List transactional jobs", &[Read], false, true, false),
        pg_entry::<ArtifactContentRequest, ArtifactContentProjectionMetadata>("artifact.content", "Read verified job artifact content", &[Read], false, true, false),
        pg_entry::<ArtifactReadRequest, ArtifactReadResult>("artifact.read", "Read transactional job artifact", &[Read], false, true, false),
    ]
}

#[cfg(all(test, feature = "legacy-runtime"))]
mod pg_portable_catalog_parity_tests {
    use super::*;

    #[test]
    fn pg_portable_catalog_is_exactly_the_legacy_sdk_schema_for_each_exposed_tool() {
        let legacy = RuntimeServer::tool_router().list_all();
        let portable = pg_portable_tool_catalog();
        assert_eq!(portable.len(), 21);
        for tool in portable {
            let original = legacy.iter().find(|t| t.name == tool.name)
                .unwrap_or_else(|| panic!("missing legacy contract for {}", tool.name));
            assert_eq!(tool.input_schema, original.input_schema, "{} input", tool.name);
            assert_eq!(tool.output_schema, original.output_schema, "{} output", tool.name);
            assert_eq!(tool.annotations, original.annotations, "{} annotations", tool.name);
        }
    }
}

/// Additional PG-native Workspace ownership tools: deliberately not legacy
/// SDK parity tools, and not tied to Harness's independent database.
fn pg_workspace_claim_catalog() -> Vec<Tool> {
    use PgEffect::*;
    vec![
        pg_entry::<ordivon_runtime_core::WorkspaceClaimReserveRequest,
                 ordivon_runtime_core::WorkspaceClaimProjection>(
            "workspace.claim.reserve", "Pin workspace for logical Run", &[Read, Write, ReserveWorkspace], true, true, false),
        pg_entry::<ordivon_runtime_core::WorkspaceClaimKeyRequest,
                 ordivon_runtime_core::WorkspaceClaimProjection>(
            "workspace.claim.get", "Read exact Runtime workspace claim", &[Read], false, true, false),
        // No raw release Tool is registered until the original Run has an
        // independent Domain recipient and all-issued native OS finalizer.
        // A dedicated bearer cannot make these facts true by itself.
    ]
}


#[cfg(all(test, feature = "postgres-runtime"))]
mod workspace_claim_catalog_contract_tests {
    use super::*;

    #[test]
    fn runtime_owned_pin_tools_are_typed_and_distinct_from_legacy_contracts() {
        let additions = pg_workspace_claim_catalog();
        let names = additions.iter().map(|t| t.name.to_string()).collect::<Vec<_>>();
        assert_eq!(names, [
            "workspace.claim.reserve", "workspace.claim.get"
        ]);
        assert!(additions.iter().all(|t| !t.input_schema.is_empty()));
        assert!(additions.iter().all(|t| t.output_schema.is_some()));
        assert_eq!(pg_portable_tool_catalog().len(), 21);
        assert!(additions.iter().all(|a|
            pg_portable_tool_catalog().iter().all(|old| old.name != a.name)));
    }
}
