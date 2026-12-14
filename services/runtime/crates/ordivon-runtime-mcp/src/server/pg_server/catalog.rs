//! Existing native PG Tool catalog, operator timer readiness and agent-visible projections.
use super::{
    CLAIM_ONLY_TOOL_NAMES, DispatcherProbe, PgRuntimeServer, Tool, json, pg_portable_tool_catalog,
    pg_workspace_claim_catalog, qualify_pg_scheduling_output_schema,
    restrict_new_effect_catalog, PgDescribeRequest, PgEffectMatch, PgInputKeyCompletion, PgInputKeySelection,
};

impl PgRuntimeServer {
    pub(super) fn release_ready(&self) -> bool {
        let Some(config)=&self.release else { return false; };
        if !config.source_repo.is_dir()
            || !config.operator_executable.is_file()
            || !config.receipt_root.is_absolute()
        { return false; }
        // Synchronous postgres starts its own Tokio runtime when establishing
        // a connection. Tool catalogs are read both from async MCP handlers
        // and from the Tokio-driven PG binary startup path. Do not connect on
        // a Tokio worker: one shared boundary covers all those consumers.
        let qualified = if tokio::runtime::Handle::try_current().is_ok() {
            let runtime = self.runtime.clone();
            std::thread::spawn(move || runtime.release_qualified().unwrap_or(false))
                .join()
                .unwrap_or(false)
        } else {
            self.runtime.release_qualified().unwrap_or(false)
        };
        if !qualified { return false; }
        match &config.dispatcher {
            DispatcherProbe::SystemdTimer(timer) => {
                if !timer.starts_with("ordivon-")
                    || !timer.ends_with(".timer")
                    || !timer
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'.'))
                {
                    return false;
                }
                std::process::Command::new("/usr/bin/systemctl")
                    .args(["is-active", "--quiet", timer])
                    .status()
                    .is_ok_and(|status| status.success())
            }
            // Platforms without systemd report liveness through the
            // dispatcher's own bounded heartbeat. A missing, stale, malformed
            // or future-dated file is never readiness.
            DispatcherProbe::HeartbeatFile { .. } => {
                super::inspect_heartbeat(&config.dispatcher, std::time::SystemTime::now()).alive()
            }
        }
    }
    pub(super) fn catalog_for(&self) -> Vec<Tool> {
        self.visible_catalog(self.release_ready())
    }
    pub(super) fn visible_catalog(&self, release_ready: bool) -> Vec<Tool> {
        let mut tools = Self::catalog_for_route(release_ready, self.claim_release_ingress.may_release());
        if let Some(limit) = &self.effect_ceiling {
            tools.retain(|t| super::pg_bounded_effects(t, &limit.0).is_ok());
        }
        if self.claim_release_ingress.claim_only() {
            tools.retain(|tool| CLAIM_ONLY_TOOL_NAMES.contains(&tool.name.as_ref()));
        }
        restrict_new_effect_catalog(&mut tools, self.required_new_execution_profile);
        tools
    }
    // Protect the Agent-visible catalog as well as raw tools/call: an ordinary
    // executor should not plan a domain-finalizer effect it cannot invoke.
    // The raw call guard remains authoritative against a hand-written request.
    pub(super) fn catalog_for_route(release_ready: bool, release_allowed: bool) -> Vec<Tool> {
        Self::unscoped_catalog()
            .iter()
            .filter(|tool| release_ready || tool.name != "release.apply")
            .filter(|tool| release_allowed || tool.name != "workspace.claim.release")
            .cloned()
            .collect()
    }
    pub fn configured_tool_count(&self) -> usize {
        self.catalog_for().len()
    }
    pub fn catalog() -> Vec<Tool> {
        Self::catalog_for_route(false, false)
    }
    // Immutable registrations only. Caller, release readiness, profile and
    // operation limits are evaluated on each request, outside the templates.
    pub(super) fn unscoped_catalog() -> &'static [Tool] {
        static TEMPLATES: std::sync::LazyLock<Vec<Tool>> =
            std::sync::LazyLock::new(PgRuntimeServer::build_templates);
        &TEMPLATES
    }
    fn build_templates() -> Vec<Tool> {
        pg_portable_tool_catalog().into_iter()
            .chain(pg_workspace_claim_catalog())
            .filter_map(|mut t| {
            let description = match t.name.as_ref() {
                "runtime.describe" => "Describe the PostgreSQL Runtime. An optional effectBudget selects visible tools by effect upper bound, without granting admission.",
                "job.list" => "Principal-scoped, newest-first PostgreSQL Job listing with exact cursor and no historical SQLite IDs.",
                "workspace.get" => "Read exact current Git source identity and PG-protected Job identities (active, held or settlement unqualified; not proof of physical liveness) for one fresh-epoch Workspace. dirty and sourceStateDigest exclude ignored output. closeBlockedPaths reports bounded file-side close blockers including ignored output; an empty list is not proof of close eligibility.",
                "workspace.list" => "List fresh-epoch Git Workspaces in stable creation-time order, without SQLite history. dirty excludes ignored output and does not establish close eligibility.",
                "workspace.diff" => "Read bounded Git diff with mature Workspace source authority; no SQLite state.",
                "workspace.changes" => "Page exact changed Workspace paths using the existing bounded Workspace diff implementation.",
                "workspace.file" => "Project a digest-verified bounded Workspace binary file into a native MCP resource.",
                "workspace.content" => "Project an exact digest-bound PNG or JPEG Workspace image using the mature native Workspace reader.",
                "artifact.content" => "Read an exact digest-verified PostgreSQL Artifact as a native MCP embedded binary resource.",
                "workspace.close" => "Close a fresh-epoch Git Workspace only after the PostgreSQL Job and Runtime-owned logical Run Claim fences find no held consumer. Non-force close rejects tracked changes and untracked paths including ignored output; source-clean is not close-safe. Recent Job activity requires explicit consumerReleased=true to declare the caller's task complete, without overriding active or held consumers.",
                "workspace.claim.reserve" => "Atomically pin a verified OPEN physical Workspace in the Runtime PostgreSQL database. This is not a Harness Run READY or Tool grant; exact clientRequestId supports lost-response readback.",
                "workspace.claim.get" => "Read only this principal's exact Runtime-owned Workspace claim by the original clientRequestId.",
                "workspace.claim.release" => "Explicitly release this principal's Runtime-owned Workspace pin; this is not artifact delivery or source finalization.",
                "workspace.mutate" => "Apply the mature atomic Workspace mutation contract, serialized against active PostgreSQL Job admission.",
                "workspace.read" => "Read bounded UTF-8 files from an isolated fresh-epoch Workspace using the native Workspace path authority.",
                "workspace.open" => "Create a fresh Git Workspace using the native Workspace contract. A caller-owned stable workspaceId is REQUIRED; on response loss use workspace.get with that exact ID before any replay. Agent notice: PG Workspaces are ephemeral, and the lifecycle timer may be disabled; if enabled its cadence is operator-defined. Four hours after the latest Job activity is only a minimum quiet period, not a guaranteed reclamation deadline. Commit/publish deliverables to Git or Artifact; never use Workspace files as durable evidence. The successful open response includes retentionNotice. Qualified Linux PG Runtime accepts optional initialClaim with clientRequestId and runRef: the original authenticated Claim must commit before OPEN publication. Recover an unfinished opening only with the same request and Claim key; read workspace.claim.get independently. This grants neither execution nor release authority.",
                "workspace.execPlan" => "Run an ordered plan with the mature native Runner; PG commits the exact immutable step plan before physical launch. Explicit continueOnError permits later steps after ordinary process failure without erasing the failure; cancellation and timeouts stop later steps. No input or credential bindings.",
                "workspace.exec" => "Fresh PostgreSQL execution vertical: one trusted_local local_linux command. Host Dependencies are admitted as exact file commitments and rechecked before native launch; foreignReferences and Windows context are rejected. PostgreSQL commits admission and dispatch intent before the existing systemd runner launches. A starting Attempt is dispatch intent, not proof of a running process. Ambiguous launches are never automatically reissued. Use job.observe to reconcile native runner evidence.",
                "release.apply" => "Admit an exact qualified PG Runtime ReleaseEffect atomically. An independent running native systemd dispatcher consumes it and verifies actual installed Runtime bytes and MCP readback; connection loss requires release.get reconciliation, not another deployment.",
                "release.get" => "Read an authenticated principal-owned, durably bound PostgreSQL ReleaseEffect and validate its immutable operator receipt. Never dispatches, retries, or claims a release merely because the Runtime Job terminated.",
                "job.get" => "Read a PostgreSQL Job projection without dispatch or reconciliation. migrationVersion=0 identifies the fresh PG schema rather than SQLite migrations.",
                "job.observe" => "Observe and reconcile a principal-owned PostgreSQL Job using native runner evidence; can update existing attempts and release resources; dispatch belongs to the independent scheduler. Supports terminal and change_or_terminal waiting with bounded output offsets. Does not claim domain semantic completion.",
                "job.cancel" => "Persist PostgreSQL cancellation intent before requesting the native systemd cgroup stop. A stop submission never proves terminal execution. Pending work cancels before dispatch; issued work requires native terminal evidence.",
                "artifact.read" => "Read a bounded verified UTF-8 range of a PostgreSQL-registered Artifact. Revalidates retained bytes against their digest and length.",
                _ => return None,
            };
            if t.name.as_ref() == "runtime.describe" {
                t.input_schema = rmcp::handler::server::common::schema_for_input::<PgDescribeRequest>()
                    .expect("PG discovery input is an object");
                t.output_schema = Some(DESCRIBE_OUTPUT.clone());
            }
            if t.name.as_ref() == "workspace.get" {
                t.input_schema = rmcp::handler::server::common::schema_for_input::<super::pg_close_proposal::PgWorkspaceGet>()
                    .expect("PG workspace inspection input is an object");
                t = t.with_raw_output_schema(
                    rmcp::handler::server::common::schema_for_output::<
                        super::ToolOutcome<super::pg_close_proposal::WorkspaceInspection>,
                    >(),
                );
            }
            use super::pg_artifact_read::{PgInspection, PgJobGet, PgRead};
            if t.name.as_ref() == "job.get" {
                t.input_schema = rmcp::handler::server::common::schema_for_input::<PgJobGet>()
                    .expect("PG Job selection input is an object");
                t.output_schema = Some(rmcp::handler::server::common::schema_for_output::<
                    super::ToolOutcome<PgInspection>,
                >());
            }
            if t.name.as_ref() == "artifact.read" {
                t.input_schema = rmcp::handler::server::common::schema_for_input::<PgRead>()
                    .expect("PG Artifact read input is an object");
            }
            if matches!(t.name.as_ref(), "artifact.read" | "artifact.content") {
                let input = std::sync::Arc::make_mut(&mut t.input_schema);
                let props = input.get_mut("properties").expect("artifact request properties");
                props["maxBytes"]["maximum"] =
                    json!(ordivon_runtime_core::PgRuntime::MAX_ARTIFACT_READ_BYTES);
            }
            qualify_pg_scheduling_output_schema(&mut t);
            t.description=Some(description.into());
            Some(t)
        }).collect()
    }

}

