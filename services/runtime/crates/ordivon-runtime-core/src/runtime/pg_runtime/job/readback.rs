//! Projection-only Job inspection; no new dispatch, reconciliation or native effect.
use super::*;
impl PgRuntime {
    /// Projection only: never calls reconciliation or the OS execution provider.
    pub fn get(
        &self,
        principal: &str,
        job: &str,
        event_limit: u32,
    ) -> RuntimeResult<RuntimeJobInspection> {
        self.get_with_artifact(principal, job, event_limit, None)
            .map(|(inspection, _)| inspection)
    }

    pub fn get_with_artifact(
        &self,
        principal: &str,
        job: &str,
        event_limit: u32,
        kind: Option<&str>,
    ) -> RuntimeResult<(RuntimeJobInspection, Option<PgArtifactMatch>)> {
        crate::runtime::validate_logical_id(job, "jobId")?;
        if !(1..=MAX_INSPECTION_EVENT_LIMIT).contains(&event_limit) {
            return Err(RuntimeError::invalid(
                "event limit out of range",
                "eventLimit",
            ));
        }
        let mut db = self.store()?;
        let mut tx = db
            .client
            .build_transaction()
            .isolation_level(postgres::IsolationLevel::RepeatableRead)
            .read_only(true)
            .start()
            .map_err(pg_read_error)?;
        // Authorize the same repeatable-read cut used by the claim, plan and manifest.
        // A qualified Job selects exactly one Attempt. A second row means omitted history.
        let row = tx
            .query_opt(
                "SELECT principal,client_request_id,created_at_ms,workspace_id,
                    EXISTS(SELECT 1 FROM attempts WHERE job_id=$1 OFFSET 1) AS history
                 FROM jobs WHERE job_id=$1",
                &[&job],
            )
            .map_err(pg_read_error)?;
        let j = Self::owned_job(row, principal)?;
        let (snapshot, manifest) = self.qualified_job(&mut tx, job)?;
        let (a, p, operation, exit) = self.readback_attempt(&mut tx, &snapshot)?;
        if j.get::<_, &str>("workspace_id") != p.workspace_id {
            return Err(RuntimeError::new(
                RuntimeErrorCode::ReconciliationRequired,
                "PG Job and execution plan disagree on Workspace identity",
                Some("workspaceId"),
                false,
            )
            .with_operation_id(job));
        }
        let (artifacts, current) = read_artifact_summary(&mut tx, job, &snapshot.attempt_id)?;
        let created = j.get::<_, i64>("created_at_ms") as u64;
        let (episodes, timeline, events_truncated) =
            event_projection::read_job_events(&mut tx, job, created, event_limit)?;
        let selected = kind.map(|k| match snapshot.resolution {
            None => PgArtifactMatch::Pending,
            Some(_) => match_artifact(manifest, &snapshot.attempt_id, k),
        });
        tx.commit().map_err(pg_read_error)?;
        let settlement = PgSettlement::qualify(
            &snapshot,
            current.results,
            current.complete_digest.as_deref(),
        );
        let inspection = RuntimeJobInspection {
            schema_version: 2,
            generated_at_ms: now()? as u64,
            migration_version: 0,
            job: RuntimeInspectionJob {
                job_id: job.into(),
                client_request_id: j.get("client_request_id"),
                operation_digest: operation,
                workspace_id: p.workspace_id,
                source_revision: p.source_revision,
                workspace_source_digest: p.workspace_source_digest,
                created_at_ms: created,
                desired_state: if snapshot.desired_state == "run" {
                    JobDesiredState::Run
                } else {
                    JobDesiredState::Cancelled
                },
                resolution: settlement.resolution(),
                mechanically_converged: settlement.mechanically_converged(),
                semantic_completion_evaluated: false,
            },
            attempts: vec![RuntimeInspectionAttempt {
                attempt_id: a.attempt_id,
                attempt_number: a.attempt_number,
                state: a.state,
                termination_intent: a.termination_intent,
                created_at_ms: a.created_at_ms,
                // Same committed Attempt snapshot as the terminal facts.
                // Runner binding is an observation, not physical process start.
                started_at_ms: snapshot.started_at_ms.and_then(|v| u64::try_from(v).ok()),
                finished_at_ms: snapshot.finished_at_ms.map(|v| v as u64),
                // Do not invent physical duration from mixed clock semantics.
                duration_ms: None,
                exit_code: exit,
                result_available: settlement.result_available(),
                reservation_state: ReservationState::parse(&snapshot.reservation_state)?,
                reservation_release_reason: None,
                conditions: vec![],
                artifact_count: current.count,
                artifact_bytes: current.bytes,
                truncated_artifacts: current.truncated,
            }],
            attempts_truncated: j.get("history"),
            artifacts,
            episodes,
            timeline,
            events_truncated,
        };
        Ok((inspection, selected))
    }
}

// The summary spans all Attempts. Only the selected Attempt's validated
// terminal manifest can supply identity. Never select an arbitrary first row.
fn match_artifact(
    manifest: Vec<PgArtifactRegistration>,
    attempt: &str,
    kind: &str,
) -> PgArtifactMatch {
    let mut matches = manifest.into_iter().filter(|a| a.kind == kind);
    match (matches.next(), matches.next()) {
        (None, _) => PgArtifactMatch::Missing,
        (Some(_), Some(_)) => PgArtifactMatch::Ambiguous,
        (Some(a), None) => PgArtifactMatch::Unique(ArtifactDescriptor {
            artifact_id: a.artifact_id,
            attempt_id: attempt.into(),
            kind: a.kind,
            digest: a.digest,
            retained_bytes: a.byte_length as u64,
            dropped_bytes: None,
            truncated: a.truncated,
        }),
    }
}

