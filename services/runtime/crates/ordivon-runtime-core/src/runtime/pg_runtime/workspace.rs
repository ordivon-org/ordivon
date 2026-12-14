//! PostgreSQL Runtime Workspace identity, mutation and inventory.
//! Consumer-safe retirement is isolated in workspace/retirement.rs.
use super::*;
#[cfg(target_os = "linux")]
mod incremental_retirement;
mod retirement;

// The advisory lock serializes Job admission, terminal/lease updates and
// Workspace effects. A PostgreSQL SERIALIZABLE snapshot is frozen when the
// lock-acquisition SELECT starts, i.e. *before* the transaction actually
// acquires a contended lock. Such a snapshot can miss newly committed leases,
// even after the holder releases the lock and this transaction later commits.
// READ COMMITTED takes the Workspace guard queries' snapshots after the lock
// is acquired, matching the existing PG scheduler's lock+isolation protocol.
// The global lock is deliberately retained across Git/FS physical effects:
// moving them outside this fence requires an independently recoverable intent.
const WORKSPACE_EFFECT_ISOLATION: postgres::IsolationLevel =
    postgres::IsolationLevel::ReadCommitted;

// Reuse the existing legacy Runtime bounded-Git-probe pattern (452e0c):
// the PG-only page already batches SQL and still needs current Git truth.
const WORKSPACE_LIST_LIVE_GIT_PARALLELISM: usize = 4;

// One conservative PG protection predicate for get/list/mutate/close.
// A Job is absent from the protection set only when its resolution agrees
// with a latest Attempt, it has no current pointer, every persisted Attempt
// has a known settled state + terminal witnesses + released reservation,
// and every recorded allocation has a release witness. An absent allocation
// is permitted by the historical schema; a missing reservation is not.
// These IDs are protection roots (including ambiguous durable state), NOT
// a claim that each Job is physically running. Age is a separate retirement
// prerequisite; a caller release never waives unsettled roots.
// Use one set-shaped query scoped to the requested Workspace page; values
// remain PostgreSQL bind arguments, and off-page history is not a root.
const WORKSPACE_ACTIVE_OR_HELD: &str = "(
    j.resolution IS NULL OR j.current_attempt_id IS NOT NULL OR j.job_id IN (
        SELECT a.job_id FROM attempts a JOIN scoped_jobs own ON own.job_id=a.job_id
        LEFT JOIN concurrency_reservations r ON r.attempt_id=a.attempt_id
        WHERE a.state NOT IN ('succeeded','failed','timed_out','cancelled','lost')
           OR a.finished_at_ms IS NULL OR a.finished_at_ms < 0
           OR a.result_digest IS NULL OR a.result_digest = ''
           OR r.state IS DISTINCT FROM 'released'
           OR r.released_at_ms IS NULL OR r.released_at_ms < 0
        UNION ALL
        SELECT a.job_id FROM attempts a JOIN scoped_jobs own ON own.job_id=a.job_id JOIN job_allocations al
            ON al.attempt_id=a.attempt_id
        WHERE al.state IS DISTINCT FROM 'released'
           OR al.released_at_ms IS NULL OR al.released_at_ms < 0
        UNION ALL
        SELECT owned.job_id FROM scoped_jobs owned LEFT JOIN (
            SELECT DISTINCT ON (a.job_id) a.job_id,a.state FROM attempts a JOIN scoped_jobs own ON own.job_id=a.job_id
            ORDER BY a.job_id,a.attempt_number DESC
        ) latest ON latest.job_id=owned.job_id
        WHERE owned.resolution IS DISTINCT FROM latest.state
    )
)";

fn workspace_consumer_sql(select: &str, scope: &str, order_by: &str) -> String {
    format!("WITH scoped_jobs AS MATERIALIZED (
        SELECT j.job_id,j.workspace_id,j.resolution,j.current_attempt_id,j.created_at_ms,j.execution_plan_json
        FROM jobs j WHERE {scope}
    ) SELECT {select} FROM scoped_jobs j WHERE {WORKSPACE_ACTIVE_OR_HELD}{order_by}")
}

// Shared by the exact observation and the authoritative in-transaction check.
// The advisory read does not obtain or transfer a Claim.
const HELD_WORKSPACE_CLAIM: &str = "SELECT EXISTS (
    SELECT 1 FROM workspace_consumer_claims
    WHERE workspace_id=$1 AND store_root=$2 AND state='held'
)";

#[derive(serde::Serialize, schemars::JsonSchema)]
#[serde(rename_all = "camelCase")]
struct WorkspaceIdentity {
    workspace_id: String,
    source_repo: String,
    source_revision: String,
    current_head_revision: String,
    created_at_ms: u128,
    head_mode: String,
    dirty: bool,
    active_job_ids: Vec<String>,
}

#[derive(serde::Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
enum CloseBlocker {
    ProtectedJob,
    HeldClaim,
    TrackedPaths,
    UntrackedPaths,
    IgnoredPaths,
}

#[derive(serde::Serialize, schemars::JsonSchema)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum CloseObservation {
    RecheckAtClose,
    Blocked {
        #[schemars(length(min = 1), extend("uniqueItems" = true))]
        blockers: Vec<CloseBlocker>,
        #[serde(rename = "pathsTruncated")]
        paths_truncated: bool,
    },
}

