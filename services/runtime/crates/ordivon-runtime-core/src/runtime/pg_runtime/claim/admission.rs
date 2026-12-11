//! Original PG atomic Claim reserve with Workspace lifecycle and exact Source binding.
use super::contract::{WorkspaceClaimProjection, WorkspaceClaimReserveRequest, validate_key};
use super::persistence::query_claim;
use super::{
    PgRuntime, RuntimeError, RuntimeErrorCode, RuntimeResult, io, now, universal,
    workspace_effect_commit,
};
use uuid::Uuid;

impl PgRuntime {
    /// Compose the existing native OPENING record and PG Claim into a
    /// recoverable publication: OPEN is never visible before HELD commits.
    /// This does not confer execution authority or Claim release authority.
    pub fn open_workspace_with_claim(
        &self,
        principal: &str,
        request: &universal::GitWorkspaceCreateRequest,
        client_request_id: &str,
        run_ref: &str,
    ) -> RuntimeResult<universal::CompactWorkspaceOpenResult> {
        #[cfg(windows)]
        {
            let _ = (principal, request, client_request_id, run_ref);
            return Err(RuntimeError::invalid(
                "combined Claim birth requires qualified Linux publication",
                "initialClaim",
            ));
        }
        #[cfg(target_os = "linux")]
        {
            validate_key(request.schema_version, principal, client_request_id)?;
            crate::runtime::types::validate_logical_id(run_ref, "runRef")?;
            request
                .validate_shape()
                .map_err(crate::runtime::error::map_universal_error)?;
            let identity = claim_birth_identity(principal, request, client_request_id, run_ref);
            let store_root = self
                .config
                .executor
                .canonical_store_root()
                .map_err(io)?
                .to_string_lossy()
                .into_owned();
            let mut db = self.store()?;
            let mut tx = self.begin_workspace_effect_tx(&mut db)?;
            let existing = query_claim(&mut tx, principal, client_request_id, true)?;
            if let Some(claim) = &existing {
                if claim.workspace_id != request.workspace_id
                    || claim.store_root != store_root
                    || claim.run_ref != run_ref
                    || claim.state != "held"
                    || !self
                        .config
                        .executor
                        .workspace_record_path(&request.workspace_id)
                        .is_file()
                {
                    return Err(RuntimeError::new(
                        RuntimeErrorCode::IdempotencyConflict,
                        "original Claim birth identity or standing differs",
                        Some("clientRequestId"),
                        false,
                    ));
                }
            }
            if !self
                .config
                .executor
                .workspace_path(&request.workspace_id)
                .exists()
            {
                super::super::workspace_headroom::ensure_workspace_headroom(
                    &self.config.workspace_headroom,
                )?;
            }
            let record = universal::prepare_git_workspace_record(
                &self.config.executor,
                request,
                Some(&identity),
            )
            .map_err(crate::runtime::error::map_universal_error)?;
            let physical_digest = universal::workspace_source_state_digest_at(
                std::path::Path::new(&record.workspace_path),
            )
            .map_err(io)?;
            let expected = WorkspaceClaimReserveRequest {
                schema_version: request.schema_version,
                workspace_id: request.workspace_id.clone(),
                client_request_id: client_request_id.to_owned(),
                run_ref: run_ref.to_owned(),
                expected_source_state_digest: physical_digest.clone(),
            };
            let held = match existing {
                Some(claim) => {
                    if claim.source_repo != record.source_repo
                        || claim.source_revision != record.source_revision
                        || claim.source_state_digest_at_reserve != physical_digest
                    {
                        return Err(RuntimeError::new(
                            RuntimeErrorCode::RevisionMismatch,
                            "prepared source differs from the original durable Claim",
                            Some("initialClaim"),
                            false,
                        ));
                    }
                    claim
                }
                None => insert_held_claim(
                    &mut tx,
                    principal,
                    &expected,
                    &store_root,
                    &record,
                    &physical_digest,
                )?,
            };
            // An interrupted first COMMIT leaves the original durable OPENING
            // intent, never an ordinary unprotected Workspace. Recover under
            // the same claim key and opening identity, not a replacement ID.
            workspace_effect_commit(tx.commit(), "workspace.open.initialClaim")?;
            let mut publish = || -> RuntimeResult<()> {
                let mut tx = self.begin_workspace_effect_tx(&mut db)?;
                let current = query_claim(&mut tx, principal, client_request_id, true)?
                    .ok_or_else(|| {
                        RuntimeError::new(
                            RuntimeErrorCode::WorkspaceNotFound,
                            "durable Claim absent at publication",
                            Some("initialClaim"),
                            false,
                        )
                    })?;
                if current.claim_id != held.claim_id
                    || current.state != "held"
                    || current.workspace_id != held.workspace_id
                    || current.source_state_digest_at_reserve != physical_digest
                    || universal::workspace_source_state_digest_at(std::path::Path::new(
                        &record.workspace_path,
                    ))
                    .map_err(io)?
                        != physical_digest
                {
                    return Err(RuntimeError::new(
                        RuntimeErrorCode::RevisionMismatch,
                        "Claim or physical source changed before publication",
                        Some("initialClaim"),
                        false,
                    ));
                }
                universal::publish_prepared_git_workspace(
                    &self.config.executor,
                    &record,
                    Some(&identity),
                )
                .map_err(crate::runtime::error::map_universal_error)?;
                workspace_effect_commit(tx.commit(), "workspace.open.publish")?;
                Ok(())
            };
            publish().map_err(|e| {
                RuntimeError::new(
                    RuntimeErrorCode::DispatchOutcomeUnknown,
                    format!(
                        "Claim may be held; reconcile the original opening and Claim key: {}",
                        e.message
                    ),
                    Some("initialClaim"),
                    false,
                )
            })?;
            Ok(universal::CompactWorkspaceOpenResult {
                workspace_id: record.workspace_id,
                source_revision: record.source_revision,
                retention_notice: Some(
                    "Original Runtime Claim is held. Read back workspace.claim.get using its original request key. Job completion alone does not release this consumer.".into(),
                ),
            })
        }
    }

