//! Native resource observation for PostgreSQL scheduling.
//! Missing controller evidence remains UNKNOWN, never fabricated free capacity.
use super::{RuntimeError, RuntimeErrorCode, RuntimeResult};
use crate::resource_scheduling::ResourceRequest;
use std::{fs, path::Path};

/// Native controller read errors mean UNKNOWN, never an unschedulable verdict.
pub(super) fn native_resource_error(message: impl std::fmt::Display) -> RuntimeError {
    RuntimeError::new(
        RuntimeErrorCode::ToolFailed,
        format!("native scheduling resource observation unavailable: {message}"),
        Some("scheduling.resources"),
        true,
    )
}

/// No attempt-bound Windows usage witness yet. Charge the full PG request in
/// both preflight and the transaction, even if native availability already
/// reflects some usage. Never substitute a peak or process-wide observation.
#[cfg(windows)]
pub(super) fn unspent_windows_allocation(request: &ResourceRequest) -> (u64, u64) {
    (request.memory_bytes, u64::from(request.pids))
}

/// A *missing unit directory* is an unstarted (or removed) cgroup and thus
/// contributes no observed usage. The committed PG Allocation still reserves
/// its full resource request. An existing unit with missing/corrupt controller
/// files is UNKNOWN and must not be interpreted as zero usage.
///
/// Read each cgroup file directly in the normal path: only an ENOENT triggers
/// an extra directory check, avoiding a per-allocation metadata round trip.
pub(super) fn unspent_native_allocation(
    group: &Path,
    request: &ResourceRequest,
) -> RuntimeResult<(u64, u64)> {
    let read_current = |name: &str| -> RuntimeResult<Option<u64>> {
        let path = group.join(name);
        match fs::read_to_string(&path) {
            Ok(value) => value
                .trim()
                .parse::<u64>()
                .map(Some)
                .map_err(|e| native_resource_error(format!("{}: {e}", path.display()))),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                match fs::symlink_metadata(group) {
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
                    Ok(_) => Err(native_resource_error(format!(
                        "{} missing from existing cgroup",
                        path.display()
                    ))),
                    Err(e) => Err(native_resource_error(format!("{}: {e}", group.display()))),
                }
            }
            Err(e) => Err(native_resource_error(format!("{}: {e}", path.display()))),
        }
    };
    let Some(memory) = read_current("memory.current")? else {
        return Ok((request.memory_bytes, u64::from(request.pids)));
    };
    let Some(pids) = read_current("pids.current")? else {
        return Ok((request.memory_bytes, u64::from(request.pids)));
    };
    Ok((
        request.memory_bytes.saturating_sub(memory),
        u64::from(request.pids).saturating_sub(pids),
    ))
}

/// An observation of the native compute-app list, not physical isolation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum GpuObservation {
    Idle,
    Busy,
    Unknown,
}

#[cfg(not(windows))]
fn parse_gpu_observation(identity: &str, apps: &str, requested: &str) -> GpuObservation {
    if identity.trim() != requested {
        return GpuObservation::Unknown;
    }
    if apps.trim().is_empty() {
        return GpuObservation::Idle;
    }
    if apps
        .lines()
        .all(|line| line.trim().parse::<u32>().is_ok_and(|pid| pid > 0))
    {
        GpuObservation::Busy
    } else {
        GpuObservation::Unknown
    }
}

pub(super) fn gpu_observation(_id: &str) -> GpuObservation {
    #[cfg(not(windows))]
    {
        use std::process::{Command, Stdio};
        // Absolute native tools, bounded execution, no caller-controlled PATH.
        let Some(smi) = ["/usr/bin/nvidia-smi", "/usr/lib/wsl/lib/nvidia-smi"]
            .into_iter()
            .find(|p| Path::new(p).is_file())
        else {
            return GpuObservation::Unknown;
        };
        let query = |field: &str| -> Option<String> {
            let out = Command::new("/usr/bin/timeout")
                .args([
                    "--kill-after=1s",
                    "2s",
                    smi,
                    "--id",
                    _id,
                    field,
                    "--format=csv,noheader",
                ])
                .env_clear()
                .stdin(Stdio::null())
                .stderr(Stdio::null())
                .output()
                .ok()?;
            if !out.status.success() || out.stdout.len() > 65536 {
                return None;
            }
            String::from_utf8(out.stdout).ok()
        };
        let (Some(identity), Some(apps)) =
            (query("--query-gpu=uuid"), query("--query-compute-apps=pid"))
        else {
            return GpuObservation::Unknown;
        };
        parse_gpu_observation(&identity, &apps, _id)
    }
    #[cfg(windows)]
    {
        GpuObservation::Unknown
    }
}

#[cfg(all(test, not(windows)))]
mod gpu_observation_tests {
    use super::*;
    #[test]
    fn device_observation_never_treats_missing_or_malformed_supply_as_idle() {
        let id = "GPU-5d4f5d74-9cd2-dcfe-b96f-b09b6de7fb4a";
        assert_eq!(parse_gpu_observation(id, "", id), GpuObservation::Idle);
        assert_eq!(
            parse_gpu_observation(id, "1234\n4567\n", id),
            GpuObservation::Busy
        );
        for bad in ["N/A", "Not Supported", "0", "123\nN/A"] {
            assert_eq!(parse_gpu_observation(id, bad, id), GpuObservation::Unknown);
        }
        assert_eq!(parse_gpu_observation("", "", id), GpuObservation::Unknown);
        assert_eq!(
            parse_gpu_observation("GPU-other", "", id),
            GpuObservation::Unknown
        );
    }
}