#[derive(serde::Serialize, schemars::JsonSchema)]
#[serde(rename_all = "snake_case")]
enum DeferredCloseCheck {
    DependentWorkspaces,
    RetirementPolicy,
    SourcePreservation,
    #[cfg(target_os = "linux")]
    SystemdConsumers,
}

const DEFERRED_CLOSE_CHECKS: &[DeferredCloseCheck] = &[
    DeferredCloseCheck::DependentWorkspaces,
    DeferredCloseCheck::RetirementPolicy,
    DeferredCloseCheck::SourcePreservation,
    #[cfg(target_os = "linux")]
    DeferredCloseCheck::SystemdConsumers,
];

// Constrain facts derived from the same sample. The separate Git head/dirty
// probe may race that sample. Distinct byte paths may render as equal strings.
fn blocked_evidence_schema() -> serde_json::Value {
    use serde_json::json;
    use CloseBlocker::*;
    let matches = |field: &str, reasons: &[CloseBlocker]| {
        let present = json!({"properties":{"closeObservation":{"properties":{
            "blockers":{"contains":{"enum":reasons}}
        }}}});
        json!({
            "if":{"properties":{(field):{"minItems":1}}},
            "then":present,
            "else":{"not":present}
        })
    };
    json!({"allOf":[
        matches("activeJobIds", &[ProtectedJob]),
        matches("closeBlockedPaths", &[TrackedPaths, UntrackedPaths, IgnoredPaths]),
        {
            "if":{"properties":{"closeObservation":{"properties":{"pathsTruncated":{"const":true}}}}},
            "then":{"properties":{"closeBlockedPaths":{"minItems":universal::MAX_DIRTY_PATHS}}}
        }
    ]})
}

/// Exact read only. Job and claim protection share one PG snapshot. Git
/// samples, dependencies, continuation and preservation require live checks.
#[derive(serde::Serialize, schemars::JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
#[schemars(extend(
    "if" = serde_json::json!({"properties": {
        "closeObservation": {"properties": {"kind": {"const": "recheck_at_close"}}}
    }}),
    "then" = serde_json::json!({"properties": {
        "activeJobIds": {"maxItems": 0},
        "closeBlockedPaths": {"maxItems": 0}
    }}),
    "else" = blocked_evidence_schema()
))]
pub struct PgWorkspaceGetResult {
    #[serde(flatten)]
    workspace: WorkspaceIdentity,
    source_state_digest: String,
    #[schemars(extend("maxItems" = universal::MAX_DIRTY_PATHS))]
    close_blocked_paths: Vec<String>,
    close_observation: CloseObservation,
    #[schemars(extend("minItems" = DEFERRED_CLOSE_CHECKS.len(), "uniqueItems" = true))]
    deferred_close_checks: &'static [DeferredCloseCheck],
    #[serde(skip)]
    #[schemars(skip)]
    activity_fence: Option<universal::WorkspaceAge24Fence>,
}

impl WorkspaceIdentity {
    fn from_record(
        record: universal::WorkspaceRecord,
        (head, head_mode, dirty): (String, universal::WorkspaceHeadMode, bool),
        active_job_ids: Vec<String>,
    ) -> Self {
        WorkspaceIdentity {
            workspace_id: record.workspace_id,
            source_repo: record.source_repo,
            source_revision: record.source_revision,
            current_head_revision: head,
            created_at_ms: record.created_unix_ms,
            head_mode: head_mode.as_str().to_owned(),
            dirty,
            active_job_ids,
        }
    }
}

#[derive(Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize, schemars::JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PgCloseBinding {
    #[schemars(length(min = universal::WORKSPACE_ID_MIN_LENGTH, max = universal::WORKSPACE_ID_MAX_LENGTH), regex(pattern = universal::WORKSPACE_ID_PATTERN))]
    pub workspace_id: String,
    #[serde(deserialize_with = "decode_close_activity")]
    pub age24_fence: universal::WorkspaceAge24Fence,
    #[schemars(length(min = 71, max = 71), regex(pattern = "^sha256:[0-9a-f]{64}$"))]
    pub source_state_digest: String,
}

// Tagged/flattened Serde inputs buffer values; their content deserializer
// does not support u128. Reuse the native JSON deserializer for this field.
fn decode_close_activity<'de, D: serde::Deserializer<'de>>(
    d: D,
) -> Result<universal::WorkspaceAge24Fence, D::Error> {
    let value = <serde_json::Value as serde::Deserialize>::deserialize(d)?;
    serde_json::from_value(value).map_err(serde::de::Error::custom)
}

impl PgWorkspaceGetResult {
    pub fn close_binding(&self) -> Option<PgCloseBinding> {
        if self.workspace.dirty
            || !matches!(self.close_observation, CloseObservation::RecheckAtClose)
        {
            return None;
        }
        Some(PgCloseBinding {
            workspace_id: self.workspace.workspace_id.clone(),
            age24_fence: self.activity_fence.clone()?,
            source_state_digest: self.source_state_digest.clone(),
        })
    }
}

