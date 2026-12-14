//! Original principal-scoped qualified-epoch PostgreSQL Job cursor, one repeatable-read transaction.
use super::super::{error, io, pg, PgRuntime, RuntimeError, RuntimeJobListRequest, RuntimeResult};
use postgres::types::Type;
use serde_json::json;

impl PgRuntime {
    /// Principal-scoped, read-only cursor over new-epoch PostgreSQL Job identity.
    pub fn list(
        &self,
        principal: &str,
        request: &RuntimeJobListRequest,
    ) -> RuntimeResult<serde_json::Value> {
        use crate::runtime::{
            validate_client_request_id, validate_logical_id, MAX_RUNTIME_LIST_LIMIT,
        };

        if !(1..=MAX_RUNTIME_LIST_LIMIT).contains(&request.limit) {
            return Err(RuntimeError::invalid(
                format!("limit must be in 1..={MAX_RUNTIME_LIST_LIMIT}"),
                "limit",
            ));
        }
        if let Some(id) = &request.client_request_id {
            validate_client_request_id(id, "clientRequestId")?;
        }
        if let Some(id) = &request.workspace_id {
            crate::universal::validate_id(id, "workspaceId")
                .map_err(crate::runtime::error::map_universal_error)?;
        }
        // Cursor wire values must be representable in the PG bigint ordering.
        let cursor_at = request
            .cursor
            .as_ref()
            .map(|c| {
                validate_logical_id(&c.job_id, "cursor.jobId")?;
                i64::try_from(c.created_at_ms).map_err(|_| {
                    RuntimeError::invalid(
                        "cursor createdAtMs exceeds PostgreSQL bigint range",
                        "cursor.createdAtMs",
                    )
                })
            })
            .transpose()?;
        let mut db = self.store()?;
        // This is a projection of CURRENT Runtime truth, not an archival SQL
        // browser. Read stage, physical PG epoch and rows from one consistent
        // snapshot; never report a branch-restored Job as current after PITR.
        let mut tx = db
            .client
            .build_transaction()
            .isolation_level(postgres::IsolationLevel::RepeatableRead)
            .read_only(true)
            .start()
            .map_err(io)?;
        let stage = tx.query_opt(
            "SELECT state,source_sha256,promotion_allowed FROM _stage_control WHERE id='source'",
            &[],
        ).map_err(io)?.ok_or_else(|| error("PG Runtime source writer not qualified"))?;
        if stage.get::<_, String>(0) != "QUALIFIED_WRITER"
            || stage.get::<_, String>(1) != self.config.source_sha256
            || !stage.get::<_, bool>(2)
        {
            return Err(error("PG Runtime source writer not qualified"));
        }
        crate::pg_admission::require_pg_writer_epoch(&mut tx, &self.config.source_sha256, false)
            .map_err(pg)?;
        let cursor_id = request.cursor.as_ref().map(|c| c.job_id.clone());
        let limit = i64::from(request.limit) + 1;
        // Job-wide Artifact inventory is useful for discovery, but result
        // availability belongs to the selected Attempt, not its history.
        // The terminal reason is a partial projection of exactly one coherent
        // JOB_TERMINAL event for that Attempt, never an exit-code inference.
        // The selected Attempt join is at most one row per Job (Attempt PK).
        // Filter and order depend only on Job; materialize limit+1 before
        // enriching it, then retain the same final order and null semantics.
        let rows=tx.query_typed(
            "WITH page AS MATERIALIZED (
                SELECT j.* FROM jobs j WHERE j.principal=$1
                AND ($2::text IS NULL OR j.client_request_id=$2::text)
                AND ($3::text IS NULL OR j.workspace_id=$3::text)
                AND ($4::bigint IS NULL OR (j.created_at_ms,j.job_id)<($4::bigint,$5::text))
                ORDER BY j.created_at_ms DESC,j.job_id DESC LIMIT $6
             )
             SELECT j.job_id,j.operation_digest,j.client_request_id,j.workspace_id,j.created_at_ms,
                j.desired_state,j.resolution,a.attempt_id,a.state,a.termination_intent,a.exit_code,
                a.started_at_ms,a.finished_at_ms,j.execution_plan_json,art.total,art.results,
                x.state AS allocation_state,
                CASE WHEN j.resolution IS NOT NULL AND a.state=j.resolution AND a.finished_at_ms IS NOT NULL
                THEN (SELECT CASE WHEN count(*)=1 AND count(*) FILTER (WHERE e.origin='SYSTEM_DERIVED' AND e.new_state=j.resolution)=1
                      THEN min(NULLIF(e.reason_code,'')) END
                      FROM job_events e WHERE e.job_id=j.job_id AND e.attempt_id=a.attempt_id AND e.event_type='JOB_TERMINAL')
                END,c.state AS capacity_state,a.result_digest,j.current_attempt_id,j.row_version,a.row_version,art.complete_digest,
                c.released_at_ms AS reservation_released_at,x.released_at_ms AS allocation_released_at
             FROM page j
             LEFT JOIN attempts a ON a.job_id=j.job_id AND a.attempt_id=
                CASE WHEN j.resolution IS NULL THEN j.current_attempt_id ELSE
                    (SELECT last.attempt_id FROM attempts last WHERE last.job_id=j.job_id
                     ORDER BY last.attempt_number DESC LIMIT 1) END
             LEFT JOIN concurrency_reservations c ON c.attempt_id=a.attempt_id
             LEFT JOIN job_allocations x ON x.attempt_id=a.attempt_id
             CROSS JOIN LATERAL (
                SELECT count(*) AS total,
                    count(*) FILTER(WHERE attempt_id=a.attempt_id AND kind='execution_result') AS results,
                    min(digest) FILTER(WHERE attempt_id=a.attempt_id AND kind='execution_result' AND NOT truncated) AS complete_digest
                FROM artifacts WHERE job_id=j.job_id
             ) art
             ORDER BY j.created_at_ms DESC,j.job_id DESC",
            &[
                (&principal, Type::TEXT),
                (&request.client_request_id, Type::TEXT),
                (&request.workspace_id, Type::TEXT),
                (&cursor_at, Type::INT8),
                (&cursor_id, Type::TEXT),
                (&limit, Type::INT8),
            ]
        ).map_err(io)?;
        tx.commit().map_err(io)?;
        let more = rows.len() > request.limit as usize;
        let mut jobs = Vec::new();
        for r in rows.iter().take(request.limit as usize) {
            jobs.push(self.project_job_list_row(r)?);
        }
        let next_cursor = if more {
            jobs.last()
                .map(|v| json!({"createdAtMs":v["createdAtMs"],"jobId":v["jobId"]}))
        } else {
            None
        };
        Ok(json!({"jobs":jobs,"nextCursor":next_cursor}))
    }
}
