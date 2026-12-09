//! Read-only pressure planning. Reclaim authority remains with the native
//! Workspace/Claim/Job lifecycle, never with this observation.
use super::workspace_headroom::filesystem_available_bytes;
use serde_json::{json, Value};
use std::path::Path;

fn integer(value: &Value, key: &str) -> Result<u64, String> {
    value[key]
        .as_u64()
        .ok_or_else(|| format!("{key} must be a nonnegative integer"))
}

fn positive(value: &Value, key: &str) -> Result<u64, String> {
    integer(value, key).and_then(|n| {
        if n > 0 {
            Ok(n)
        } else {
            Err(format!("{key} must be positive"))
        }
    })
}

/// A physical observation and pure decision; no database, state-file writes,
/// reclaim, or release effects are admitted through this function.
pub fn observe_storage_pressure(request: &Value) -> Result<Value, String> {
    let policy = &request["policy"];
    if policy["schemaVersion"].as_u64() != Some(1) {
        return Err("unsupported pressure policy schemaVersion".into());
    }
    let path = policy["hostStoragePath"]
        .as_str()
        .map(Path::new)
        .filter(|p| p.is_absolute() && p.is_dir())
        .ok_or("hostStoragePath must be an existing absolute directory")?;
    let free = filesystem_available_bytes(path).map_err(|e| e.to_string())?;
    plan(request, free)
}