impl PgRuntime {
    /// Local read-only registry pressure observation. Count the same protected
    /// Jobs as Workspace get/list/close, across every principal in one PG cut.
    /// This is not a physical settlement certificate or maintenance permission.
    pub fn observe_registry_pressure(
        dsn: &str,
        schema: &str,
        expected_source: &str,
    ) -> RuntimeResult<serde_json::Value> {
        let mut db = PgAdmissionStore::connect(dsn, schema).map_err(pg)?;
        let mut tx = db
            .client
            .build_transaction()
            .isolation_level(postgres::IsolationLevel::RepeatableRead)
            .read_only(true)
            .start()
            .map_err(io)?;
        tx.batch_execute("SET LOCAL statement_timeout = '5000ms'")
            .map_err(io)?;
        let writer = tx.query_opt(
            "SELECT state,source_sha256,promotion_allowed FROM _stage_control WHERE id='source'",
            &[],
        ).map_err(io)?;
        if !writer.is_some_and(|row| {
            row.get::<_, String>(0) == "QUALIFIED_WRITER"
                && row.get::<_, String>(1) == expected_source
                && row.get::<_, bool>(2)
        }) {
            return Err(error("PG pressure writer not qualified"));
        }
        crate::pg_admission::require_pg_writer_epoch(&mut tx, expected_source, false)
            .map_err(pg)?;
        let epoch: String = tx
            .query_one(
                "SELECT source_sha256 FROM _stage_control WHERE id='epoch'",
                &[],
            )
            .map_err(io)?
            .get(0);
        let counts = tx.query_one(
            "SELECT
                (SELECT COUNT(*) FROM jobs),
                (SELECT COUNT(*) FROM jobs WHERE resolution IS NULL OR current_attempt_id IS NOT NULL),
                (SELECT COUNT(*) FROM workspace_consumer_claims WHERE state='held'),
                (SELECT COUNT(*) FROM concurrency_reservations WHERE state='active'),
                (SELECT COUNT(*) FROM concurrency_reservations WHERE state='held_orphaned'),
                (SELECT COUNT(*) FROM attempts WHERE finished_at_ms IS NULL
                    AND state IN ('starting','stopping','recovering'))",
            &[],
        ).map_err(io)?;
        let protected: i64 = tx
            .query_one(&workspace_consumer_sql("count(*)", "TRUE", ""), &[])
            .map_err(io)?
            .get(0);
        tx.commit().map_err(io)?;
        Ok(json!({
            "backend": "postgresql",
            "writerEpoch": epoch,
            "jobsTotal": counts.get::<_, i64>(0),
            "unresolvedJobs": counts.get::<_, i64>(1),
            "heldWorkspaceClaims": counts.get::<_, i64>(2),
            "activeReservations": counts.get::<_, i64>(3),
            "heldReservations": counts.get::<_, i64>(4),
            "unfinishedTransitionAttempts": counts.get::<_, i64>(5),
            "protectedJobs": protected,
        }))
    }

