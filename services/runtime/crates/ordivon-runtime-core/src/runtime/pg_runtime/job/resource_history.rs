//! Bounded advisory history from the existing committed PG Job and Artifact authority.
use super::*;
use crate::universal::{
    RunnerResourceReceipt, RESOURCE_RECEIPT_FILE, RESOURCE_RECEIPT_PROVIDER_LINUX_CGROUP_V2,
    RESOURCE_RECEIPT_SCHEMA_VERSION, RESOURCE_RECEIPT_SCOPE_ATTEMPT_CGROUP,
};
use serde_json::Value;
use std::path::Path;

const MAX_HISTORY_JOBS: i64 = 32;
const MAX_RELOCATED_HISTORY_JOBS: i64 = 128;
const MAX_HISTORY_READS: usize = 8;
const MAX_RECEIPT_BYTES: u64 = 4096;

// Limit the recent candidate window before joining terminal attempts. Query
// timeout also bounds a scan when a registry lacks a useful workspace index.
const HISTORY_SQL: &str = "WITH recent AS MATERIALIZED (
    (SELECT job_id, resolution, execution_plan_json, execution_plan_digest,
            workspace_snapshot_json, current_attempt_id, created_at_ms
       FROM jobs WHERE principal=$1 AND workspace_id=$2
      ORDER BY created_at_ms DESC,job_id DESC LIMIT $3)
    UNION ALL
    (SELECT job_id, resolution, execution_plan_json, execution_plan_digest,
            workspace_snapshot_json, current_attempt_id, created_at_ms
       FROM jobs WHERE principal=$1 AND workspace_id<>$2
      ORDER BY created_at_ms DESC,job_id DESC LIMIT $5)
) SELECT j.job_id,a.attempt_id,a.launch_token_digest,j.execution_plan_json,
         j.execution_plan_digest,j.workspace_snapshot_json,r.artifact_id,r.digest,a.state
    FROM recent j
    JOIN LATERAL (SELECT * FROM attempts WHERE job_id=j.job_id
                  ORDER BY attempt_number DESC LIMIT 1) a ON true
    JOIN artifacts r ON r.job_id=j.job_id AND r.attempt_id=a.attempt_id
   WHERE j.resolution=a.state AND a.state IN ('succeeded','failed','timed_out')
     AND (j.current_attempt_id IS NULL OR j.current_attempt_id=a.attempt_id)
     AND a.finished_at_ms IS NOT NULL AND a.result_digest IS NOT NULL
     AND r.kind='resource_receipt' AND r.relative_path=$4
     AND NOT r.truncated AND r.media_type='application/json' AND r.byte_length BETWEEN 1 AND 4096
     AND octet_length(j.execution_plan_json)<=262144
     AND octet_length(j.workspace_snapshot_json)<=262144
     ORDER BY j.created_at_ms DESC,j.job_id DESC";

fn same_workload(a: &Value, b: &Value, cache_root: &Path) -> bool {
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
    if a == b {
        return true;
    }
    // Relocation is an advisory memory-estimate equivalence only, never
    // execution identity or authorization. Keep all caller-controlled data
    // and the complete committed source digest exact. Scoped readsets do
    // not qualify for relocation: unseen source could differ.
    if a["workspaceId"] == b["workspaceId"] {
        return false;
    }
    normalize_relocation(&mut a, cache_root).is_some()
        && normalize_relocation(&mut b, cache_root).is_some()
        && a == b
}

