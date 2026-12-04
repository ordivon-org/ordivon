//! Runtime release-effect qualification; no process launch or release policy.
use super::admission::PgReleaseInsert;
use super::*;

fn upgrade_fence_state(intent_digest: &str) -> Result<String, PgAdmissionError> {
    if crate::universal::parse_sha256_digest(intent_digest).is_none() {
        return Err(PgAdmissionError::InvalidInput);
    }
    Ok(format!("RELEASE_UPGRADE_FENCED:{intent_digest}"))
}

impl PgAdmissionStore {
    /// Revoke new ReleaseEffect admission before the independently authorized
    /// release-control-plane upgrader begins its physical service transaction.
    ///
    /// This uses the existing release qualification row and shared admission
    /// lock; the caller's existing PostgreSQL operator credential must be
    /// authorized to update promotion_allowed. No MCP entrypoint, service
    /// stop, filesystem switch, or automatic restoration is performed here.
    /// An unknown COMMIT requires journal/readback reconciliation; an already
    /// disabled qualification does not prove that this caller owns the fence.
    pub fn fence_release_operator_upgrade(
        &mut self,
        expected_source: &str,
        intent_digest: &str,
    ) -> Result<(), PgAdmissionError> {
        let fence_state = upgrade_fence_state(intent_digest)?;
        // READ COMMITTED deliberately observes the state *after* acquiring
        // the lock, even if another release admission was completing while
        // this transaction waited. All release admissions/dispatches settle
        // under the same advisory transaction lock.
        let mut tx = self
            .client
            .build_transaction()
            .isolation_level(IsolationLevel::ReadCommitted)
            .start()?;
        tx.query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])?;
        let writer = tx.query_opt(
            "SELECT state,source_sha256,promotion_allowed FROM _stage_control WHERE id='source' FOR UPDATE",
            &[],
        )?;
        if !writer.is_some_and(|row| {
            row.get::<_, String>(0) == "QUALIFIED_WRITER"
                && row.get::<_, String>(1) == expected_source
                && row.get::<_, bool>(2)
        }) {
            return Err(PgAdmissionError::Unqualified);
        }
        require_pg_writer_epoch(&mut tx, expected_source, true)?;
        let release = tx.query_opt(
            "SELECT state,source_sha256,promotion_allowed FROM _stage_control WHERE id='release' FOR UPDATE",
            &[],
        )?;
        if !release.is_some_and(|row| {
            row.get::<_, String>(0) == "QUALIFIED_RELEASE"
                && row.get::<_, String>(1) == expected_source
                && row.get::<_, bool>(2)
        }) {
            return Err(PgAdmissionError::Unqualified);
        }
        // Do not strand an existing operator effect by revoking its authority.
        // Require the terminal Job, all Attempts, reservations and any
        // allocations to agree that the release is settled. This is a DB
        // fence, not independent verification of installed receipt bytes.
        let unsettled: bool = tx.query_one(
            "SELECT EXISTS(SELECT 1 FROM job_runtime_release_effects r JOIN jobs j ON j.job_id=r.job_id WHERE              j.resolution IS NULL OR j.resolution NOT IN ('succeeded','failed') OR j.current_attempt_id IS NOT NULL              OR NOT EXISTS(SELECT 1 FROM attempts a WHERE a.job_id=j.job_id)              OR EXISTS(SELECT 1 FROM attempts a LEFT JOIN concurrency_reservations c ON c.attempt_id=a.attempt_id                 LEFT JOIN job_allocations x ON x.attempt_id=a.attempt_id WHERE a.job_id=j.job_id AND (                 a.state IS DISTINCT FROM j.resolution OR a.finished_at_ms IS NULL                 OR a.result_digest IS NULL OR a.result_digest=''                 OR c.state IS DISTINCT FROM 'released' OR c.released_at_ms IS NULL                 OR (x.attempt_id IS NOT NULL AND (x.state IS DISTINCT FROM 'released' OR x.released_at_ms IS NULL)))))",
            &[],
        )?.get(0);
        if unsettled {
            return Err(PgAdmissionError::PendingEffect);
        }
        if tx.execute(
            "UPDATE _stage_control SET state=$2,promotion_allowed=false WHERE id='release' AND state='QUALIFIED_RELEASE' AND source_sha256=$1 AND promotion_allowed",
            &[&expected_source, &fence_state],
        )? != 1 {
            return Err(PgAdmissionError::Unqualified);
        }
        tx.commit().map_err(|_| PgAdmissionError::UnknownCommit)
    }

    /// Run one short, already authorized namespace operation only while the
    /// exact durable upgrade intent still owns the existing release fence.
    /// Holding the ordinary PG admission lock across the physical operation
    /// prevents a concurrent release-qualification update through this contract.
    /// The caller independently owns the dispatcher lock and service quiescence.
    /// A failed COMMIT after a physical operation is UNKNOWN, not permission
    /// to replay a toggle. The namespace journal remains the recovery authority.
    #[cfg(target_os = "linux")]
    pub(crate) fn with_release_operator_upgrade_fence<T>(
        &mut self,
        expected_source: &str,
        intent_digest: &str,
        operation: impl FnOnce() -> std::io::Result<T>,
    ) -> Result<std::io::Result<T>, PgAdmissionError> {
        let state = upgrade_fence_state(intent_digest)?;
        let mut tx = self
            .client
            .build_transaction()
            .isolation_level(IsolationLevel::ReadCommitted)
            .start()?;
        tx.query_one("SELECT pg_advisory_xact_lock($1)", &[&79245017_i64])?;
        let writer = tx.query_opt(
            "SELECT state,source_sha256,promotion_allowed FROM _stage_control WHERE id='source' FOR UPDATE",
            &[],
        )?;
        if !writer.is_some_and(|row| {
            row.get::<_, String>(0) == "QUALIFIED_WRITER"
                && row.get::<_, String>(1) == expected_source
                && row.get::<_, bool>(2)
        }) {
            return Err(PgAdmissionError::Unqualified);
        }
        require_pg_writer_epoch(&mut tx, expected_source, true)?;
        let row = tx.query_opt(
            "SELECT state,source_sha256,promotion_allowed FROM _stage_control WHERE id='release' FOR UPDATE",
            &[],
        )?;
        if !row.is_some_and(|row| {
            row.get::<_, String>(0) == state
                && row.get::<_, String>(1) == expected_source
                && !row.get::<_, bool>(2)
        }) {
            return Err(PgAdmissionError::Unqualified);
        }
        // The application role is permitted to lock id, but not to assert
        // operator authority. Require permission without changing any bytes.
        if !tx.query_one(
            "SELECT has_column_privilege(current_user, '_stage_control', 'promotion_allowed', 'UPDATE')",
            &[],
        )?.get::<_, bool>(0) {
            return Err(PgAdmissionError::Unqualified);
        }
        let result = operation();
        tx.commit().map_err(|_| PgAdmissionError::UnknownCommit)?;
        Ok(result)
    }

    /// Internal PG-only release admission. No MCP caller can invoke this until
    /// an independently qualified operator installation/reconciliation contract
    /// exists. No filesystem or systemd effects occur in this transaction.
    pub fn admit_release_effect(
        &mut self,
        input: &PgAdmissionInput,
        request: &crate::runtime::RuntimeReleaseRequest,
        receipt_path: &std::path::Path,
        workspace_guard: &dyn Fn() -> Result<(), PgAdmissionError>,
    ) -> Result<PgAdmissionOutcome, PgAdmissionError> {
        use crate::runtime::{
            runtime_release_effect_id, runtime_release_request_identity_digest,
            ReleaseStateContract, RuntimeReleaseContract, RuntimeReleaseEffectBinding,
        };
        ReleaseStateContract::validate_request(request)
            .map_err(|_| PgAdmissionError::InvalidInput)?;
        let expected_tool_count = i32::try_from(request.expected_tool_count)
            .map_err(|_| PgAdmissionError::InvalidInput)?;
        if !receipt_path.is_absolute()
            || receipt_path
                .components()
                .any(|part| matches!(part, std::path::Component::ParentDir))
            || request.principal != input.principal
            || request.client_request_id != input.client_request_id
            || request.workspace_id != input.workspace_id
            || runtime_release_request_identity_digest(request)
                .map_err(|_| PgAdmissionError::InvalidInput)?
                != input.request_digest
        {
            return Err(PgAdmissionError::InvalidInput);
        }
        let binding = RuntimeReleaseEffectBinding {
            contract: RuntimeReleaseContract::RuntimeReleaseV1,
            effect_id: runtime_release_effect_id(request),
            request_digest: input.request_digest.clone(),
            workspace_id: request.workspace_id.clone(),
            commit: request.commit.clone(),
            candidate_manifest_digest: request.candidate_manifest_digest.clone(),
            expected_tool_count: request.expected_tool_count,
            receipt_path: receipt_path.to_string_lossy().into_owned(),
        };
        let json = serde_json::to_string(&binding).map_err(|_| PgAdmissionError::InvalidInput)?;
        let digest = format!("sha256:{}", hex::encode(Sha256::digest(json.as_bytes())));
        let snapshot: serde_json::Value = serde_json::from_str(&input.workspace_snapshot_json)
            .map_err(|_| PgAdmissionError::InvalidInput)?;
        if snapshot
            .get("runtimeReleaseEffectDigest")
            .and_then(serde_json::Value::as_str)
            != Some(digest.as_str())
        {
            return Err(PgAdmissionError::InvalidInput);
        }
        let columns = PgReleaseInsert {
            effect_id: binding.effect_id.clone(),
            request_digest: binding.request_digest.clone(),
            workspace_id: binding.workspace_id.clone(),
            commit: binding.commit.clone(),
            candidate_manifest_digest: binding.candidate_manifest_digest.clone(),
            expected_tool_count,
            receipt_path: binding.receipt_path.clone(),
        };
        self.admit_inner(
            input,
            Some((&columns, &digest)),
            Some(workspace_guard),
            None,
        )
    }
}