    /// Common qualified, lock-ordered transaction for every Workspace write.
    /// Do not take a SERIALIZABLE/REPEATABLE READ snapshot while *waiting* on
    /// the global advisory lock: it can predate a completed Job admission.
    pub(super) fn begin_workspace_effect_tx<'a>(
        &self,
        db: &'a mut PgAdmissionStore,
    ) -> RuntimeResult<postgres::Transaction<'a>> {
        let mut tx = db
            .client
            .build_transaction()
            .isolation_level(WORKSPACE_EFFECT_ISOLATION)
            .start()
            .map_err(io)?;
        tx.query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])
            .map_err(io)?;
        self.require_qualified_writer_tx(&mut tx)?;
        Ok(tx)
    }
    /// Mutations reuse the upstream atomic file batch, fenced against PG Job admission.
    /// No SQLite authority, historical Job import, or dual writer is involved.
    pub fn mutate_workspace(
        &self,
        request: &WorkspaceMutateRequest,
    ) -> RuntimeResult<WorkspaceMutateResult> {
        let mut db = self.store()?;
        let mut tx = self.begin_workspace_effect_tx(&mut db)?;
        request
            .validate_shape()
            .map_err(super::super::error::map_universal_error)?;
        let paths = request
            .mutations
            .iter()
            .map(|m| m.relative_path.clone())
            .collect::<Vec<_>>();
        let access = crate::resource_scheduling::WorkspaceAccess {
            read_only: false,
            read_paths: paths.clone(),
            write_paths: paths,
        };
        let consumers = tx
            .query(
                &workspace_consumer_sql("j.execution_plan_json", "j.workspace_id=$1", ""),
                &[&request.workspace_id],
            )
            .map_err(io)?;
        for row in consumers {
            let plan: RuntimeExecutionPlan = decode(&row.get::<_, String>(0))?;
            if self
                .scheduling_contract(&plan)?
                .workspace_access
                .conflicts(&access)
            {
                return Err(RuntimeError::new(
                    RuntimeErrorCode::ConcurrencyLimit,
                    "Mutation conflicts with a committed Workspace read/write lease",
                    Some("mutations"),
                    true,
                ));
            }
        }
        let result = universal::mutate_workspace(&self.config.executor, request)
            .map_err(super::super::error::map_universal_error)?;
        workspace_effect_commit(tx.commit(), "workspace.mutate")?;
        Ok(result)
    }
    pub fn executor_config(&self) -> UniversalExecutorConfig {
        self.config.executor.clone()
    }
    fn project_inventory_workspace(
        &self,
        observed: &universal::WorkspaceRecord,
        git: Result<(String, universal::WorkspaceHeadMode, bool), universal::UniversalExecError>,
        jobs: Vec<String>,
        include_digest: bool,
    ) -> RuntimeResult<serde_json::Value> {
        let record =
            universal::load_workspace_record(&self.config.executor, &observed.workspace_id)
                .map_err(super::super::error::map_universal_error)?;
        if &record != observed {
            return Err(RuntimeError::new(
                RuntimeErrorCode::WorkspaceStateMismatch,
                "Workspace identity changed between physical list inventory and Git projection",
                Some("workspaceId"),
                true,
            ));
        }
        let mut row = json!(WorkspaceIdentity::from_record(
            record,
            git.map_err(super::super::error::map_universal_error)?,
            jobs
        ));
        if include_digest {
            row["sourceStateDigest"] = json!(universal::workspace_source_state_digest(
                &self.config.executor,
                &observed.workspace_id
            )
            .map_err(io)?);
        }
        Ok(row)
    }

    pub fn observe_workspace(
        &self,
        request: &RuntimeWorkspaceGetRequest,
        include_activity: bool,
    ) -> RuntimeResult<PgWorkspaceGetResult> {
        if request.schema_version != 1 {
            return Err(RuntimeError::invalid(
                "schemaVersion must be 1",
                "schemaVersion",
            ));
        }
        let record = universal::load_workspace_record(&self.config.executor, &request.workspace_id)
            .map_err(super::super::error::map_universal_error)?;
        let git = universal::workspace_head_and_dirty_at(Path::new(&record.workspace_path))
            .map_err(super::super::error::map_universal_error)?;
        let jobs = workspace_consumer_sql(
            "j.job_id",
            "j.workspace_id=$1",
            " ORDER BY j.created_at_ms DESC",
        );
        let root = self.config.executor.canonical_store_root().map_err(io)?;
        // An action-intent observation binds PG protection and the durable
        // admission witness in the same statement snapshot. Plain reads keep
        // the original query and do not depend on the optional migration.
        let query = if include_activity {
            format!(
                "SELECT ARRAY({jobs}), ({HELD_WORKSPACE_CLAIM}), activity.* FROM ({}) activity",
                retirement::WORKSPACE_ACTIVITY_SQL
            )
        } else {
            format!("SELECT ARRAY({jobs}), ({HELD_WORKSPACE_CLAIM})")
        };
        let protection = self
            .store()?
            .client
            .query_one(
                &query,
                &[&request.workspace_id, &root.to_string_lossy().into_owned()],
            )
            .map_err(io)?;
        let active_job_ids: Vec<String> = protection.get(0);
        let activity_fence = include_activity
            .then(|| {
                retirement::WorkspaceActivityObservation::from_row(&protection, 2)
                    .map(|activity| activity.fence(record.created_unix_ms))
            })
            .transpose()?;
        let source_state_digest =
            universal::workspace_source_state_digest(&self.config.executor, &request.workspace_id)
                .map_err(io)?;
        let files = universal::workspace_dirty_paths(Path::new(&record.workspace_path))
            .map_err(super::super::error::map_universal_error)?;
        let blockers: Vec<_> = [
            (!active_job_ids.is_empty(), CloseBlocker::ProtectedJob),
            (protection.get(1), CloseBlocker::HeldClaim),
            (files.tracked, CloseBlocker::TrackedPaths),
            (files.untracked, CloseBlocker::UntrackedPaths),
            (files.ignored, CloseBlocker::IgnoredPaths),
        ]
        .into_iter()
        .filter_map(|(present, reason)| present.then_some(reason))
        .collect();
        let close_observation = if blockers.is_empty() {
            CloseObservation::RecheckAtClose
        } else {
            CloseObservation::Blocked {
                blockers,
                paths_truncated: files.truncated,
            }
        };
        Ok(PgWorkspaceGetResult {
            workspace: WorkspaceIdentity::from_record(record, git, active_job_ids),
            source_state_digest,
            close_blocked_paths: files.sample,
            close_observation,
            deferred_close_checks: DEFERRED_CLOSE_CHECKS,
            activity_fence,
        })
    }

    pub fn get_workspace(
        &self,
        request: &RuntimeWorkspaceGetRequest,
    ) -> RuntimeResult<serde_json::Value> {
        serde_json::to_value(self.observe_workspace(request, false)?).map_err(io)
    }

    /// Fresh PG workspaces only; historical SQLite Workspace registries are deliberately absent.
    pub fn list_workspaces(
        &self,
        request: &RuntimeWorkspaceListRequest,
    ) -> RuntimeResult<serde_json::Value> {
        if request.schema_version != 1 || request.limit == 0 || request.limit > 100 {
            return Err(RuntimeError::invalid(
                "invalid workspace listing bounds",
                "limit",
            ));
        }
        // Reuse the canonical physical Workspace inventory. Silently dropping
        // corrupt candidates would falsely imply that the Workspace is absent.
        let inventory = universal::list_open_workspace_record_inventory(&self.config.executor)
            .map_err(super::super::error::map_universal_error)?;
        let mut issues = inventory
            .issues
            .into_iter()
            .map(|issue| {
                let error = super::super::error::map_universal_error(issue.error);
                json!({
                    "workspaceId": issue.workspace_id,
                    "stage": "inventory",
                    "code": error.code.as_str(),
                    "message": error.message,
                    "retryable": error.retryable
                })
            })
            .collect::<Vec<_>>();
        if let Some(cursor) = &request.cursor {
            universal::validate_id(&cursor.workspace_id, "cursor.workspaceId")
                .map_err(super::super::error::map_universal_error)?;
        }
        // Page physical records *before* invoking Git/PG projections. The former
        // implementation inspected every open Workspace, even for limit=1;
        // one damaged old Worktree or expensive source hash could fail or stall
        // the entire list, preventing an Agent from seeing the healthy page.
        let mut records = inventory.records;
        records.sort_by(|a, b| {
            b.created_unix_ms
                .cmp(&a.created_unix_ms)
                .then_with(|| a.workspace_id.cmp(&b.workspace_id))
        });
        if let Some(cursor) = &request.cursor {
            records.retain(|record| {
                record.created_unix_ms < u128::from(cursor.created_at_ms)
                    || (record.created_unix_ms == u128::from(cursor.created_at_ms)
                        && record.workspace_id.as_str() > cursor.workspace_id.as_str())
            });
        }
        let more = records.len() > request.limit as usize;
        records.truncate(request.limit as usize);
        // Advance over the physical page, not just projected successes, so a
        // corrupt Git checkout cannot trap callers on an identical cursor.
        let next_cursor = if more {
            records.last().map(|record| {
                json!({
                    "createdAtMs": record.created_unix_ms,
                    "workspaceId": record.workspace_id
                })
            })
        } else {
            None
        };
        // One PostgreSQL readback for the selected page, rather than one new
        // connection, qualification check, and SQL query per Workspace.
        // This is a projection of one PG observation, not a claim that Git
        // and PostgreSQL participate in the same physical snapshot.
        let ids = records
            .iter()
            .map(|record| record.workspace_id.clone())
            .collect::<Vec<_>>();
        let mut active_jobs: std::collections::BTreeMap<String, Vec<String>> =
            std::collections::BTreeMap::new();
        if !ids.is_empty() {
            let mut db = self.store()?;
            for row in db
                .client
                .query(
                    &workspace_consumer_sql(
                        "j.workspace_id,j.job_id",
                        "j.workspace_id = ANY($1::TEXT[])",
                        " ORDER BY j.created_at_ms DESC",
                    ),
                    &[&ids],
                )
                .map_err(io)?
            {
                active_jobs
                    .entry(row.get::<_, String>(0))
                    .or_default()
                    .push(row.get::<_, String>(1));
            }
        }
        // Git status is the real source of HEAD/dirty truth. Bound read-only
        // fan-out within the selected physical page; never cache these results
        // or treat a successful Git probe as original Run consumer release.
        // Exact digest mode intentionally stays serial to bound disk pressure.
        let live_git = if records.len() <= 1 || request.include_source_state_digest {
            records
                .iter()
                .map(|record| {
                    universal::workspace_head_and_dirty_at(Path::new(&record.workspace_path))
                })
                .collect::<Vec<_>>()
        } else {
            let workers = records.len().min(WORKSPACE_LIST_LIVE_GIT_PARALLELISM);
            let chunk_size = records.len().div_ceil(workers);
            std::thread::scope(|scope| -> RuntimeResult<Vec<_>> {
                let mut threads = Vec::with_capacity(workers);
                for (chunk_index, chunk) in records.chunks(chunk_size).enumerate() {
                    threads.push(scope.spawn(move || {
                        chunk
                            .iter()
                            .enumerate()
                            .map(|(offset, record)| {
                                (
                                    chunk_index * chunk_size + offset,
                                    universal::workspace_head_and_dirty_at(Path::new(
                                        &record.workspace_path,
                                    )),
                                )
                            })
                            .collect::<Vec<_>>()
                    }));
                }
                let mut indexed = Vec::with_capacity(records.len());
                for worker in threads {
                    indexed.extend(worker.join().map_err(|_| {
                        RuntimeError::new(
                            RuntimeErrorCode::ToolFailed,
                            "Workspace live Git projection worker panicked",
                            Some("workspaceId"),
                            false,
                        )
                    })?);
                }
                indexed.sort_by_key(|(index, _)| *index);
                Ok(indexed.into_iter().map(|(_, git)| git).collect())
            })?
        };
        let mut workspaces = Vec::with_capacity(records.len());
        for (record, git) in records.into_iter().zip(live_git) {
            let workspace_id = record.workspace_id.clone();
            let jobs = active_jobs.remove(&workspace_id).unwrap_or_default();
            match self.project_inventory_workspace(
                &record,
                git,
                jobs,
                request.include_source_state_digest,
            ) {
                Ok(value) => {
                    workspaces.push(value);
                }
                Err(error) if error.is_reconciliation_fatal() => return Err(error),
                Err(error) => issues.push(json!({
                    "workspaceId": workspace_id,
                    "stage": "projection",
                    "code": error.code.as_str(),
                    "message": error.message,
                    "retryable": error.retryable
                })),
            }
        }
        Ok(json!({
            "workspaces": workspaces,
            "nextCursor": next_cursor,
            "issues": issues
        }))
    }
    pub fn open_workspace(
        &self,
        request: &GitWorkspaceCreateRequest,
    ) -> RuntimeResult<CompactWorkspaceOpenResult> {
        let mut db = self.store()?;
        let tx = self.begin_workspace_effect_tx(&mut db)?;
        // Both host VHD backing and guest PostgreSQL/worktree carriers must
        // pass while the existing PG Workspace effect/admission lock is held.
        super::workspace_headroom::ensure_workspace_headroom(&self.config.workspace_headroom)?;
        #[cfg(windows)]
        if self.config.interactive_workspace_sid.is_some() {
            // A syntactically plausible account SID alone might identify a
            // domain group. Require the existing observed active-user token
            // before granting any fresh presentation leaf to that SID.
            let snapshot = super::super::windows::snapshot_windows_runtime_context_for(
                &self.config.windows,
                WindowsExecutionContextRequest::new(
                    WindowsExecutionIdentity::ActiveUser,
                    WindowsPayloadPrivilege::Limited,
                ),
            )?;
            self.require_interactive_context(&snapshot.token_user_sid, snapshot.session_id)?;
        }
        let mut result = universal::create_git_workspace(&self.config.executor, request)
            .map_err(super::super::error::map_universal_error)?;
        #[cfg(windows)]
        if let Some(sid) = self.config.interactive_workspace_sid.as_deref() {
            // The original physical open already committed its native record.
            // Any ACL failure is a recoverable UNKNOWN effect, not a claim
            // that the Workspace was never created.
            self.prepare_interactive_workspace_leaves(&result.workspace_id, sid)
                .map_err(|e| {
                    RuntimeError::new(
                        RuntimeErrorCode::DispatchOutcomeUnknown,
                        format!(
                            "Workspace exists but interactive presentation may be incomplete: {}",
                            e.message
                        ),
                        Some("workspaceId"),
                        false,
                    )
                })?;
        }
        workspace_effect_commit(tx.commit(), "workspace.open")?;
        result.retention_notice = Some(
            "PG Runtime Workspace is temporary. The systemd lifecycle timer may be disabled; when enabled, its cadence is operator-defined and no cleanup is guaranteed. Four hours after the latest Job activity is a minimum quiet period, not an ownership lease or promised cleanup time. An eligible clean Workspace may be reclaimed after native Job, source, and policy checks. Other Agent or external consumers are not proven absent by Job completion or a caller's consumerReleased assertion. Publish valuable source and ignored outputs to their real Git/Artifact/destination consumers and read them back before relinquishing the Workspace. Continue unfinished work in a new or retained Workspace."
                .to_string(),
        );
        Ok(result)
    }
}