fn plan(request: &Value, free: u64) -> Result<Value, String> {
    let now = integer(request, "nowMs")?;
    let policy = &request["policy"];
    let state = &request["state"];
    let registry = &request["registry"];
    if !state.is_object() || !registry.is_object() {
        return Err("pressure state and registry must be objects".into());
    }
    let hard = positive(policy, "hardFloorBytes")?;
    let soft = positive(policy, "softTriggerBytes")?;
    if soft <= hard {
        return Err("softTriggerBytes must exceed hardFloorBytes".into());
    }
    let horizon = positive(policy, "reactionHorizonSeconds")?;
    let event_interval = positive(policy, "eventProbeMinIntervalSeconds")?;
    let max_interval = positive(policy, "maxProbeIntervalSeconds")?;
    let window = positive(policy, "sampleWindowSeconds")?;
    let cutoff = now.saturating_sub(window.saturating_mul(1000));
    let mut samples: Vec<(u64, u64)> = state["samples"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|v| Some((v["observedAtMs"].as_u64()?, v["freeBytes"].as_u64()?)))
        .filter(|(at, _)| *at >= cutoff && *at < now)
        .collect();
    samples.push((now, free));
    samples.sort_by_key(|row| row.0);
    if samples.len() > 128 {
        samples.drain(..samples.len() - 128);
    }
    let rate = samples
        .windows(2)
        .filter_map(|w| {
            let elapsed = w[1].0 - w[0].0;
            let consumed = w[0].1.saturating_sub(w[1].1);
            (elapsed > 0 && consumed > 0).then(|| consumed as f64 / (elapsed as f64 / 1000.0))
        })
        .fold(0.0_f64, f64::max);
    let time_to_floor = (rate > 0.0 && free > hard).then(|| (free - hard) as f64 / rate);
    let previous = &state["registrySignal"];
    let mut changed = false;
    if previous.is_object() {
        let pg = registry["backend"] == "postgresql";
        let keys: &[&str] = if pg {
            &["heldReservations", "unfinishedTransitionAttempts"]
        } else {
            &["heldReservations", "recoveryRequired", "migrationVersion"]
        };
        changed = (pg
            && (previous["backend"] != "postgresql"
                || previous["writerEpoch"] != registry["writerEpoch"]))
            || previous["jobsTotal"]
                .as_u64()
                .zip(registry["jobsTotal"].as_u64())
                .is_some_and(|(old, current)| current > old)
            || keys.iter().any(|key| {
                previous[*key]
                    .as_u64()
                    .is_some_and(|old| registry[*key].as_u64() != Some(old))
            });
    }
    let last = state["lastExpensiveProbeAtMs"].as_u64();
    let since = last.map(|v| now.saturating_sub(v) as f64 / 1000.0);
    let next = state["nextExpensiveProbeAfterMs"].as_u64();
    let cooldown_elapsed = next.is_none_or(|v| now >= v);
    let breached = time_to_floor.is_some_and(|t| t <= horizon as f64);
    let cooldown_outlasts_floor = breached
        && next
            .zip(time_to_floor)
            .is_some_and(|(v, t)| v.saturating_sub(now) as f64 >= t * 1000.0);
    let since_at_least = |seconds| since.is_none_or(|s| s >= seconds as f64);
    let (action, reason) = if free <= hard {
        (true, "HARD_FLOOR_REACHED")
    } else if breached && (free <= soft || cooldown_elapsed || cooldown_outlasts_floor) {
        (true, "TIME_TO_FLOOR_WITHIN_REACTION_HORIZON")
    } else if breached && free > soft {
        (false, "FORECAST_PRESSURE_COOLDOWN")
    } else if free <= soft {
        if changed && since_at_least(event_interval) {
            (true, "REGISTRY_ACTIVITY_CHANGED")
        } else if since_at_least(max_interval) && cooldown_elapsed {
            (true, "MAX_PROBE_INTERVAL_ELAPSED")
        } else if cooldown_elapsed && last.is_none() {
            (true, "FIRST_SOFT_PRESSURE_PROBE")
        } else {
            (false, "SOFT_PRESSURE_COOLDOWN")
        }
    } else {
        (false, "NORMAL_ABOVE_SOFT_TRIGGER")
    };
    Ok(json!({
        "samples": samples.into_iter().map(|(at, bytes)| json!({"observedAtMs":at,"freeBytes":bytes})).collect::<Vec<_>>(),
        "decision": {
            "action":action, "reason":reason, "freeBytes":free,
            "hardFloorBytes":hard,"softTriggerBytes":soft,
            "consumptionBytesPerSecond":rate,"timeToHardFloorSeconds":time_to_floor,
            "registrySignal":registry,"registryActivityChanged":changed,
            "secondsSinceExpensiveProbe":since,"cooldownElapsed":cooldown_elapsed
        }
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    const GIB: u64 = 1024 * 1024 * 1024;

    fn request() -> Value {
        json!({"nowMs":20_000_000_u64,"state":{},
            "registry":{"backend":"postgresql","writerEpoch":"epoch","jobsTotal":2,"heldReservations":0,"unfinishedTransitionAttempts":0},
            "policy":{"schemaVersion":1,"hostStoragePath":"/","hardFloorBytes":20*GIB,"softTriggerBytes":28*GIB,
                "reactionHorizonSeconds":7200,"eventProbeMinIntervalSeconds":1800,
                "maxProbeIntervalSeconds":21600,"sampleWindowSeconds":21600}})
    }

    #[test]
    fn floor_and_forecast_respect_bounded_cooldown() {
        let mut r = request();
        assert_eq!(plan(&r, 30 * GIB).unwrap()["decision"]["action"], false);
        r["state"] = json!({"lastExpensiveProbeAtMs":19_940_000,"nextExpensiveProbeAfterMs":20_600_000,
            "samples":[{"observedAtMs":18_200_000,"freeBytes":68*GIB}]});
        assert_eq!(
            plan(&r, 20 * GIB).unwrap()["decision"]["reason"],
            "HARD_FLOOR_REACHED"
        );
        assert_eq!(
            plan(&r, 50 * GIB).unwrap()["decision"]["reason"],
            "FORECAST_PRESSURE_COOLDOWN"
        );
        r["state"]["nextExpensiveProbeAfterMs"] = json!(23_600_000);
        assert_eq!(
            plan(&r, 50 * GIB).unwrap()["decision"]["reason"],
            "TIME_TO_FLOOR_WITHIN_REACTION_HORIZON"
        );
    }

    #[test]
    fn malformed_history_cannot_fabricate_pressure() {
        let mut r = request();
        r["state"] = json!({"samples":[{"observedAtMs":true,"freeBytes":99*GIB},
            {"observedAtMs":19_999_999,"freeBytes":-1},{"observedAtMs":20_000_001,"freeBytes":99*GIB},
            {"observedAtMs":19_999_998,"freeBytes":"999999999999999"}]});
        let value = plan(&r, 50 * GIB).unwrap();
        assert_eq!(value["samples"].as_array().unwrap().len(), 1);
        assert_eq!(value["decision"]["consumptionBytesPerSecond"], 0.0);
        assert_eq!(value["decision"]["action"], false);
    }

    #[test]
    fn registry_changes_and_invalid_policy() {
        let mut r = request();
        r["state"] = json!({"registrySignal":{"backend":"postgresql","writerEpoch":"prior","jobsTotal":2,"heldReservations":0,"unfinishedTransitionAttempts":0},
            "lastExpensiveProbeAtMs":1,"nextExpensiveProbeAfterMs":99_000_000});
        assert_eq!(
            plan(&r, 26 * GIB).unwrap()["decision"]["reason"],
            "REGISTRY_ACTIVITY_CHANGED"
        );
        r["policy"]["softTriggerBytes"] = json!(20 * GIB);
        assert!(plan(&r, 26 * GIB).is_err());
    }
}