// Only the schema is static. Never cache route visibility or admission.
static DESCRIBE_OUTPUT: std::sync::LazyLock<
    std::sync::Arc<serde_json::Map<String, serde_json::Value>>,
> = std::sync::LazyLock::new(|| {
    let inline = || schemars::generate::SchemaSettings::draft2020_12()
        .with(|s| s.inline_subschemas = true)
        .into_generator();
    let ceiling = inline().into_root_schema_for::<Option<super::PgEffectCeiling>>();
    let matches = inline().into_root_schema_for::<Vec<PgEffectMatch>>();
    let selection = inline().into_root_schema_for::<PgInputKeySelection>();
    let completions = inline().into_root_schema_for::<Vec<PgInputKeyCompletion>>();
    let branch = |kind: &str, rows: serde_json::Value| json!({
        "properties":{
            "inputKeySelection":{"properties":{"kind":{"const":kind}}},
            "effectMatches":rows
        }
    });
    let known = json!({
        "required":["missingInputs"],
        "properties":{"missingInputs":{"type":"array"}}
    });
    let covered = json!({"properties":{"missingInputs":{"maxItems":0}}});
    std::sync::Arc::new(json!({
                    "type":"object",
                    "properties":{
                        "effectCeiling":ceiling,
                        "globalExecutionLimit":{"type":["integer","null"],"description":"Null: native allocations are resource governed, not Job-count governed."},
                        "scheduling":{"type":"object"}, "node":{"type":"object"},
                        "effectMatches":matches,
                        "inputKeySelection":selection,
                        "inputKeyCompletions":{"allOf":[completions],"minItems":1},
                        "uniqueByAdditionalSuccessKey":{"type":"object","additionalProperties":{"type":"string","minLength":1}}
                    },
                    "if":{"required":["inputKeySelection"],"properties":{
                        "inputKeySelection":{"properties":{"kind":{"const":"ambiguous_key_matches"}}}
                    }},
                    "then":{"required":["uniqueByAdditionalSuccessKey"]},
                    "else":{"not":{"required":["uniqueByAdditionalSuccessKey"]}},
                    "allOf":[{
                        "if":{"required":["inputKeySelection"],"properties":{
                            "inputKeySelection":{"properties":{"kind":{"const":"missing_keys"}}}
                        }},
                        "then":{"required":["inputKeyCompletions"]},
                        "else":{"not":{"required":["inputKeyCompletions"]}}
                    }],
                    "dependentRequired":{
                        "effectMatches":["inputKeySelection"],
                        "inputKeySelection":["effectMatches","effectCeiling"]
                    },
                    "dependentSchemas":{"inputKeySelection":{"oneOf":[
                        branch("no_visible_match",json!({"maxItems":0})),
                        branch("keys_unspecified",json!({
                            "minItems":1,"items":{"not":{"required":["missingInputs"]}}
                        })),
                        branch("missing_keys",json!({
                            "minItems":1,"items":known,"not":{"contains":covered}
                        })),
                        branch("unique_key_match",json!({
                            "items":known,"contains":covered,"minContains":1,"maxContains":1
                        })),
                        branch("ambiguous_key_matches",json!({
                            "items":known,"contains":covered,"minContains":2
                        }))
                    ]}},
                    "additionalProperties":true
                }).as_object().unwrap().clone())
});
