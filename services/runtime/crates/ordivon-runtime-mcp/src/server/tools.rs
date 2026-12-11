use super::*;

#[tool_router(vis = "pub(super)")]
impl RuntimeServer {
    #[tool(
        name = "runtime.describe",
        description = "Project the current Runtime node's execution affordances without reconciling, dispatching, selecting, or mutating work. Returns operator ceilings, allowed executable roots, named immutable-input authorities without host authority paths, and per-target configured/available state including current Runtime-owned provider identity, whether explicit Host Dependency commitments are supported, and the exact continuity scope Runtime can witness for those commitments. The Linux scope runtime_host_namespace_path_witness means admission/pre-dispatch digest binding plus Runtime-host-namespace path/topology watching; it is not target mount/root namespace isolation or proof that target code consumed those bytes. Windows authority availability is probed read-only; this projection never becomes admission authority, and new Jobs independently bind current provider truth at admission.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<RuntimeDescribeResult>>(),
        annotations(
            title = "Describe runtime affordances",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn runtime_describe(
        &self,
        Parameters(request): Parameters<RuntimeDescribeRequest>,
    ) -> ToolOutcome<RuntimeDescribeResult> {
        if request.schema_version != RUNTIME_SCHEMA_VERSION {
            return ToolOutcome::Error(ToolError::invalid(
                "schemaVersion must be 1",
                "schemaVersion",
            ));
        }
        let runtime = self.state.runtime.clone();
        let global_execution_limit = self.state.execution.global_limit;
        let structured_release_configured = self.state.release.is_some();
        let input_ingress_authorities = self
            .state
            .input_ingress
            .as_ref()
            .map(|config| config.authorities.clone())
            .unwrap_or_default();
        let credential_materialization_bindings = self.credential_materialization_binding_names();
        self.run_core("runtime.describe", move || {
            Ok(RuntimeDescribeResult::from_capabilities(
                runtime.capabilities(),
                global_execution_limit,
                structured_release_configured,
                input_ingress_authorities,
                credential_materialization_bindings,
            ))
        })
        .await
    }

    #[tool(
        name = "credential.materialize",
        description = "Ensure one operator-configured credential binding through the native Windows privileged broker. The caller supplies only a logical binding and clientRequestId; host paths, credential bytes, and credential digests are never request fields or result fields. Runtime enforces the authenticated-principal allowlist before invoking the broker. Exact re-invocation converges on the same broker-owned authority bearer and missing endpoint copies; conflicting endpoint bytes fail closed. The receipt proves byte materialization only and does not prove consumer reload or provider authentication.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<CredentialMaterializationToolResult>>(),
        annotations(
            title = "Materialize credential binding",
            read_only_hint = false,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn credential_materialize(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<CredentialMaterializationToolRequest>,
    ) -> ToolOutcome<CredentialMaterializationToolResult> {
        let server = self.clone();
        self.run_core("credential.materialize", move || {
            server.perform_credential_materialization(&principal.principal, request)
        })
        .await
    }

    #[tool(
        name = "input.ingest",
        description = "Admit one exact external file into an explicitly ingress-enabled operator InputAuthority through a private Runtime staging boundary and Workstation-owned digest-fenced materializer. This adapter is disabled unless separately operator-configured; ordinary InputAuthority presence never grants upload authority. The temporary download URL is not persisted or passed to Workstation. expectedSha256 is verified before Workstation commit, and Workstation independently enforces no-overwrite/path/digest rules. A committed receipt proves byte materialization only, not domain acceptance or provider identity.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<InputIngressToolResult>>(),
        annotations(
            title = "Ingest exact external input",
            read_only_hint = false,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = true
        )
    )]
    async fn input_ingest(
        &self,
        Parameters(request): Parameters<InputIngressToolRequest>,
    ) -> ToolOutcome<InputIngressToolResult> {
        match self.perform_input_ingress(request).await {
            Ok(result) => ToolOutcome::Success(result),
            Err(error) => ToolOutcome::Error(error),
        }
    }

