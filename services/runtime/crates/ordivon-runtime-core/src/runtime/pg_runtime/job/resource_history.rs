//! Bounded advisory history from the existing committed PG Job and Artifact authority.
use super::*;
use crate::runtime::job_attempt_state::{JobIdentityContract, OperationIdentityBindings};
use crate::universal::{
    RunnerResourceReceipt, RESOURCE_RECEIPT_FILE, RESOURCE_RECEIPT_PROVIDER_LINUX_CGROUP_V2,
    RESOURCE_RECEIPT_SCHEMA_VERSION, RESOURCE_RECEIPT_SCOPE_ATTEMPT_CGROUP,
};
use serde_json::Value;

const MAX_HISTORY_JOBS: i64 = 32;
const MAX_HISTORY_READS: usize = 8;
const MAX_RECEIPT_BYTES: u64 = 4096;

// Limit the recent candidate window before joining terminal attempts. Query
// timeout also bounds a scan when a registry lacks a useful workspace index.
const HISTORY_SQL: &str = "WITH recent AS MATERIALIZED (
    SELECT job_id, resolution, execution_plan_json, execution_plan_digest,
           workspace_snapshot_json, current_attempt_id, created_at_ms,
           request_digest, operation_digest
      FROM jobs WHERE principal=$1 AND workspace_id=$2
     ORDER BY created_at_ms DESC,job_id DESC LIMIT $3
) SELECT j.job_id,a.attempt_id,a.launch_token_digest,j.execution_plan_json,
         j.execution_plan_digest,j.workspace_snapshot_json,r.artifact_id,r.digest,a.state,
         j.request_digest,j.operation_digest
    FROM recent j
    JOIN attempts a ON a.attempt_id=COALESCE(j.current_attempt_id,
         (SELECT last.attempt_id FROM attempts last WHERE last.job_id=j.job_id
          ORDER BY last.attempt_number DESC LIMIT 1)) AND a.job_id=j.job_id
    JOIN artifacts r ON r.job_id=j.job_id AND r.attempt_id=a.attempt_id
   WHERE j.resolution=a.state AND a.state IN ('succeeded','failed','timed_out')
     AND a.finished_at_ms IS NOT NULL AND a.result_digest IS NOT NULL
     AND r.kind='resource_receipt' AND r.relative_path=$4
     AND NOT r.truncated AND r.media_type='application/json' AND r.byte_length BETWEEN 1 AND 4096
     AND octet_length(j.execution_plan_json)<=262144
     AND octet_length(j.workspace_snapshot_json)<=262144
     ORDER BY j.created_at_ms DESC,j.job_id DESC";

// One-sided finite-sample order statistic under exchangeability.
// A rank beyond n means no finite distribution-free upper estimate.
fn upper_rank(n: usize, coverage_percent: usize) -> Option<usize> {
    if n == 0 || !(1..100).contains(&coverage_percent) {
        return None;
    }
    let rank = n
        .checked_add(1)?
        .checked_mul(coverage_percent)?
        .div_ceil(100);
    (rank <= n).then_some(rank)
}

#[derive(Debug, serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub(in crate::runtime::pg_runtime) struct ResourceCalibration {
    policy: &'static str,
    baseline_bytes: u64,
    pub(in crate::runtime::pg_runtime) memory_bytes: u64,
    samples: Vec<HistorySample>,
    empirical_p90_bytes: Option<u64>,
    finite_rank_90: Option<usize>,
    finite_rank_95: Option<usize>,
}

impl ResourceCalibration {
    // No selected evidence means no change of operation identity. Keep
    // cold-start and unavailable-history Jobs compatible with v4.
    pub(in crate::runtime::pg_runtime) fn has_evidence(&self) -> bool {
        !self.samples.is_empty()
    }
}

#[derive(Debug, serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct HistorySample {
    job_id: String,
    attempt_id: String,
    artifact_digest: String,
    plan_digest: String,
    operation_digest: String,
    observed_bytes: u64,
    censored: bool,
}

fn summarize(baseline: u64, samples: Vec<HistorySample>) -> ResourceCalibration {
    let memory_bytes = estimate_memory(
        baseline,
        samples.iter().map(|s| (s.observed_bytes, s.censored)),
    );
    let mut clean: Vec<u64> = samples
        .iter()
        .filter(|s| !s.censored)
        .map(|s| s.observed_bytes)
        .collect();
    clean.sort_unstable();
    let empirical_p90_bytes = clean
        .len()
        .checked_mul(9)
        .map(|n| n.div_ceil(10))
        .and_then(|rank| rank.checked_sub(1))
        .and_then(|i| clean.get(i))
        .copied();
    // Censored observations invalidate the uncensored rank argument. Even
    // a finite rank is only diagnostic: exchangeability is not established.
    let all_uncensored = clean.len() == samples.len();
    ResourceCalibration {
        policy: "qualified_peak_v1_upward_from_baseline",
        baseline_bytes: baseline,
        memory_bytes,
        empirical_p90_bytes,
        finite_rank_90: all_uncensored
            .then(|| upper_rank(clean.len(), 90))
            .flatten(),
        finite_rank_95: all_uncensored
            .then(|| upper_rank(clean.len(), 95))
            .flatten(),
        samples,
    }
}