#[cfg(test)]
mod workspace_active_consumer_tests {
    use super::*;

    /// Check actual PostgreSQL joins, not a mock predicate. Terminal Job
    /// labels cannot hide unresolved, malformed, or held resource roots.
    /// All normal read/effect projections share this protection predicate.
    /// No production tables are touched; all fixture tables are TEMP.
    #[test]
    #[ignore = "requires explicitly disposable ORDIVON_PG_TEST_DSN"]
    fn native_pg_held_terminal_job_is_visible_to_workspace_reads_and_guards() {
        let dsn = std::env::var("ORDIVON_PG_TEST_DSN")
            .expect("dedicated disposable PostgreSQL cluster required");
        let mut pg = postgres::Client::connect(&dsn, postgres::NoTls).unwrap();
        pg.batch_execute(
            "CREATE TEMP TABLE jobs (
                job_id TEXT PRIMARY KEY, workspace_id TEXT, resolution TEXT,
                execution_plan_json TEXT, created_at_ms BIGINT, current_attempt_id TEXT
            );
            CREATE TEMP TABLE attempts (
                attempt_id TEXT PRIMARY KEY, job_id TEXT, attempt_number BIGINT,
                state TEXT NOT NULL, finished_at_ms BIGINT, result_digest TEXT
            );
            CREATE TEMP TABLE concurrency_reservations (
                attempt_id TEXT PRIMARY KEY, state TEXT NOT NULL, released_at_ms BIGINT
            );
            CREATE TEMP TABLE job_allocations (
                attempt_id TEXT PRIMARY KEY, state TEXT NOT NULL, released_at_ms BIGINT
            );
            INSERT INTO jobs VALUES
                ('pending','ws-contract',NULL,'pending-plan',30,NULL),
                ('held-terminal','ws-contract','succeeded','held-plan',20,NULL),
                ('released-terminal','ws-contract','succeeded','released-plan',10,NULL),
                ('unsettled-terminal','ws-contract','succeeded','unsettled-plan',15,NULL),
                ('unrelated','ws-other','succeeded','unrelated-plan',35,NULL);
            INSERT INTO attempts VALUES
                ('a-held','held-terminal',1,'orphaned',1,'result'),
                ('a-released','released-terminal',1,'succeeded',1,'result'),
                ('a-old','unsettled-terminal',1,'running',NULL,NULL),
                ('a-new','unsettled-terminal',2,'succeeded',1,'result'),
                ('a-unrelated','unrelated',1,'running',NULL,NULL);
            INSERT INTO concurrency_reservations VALUES
                ('a-held','held_orphaned',NULL),('a-released','released',1),
                ('a-old','released',1),('a-new','released',1),
                ('a-unrelated','active',NULL);",
        )
        .unwrap();

