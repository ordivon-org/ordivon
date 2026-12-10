//! Read-only pressure planning. Reclaim authority remains with the native
//! Workspace/Claim/Job lifecycle, never with this observation.
use super::workspace_headroom::filesystem_available_bytes;
use serde::Deserialize;
use serde_json::{Value, json};
use std::path::Path;

#[derive(Deserialize)]
enum PgBackend {
    #[serde(rename = "postgresql")]
    Postgres,
}

// Validate the complete current observation, not just the fields that trigger probes.
// Carrier metadata stays in the original signal echoed to the caller.
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct PgSignal<'a> {
    #[serde(rename = "backend")]
    _backend: PgBackend,
    writer_epoch: &'a str,
    jobs_total: u64,
    #[serde(rename = "activeReservations")]
    _active_reservations: u64,
    held_reservations: u64,
    unfinished_transition_attempts: u64,
}

impl<'a> PgSignal<'a> {
    fn read(value: &'a Value) -> Result<Self, String> {
        let signal = Self::deserialize(value)
            .map_err(|_| "current registry must be a PostgreSQL pressure signal".to_owned())?;
        if signal.writer_epoch.is_empty() {
            return Err("PostgreSQL pressure signal has no writer epoch".into());
        }
        Ok(signal)
    }

    fn changed_since(&self, previous: &Value) -> bool {
        if !previous.is_object() {
            return false;
        }
        // Legacy or malformed history is incomparable, not current authority.
        PgSignal::read(previous).map_or(true, |old| {
            self.writer_epoch != old.writer_epoch
                || self.jobs_total > old.jobs_total
                || self.held_reservations != old.held_reservations
                || self.unfinished_transition_attempts != old.unfinished_transition_attempts
        })
    }
}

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
    if !state.is_object() {
        return Err("pressure state must be an object".into());
    }
    let signal = PgSignal::read(registry)?;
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
    let changed = signal.changed_since(&state["registrySignal"]);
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
        } else if state.get("lastYieldBytes").is_some_and(Value::is_null)
            && last
                .zip(next)
                .is_some_and(|(at, retry)| at < retry && retry <= now)
        {
            (true, "SOFT_PRESSURE_INCOMPLETE_RETRY")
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
            "registry":{"backend":"postgresql","writerEpoch":"epoch","jobsTotal":2,"activeReservations":0,"heldReservations":0,"unfinishedTransitionAttempts":0},
            "policy":{"schemaVersion":1,"hostStoragePath":"/","hardFloorBytes":20*GIB,"softTriggerBytes":28*GIB,
                "reactionHorizonSeconds":7200,"eventProbeMinIntervalSeconds":1800,
                "maxProbeIntervalSeconds":21600,"sampleWindowSeconds":21600}})
    }

    #[test]
    fn only_a_typed_pg_signal_is_current_and_an_old_snapshot_remains_history() {
        let mut r = request();
        let valid = r["registry"].clone();
        for (key, bad) in [
            ("backend", json!("sqlite")),
            ("backend", Value::Null),
            ("writerEpoch", json!("")),
            ("heldReservations", json!(false)),
            ("unfinishedTransitionAttempts", json!(-1)),
            ("jobsTotal", json!("2")),
            ("activeReservations", Value::Null),
        ] {
            r["registry"] = valid.clone();
            r["registry"][key] = bad;
            assert!(plan(&r, 26 * GIB).is_err(), "{key}: {}", r["registry"]);
        }
        r["registry"] = valid;
        r["state"]["registrySignal"] = json!({"jobsTotal": 99, "migrationVersion": 6});
        assert_eq!(
            plan(&r, 26 * GIB).unwrap()["decision"]["registryActivityChanged"],
            true
        );
    }

    #[test]
    fn pg_activity_and_soft_floor_decisions_use_the_same_native_plan() {
        let mut r = request();
        let now = 20_000_000u64;
        let current = r["registry"].clone();
        let old = |signal: &Value| {
            json!({"registrySignal": signal,
            "lastExpensiveProbeAtMs": 1, "nextExpensiveProbeAfterMs": now + 99_000_000})
        };
        for (key, value, expected) in [
            ("writerEpoch", json!("prior"), true),
            ("jobsTotal", json!(1), true),
            ("jobsTotal", json!(3), false),
            ("activeReservations", json!(3), false),
            ("heldReservations", json!(1), true),
            ("unfinishedTransitionAttempts", json!(1), true),
        ] {
            let mut prior = current.clone();
            prior[key] = value;
            r["state"] = old(&prior);
            let d = &plan(&r, 26 * GIB).unwrap()["decision"];
            assert_eq!(d["registryActivityChanged"], expected, "{key}");
            assert_eq!(
                d["reason"],
                if expected {
                    "REGISTRY_ACTIVITY_CHANGED"
                } else {
                    "SOFT_PRESSURE_COOLDOWN"
                }
            );
        }
        r["state"] = json!({"samples":[{"observedAtMs":now - 3_600_000,"freeBytes":27*GIB}],
            "lastExpensiveProbeAtMs":now,"nextExpensiveProbeAfterMs":now + 99_000_000});
        assert_eq!(
            plan(&r, 24 * GIB).unwrap()["decision"]["reason"],
            "TIME_TO_FLOOR_WITHIN_REACTION_HORIZON"
        );
        r["state"] = json!({"samples":[{"observedAtMs":now - 1_800_000,"freeBytes":68*GIB}]});
        assert_eq!(
            plan(&r, 50 * GIB).unwrap()["decision"]["reason"],
            "TIME_TO_FLOOR_WITHIN_REACTION_HORIZON"
        );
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
    fn incomplete_reclaim_retries_only_after_its_recorded_deadline() {
        let mut r = request();
        let now = 20_000_000u64;
        let current = r["registry"].clone();
        for (yield_value, retry, expected) in [
            (Value::Null, now - 1, true),
            (Value::Null, now, true),
            (Value::Null, now + 1, false),
            (json!(0), now, false),
            (json!(1), now, false),
            (json!("unknown"), now, false),
            (Value::Null, now - 1_800_000, false),
        ] {
            r["state"] = json!({"registrySignal":current,
                "lastYieldBytes":yield_value,
                "lastExpensiveProbeAtMs":now-1_800_000,
                "nextExpensiveProbeAfterMs":retry});
            let result = plan(&r, 26 * GIB).unwrap();
            assert_eq!(result["decision"]["action"], expected);
            assert_eq!(
                result["decision"]["reason"],
                if expected {
                    "SOFT_PRESSURE_INCOMPLETE_RETRY"
                } else {
                    "SOFT_PRESSURE_COOLDOWN"
                }
            );
            assert_eq!(plan(&r, 30 * GIB).unwrap()["decision"]["action"], false);
            assert_eq!(
                plan(&r, 20 * GIB).unwrap()["decision"]["reason"],
                "HARD_FLOOR_REACHED"
            );
        }
        r["state"]["nextExpensiveProbeAfterMs"] = json!(now);
        r["state"].as_object_mut().unwrap().remove("lastYieldBytes");
        assert_eq!(plan(&r, 26 * GIB).unwrap()["decision"]["action"], false);
        r["state"]["lastYieldBytes"] = Value::Null;
        r["state"]
            .as_object_mut()
            .unwrap()
            .remove("lastExpensiveProbeAtMs");
        assert_ne!(
            plan(&r, 26 * GIB).unwrap()["decision"]["reason"],
            "SOFT_PRESSURE_INCOMPLETE_RETRY"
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
        r["state"] = json!({"registrySignal":{"backend":"postgresql","writerEpoch":"prior","jobsTotal":2,"activeReservations":0,"heldReservations":0,"unfinishedTransitionAttempts":0},
            "lastExpensiveProbeAtMs":1,"nextExpensiveProbeAfterMs":99_000_000});
        assert_eq!(
            plan(&r, 26 * GIB).unwrap()["decision"]["reason"],
            "REGISTRY_ACTIVITY_CHANGED"
        );
        r["policy"]["softTriggerBytes"] = json!(20 * GIB);
        assert!(plan(&r, 26 * GIB).is_err());
    }
}
