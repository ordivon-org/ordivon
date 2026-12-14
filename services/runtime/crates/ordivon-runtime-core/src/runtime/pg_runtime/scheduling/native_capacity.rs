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
    let read_controller = |name: &str| -> RuntimeResult<Option<String>> {
        let path = group.join(name);
        match fs::read_to_string(&path) {
            Ok(value) => Ok(Some(value)),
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
    let read_current = |name: &str| -> RuntimeResult<Option<u64>> {
        read_controller(name)?
            .map(|value| {
                value.trim().parse::<u64>().map_err(|e| {
                    native_resource_error(format!("{}: {e}", group.join(name).display()))
                })
            })
            .transpose()
    };
    let Some(memory) = read_current("memory.current")? else {
        return Ok((request.memory_bytes, u64::from(request.pids)));
    };
    let Some(pids) = read_current("pids.current")? else {
        return Ok((request.memory_bytes, u64::from(request.pids)));
    };
    let Some(stat) = read_controller("memory.stat")? else {
        return Ok((request.memory_bytes, u64::from(request.pids)));
    };
    let resident_credit = conservative_resident_credit(memory, &stat).map_err(|e| {
        native_resource_error(format!("{}: {e}", group.join("memory.stat").display()))
    })?;
    Ok((
        request.memory_bytes.saturating_sub(resident_credit),
        u64::from(request.pids).saturating_sub(pids),
    ))
}

// MemAvailable estimates reclaimable pages as available. Do not also credit
// all file cache and reclaimable slab as consumed reservation. Credit only
// observed resident anonymous and shmem charges, bounded by memory.current.
// Controller observations are not an atomic snapshot; this is a conservative
// policy, not a proof of exact kernel-reclaimable capacity.
fn conservative_resident_credit(current: u64, stat: &str) -> Result<u64, String> {
    let mut anon = None;
    let mut shmem = None;
    for line in stat.lines() {
        let mut fields = line.split_whitespace();
        let target = match fields.next() {
            Some("anon") => &mut anon,
            Some("shmem") => &mut shmem,
            _ => continue,
        };
        let value = fields
            .next()
            .and_then(|v| v.parse::<u64>().ok())
            .ok_or_else(|| "invalid resident memory.stat value".to_string())?;
        if fields.next().is_some() || target.replace(value).is_some() {
            return Err("malformed or duplicate resident memory.stat field".into());
        }
    }
    let anon = anon.ok_or_else(|| "missing anon memory.stat field".to_string())?;
    let shmem = shmem.ok_or_else(|| "missing shmem memory.stat field".to_string())?;
    let resident = anon
        .checked_add(shmem)
        .ok_or_else(|| "resident memory.stat sum overflows".to_string())?;
    Ok(current.min(resident))
}

#[cfg(test)]
mod resident_credit_tests {
    use super::*;

    #[test]
    fn reclaimable_cache_is_not_spent_reservation() {
        let root =
            std::env::temp_dir().join(format!("ordivon-resource-credit-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        let request = ResourceRequest {
            memory_bytes: 1024,
            pids: 16,
            ..Default::default()
        };
        let result = {
            std::fs::write(root.join("memory.current"), "640\n").unwrap();
            std::fs::write(root.join("pids.current"), "3\n").unwrap();
            std::fs::write(
                root.join("memory.stat"),
                "anon 128\nfile 512\nshmem 64\nslab_reclaimable 0\n",
            )
            .unwrap();
            let observed = unspent_native_allocation(&root, &request).unwrap();
            std::fs::remove_file(root.join("memory.stat")).unwrap();
            assert!(unspent_native_allocation(&root, &request).is_err());
            std::fs::write(root.join("memory.stat"), "anon invalid\nshmem 0\n").unwrap();
            assert!(unspent_native_allocation(&root, &request).is_err());
            observed
        };
        std::fs::remove_dir_all(root).unwrap();
        assert_eq!(result, (832, 13));
    }

    #[test]
    fn resident_credit_bounds_and_unknown() {
        assert_eq!(
            conservative_resident_credit(100, "anon 90\nshmem 90\n"),
            Ok(100)
        );
        assert_eq!(
            conservative_resident_credit(100, "anon 0\nshmem 0\nfile 100\n"),
            Ok(0)
        );
        assert!(
            conservative_resident_credit(u64::MAX, "anon 18446744073709551615\nshmem 1\n").is_err()
        );
        for bad in [
            "anon 1\n",
            "anon x\nshmem 2\n",
            "anon 1\nanon 2\nshmem 0\n",
            "anon 1 2\nshmem 0\n",
        ] {
            assert!(conservative_resident_credit(100, bad).is_err());
        }
    }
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