        // Assert the observable contract, not the SQL spelling. Each projection
        // must return exactly the same protected roots, including the plans
        // consumed by mutation and the count consumed by retirement.
        fn assert_projections(pg: &mut postgres::Client, expected: &[(&str, &str)]) {
            let mut expected_ids: Vec<_> = expected.iter().map(|(id, _)| id.to_string()).collect();
            expected_ids.sort();
            let mut expected_plans: Vec<_> =
                expected.iter().map(|(_, plan)| plan.to_string()).collect();
            expected_plans.sort();
            let exact: Vec<String> = pg
                .query(
                    &workspace_consumer_sql("j.job_id", "j.workspace_id=$1", " ORDER BY j.job_id"),
                    &[&"ws-contract"],
                )
                .unwrap()
                .iter()
                .map(|row| row.get(0))
                .collect();
            let ids = vec!["ws-contract".to_string()];
            let list: Vec<(String, String)> = pg
                .query(
                    &workspace_consumer_sql(
                        "j.workspace_id,j.job_id",
                        "j.workspace_id = ANY($1::TEXT[])",
                        " ORDER BY j.job_id",
                    ),
                    &[&ids],
                )
                .unwrap()
                .iter()
                .map(|row| (row.get(0), row.get(1)))
                .collect();
            let expected_list: Vec<_> = expected_ids
                .iter()
                .map(|id| ("ws-contract".to_string(), id.clone()))
                .collect();
            let close_count: i64 = pg
                .query_one(
                    &workspace_consumer_sql("count(*)", "j.workspace_id=$1", ""),
                    &[&"ws-contract"],
                )
                .unwrap()
                .get(0);
            let plans: Vec<String> = pg
                .query(
                    &workspace_consumer_sql(
                        "j.execution_plan_json",
                        "j.workspace_id=$1",
                        " ORDER BY j.execution_plan_json",
                    ),
                    &[&"ws-contract"],
                )
                .unwrap()
                .iter()
                .map(|row| row.get(0))
                .collect();
            assert_eq!(exact, expected_ids, "get");
            assert_eq!(list, expected_list, "list");
            assert_eq!(close_count, expected.len() as i64, "close");
            assert_eq!(plans, expected_plans, "mutate");
        }
        let baseline = [
            ("pending", "pending-plan"),
            ("held-terminal", "held-plan"),
            ("unsettled-terminal", "unsettled-plan"),
        ];
        assert_projections(&mut pg, &baseline);