fn normalize_relocation(plan: &mut Value, cache_root: &Path) -> Option<()> {
    if plan["executionProfile"] != "trusted_local"
        || plan["executionTarget"] != "local_linux"
        || plan["workspaceSourceDigest"].as_str()?.is_empty()
        || plan
            .pointer("/budget/scheduling/workspaceAccess/readPaths")
            .is_some_and(|paths| paths.as_array().is_none_or(|paths| !paths.is_empty()))
    {
        return None;
    }
    let id = plan["workspaceId"].as_str()?.to_owned();
    let mut components = Path::new(&id).components();
    if !matches!(components.next(), Some(std::path::Component::Normal(_)))
        || components.next().is_some()
        || id.is_empty()
    {
        return None;
    }
    let root = std::path::PathBuf::from(plan["workspacePath"].as_str()?);
    if !root.is_absolute() {
        return None;
    }
    let cache = cache_root.join(id);
    let normalize_command = |command: &mut Value| -> Option<()> {
        let cwd = Path::new(command["cwd"].as_str()?);
        let relative = cwd.strip_prefix(&root).ok()?;
        if relative
            .components()
            .any(|part| !matches!(part, std::path::Component::Normal(_)))
        {
            return None;
        }
        command["cwd"] = relative.to_str()?.into();
        if let Some(env) = command.get_mut("env") {
            let env = env.as_object_mut()?;
            // These are exactly the private generated cache locations of
            // pg_workspace_tool_environment. Preserve arbitrary env values.
            for (name, expected) in [
                ("XDG_CACHE_HOME", cache.clone()),
                ("PYTHONPYCACHEPREFIX", cache.join("python-bytecode")),
                ("RUFF_CACHE_DIR", cache.join("ruff")),
            ] {
                if let Some(value) = env.get_mut(name) {
                    if value.as_str() == expected.to_str() {
                        *value = serde_json::json!({"relocatedWorkspaceCache":name});
                    }
                }
            }
        }
        Some(())
    };
    normalize_command(plan)?;
    if let Some(steps) = plan.get_mut("steps") {
        for step in steps.as_array_mut()? {
            normalize_command(step)?;
        }
    }
    plan["workspaceId"] = Value::Null;
    plan["workspacePath"] = Value::Null;
    Some(())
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
        !succeeded || events.high > 0 || events.max > 0 || events.oom > 0 || events.oom_kill > 0,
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
    ) -> Option<u64> {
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
                        &MAX_RELOCATED_HISTORY_JOBS,
                    ],
                )
                .ok()?;
            tx.commit().ok()?;
            rows
        };
        let mut samples = Vec::new();
        let mut reads = 0;
        let cache = self
            .config
            .executor
            .workspace_cache_path(&plan.workspace_id);
        let cache_root = cache.parent()?;
        for row in rows {
            let raw: String = row.get(3);
            let digest: String = row.get(4);
            if universal::sha256_bytes(raw.as_bytes()) != digest {
                continue;
            }
            let Ok(prior) = serde_json::from_str::<Value>(&raw) else {
                continue;
            };
            if !same_workload(&current, &prior, cache_root) {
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
            let Ok(content) = self.read_artifact_content(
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
                samples.push(sample);
            }
        }
        Some(estimate_memory(baseline, samples))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
    fn relocation_reuses_history_without_equating_different_source_or_work() {
        let a = serde_json::json!({
            "workspaceId":"old","workspacePath":"/tmp/old","cwd":"/tmp/old/sub",
            "workspaceSourceDigest":"sha256:one","sourceRevision":"same",
            "executionProfile":"trusted_local","executionTarget":"local_linux",
            "budget":{"scheduling":{"resources":{"memoryBytes":128,"cpuMillis":100}}},
            "args":["train.py"],"env":{"USER_OPTION":"unchanged","XDG_CACHE_HOME":"/tmp/cache/old",
                "PYTHONPYCACHEPREFIX":"/tmp/cache/old/python-bytecode","RUFF_CACHE_DIR":"/tmp/cache/old/ruff"}
        });
        let mut b = a.clone();
        b["workspaceId"] = "new".into();
        b["workspacePath"] = "/tmp/new".into();
        b["cwd"] = "/tmp/new/sub".into();
        b["env"]["XDG_CACHE_HOME"] = "/tmp/cache/new".into();
        b["env"]["PYTHONPYCACHEPREFIX"] = "/tmp/cache/new/python-bytecode".into();
        b["env"]["RUFF_CACHE_DIR"] = "/tmp/cache/new/ruff".into();
        assert!(same_workload(&a, &b, Path::new("/tmp/cache")));
        b["cwd"] = "/tmp/new/other".into();
        assert!(!same_workload(&a, &b, Path::new("/tmp/cache")));
        b["cwd"] = "/tmp/new/sub".into();
        b["workspaceSourceDigest"] = "sha256:two".into();
        assert!(!same_workload(&a, &b, Path::new("/tmp/cache")));
        b["workspaceSourceDigest"] = "sha256:one".into();
        b["args"] = serde_json::json!(["different.py"]);
        assert!(!same_workload(&a, &b, Path::new("/tmp/cache")));
        b["args"] = a["args"].clone();
        b["env"]["USER_OPTION"] = "changed".into();
        assert!(!same_workload(&a, &b, Path::new("/tmp/cache")));
        b["env"]["USER_OPTION"] = "unchanged".into();
        b["cwd"] = "/tmp/new-other/sub".into();
        assert!(!same_workload(&a, &b, Path::new("/tmp/cache")));
        b["cwd"] = "/tmp/new/sub".into();
        b["env"]["XDG_CACHE_HOME"] = "/tmp/custom".into();
        assert!(!same_workload(&a, &b, Path::new("/tmp/cache")));
    }

    #[test]
    fn history_matching_excludes_every_plan_dimension_except_memory_estimate() {
        let a = serde_json::json!({"budget":{"scheduling":{"resources":{"memoryBytes":128,"cpuMillis":100}}},"args":["a"],"workspaceSourceDigest":"sha256:one"});
        let mut b = a.clone();
        b["budget"]["scheduling"]["resources"]["memoryBytes"] = 256.into();
        assert!(same_workload(&a, &b, Path::new("/tmp/cache")));
        b["args"] = serde_json::json!(["b"]);
        assert!(!same_workload(&a, &b, Path::new("/tmp/cache")));
        b = a.clone();
        b["workspaceSourceDigest"] = "sha256:two".into();
        assert!(!same_workload(&a, &b, Path::new("/tmp/cache")));
        b = a.clone();
        b["budget"]["scheduling"]["resources"]["cpuMillis"] = 200.into();
        assert!(!same_workload(&a, &b, Path::new("/tmp/cache")));
        assert!(!same_workload(
            &a,
            &serde_json::json!({}),
            Path::new("/tmp/cache")
        ));
    }
}