    /// A HELD claim is a durable physical pin. The Run remains semantic truth
    /// in Harness's independent DB: this method does not grant Tool execution.
    /// The same Runtime PG admission lock protects this insert AND NativeClose.
    pub fn reserve_workspace_claim(
        &self,
        principal: &str,
        request: &WorkspaceClaimReserveRequest,
    ) -> RuntimeResult<WorkspaceClaimProjection> {
        validate_key(
            request.schema_version,
            principal,
            &request.client_request_id,
        )?;
        crate::runtime::types::validate_logical_id(&request.run_ref, "runRef")?;
        universal::validate_id(&request.workspace_id, "workspaceId").map_err(io)?;
        if !request.expected_source_state_digest.starts_with("sha256:")
            || request.expected_source_state_digest.len() != 71
            || !request.expected_source_state_digest[7..]
                .bytes()
                .all(|x| x.is_ascii_hexdigit())
        {
            return Err(RuntimeError::invalid(
                "exact sha256 sourceStateDigest required",
                "expectedSourceStateDigest",
            ));
        }
        let store_root = self
            .config
            .executor
            .canonical_store_root()
            .map_err(io)?
            .to_string_lossy()
            .into_owned();
        let mut db = self.store()?;
        let mut tx = self.begin_workspace_effect_tx(&mut db)?;
        if let Some(existing) = query_claim(&mut tx, principal, &request.client_request_id, true)? {
            if existing.workspace_id != request.workspace_id
                || existing.store_root != store_root
                || existing.run_ref != request.run_ref
                || existing.source_state_digest_at_reserve != request.expected_source_state_digest
            {
                return Err(RuntimeError::new(
                    RuntimeErrorCode::IdempotencyConflict,
                    "clientRequestId already binds a different physical Workspace/Run",
                    Some("clientRequestId"),
                    false,
                ));
            }
            tx.commit().map_err(io)?;
            return Ok(existing);
        }
        // This read MUST follow Runtime's own PG lock, NOT a cached Harness
        // preflight. A Closed/Opening record, missing Git directory, or stale
        // source identity must refuse claim creation, including after a crash
        // between Git removal and closed tombstone.
        let record = universal::load_workspace_record(&self.config.executor, &request.workspace_id)
            .map_err(crate::runtime::error::map_universal_error)?;
        let physical_digest =
            universal::workspace_source_state_digest(&self.config.executor, &request.workspace_id)
                .map_err(io)?;
        if physical_digest != request.expected_source_state_digest {
            return Err(RuntimeError::new(
                RuntimeErrorCode::RevisionMismatch,
                "Workspace source changed before Runtime-owned claim admission",
                Some("expectedSourceStateDigest"),
                false,
            ));
        }
        let projection = insert_held_claim(
            &mut tx,
            principal,
            request,
            &store_root,
            &record,
            &physical_digest,
        )?;
        workspace_effect_commit(tx.commit(), "workspace.claim.reserve")?;
        Ok(projection)
    }
}

pub(super) fn insert_held_claim(
    tx: &mut postgres::Transaction<'_>,
    principal: &str,
    request: &WorkspaceClaimReserveRequest,
    store_root: &str,
    record: &universal::WorkspaceRecord,
    physical_digest: &str,
) -> RuntimeResult<WorkspaceClaimProjection> {
    let id = format!("wclaim-{}", Uuid::now_v7());
    let time = now()?;
    tx.execute(
        "INSERT INTO workspace_consumer_claims
             (claim_id,principal,client_request_id,store_root,workspace_id,run_ref,source_repo,
              source_revision,source_state_digest,state,created_at_ms,updated_at_ms)
             VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,'held',$10,$10)",
        &[
            &id,
            &principal.to_owned(),
            &request.client_request_id,
            &store_root,
            &request.workspace_id,
            &request.run_ref,
            &record.source_repo,
            &record.source_revision,
            &physical_digest,
            &time,
        ],
    )
    .map_err(io)?;
    Ok(WorkspaceClaimProjection {
        schema_version: 1,
        claim_id: id,
        workspace_id: request.workspace_id.clone(),
        client_request_id: request.client_request_id.clone(),
        run_ref: request.run_ref.clone(),
        store_root: store_root.to_owned(),
        source_repo: record.source_repo.clone(),
        source_revision: record.source_revision.clone(),
        source_state_digest_at_reserve: physical_digest.to_owned(),
        state: "held".to_string(),
        created_at_ms: time,
        updated_at_ms: time,
    })
}

#[cfg(target_os = "linux")]
pub(super) fn claim_birth_identity(
    principal: &str,
    request: &universal::GitWorkspaceCreateRequest,
    client_request_id: &str,
    run_ref: &str,
) -> String {
    universal::sha256_bytes(
        serde_json::json!({
            "kind": "ordivon.native-workspace-claim-birth-v1",
            "principal": principal,
            "workspaceId": request.workspace_id,
            "sourceRepo": request.source_repo,
            "sourceRevision": request.source_revision,
            "clientRequestId": client_request_id,
            "runRef": run_ref,
        })
        .to_string()
        .as_bytes(),
    )
}