        // Independent counterexamples: each mutation changes the durable
        // evidence of a previously fully settled Job, not a file layout.
        // Every restore must remove the extra protection root again.
        for (change, restore, added) in [
            (
                "UPDATE attempts SET state='running' WHERE attempt_id='a-released'",
                "UPDATE attempts SET state='succeeded' WHERE attempt_id='a-released'",
                ("released-terminal", "released-plan"),
            ),
            (
                "UPDATE attempts SET state='future_state' WHERE attempt_id='a-released'",
                "UPDATE attempts SET state='succeeded' WHERE attempt_id='a-released'",
                ("released-terminal", "released-plan"),
            ),
            (
                "UPDATE attempts SET finished_at_ms=NULL WHERE attempt_id='a-released'",
                "UPDATE attempts SET finished_at_ms=1 WHERE attempt_id='a-released'",
                ("released-terminal", "released-plan"),
            ),
            (
                "UPDATE attempts SET result_digest='' WHERE attempt_id='a-released'",
                "UPDATE attempts SET result_digest='result' WHERE attempt_id='a-released'",
                ("released-terminal", "released-plan"),
            ),
            (
                "DELETE FROM concurrency_reservations WHERE attempt_id='a-released'",
                "INSERT INTO concurrency_reservations VALUES ('a-released','released',1)",
                ("released-terminal", "released-plan"),
            ),
            (
                "UPDATE concurrency_reservations SET state='unknown' WHERE attempt_id='a-released'",
                "UPDATE concurrency_reservations SET state='released' WHERE attempt_id='a-released'",
                ("released-terminal", "released-plan"),
            ),
            (
                "UPDATE concurrency_reservations SET released_at_ms=NULL WHERE attempt_id='a-released'",
                "UPDATE concurrency_reservations SET released_at_ms=1 WHERE attempt_id='a-released'",
                ("released-terminal", "released-plan"),
            ),
            (
                "INSERT INTO job_allocations VALUES ('a-released','active',NULL)",
                "DELETE FROM job_allocations WHERE attempt_id='a-released'",
                ("released-terminal", "released-plan"),
            ),
            (
                "INSERT INTO job_allocations VALUES ('a-released','released',NULL)",
                "DELETE FROM job_allocations WHERE attempt_id='a-released'",
                ("released-terminal", "released-plan"),
            ),
            (
                "UPDATE jobs SET current_attempt_id='a-released' WHERE job_id='released-terminal'",
                "UPDATE jobs SET current_attempt_id=NULL WHERE job_id='released-terminal'",
                ("released-terminal", "released-plan"),
            ),
            (
                "UPDATE attempts SET state='failed' WHERE attempt_id='a-released'",
                "UPDATE attempts SET state='succeeded' WHERE attempt_id='a-released'",
                ("released-terminal", "released-plan"),
            ),
            (
                "INSERT INTO jobs VALUES ('missing-attempt','ws-contract','succeeded','plan',5,NULL)",
                "DELETE FROM jobs WHERE job_id='missing-attempt'",
                ("missing-attempt", "plan"),
            ),
        ] {
            pg.batch_execute(change).unwrap();
            let mut expected = baseline.to_vec();
            expected.push(added);
            assert_projections(&mut pg, &expected);
            pg.batch_execute(restore).unwrap();
            assert_projections(&mut pg, &baseline);
        }

