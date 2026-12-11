#[derive(Clone)]
pub struct ServerConfig {
    pub runtime: RuntimeConfig,
    pub input_authorities: Vec<InputAuthority>,
    pub credential_authorities: Vec<CredentialAuthority>,
    pub workspace_headroom: Vec<WorkspaceHeadroomConfig>,
    pub execution: ExecutionContext,
    pub release: Option<RuntimeReleaseExecutionConfig>,
    pub credential_materialization: Option<CredentialMaterializationExecutionConfig>,
    pub trace_path: Option<PathBuf>,
}

#[derive(Clone)]
pub struct RuntimeServer {
    state: Arc<ServerState>,
    #[allow(dead_code)]
    tool_router: ToolRouter<Self>,
}

struct ServerState {
    runtime: Runtime,
    executor: UniversalExecutorConfig,
    execution: ExecutionContext,
    release: Option<RuntimeReleaseExecutionConfig>,
    credential_materialization: Option<CredentialMaterializationExecutionConfig>,
    credential_materialization_broker: Option<WindowsPrivilegedBrokerConfig>,
    trace_path: Option<PathBuf>,
}

impl RuntimeServer {
    pub fn new(config: ServerConfig) -> Result<Self, ToolError> {
        let default_runtime_ms = config.runtime.executor.max_runtime_ms;
        Self::new_with_default_runtime_ms(config, default_runtime_ms)
    }

    pub fn new_with_default_runtime_ms(
        config: ServerConfig,
        default_runtime_ms: u64,
    ) -> Result<Self, ToolError> {
        let executor = config.runtime.executor.clone();
        executor.ensure_store().map_err(ToolError::from)?;
        let credential_materialization_broker = config
            .runtime
            .windows
            .as_ref()
            .and_then(|windows| windows.privileged_broker.clone());
        if let Some(materialization) = config.credential_materialization.as_ref() {
            if credential_materialization_broker.is_none() {
                return Err(ToolError::invalid(
                    "credential materialization requires the native Windows privileged broker",
                    "credentialMaterialization",
                ));
            }
            if materialization.bindings.is_empty() {
                return Err(ToolError::invalid(
                    "credential materialization requires at least one binding",
                    "credentialMaterialization.bindings",
                ));
            }
            for (binding, principals) in &materialization.bindings {
                let valid_binding = !binding.is_empty()
                    && binding.len() <= 128
                    && binding.bytes().all(|byte| {
                        byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-')
                    });
                if !valid_binding || principals.is_empty() {
                    return Err(ToolError::invalid(
                        "credential materialization bindings require a safe name and non-empty principal allowlist",
                        "credentialMaterialization.bindings",
                    ));
                }
                if principals.iter().any(|principal| {
                    principal.trim().is_empty()
                        || principal.len() > 256
                        || principal.chars().any(char::is_whitespace)
                }) {
                    return Err(ToolError::invalid(
                        "credential materialization principal allowlist contains an invalid principal",
                        "credentialMaterialization.bindings",
                    ));
                }
            }
        }
        let runtime = Runtime::new_with_authorities_default_runtime_and_workspace_headrooms(
            config.runtime, config.input_authorities, config.credential_authorities,
            default_runtime_ms, config.workspace_headroom,
        )
        .map_err(ToolError::from)?;
        if let Some(release) = config.release.as_ref() {
            for (path, field) in [
                (&release.source_repo, "release.sourceRepo"),
                (&release.install_dir, "release.installDir"),
                (&release.database, "release.database"),
                (&release.env_file, "release.envFile"),
                (&release.receipt_root, "release.receiptRoot"),
            ] {
                if !path.is_absolute() {
                    return Err(ToolError::invalid(
                        "Runtime Release paths must be absolute",
                        field,
                    ));
                }
            }
            if release.timeout_ms == 0 || release.timeout_ms > executor.max_runtime_ms {
                return Err(ToolError::invalid(
                    "Runtime Release timeout must fit inside Runtime maxRuntimeMs",
                    "release.timeoutMs",
                ));
            }
        }
        let state = Arc::new(ServerState {
            runtime,
            executor,
            execution: config.execution,
            release: config.release,
            credential_materialization: config.credential_materialization,
            credential_materialization_broker,
            trace_path: config.trace_path,
        });
        Ok(Self {
            state,
            tool_router: Self::tool_router(),
        })
    }