#[cfg(test)]
fn research_upper_95(samples: &[u64], censored: bool, exchangeable: bool) -> Option<u64> {
    if censored || !exchangeable {
        return None;
    }
    let rank = upper_rank(samples.len(), 95)?;
    let mut sorted = samples.to_vec();
    sorted.sort_unstable();
    sorted.get(rank - 1).copied()
}

pub(in crate::runtime::pg_runtime) fn resource_operation_digest(
    request: &str,
    plan: &str,
    provider: &str,
    snapshot: &Value,
) -> Option<String> {
    let calibration_digest = match snapshot.get("resourceCalibration") {
        Some(value) if value.is_object() => {
            Some(universal::sha256_bytes(&serde_json::to_vec(value).ok()?))
        }
        Some(_) => return None,
        None => None,
    };
    Some(JobIdentityContract::operation_digest(
        request,
        plan,
        match calibration_digest.as_deref() {
            Some(calibration_digest) => {
                OperationIdentityBindings::ProviderWithResourceCalibration {
                    provider_digest: provider,
                    calibration_digest,
                }
            }
            None => OperationIdentityBindings::Provider {
                provider_digest: provider,
            },
        },
    ))
}

fn same_workload(a: &Value, b: &Value) -> bool {
    let mut a = a.clone();
    let mut b = b.clone();
    let memory = "/budget/scheduling/resources/memoryBytes";
    for plan in [&mut a, &mut b] {
        let Some(value) = plan.pointer_mut(memory) else {
            return false;
        };
        if value.as_u64().is_none() {
            return false;
        }
        *value = 0.into();
    }
    a == b
}

// Observations are estimates, not capacity guarantees. Never reduce an
// existing request, and treat censored samples as lower bounds with larger
// headroom. u128 avoids overflow when adding the safety margin.
fn estimate_memory(baseline: u64, samples: impl IntoIterator<Item = (u64, bool)>) -> u64 {
    samples
        .into_iter()
        .fold(baseline, |estimate, (peak, censored)| {
            let numerator = if censored { 3u128 } else { 5u128 };
            let denominator = if censored { 2u128 } else { 4u128 };
            let padded = (u128::from(peak) * numerator).div_ceil(denominator);
            estimate.max(padded.min(i64::MAX as u128) as u64)
        })
}

fn receipt_memory(
    bytes: &[u8],
    job: &str,
    attempt: &str,
    token: &str,
    succeeded: bool,
) -> Option<(u64, bool)> {
    let receipt: RunnerResourceReceipt = serde_json::from_slice(bytes).ok()?;
    if receipt.schema_version != RESOURCE_RECEIPT_SCHEMA_VERSION
        || receipt.task_id != attempt
        || receipt.attempt_id != attempt
        || receipt.job_id != job
        || receipt.launch_token_digest != token
        || receipt.scope != RESOURCE_RECEIPT_SCOPE_ATTEMPT_CGROUP
        || receipt.provider != RESOURCE_RECEIPT_PROVIDER_LINUX_CGROUP_V2
        || receipt.memory.peak_bytes == 0
    {
        return None;
    }
    let events = receipt.memory.events;
    Some((
        receipt
            .memory
            .peak_bytes
            .saturating_add(receipt.memory.swap_peak_bytes.unwrap_or(0)),
        // A missing swap measurement is an incomplete lower-bound sample,
        // not evidence that no swap was used.
        !succeeded
            || receipt.memory.swap_peak_bytes.is_none()
            || events.high > 0
            || events.max > 0
            || events.oom > 0
            || events.oom_kill > 0,
    ))
}