        // Positive reachability: resolve each of the three protected roots
        // using complete terminal witnesses, without changing the unrelated
        // Workspace. All four consumers must observe the same empty set.
        pg.batch_execute(
            "UPDATE jobs SET resolution='succeeded' WHERE job_id='pending';
             INSERT INTO attempts VALUES ('a-pending','pending',1,'succeeded',1,'result');
             INSERT INTO concurrency_reservations VALUES ('a-pending','released',1);
             UPDATE attempts SET state='succeeded' WHERE attempt_id='a-held';
             UPDATE concurrency_reservations SET state='released',released_at_ms=1 WHERE attempt_id='a-held';
             UPDATE attempts SET state='succeeded',finished_at_ms=1,result_digest='result' WHERE attempt_id='a-old';"
        ).unwrap();
        assert_projections(&mut pg, &[]);
    }
}

#[cfg(test)]
mod workspace_lock_snapshot_tests {
    use super::*;
    use std::sync::mpsc;

    /// Reproduce the actual PostgreSQL advisory-lock MVCC order, not an
    /// in-memory model. All writes are confined to an explicitly disposable
    /// ORDIVON_PG_TEST_DSN. A Job inserted by the preceding lock owner MUST
    /// be visible to Workspace.close/mutate after acquiring that same lock.
    #[test]
    #[ignore = "requires explicit disposable ORDIVON_PG_TEST_DSN"]
    fn native_pg_workspace_lock_wait_observes_newly_committed_job_lease() {
        let dsn = std::env::var("ORDIVON_PG_TEST_DSN")
            .expect("dedicated disposable PostgreSQL cluster required");
        let mut admin = postgres::Client::connect(&dsn, postgres::NoTls).unwrap();
        let table = format!("runtime_workspace_lock_{}", uuid::Uuid::now_v7().simple());
        admin
            .batch_execute(&format!("CREATE TABLE {table} (job_id TEXT PRIMARY KEY)"))
            .unwrap();
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            for (legacy, expected) in [(true, 0_i64), (false, 1_i64)] {
                admin
                    .batch_execute(&format!("TRUNCATE TABLE {table}"))
                    .unwrap();
                let mut holder = postgres::Client::connect(&dsn, postgres::NoTls).unwrap();
                let mut waiter = postgres::Client::connect(&dsn, postgres::NoTls).unwrap();
                let waiter_pid: i32 = waiter
                    .query_one("SELECT pg_backend_pid()", &[])
                    .unwrap()
                    .get(0);
                let mut holder_tx = holder
                    .build_transaction()
                    .isolation_level(postgres::IsolationLevel::Serializable)
                    .start()
                    .unwrap();
                holder_tx
                    .query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])
                    .unwrap();
                holder_tx
                    .execute(
                        &format!("INSERT INTO {table} VALUES ('admitted-before-release')"),
                        &[],
                    )
                    .unwrap();

                let (started, observed) = mpsc::sync_channel::<()>(1);
                let selected = table.clone();
                let thread = std::thread::spawn(move || {
                    let mut waiting_tx = waiter
                        .build_transaction()
                        .isolation_level(if legacy {
                            postgres::IsolationLevel::Serializable
                        } else {
                            WORKSPACE_EFFECT_ISOLATION
                        })
                        .start()
                        .unwrap();
                    started.send(()).unwrap();
                    waiting_tx
                        .query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])
                        .unwrap();
                    let count: i64 = waiting_tx
                        .query_one(
                            &format!(
                                "SELECT count(*) FROM {selected} WHERE job_id='admitted-before-release'"
                            ),
                            &[],
                        )
                        .unwrap()
                        .get(0);
                    waiting_tx.commit().unwrap();
                    count
                });
                observed
                    .recv_timeout(std::time::Duration::from_secs(2))
                    .unwrap();
                let deadline = std::time::Instant::now() + std::time::Duration::from_secs(4);
                loop {
                    let waiting = admin
                        .query_one(
                            "SELECT wait_event_type='Lock' AND wait_event='advisory' \
                         FROM pg_stat_activity WHERE pid=$1",
                            &[&waiter_pid],
                        )
                        .unwrap();
                    if waiting.get::<_, Option<bool>>(0) == Some(true) {
                        break;
                    }
                    assert!(
                        std::time::Instant::now() < deadline,
                        "second PG transaction never waited on the actual advisory lock"
                    );
                    std::thread::sleep(std::time::Duration::from_millis(20));
                }
                // Only now may the prior Job admission complete. SERIALIZABLE
                // already pinned its MVCC snapshot before this COMMIT;
                // READ COMMITTED takes its next snapshot after this COMMIT.
                holder_tx.commit().unwrap();
                let seen = thread.join().unwrap();
                assert_eq!(
                    seen, expected,
                    "Workspace SQL must see a newly committed Job after lock acquisition; legacy SERIALIZABLE is a negative control"
                );
            }
        }));
        admin.batch_execute(&format!("DROP TABLE {table}")).unwrap();
        if let Err(panic) = result {
            std::panic::resume_unwind(panic);
        }
    }
}