    #[tool(
        name = "release.apply",
        description = "Admit one exact Runtime self-release as a structured reconciliable effect. The caller chooses the Runtime-owner commit resolved from a Workspace revision and an exact candidate-manifest digest; operator configuration owns source/install/Registry/environment/receipt authority. Exact clientRequestId replay is resolved before consulting current Workspace or candidate state. New admission commits a durable release effect and an Accepted Runtime Job, then returns without directly dispatching it; normal Runtime reconciliation owns later at-most-once execution. A connection loss during self-replacement is not failure evidence: reconnect with release.get using the same clientRequestId. The deployment receipt, not process exit alone, is authoritative for whether the external release effect committed.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<RuntimeReleaseAdmission>>(),
        annotations(
            title = "Apply structured Runtime release",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = true,
            open_world_hint = true
        )
    )]
    async fn release_apply(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<RuntimeReleaseApplyToolRequest>,
    ) -> ToolOutcome<RuntimeReleaseAdmission> {
        let runtime = self.state.runtime.clone();
        let release_config = self.state.release.clone();
        let execution = self.state.execution.with_principal(principal.principal);
        let principal = execution.principal.clone();
        let global_limit = execution.global_limit;
        self.run_core("release.apply", move || {
            let release_request = RuntimeReleaseRequest {
                schema_version: request.schema_version,
                client_request_id: request.client_request_id.clone(),
                principal: principal.clone(),
                workspace_id: request.workspace_id.clone(),
                commit: request.commit.clone(),
                candidate_manifest_digest: request.candidate_manifest_digest.clone(),
                expected_tool_count: request.expected_tool_count,
            };

            // Exact replay is intentionally resolved before current operator/world state.
            if let Some(replay) = runtime
                .find_runtime_release_for_apply(&release_request)
                .map_err(ToolError::from)?
            {
                return Ok(replay);
            }

            let release = release_config.ok_or_else(|| {
                ToolError::invalid(
                    "structured Runtime release is not configured on this node",
                    "release",
                )
            })?;
            let workspace = runtime
                .get_workspace(&RuntimeWorkspaceGetRequest {
                    schema_version: RUNTIME_SCHEMA_VERSION,
                    workspace_id: request.workspace_id.clone(),
                })
                .map_err(ToolError::from)?;
            let source_identity =
                runtime_release_source_identity(&release.source_repo).map_err(|error| {
                    ToolError::invalid(
                        format!("configured Runtime release source is invalid: {error}"),
                        "release.sourceRepo",
                    )
                })?;
            let workspace_source =
                std::fs::canonicalize(&workspace.source_repo).map_err(|error| {
                    ToolError::invalid(
                        format!("Workspace source repository is unavailable: {error}"),
                        "workspaceId",
                    )
                })?;
            if workspace_source != source_identity.git_root {
                return Err(ToolError::invalid(
                    "Workspace Git root does not match operator-owned Runtime release source",
                    "workspaceId",
                ));
            }
            let owner_commit = runtime_release_owner_commit(
                &source_identity.owner_root,
                &workspace.current_head_revision,
            )
            .map_err(|error| {
                ToolError::invalid(
                    format!("cannot resolve Runtime owner revision from Workspace: {error}"),
                    "commit",
                )
            })?;
            if owner_commit != request.commit {
                return Err(ToolError::invalid(
                    "requested commit does not match the Runtime owner revision at Workspace HEAD",
                    "commit",
                ));
            }
            let configured_source = source_identity.owner_root;
            if workspace.dirty {
                return Err(ToolError::invalid(
                    "Runtime release Workspace must be clean",
                    "workspaceId",
                ));
            }

            let candidate_dir = release.candidate_dir(&request.commit);
            let candidate_manifest = candidate_dir.join("ordivon-deployment-manifest.json");
            let candidate_deployer = release.candidate_deployer(&request.commit);
            let manifest_metadata =
                std::fs::symlink_metadata(&candidate_manifest).map_err(|error| {
                    ToolError::invalid(
                        format!("Runtime release candidate manifest is unavailable: {error}"),
                        "candidateManifestDigest",
                    )
                })?;
            if manifest_metadata.file_type().is_symlink() || !manifest_metadata.is_file() {
                return Err(ToolError::invalid(
                    "Runtime release candidate manifest must be a regular non-symlink file",
                    "candidateManifestDigest",
                ));
            }
            if manifest_metadata.len() > 4 * 1024 * 1024 {
                return Err(ToolError::invalid(
                    "Runtime release candidate manifest is too large",
                    "candidateManifestDigest",
                ));
            }
            let manifest_bytes = std::fs::read(&candidate_manifest).map_err(|error| {
                ToolError::invalid(
                    format!("cannot read Runtime release candidate manifest: {error}"),
                    "candidateManifestDigest",
                )
            })?;
            let manifest_digest =
                format!("sha256:{}", hex::encode(Sha256::digest(&manifest_bytes)));
            if manifest_digest != request.candidate_manifest_digest {
                return Err(ToolError::invalid(
                    "Runtime release candidate manifest digest does not match current bytes",
                    "candidateManifestDigest",
                ));
            }
            let deployer_metadata =
                std::fs::symlink_metadata(&candidate_deployer).map_err(|error| {
                    ToolError::invalid(
                        format!("Runtime release candidate deployer is unavailable: {error}"),
                        "commit",
                    )
                })?;
            if deployer_metadata.file_type().is_symlink() || !deployer_metadata.is_file() {
                return Err(ToolError::invalid(
                    "Runtime release candidate deployer must be a regular non-symlink file",
                    "commit",
                ));
            }

            let effect_id = ordivon_runtime_core::runtime_release_effect_id(&release_request);
            let request_digest =
                ordivon_runtime_core::runtime_release_request_identity_digest(&release_request)
                    .map_err(ToolError::from)?;
            let receipt_path = release.receipt_root.join(format!("effect-{effect_id}"));
            let args = vec![
                "apply".to_string(),
                "--source-repo".to_string(),
                configured_source.to_string_lossy().into_owned(),
                "--commit".to_string(),
                request.commit.clone(),
                "--confirm-commit".to_string(),
                request.commit.clone(),
                "--candidate-dir".to_string(),
                candidate_dir.to_string_lossy().into_owned(),
                "--candidate-manifest".to_string(),
                candidate_manifest.to_string_lossy().into_owned(),
                "--install-dir".to_string(),
                release.install_dir.to_string_lossy().into_owned(),
                "--database".to_string(),
                release.database.to_string_lossy().into_owned(),
                "--env-file".to_string(),
                release.env_file.to_string_lossy().into_owned(),
                "--receipt-root".to_string(),
                release.receipt_root.to_string_lossy().into_owned(),
                "--service".to_string(),
                release.service_name.clone(),
                "--expected-tool-count".to_string(),
                request.expected_tool_count.to_string(),
                "--require-ref".to_string(),
                release.required_ref.clone(),
                "--effect-id".to_string(),
                effect_id.clone(),
                "--effect-request-digest".to_string(),
                request_digest,
                "--candidate-manifest-digest".to_string(),
                request.candidate_manifest_digest.clone(),
                "--drain-seconds".to_string(),
                "30".to_string(),
            ];
            let mut args = args;
            if let Some(broker_service_name) = release.broker_service_name.as_ref() {
                args.extend(["--broker-service".to_string(), broker_service_name.clone()]);
            }
            let proposal = JobRunProposal {
                schema_version: RUNTIME_SCHEMA_VERSION,
                client_request_id: request.client_request_id.clone(),
                principal: principal.clone(),
                global_limit,
                execution: ExecutionProposal {
                    workspace_id: request.workspace_id.clone(),
                    executable: candidate_deployer.to_string_lossy().into_owned(),
                    args,
                    cwd_relative: ".".to_string(),
                    env: BTreeMap::new(),
                    timeout_ms: Some(release.timeout_ms),
                    stdout_limit_bytes: Some(262_144),
                    stderr_limit_bytes: Some(262_144),
                    steps: Vec::new(),
                    budget: ExecutionBudgetProposal::default(),
                    execution_profile: ExecutionProfile::TrustedLocal,
                    execution_target: release.execution_target(),
                    windows_authority: release.windows_authority(),
                    windows_context: None,
                    foreign_references: vec![ForeignReference {
                        namespace: "ordivon.runtime".to_string(),
                        reference_type: "runtime_release".to_string(),
                        id: effect_id,
                        generation: Some(request.commit.clone()),
                        digest: Some(request.candidate_manifest_digest.clone()),
                    }],
                    host_dependencies: Vec::new(),
                },
                wait_ms: 0,
                stdout_tail_bytes: 0,
                stderr_tail_bytes: 0,
            };
            runtime
                .admit_runtime_release_effect(&release_request, &proposal, &receipt_path)
                .map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "release.get",
        description = "Project one exact structured Runtime release effect by clientRequestId without reconciling, dispatching, retrying, or changing the external world. Joins durable Job/Attempt truth with the deterministic deployment receipt. Receipt truth is authoritative for deployed/not-committed/rolled-back release effects even when the generic execution channel was interrupted by Runtime self-replacement. Use this after any uncertain release.apply response; never infer release completion from transport loss or process status alone.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<RuntimeReleaseProjection>>(),
        annotations(
            title = "Get structured Runtime release",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn release_get(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<RuntimeReleaseGetToolRequest>,
    ) -> ToolOutcome<RuntimeReleaseProjection> {
        let runtime = self.state.runtime.clone();
        let principal = principal.principal;
        self.run_core("release.get", move || {
            runtime
                .get_runtime_release_effect(&RuntimeReleaseGetRequest {
                    schema_version: request.schema_version,
                    principal,
                    client_request_id: request.client_request_id,
                })
                .map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.open",
        description = "Resolve a local revision and create one detached Git Workspace. On PostgreSQL Linux Runtime, read the returned retentionNotice: four hours is a minimum idle threshold, not a lease; cleanup cadence is operator-configured, not necessarily hourly. Publish deliverables to Git/Artifact. The caller MUST choose and persist a stable workspaceId before sending the open request; omitting it is rejected to prevent duplicate Worktrees after lost responses. Repeating workspace.open is not a general idempotent replay: after an uncertain response, first use workspace.get on that original ID. If it reports an unfinished durable opening, the exact original workspace.open request with that ID can reconcile the pre-recorded Git operation; unrecorded or mismatched physical directories remain rejected. This tool does not fetch remote refs.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<CompactWorkspaceOpenResult>>(),
        annotations(
            title = "Open isolated workspace",
            read_only_hint = false,
            destructive_hint = false,
            idempotent_hint = false,
            open_world_hint = false
        )
    )]
    async fn workspace_open(
        &self,
        Parameters(request): Parameters<WorkspaceOpenRequest>,
    ) -> ToolOutcome<CompactWorkspaceOpenResult> {
        let runtime = self.state.runtime.clone();
        let request = request.bind();
        self.run_core("workspace.open", move || {
            runtime.open_workspace(&request).map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.close",
        description = "Close one Workspace. By default, reject tracked changes and untracked paths, including ignored files; force=true may remove dirty files. A source-clean workspace.get or workspace.list result does not establish close eligibility. expectedSourceStateDigest compare-and-closes only the exact committed source state and remains replayable through the closed tombstone. closureDisposition distinguishes removed, already_closed, already_absent, and recovered_missing; removed only says whether this call performed physical removal. Active or held Jobs and open Workspaces whose Git authority lives under paths this close would remove block closure without reconciliation or dispatch. A bounded 4-hour consumer continuation guard also rejects early close unless consumerReleased=true explicitly declares task completion; this declaration is caller-provided, not independently authenticated.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<WorkspaceCloseResult>>(),
        annotations(
            title = "Close workspace",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn workspace_close(
        &self,
        Parameters(request): Parameters<WorkspaceCloseRequest>,
    ) -> ToolOutcome<WorkspaceCloseResult> {
        let runtime = self.state.runtime.clone();
        self.run_core("workspace.close", move || {
            runtime.close_workspace(&request).map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.get",
        description = "Return one Workspace's canonical sourceRepo, opening/base sourceRevision, exact currentHeadRevision, detached-head mode, dirty state, complete sourceStateDigest, creation time, and active Job identities. dirty and sourceStateDigest exclude ignored output; dirty=false is source cleanliness, not proof of close eligibility. This is a projection-only read: it does not reconcile or dispatch Jobs. Use it after reconnecting or after an uncertain workspace.open instead of reconstructing Workspace identity or state from memory.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<RuntimeWorkspaceSummary>>(),
        annotations(
            title = "Get workspace state",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn workspace_get(
        &self,
        Parameters(request): Parameters<RuntimeWorkspaceGetRequest>,
    ) -> ToolOutcome<RuntimeWorkspaceSummary> {
        let runtime = self.state.runtime.clone();
        self.run_core("workspace.get", move || {
            runtime.get_workspace(&request).map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.list",
        description = "List newest healthy open Workspaces using stable cursor pagination, with canonical sourceRepo, opening/base sourceRevision, and exact currentHeadRevision. Exact sourceStateDigest is omitted by default and may be requested explicitly; workspace.get remains the precise source proof boundary. dirty excludes ignored output and does not establish close eligibility. This is a projection-only read and does not reconcile or dispatch Jobs. Inventory is derived from current physical Workspace candidates rather than historical closed tombstones; current inventory and page-local projection failures are isolated with a machine-readable stage, while authority-wide failures still fail closed.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<RuntimeWorkspaceListResult>>(),
        annotations(
            title = "List open workspaces",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn workspace_list(
        &self,
        Parameters(request): Parameters<RuntimeWorkspaceListRequest>,
    ) -> ToolOutcome<RuntimeWorkspaceListResult> {
        let runtime = self.state.runtime.clone();
        self.run_core("workspace.list", move || {
            runtime.list_workspaces(&request).map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.read",
        description = "Read bounded UTF-8 content from an isolated workspace in FULL or SLICE mode.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<WorkspaceReadResult>>(),
        annotations(
            title = "Read workspace content",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn workspace_read(
        &self,
        Parameters(request): Parameters<WorkspaceReadRequest>,
    ) -> ToolOutcome<WorkspaceReadResult> {
        let config = self.state.executor.clone();
        self.run_core("workspace.read", move || match request.mode {
            WorkspaceReadMode::Full => {
                if request.offset != 0 {
                    return Err(ToolError::invalid(
                        "offset must be zero in FULL mode",
                        "offset",
                    ));
                }
                let result = read_workspace_text_compact(
                    &config,
                    &ExecWorkspaceReadRequest {
                        schema_version: request.schema_version,
                        workspace_id: request.workspace_id,
                        relative_path: request.relative_path,
                        max_bytes: request.max_bytes,
                    },
                )
                .map_err(ToolError::from)?;
                Ok(WorkspaceReadResult {
                    content: result.content,
                    digest: result.digest,
                    file_byte_length: None,
                    eof: None,
                })
            }
            WorkspaceReadMode::Slice => {
                let result = read_workspace_slice_compact(
                    &config,
                    &WorkspaceReadSliceRequest {
                        schema_version: request.schema_version,
                        workspace_id: request.workspace_id,
                        relative_path: request.relative_path,
                        offset: request.offset,
                        max_bytes: request.max_bytes,
                    },
                )
                .map_err(ToolError::from)?;
                Ok(WorkspaceReadResult {
                    content: result.content,
                    digest: result.file_digest,
                    file_byte_length: Some(result.file_byte_length),
                    eof: Some(result.eof),
                })
            }
        })
        .await
    }

    #[tool(
        name = "workspace.file",
        description = "Project one exact digest-bound regular Workspace file as a bounded MCP embedded binary resource. Runtime reuses the Workspace descriptor-bound path authority, verifies the current bytes against expectedDigest, and returns the whole file only when it fits maxBytes. Optional mediaType is caller-declared projection metadata; when omitted Runtime uses application/octet-stream. It is never semantic format validation. This creates no Runtime Artifact, external upload, delivery receipt, or consumer-acceptance standing.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<WorkspaceFileProjectionMetadata>>(),
        annotations(
            title = "Read verified workspace file",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn workspace_file(
        &self,
        Parameters(request): Parameters<WorkspaceFileToolRequest>,
    ) -> Result<CallToolResult, McpError> {
        let (media_type, media_type_standing) = match request.media_type.as_deref() {
            Some(value)
                if !value.is_empty()
                    && value.len() <= 256
                    && value.bytes().all(|byte| byte.is_ascii_graphic()) =>
            {
                (value.to_string(), "CALLER_DECLARED_UNVERIFIED".to_string())
            }
            Some(_) => {
                return workspace_file_call_result(
                    ToolOutcome::Error(ToolError::invalid(
                        "mediaType must contain 1..=256 visible ASCII characters",
                        "mediaType",
                    )),
                    "application/octet-stream".to_string(),
                    "DEFAULT_BINARY".to_string(),
                );
            }
            None => (
                "application/octet-stream".to_string(),
                "DEFAULT_BINARY".to_string(),
            ),
        };
        let core_request = WorkspaceFileRequest {
            schema_version: request.schema_version,
            workspace_id: request.workspace_id,
            relative_path: request.relative_path,
            expected_digest: request.expected_digest,
            max_bytes: request.max_bytes,
        };
        let config = self.state.executor.clone();
        let outcome = self
            .run_core("workspace.file", move || {
                read_workspace_file(&config, &core_request).map_err(ToolError::from)
            })
            .await;
        workspace_file_call_result(outcome, media_type, media_type_standing)
    }

    #[tool(
        name = "workspace.content",
        description = "Project one exact digest-bound Workspace image as native MCP image content. Runtime verifies the current file bytes against expectedDigest and validates PNG/JPEG signatures before transport; a changed file fails closed instead of silently changing the Agent's perceptual input.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<WorkspaceContentMetadata>>(),
        annotations(
            title = "Read verified workspace media content",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn workspace_content(
        &self,
        Parameters(request): Parameters<WorkspaceContentRequest>,
    ) -> Result<CallToolResult, McpError> {
        let config = self.state.executor.clone();
        let outcome = self
            .run_core("workspace.content", move || {
                read_workspace_content(&config, &request).map_err(ToolError::from)
            })
            .await;
        workspace_content_call_result(outcome)
    }

    #[tool(
        name = "workspace.mutate",
        description = "Apply one atomic validated batch. mode must be exactly WRITE, APPEND, or REPLACE_EXACT; REPLACE_EXACT requires expectedText. expectedDigest is required when a target already exists and protects the complete file version. Active or held Jobs block mutation without being reconciled or dispatched by this call. This tool has no durable clientRequestId replay receipt: after an uncertain response, inspect current Workspace state before retrying. Use workspace.exec with a mature mutation tool when durable Job replay/recovery is required.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<WorkspaceMutateResult>>(),
        annotations(
            title = "Mutate workspace files",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = false,
            open_world_hint = false
        )
    )]
    async fn workspace_mutate(
        &self,
        Parameters(request): Parameters<WorkspaceMutateRequest>,
    ) -> ToolOutcome<WorkspaceMutateResult> {
        let runtime = self.state.runtime.clone();
        self.run_core("workspace.mutate", move || {
            runtime.mutate_workspace(&request).map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.changes",
        description = "Page one exact Workspace change projection without unbounded path arrays. Entries expose atomic modified, added, deleted, and untracked changes in stable path/kind order; rename/copy interpretation stays on workspace.diff rather than adding similarity analysis to this large-change-set primitive. limit bounds entry count, maxBytes bounds encoded entry payload (not Git discovery I/O/RSS), totalEntries/remainingEntries expose traversal size, and nextCursor={changeSetDigest,afterPath,afterKind} fails closed if the projected change set changes. Use this for large change sets; workspace.diff remains the richer legacy convenience surface.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<WorkspaceChangePageResult>>(),
        annotations(
            title = "Page workspace changes",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn workspace_changes(
        &self,
        Parameters(request): Parameters<WorkspaceChangesRequest>,
    ) -> ToolOutcome<WorkspaceChangePageResult> {
        let config = self.state.executor.clone();
        self.run_core("workspace.changes", move || {
            workspace_changes_page(
                &config,
                &ExecWorkspaceChangePageRequest {
                    schema_version: request.schema_version,
                    workspace_id: request.workspace_id,
                    limit: request.limit,
                    max_bytes: request.max_bytes,
                    cursor: request.cursor,
                },
            )
            .map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.diff",
        description = "Return Git diff text with bounded Git stdout capture plus the complete legacy structured changed, modified, added, deleted, renamed, and untracked path projection. maxBytes bounds diff text only; the structured path arrays remain complete and are not response-bounded. Prefer workspace.changes for large or paged change sets.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<CompactWorkspaceDiffResult>>(),
        annotations(
            title = "Inspect workspace diff",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn workspace_diff(
        &self,
        Parameters(request): Parameters<WorkspaceDiffRequest>,
    ) -> ToolOutcome<CompactWorkspaceDiffResult> {
        let config = self.state.executor.clone();
        self.run_core("workspace.diff", move || {
            workspace_diff_compact(
                &config,
                &ExecWorkspaceDiffRequest {
                    schema_version: request.schema_version,
                    workspace_id: request.workspace_id,
                    max_bytes: request.max_bytes,
                },
            )
            .map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.exec",
        description = "Run one effect-opaque command inside a workspace with the installed service user's trusted-local authority. execution.executable must be an absolute host path and execution.cwdRelative must be relative to the Workspace root. For trusted_local local_linux only, execution.hostDependencies may declare known absolute regular host prerequisite files with exact SHA-256 digests; Runtime binds them into operation identity, validates them at admission and before dispatch, then Runner establishes path/topology drift witnesses before its final digest checks and keeps those witnesses active through the Attempt. Runtime likewise witnesses the target executable path through each step while preserving normal pathname semantics. A witnessed Runtime-host-namespace write/replace/rename/delete fails closed instead of being reported as a successful committed realization. Host Dependency continuity evidence carries scope runtime_host_namespace_path_witness: trusted_local target code retains its authority and may intentionally establish another mount/root namespace view, so this witness is not target namespace isolation or proof that the target consumed the committed bytes. This is an explicit partial prerequisite/path-continuity contract, not automatic dependency discovery, immutability, or a complete environment snapshot. Duplicate clientRequestId admission is idempotent and exact replay resolves the existing Job before consulting current dependency bytes. Omitted waitMs performs only a brief 2-second observation after durable admission; long work returns the same Job for job.observe rather than holding the MCP request open. Results expose exact Attempt state, execution and delivery disposition, recovery requirement, and explicitly do not claim semantic completion or external-effect idempotency.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<JobObservation>>(),
        annotations(
            title = "Execute transactional workspace job",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = false,
            open_world_hint = true
        )
    )]
    async fn workspace_exec(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<WorkspaceExecRequest>,
    ) -> ToolOutcome<JobObservation> {
        let runtime = self.state.runtime.clone();
        let request = self
            .state
            .execution
            .with_principal(principal.principal)
            .bind(request);
        self.run_core("workspace.exec", move || {
            runtime.run_job_proposal(&request).map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.execBound",
        description = "Admit one execution with exact immutable inputs from operator-configured named authorities. local_linux uses contained_local and a read-only /run/ordivon/inputs bind. windows_native uses trusted_local with the limited Windows token only and a provider-owned native read-only input presentation; elevated Windows input-bound execution is rejected. Each input names only an authority, relative object, expected SHA-256 digest, and presentation-relative path. Runtime resolves and copies bytes only on new admission, freezes effective input commitments into the Job, and exact replay returns the historical Job before consulting current authority state. Omitted waitMs performs only a brief 2-second observation after durable admission; long work returns the same Job for job.observe. This is physical execution evidence only and does not imply domain semantic completion or target-byte isolation from separate elevated host authority.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<JobObservation>>(),
        annotations(
            title = "Execute with immutable inputs",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = false,
            open_world_hint = false
        )
    )]
    async fn workspace_exec_bound(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<WorkspaceExecBoundRequest>,
    ) -> ToolOutcome<JobObservation> {
        let runtime = self.state.runtime.clone();
        let (proposal, inputs) = self
            .state
            .execution
            .with_principal(principal.principal)
            .bind_bound(request);
        self.run_core("workspace.execBound", move || {
            runtime
                .run_job_proposal_with_inputs(&proposal, &inputs)
                .map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.execBoundTrusted",
        description = "Admit one trusted-local Linux execution with exact immutable inputs from operator-configured named authorities. This is an explicit higher-authority sibling of workspace.execBound: it preserves exact digest-bound Job-owned input materialization and read-only /run/ordivon/inputs presentation, but intentionally retains trusted_local ambient host and network authority. It supports local_linux only, does not infer provider/domain permission from input presence, and does not make external effects idempotent or reconcilable. Exact replay returns the historical Job before consulting current authority state.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<JobObservation>>(),
        annotations(
            title = "Execute trusted-local with immutable inputs",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = false,
            open_world_hint = true
        )
    )]
    async fn workspace_exec_bound_trusted(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<WorkspaceExecBoundRequest>,
    ) -> ToolOutcome<JobObservation> {
        let runtime = self.state.runtime.clone();
        let execution = self.state.execution.with_principal(principal.principal);
        let (proposal, inputs) = match execution.bind_bound_trusted(request) {
            Ok(bound) => bound,
            Err(error) => return ToolOutcome::Error(error),
        };
        self.run_core("workspace.execBoundTrusted", move || {
            runtime
                .run_job_proposal_with_inputs(&proposal, &inputs)
                .map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.execCredentialBoundTrusted",
        description = "Admit one trusted-local Linux execution with operator-owned credentials selected by opaque authority/credential-name references. The authenticated principal must be explicitly allowlisted by the selected CredentialAuthority. Callers never provide or receive credential digests or host paths. On new admission Runtime snapshots only the authorized systemd-encrypted credential blob, freezes that ciphertext version into the Job, and lets systemd decrypt it for the target through LoadCredentialEncrypted/CREDENTIALS_DIRECTORY. Exact replay returns the historical Job before consulting current credential state. This tool does not imply provider/domain permission, does not admit Windows execution, and does not make external effects idempotent.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<JobObservation>>(),
        annotations(
            title = "Execute trusted-local with credentials",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = false,
            open_world_hint = true
        )
    )]
    async fn workspace_exec_credential_bound_trusted(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<WorkspaceExecCredentialBoundRequest>,
    ) -> ToolOutcome<JobObservation> {
        let runtime = self.state.runtime.clone();
        let execution = self.state.execution.with_principal(principal.principal);
        let (proposal, credentials) = match execution.bind_credential_bound_trusted(request) {
            Ok(bound) => bound,
            Err(error) => return ToolOutcome::Error(error),
        };
        self.run_core("workspace.execCredentialBoundTrusted", move || {
            runtime
                .run_job_proposal_with_credentials(&proposal, &credentials)
                .map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "workspace.execPlan",
        description = "Run an ordered structured execution plan inside one Workspace. Steps use absolute executables and explicit args, run sequentially, stop on the first failure by default, and continue after an ordinary process failure only when that step explicitly sets continueOnError. A continued failure remains in the Job result and the Job fails if the plan otherwise finishes; cancellation and step or Job timeouts stop later steps even when continueOnError is true. For trusted_local local_linux only, execution.hostDependencies may bind known absolute regular host prerequisite files by exact SHA-256 across the whole Job. Runtime validates them at admission and before dispatch; Runner then establishes path/topology drift witnesses before final digest validation and keeps them active across the complete plan, while each target executable path is independently witnessed through its step. Runtime fails closed on witnessed runtime drift without pretending that the files are immutable or that it inferred a complete environment closure. Exact replay resolves the committed Job before current dependency checks. Omitted waitMs performs only a brief 2-second observation after durable admission; long work returns the same Job for job.observe. The Job exposes step progress plus exact Attempt state, execution and delivery disposition, and recovery requirement without asking the caller to infer them from output.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<JobObservation>>(),
        annotations(
            title = "Execute ordered workspace plan (fail-fast by default)",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = false,
            open_world_hint = true
        )
    )]
    async fn workspace_exec_plan(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<WorkspaceExecPlanRequest>,
    ) -> ToolOutcome<JobObservation> {
        let runtime = self.state.runtime.clone();
        let execution = self.state.execution.with_principal(principal.principal);
        let request = match execution.bind_plan(request) {
            Ok(request) => request,
            Err(error) => return ToolOutcome::Error(error),
        };
        self.run_core("workspace.execPlan", move || {
            runtime.run_job_proposal(&request).map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "job.get",
        description = "Read one exact durable Job as a projection-only Runtime inspection. This never reconciles, dispatches, cancels, or otherwise advances the Job. The Job projection includes the exact sourceRevision and admission-frozen workspaceSourceDigest from its committed execution plan, so later Workspace movement cannot be mistaken for the source state this Job actually bound. It also returns bounded Attempt history, mechanical convergence, Artifact/episode summaries, and a bounded event timeline with event detail omitted; use artifact.read for bounded retained UTF-8 ranges, artifact.content for complete bounded registered Artifact bytes, and job.observe only when targeted reconciliation or waiting is intended.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<RuntimeJobInspection>>(),
        annotations(
            title = "Get transactional job",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn job_get(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<JobGetRequest>,
    ) -> ToolOutcome<RuntimeJobInspection> {
        if request.schema_version != 1 {
            return ToolOutcome::Error(ToolError::invalid(
                "schemaVersion must be 1",
                "schemaVersion",
            ));
        }
        let runtime = self.state.runtime.clone();
        let scoped = principal.scopes_job_lifecycle();
        let principal_id = principal.principal.clone();
        self.run_core("job.get", move || {
            if scoped {
                runtime.authorize_job_principal(&request.job_id, &principal_id)?;
            }
            runtime
                .inspect_job(&request.job_id, request.event_limit)
                .map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "job.observe",
        description = "Observe or briefly await one exact Job and reconcile that Job before projection. If the durable Job is still accepted with desiredState=run, this call may dispatch that already-committed execution intent; it never creates a new Job. Exact Attempt state, terminal execution disposition, delivery certainty, recovery requirement, result availability, and semanticCompletionEvaluated=false are projected explicitly. Omit offsets for tail mode, or pass stdoutOffset/stderrOffset with at least 4 tail bytes to read only new retained UTF-8 text and continue from returned next offsets.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<JobObservation>>(),
        annotations(
            title = "Observe transactional job",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = true,
            open_world_hint = true
        )
    )]
    async fn job_observe(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<JobObserveRequest>,
    ) -> ToolOutcome<JobObservation> {
        let runtime = self.state.runtime.clone();
        let scoped = principal.scopes_job_lifecycle();
        let principal_id = principal.principal.clone();
        self.run_core("job.observe", move || {
            if scoped {
                runtime.authorize_job_principal(&request.job_id, &principal_id)?;
            }
            runtime.observe_job(&request).map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "job.cancel",
        description = "Persist cancellation intent, stop the cgroup-owned process tree, and reconcile the Job.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<JobObservation>>(),
        annotations(
            title = "Cancel transactional job",
            read_only_hint = false,
            destructive_hint = true,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn job_cancel(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<JobCancelRequest>,
    ) -> ToolOutcome<JobObservation> {
        let runtime = self.state.runtime.clone();
        let scoped = principal.scopes_job_lifecycle();
        let principal_id = principal.principal.clone();
        self.run_core("job.cancel", move || {
            if scoped {
                runtime.authorize_job_principal(&request.job_id, &principal_id)?;
            }
            runtime.cancel_job(&request).map_err(ToolError::from)
        })
        .await
    }

    #[tool(
        name = "job.list",
        description = "List newest Jobs first from the current durable Registry projection with request identity, Workspace, command summary, exact Attempt state, execution and delivery disposition, recovery requirement, timestamps, duration, and Artifact count using a stable cursor. Optionally filter by exact workspaceId, clientRequestId, or their intersection so a reconnecting caller can recover historical Jobs without scanning the global ledger. This call does not reconcile or dispatch Jobs; use job.observe for targeted reconciliation. Runtime never claims Task/domain semantic completion.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<RuntimeJobListResult>>(),
        annotations(
            title = "List transactional jobs",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn job_list(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<RuntimeJobListRequest>,
    ) -> ToolOutcome<RuntimeJobListResult> {
        let runtime = self.state.runtime.clone();
        let scoped = principal.scopes_job_lifecycle();
        let principal_id = principal.principal.clone();
        self.run_core("job.list", move || {
            if scoped {
                runtime
                    .list_jobs_for_principal(&request, &principal_id)
                    .map_err(ToolError::from)
            } else {
                runtime.list_jobs(&request).map_err(ToolError::from)
            }
        })
        .await
    }

    #[tool(
        name = "artifact.content",
        description = "Project one complete verified Runtime Job Artifact as a bounded MCP embedded binary resource by exact jobId and artifactId. Runtime revalidates the registered Artifact path, digest and byte length before projection and fails closed if the whole retained object exceeds maxBytes. Registered mediaType is preserved as metadata and used only as an unverified projection hint when syntactically usable. This is Artifact-byte observation, not domain semantic completion, external delivery, or consumer acceptance.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<ArtifactContentProjectionMetadata>>(),
        annotations(
            title = "Read verified job artifact content",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn artifact_content(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<ArtifactContentRequest>,
    ) -> Result<CallToolResult, McpError> {
        let runtime = self.state.runtime.clone();
        let scoped = principal.scopes_job_lifecycle();
        let principal_id = principal.principal.clone();
        let outcome = self
            .run_core("artifact.content", move || {
                if scoped {
                    runtime.authorize_job_principal(&request.job_id, &principal_id)?;
                }
                runtime
                    .read_artifact_content(&request)
                    .map_err(ToolError::from)
            })
            .await;
        artifact_content_call_result(outcome)
    }

    #[tool(
        name = "artifact.read",
        description = "Read a bounded verified UTF-8 range from one Job Artifact by Job and Artifact identity. This compatibility surface is continuation-aware text projection; use artifact.content when the complete retained Artifact must be projected as binary bytes. Invalid UTF-8 in an otherwise digest-verified Artifact is ARTIFACT_NOT_UTF8 (non-retryable), not a Registry outage. For an authorized Job, absence of the requested registered Artifact is ARTIFACT_NOT_FOUND in both text and content reads.",
        output_schema = rmcp::handler::server::tool::schema_for_output::<ToolOutcome<ArtifactReadResult>>(),
        annotations(
            title = "Read transactional job artifact",
            read_only_hint = true,
            destructive_hint = false,
            idempotent_hint = true,
            open_world_hint = false
        )
    )]
    async fn artifact_read(
        &self,
        principal: EffectivePrincipal,
        Parameters(request): Parameters<ArtifactReadRequest>,
    ) -> ToolOutcome<ArtifactReadResult> {
        let runtime = self.state.runtime.clone();
        let scoped = principal.scopes_job_lifecycle();
        let principal_id = principal.principal.clone();
        self.run_core("artifact.read", move || {
            if scoped {
                runtime.authorize_job_principal(&request.job_id, &principal_id)?;
            }
            runtime.read_artifact(&request).map_err(ToolError::from)
        })
        .await
    }
}