impl PgRuntime {
    // Runs only before a new plan is committed, never on idempotent replay.
    // History is optional and cannot authorize execution or rewrite evidence.
    pub(in crate::runtime::pg_runtime) fn calibrate_unbounded_memory(
        &self,
        db: &mut PgAdmissionStore,
        plan: &RuntimeExecutionPlan,
        provider_digest: &str,
    ) -> Option<ResourceCalibration> {
        let baseline = plan.budget.scheduling.as_ref()?.resources.memory_bytes;
        if plan.budget.memory_max_bytes.is_some() || plan.workspace_source_digest.is_none() {
            return None;
        }
        let encoded = serde_json::to_vec(plan).ok()?;
        if encoded.len() > 262144 {
            return None;
        }
        let current: Value = serde_json::from_slice(&encoded).ok()?;
        // A separate short read-only transaction bounds advisory PG work;
        // a timeout cannot poison the subsequent new-admission transaction.
        let rows = {
            let mut tx = db.client.transaction().ok()?;
            tx.batch_execute("SET TRANSACTION READ ONLY; SET LOCAL statement_timeout='100ms'")
                .ok()?;
            let rows = tx
                .query(
                    HISTORY_SQL,
                    &[
                        &plan.principal,
                        &plan.workspace_id,
                        &MAX_HISTORY_JOBS,
                        &RESOURCE_RECEIPT_FILE,
                    ],
                )
                .ok()?;
            tx.commit().ok()?;
            rows
        };
        let mut samples = Vec::new();
        let mut reads = 0;
        for row in rows {
            let raw: String = row.get(3);
            let plan_digest: String = row.get(4);
            if universal::sha256_bytes(raw.as_bytes()) != plan_digest {
                continue;
            }
            let Ok(prior) = serde_json::from_str::<Value>(&raw) else {
                continue;
            };
            if !same_workload(&current, &prior) {
                continue;
            }
            let snapshot: String = row.get(5);
            let Ok(snapshot) = serde_json::from_str::<Value>(&snapshot) else {
                continue;
            };
            if snapshot
                .pointer("/executionProvider/executableDigest")
                .and_then(Value::as_str)
                != Some(provider_digest)
            {
                continue;
            }
            // A normalized workload match is only advisory. Rebind the
            // original, unnormalized plan to the committed PG operation
            // before consuming any receipt. Reuse the native v4 identity.
            let request_digest: String = row.get(9);
            let operation_digest: String = row.get(10);
            if resource_operation_digest(&request_digest, &plan_digest, provider_digest, &snapshot)
                .as_deref()
                != Some(operation_digest.as_str())
            {
                continue;
            }
            let job: String = row.get(0);
            let attempt: String = row.get(1);
            let token: String = row.get(2);
            let artifact_id: String = row.get(6);
            let digest: String = row.get(7);
            let state: String = row.get(8);
            if artifact_id != format!("{attempt}.resource-receipt") {
                continue;
            }
            if reads == MAX_HISTORY_READS {
                break;
            }
            reads += 1;
            // Reuse the existing authorized, no-follow, exact byte reader.
            let Ok(content) = self.read_artifact_content_in_store(
                db,
                &plan.principal,
                &ArtifactContentRequest {
                    schema_version: 1,
                    job_id: job.clone(),
                    artifact_id,
                    max_bytes: MAX_RECEIPT_BYTES,
                },
            ) else {
                continue;
            };
            if content.metadata.truncated || content.metadata.digest != digest {
                continue;
            }
            if let Some(sample) =
                receipt_memory(&content.bytes, &job, &attempt, &token, state == "succeeded")
            {
                samples.push(HistorySample {
                    job_id: job,
                    attempt_id: attempt,
                    artifact_digest: digest,
                    plan_digest,
                    operation_digest,
                    observed_bytes: sample.0,
                    censored: sample.1,
                });
            }
        }
        Some(summarize(baseline, samples))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finite_sample_upper_rank_never_invents_tail_coverage() {
        assert_eq!(upper_rank(0, 95), None);
        assert_eq!(upper_rank(8, 95), None);
        assert_eq!(upper_rank(8, 90), None);
        assert_eq!(upper_rank(9, 90), Some(9));
        assert_eq!(upper_rank(18, 95), None);
        assert_eq!(upper_rank(19, 95), Some(19));
        assert_eq!(upper_rank(39, 95), Some(38));
        assert_eq!(upper_rank(19, 100), None);
    }

    #[test]
    fn qualified_peak_only_raises_estimate_and_censored_samples_add_headroom() {
        assert_eq!(estimate_memory(128, []), 128);
        assert_eq!(estimate_memory(128, [(100, false)]), 128);
        assert_eq!(estimate_memory(128, [(160, false)]), 200);
        assert_eq!(estimate_memory(128, [(160, false), (200, true)]), 300);
        assert_eq!(estimate_memory(512, [(200, true)]), 512);
        assert_eq!(estimate_memory(128, [(u64::MAX, true)]), i64::MAX as u64);
    }

    #[test]
    fn missing_swap_observation_is_not_a_complete_memory_sample() {
        let mut value = serde_json::json!({
            "schemaVersion":1,"taskId":"attempt","attemptId":"attempt",
            "jobId":"job","launchTokenDigest":"token","observedUnixMs":1,
            "scope":"attempt_cgroup_including_runner","provider":"linux_cgroup_v2",
            "cpu":{"usageUsec":1,"userUsec":1,"systemUsec":0},
            "memory":{"peakBytes":160,"swapPeakBytes":0,
                "events":{"low":0,"high":0,"max":0,"oom":0,"oomKill":0}},
            "io":{"readBytes":0,"writeBytes":0,"readOps":0,"writeOps":0,"discardBytes":0,"discardOps":0}
        });
        let sample = |v: &Value| {
            receipt_memory(
                &serde_json::to_vec(v).unwrap(),
                "job",
                "attempt",
                "token",
                true,
            )
            .unwrap()
        };
        assert_eq!(sample(&value), (160, false));
        value["memory"]
            .as_object_mut()
            .unwrap()
            .remove("swapPeakBytes");
        assert_eq!(sample(&value), (160, true));
        assert_eq!(estimate_memory(128, [sample(&value)]), 240);
        value["memory"]["swapPeakBytes"] = Value::Null;
        assert_eq!(sample(&value), (160, true));
        value["memory"]["swapPeakBytes"] = 40.into();
        assert_eq!(sample(&value), (200, false));
        assert_eq!(estimate_memory(128, [sample(&value)]), 250);
        value["memory"]["events"]["max"] = 1.into();
        assert_eq!(sample(&value), (200, true));
    }

    #[test]
    fn empty_history_must_not_create_a_new_operation_identity() {
        let empty = summarize(128, vec![]);
        assert!(!empty.has_evidence());
        let selected = summarize(
            128,
            vec![HistorySample {
                job_id: "job".into(),
                attempt_id: "attempt".into(),
                artifact_digest: "artifact".into(),
                plan_digest: "plan".into(),
                operation_digest: "operation".into(),
                observed_bytes: 1,
                censored: false,
            }],
        );
        assert!(selected.has_evidence());
        assert_eq!(selected.memory_bytes, 128);
    }

    #[test]
    fn resource_operation_binds_selected_sample_provenance() {
        let a = serde_json::json!({"resourceCalibration":{"memoryBytes":200,"samples":[{"artifactDigest":"sha256:a"}]}});
        let mut b = a.clone();
        b["resourceCalibration"]["samples"][0]["artifactDigest"] = "sha256:b".into();
        let old = resource_operation_digest("request", "plan", "provider", &serde_json::json!({}))
            .unwrap();
        assert_eq!(
            old,
            JobIdentityContract::operation_digest(
                "request",
                "plan",
                OperationIdentityBindings::Provider {
                    provider_digest: "provider"
                }
            )
        );
        let bound = resource_operation_digest("request", "plan", "provider", &a).unwrap();
        assert_ne!(bound, old);
        assert_ne!(
            Some(bound),
            resource_operation_digest("request", "plan", "provider", &b)
        );
        assert_eq!(
            resource_operation_digest(
                "request",
                "plan",
                "provider",
                &serde_json::json!({"resourceCalibration":null})
            ),
            None
        );
    }

    #[test]
    fn qualified_research_rank_does_not_hide_censoring_or_drift() {
        assert_eq!(research_upper_95(&[160; 18], false, true), None);
        assert_eq!(research_upper_95(&[160; 19], true, true), None);
        assert_eq!(research_upper_95(&[160; 19], false, false), None);
        assert_eq!(research_upper_95(&[160; 19], false, true), Some(160));
        let mut samples = [160; 20];
        samples[19] = 320;
        assert_eq!(research_upper_95(&samples, false, true), Some(320));
    }

    #[test]
    fn history_matching_excludes_every_plan_dimension_except_memory_estimate() {
        let a = serde_json::json!({"budget":{"scheduling":{"resources":{"memoryBytes":128,"cpuMillis":100}}},"args":["a"],"workspaceSourceDigest":"sha256:one"});
        let mut b = a.clone();
        b["budget"]["scheduling"]["resources"]["memoryBytes"] = 256.into();
        assert!(same_workload(&a, &b));
        b["args"] = serde_json::json!(["b"]);
        assert!(!same_workload(&a, &b));
        b = a.clone();
        b["workspaceSourceDigest"] = "sha256:two".into();
        assert!(!same_workload(&a, &b));
        b = a.clone();
        b["budget"]["scheduling"]["resources"]["cpuMillis"] = 200.into();
        assert!(!same_workload(&a, &b));
        assert!(!same_workload(&a, &serde_json::json!({})));
    }
}