struct AttemptArtifacts {
    count: u64,
    bytes: u64,
    truncated: u64,
    results: i64,
    complete_digest: Option<String>,
}

// Count and classification are observations of the same statement snapshot.
// The empty grouping set guarantees a zero total even without any artifacts.
fn read_artifact_summary(
    client: &mut impl postgres::GenericClient,
    job: &str,
    attempt: &str,
) -> RuntimeResult<(RuntimeInspectionArtifactSummary, AttemptArtifacts)> {
    let rows = client
        .query(
            "SELECT kind,count(*),COALESCE(sum(byte_length),0)::bigint,
                    count(*) FILTER(WHERE truncated),GROUPING(kind),
                    count(*) FILTER(WHERE attempt_id=$2),
                    COALESCE(sum(byte_length) FILTER(WHERE attempt_id=$2),0)::bigint,
                    count(*) FILTER(WHERE attempt_id=$2 AND truncated),
                    count(*) FILTER(WHERE attempt_id=$2 AND kind='execution_result'),
                    min(digest) FILTER(WHERE attempt_id=$2 AND kind='execution_result' AND NOT truncated)
             FROM artifacts WHERE job_id=$1
             GROUP BY GROUPING SETS ((),(kind))",
            &[&job,&attempt],
        )
        .map_err(pg_read_error)?;
    let mut total = None;
    let mut by_kind = std::collections::BTreeMap::new();
    for row in rows {
        let count = row.get::<_, i64>(1) as u64;
        if row.get::<_, i32>(4) == 1 {
            total = Some((
                count,
                row.get::<_, i64>(2) as u64,
                row.get::<_, i64>(3) as u64,
                AttemptArtifacts {
                    count: row.get::<_, i64>(5) as u64,
                    bytes: row.get::<_, i64>(6) as u64,
                    truncated: row.get::<_, i64>(7) as u64,
                    results: row.get(8),
                    complete_digest: row.get(9),
                },
            ));
        } else {
            by_kind.insert(row.get::<_, String>(0), count);
        }
    }
    let (count, bytes, truncated, current) =
        total.ok_or_else(|| error("missing artifact summary"))?;
    Ok((
        RuntimeInspectionArtifactSummary {
            count,
            bytes,
            truncated,
            by_kind,
        },
        current,
    ))
}

#[cfg(test)]
mod artifact_summary_tests {
    use super::*;

    #[test]
    fn qualified_manifest_selection_depends_on_cardinality_not_order() {
        for n in 0..=6 {
            for mask in 0..1usize << n {
                let manifest: Vec<_> = (0..n)
                    .map(|i| PgArtifactRegistration {
                        artifact_id: format!("id-{i}"),
                        kind: (if mask & (1 << i) == 0 {
                            "stderr"
                        } else {
                            "stdout"
                        })
                        .into(),
                        relative_path: format!("p-{i}"),
                        digest: format!("sha256:{i:064x}"),
                        media_type: "text/plain".into(),
                        byte_length: i,
                        truncated: i & 1 == 0,
                        created_at_ms: i,
                    })
                    .collect();
                for rows in [manifest.clone(), manifest.into_iter().rev().collect()] {
                    match (mask.count_ones(), match_artifact(rows, "attempt", "stdout")) {
                        (0, PgArtifactMatch::Missing) | (2.., PgArtifactMatch::Ambiguous) => {}
                        (1, PgArtifactMatch::Unique(a)) => {
                            let i = mask.trailing_zeros();
                            assert_eq!(a.attempt_id, "attempt");
                            assert_eq!(a.artifact_id, format!("id-{i}"));
                            assert_eq!(a.digest, format!("sha256:{i:064x}"));
                            assert_eq!(a.retained_bytes, u64::from(i));
                            assert_eq!(a.truncated, i & 1 == 0);
                        }
                        other => panic!("unexpected selection: {other:?}"),
                    }
                }
            }
        }
    }

    #[test]
    #[ignore = "requires isolated native PostgreSQL fixture"]
    fn pg18_job_artifact_summary_groups_and_total_agree() {
        let dsn = std::env::var("ORDIVON_PG_TEST_DSN").expect("disposable PG DSN");
        let mut db = postgres::Client::connect(&dsn, postgres::NoTls).unwrap();
        db.batch_execute(
            "CREATE TEMP TABLE artifacts(job_id text NOT NULL, attempt_id text NOT NULL, digest text NOT NULL, kind text NOT NULL,
                byte_length bigint NOT NULL CHECK(byte_length>=0), truncated boolean NOT NULL);
             INSERT INTO artifacts VALUES
                ('j','a','d','stdout',0,false),('j','b','d','stdout',12,true),('j','a','d','stderr',3,false),
                ('other','c','d','stdout',99,true);",
        )
        .unwrap();
        let (got, current) = read_artifact_summary(&mut db, "j", "a").unwrap();
        assert_eq!((current.count, current.bytes, current.truncated), (2, 3, 0));
        assert_eq!((got.count, got.bytes, got.truncated), (3, 15, 1));
        assert_eq!(got.by_kind.get("stdout"), Some(&2));
        assert_eq!(got.by_kind.get("stderr"), Some(&1));
        assert_eq!(got.by_kind.values().sum::<u64>(), got.count);
        let (empty, _) = read_artifact_summary(&mut db, "missing", "a").unwrap();
        assert_eq!((empty.count, empty.bytes, empty.truncated), (0, 0, 0));
        assert!(empty.by_kind.is_empty());
    }
}