    pub fn runtime_handle(&self) -> Runtime {
        self.state.runtime.clone()
    }

    fn credential_materialization_binding_names(&self) -> Vec<String> {
        self.state
            .credential_materialization
            .as_ref()
            .map(|config| config.bindings.keys().cloned().collect())
            .unwrap_or_default()
    }

    fn perform_credential_materialization(
        &self,
        principal: &str,
        request: CredentialMaterializationToolRequest,
    ) -> Result<CredentialMaterializationToolResult, ToolError> {
        if request.schema_version != RUNTIME_SCHEMA_VERSION {
            return Err(ToolError::invalid("schemaVersion must be 1", "schemaVersion"));
        }
        let materialization = self
            .state
            .credential_materialization
            .as_ref()
            .ok_or_else(|| {
                ToolError::invalid(
                    "credential materialization is not configured on this Runtime",
                    "binding",
                )
            })?;
        let allowed_principals = materialization.bindings.get(&request.binding).ok_or_else(|| {
            ToolError::invalid("credential materialization binding is not configured", "binding")
        })?;
        if !allowed_principals.iter().any(|allowed| allowed == principal) {
            return Err(ToolError::invalid(
                "authenticated principal is not allowed to materialize this credential binding",
                "binding",
            ));
        }
        let broker = self
            .state
            .credential_materialization_broker
            .as_ref()
            .ok_or_else(|| {
                ToolError::invalid(
                    "credential materialization broker is unavailable",
                    "binding",
                )
            })?;
        let correlation = format!(
            "cred:{}",
            hex::encode(Sha256::digest(request.client_request_id.as_bytes()))
        );
        let observed = materialize_windows_credential_binding(
            broker,
            &correlation,
            &request.binding,
        )
        .map_err(ToolError::from)?;
        Ok(CredentialMaterializationToolResult {
            schema_version: RUNTIME_SCHEMA_VERSION,
            kind: "ordivon.runtime-credential-materialization".to_string(),
            binding: observed.binding,
            disposition: observed.disposition,
            endpoint_count: observed.endpoint_count,
            bytes: observed.bytes,
            secret_values_returned: false,
            secret_digests_returned: false,
            non_claims: vec![
                "materialization does not prove the consumer reloaded the credential".to_string(),
                "materialization does not prove provider authentication succeeded".to_string(),
            ],
        })
    }

    pub(crate) fn catalog_tools(&self) -> Vec<Tool> {
        self.tool_router.list_all()
    }

    pub(crate) fn list_tools_projection(&self) -> ListToolsResult {
        ListToolsResult::with_all_items(self.catalog_tools())
            .with_ttl_ms(0)
            .with_cache_scope(CacheScope::Private)
    }

    pub fn compiled_tool_catalog_identity() -> (u32, String) {
        let mut tools = Self::tool_router().list_all();
        tools.sort_by(|left, right| left.name.cmp(&right.name));
        let count = u32::try_from(tools.len()).expect("Runtime Tool catalog fits in u32");
        let bytes = serde_json::to_vec(&tools)
            .expect("Tool catalog serialization is infallible for generated schemas");
        (count, format!("sha256:{}", hex::encode(Sha256::digest(bytes))))
    }

    pub fn tool_catalog_digest(&self) -> String {
        let mut tools = self.catalog_tools();
        tools.sort_by(|left, right| left.name.cmp(&right.name));
        let bytes = serde_json::to_vec(&tools)
            .expect("Tool catalog serialization is infallible for generated schemas");
        format!("sha256:{}", hex::encode(Sha256::digest(bytes)))
    }

    pub(crate) fn discovery_result(&self) -> DiscoverResult {
        let mut result = DiscoverResult::from_server_info(
            self.supported_protocol_versions().into_owned(),
            self.get_info(),
        );
        result.meta.get_or_insert_default().0.insert(
            "com.ordivon/runtime/toolCatalogDigest".to_string(),
            serde_json::Value::String(self.tool_catalog_digest()),
        );
        result
    }
}
