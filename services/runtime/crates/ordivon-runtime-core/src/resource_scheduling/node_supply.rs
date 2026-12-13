//! Native platform supply observation; absent Windows PID/PSI dimensions remain unobserved.
use super::request::ResourceRequest;
use serde::Serialize;
use std::fs;

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct NodeResources {
    pub cpu_millis: u64,
    pub memory_total_bytes: u64,
    pub memory_available_bytes: u64,
    pub pid_capacity: Option<u64>,
    pub pids_available: Option<u64>,
    pub cpu_pressure: Option<f64>,
    pub memory_pressure: Option<f64>,
    pub io_pressure: Option<f64>,
    pub kernel_low_memory: Option<bool>,
}
/// Both limits come from the same GlobalMemoryStatusEx call. ullAvailPageFile
/// is commit headroom for this process, not system-wide commit or free disk.
#[cfg(windows)]
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct WindowsSupply {
    #[serde(flatten)]
    node: NodeResources,
    memory_physical_available_bytes: u64,
    memory_process_commit_available_bytes: u64,
    memory_reserve_bytes: u64,
}

fn text(path: &str) -> Result<String, String> {
    fs::read_to_string(path).map_err(|e| format!("{path}: {e}"))
}
fn pressure(name: &str, kind: &str) -> Result<f64, String> {
    let raw = text(&format!("/proc/pressure/{name}"))?;
    raw.lines()
        .find(|l| l.starts_with(kind))
        .and_then(|l| l.split_whitespace().find_map(|v| v.strip_prefix("avg10=")))
        .and_then(|v| v.parse().ok())
        .ok_or_else(|| format!("missing {name} PSI"))
}
/// Native systemd-run jobs are created as peers in system.slice, not as
/// descendants of the Runtime manager's own service cgroup. Observe their
/// actual shared allocation ancestry (system.slice + the cgroup v2 root).
/// This is an OS controller projection, not a replacement resource manager.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct ResourceBounds {
    cpu_millis: u64,
    memory_total_bytes: u64,
    memory_available_bytes: u64,
    pid_capacity: u64,
    pids_available: u64,
}

fn max_or_number(value: &str) -> Result<Option<u64>, String> {
    match value.trim() {
        "max" => Ok(None),
        raw => raw
            .parse::<u64>()
            .map(Some)
            .map_err(|e| format!("invalid cgroup controller limit: {e}")),
    }
}

impl ResourceBounds {
    /// Take the tightest effective constraint across ancestor cgroups.
    /// A child with "max" cannot override a parent's finite budget.
    fn constrain(
        &mut self,
        cpu_max: &str,
        memory_max: &str,
        memory_current: &str,
        pids_max: &str,
        pids_current: &str,
    ) -> Result<(), String> {
        let mut cpu = cpu_max.split_whitespace();
        let (Some(quota), Some(period), None) = (cpu.next(), cpu.next(), cpu.next()) else {
            return Err("invalid cgroup cpu.max".into());
        };
        let period: u64 = period
            .parse()
            .map_err(|e| format!("invalid CPU period: {e}"))?;
        if period == 0 {
            return Err("zero CPU period".into());
        }
        if let Some(quota) = max_or_number(quota)? {
            self.cpu_millis = self.cpu_millis.min(quota.saturating_mul(1000) / period);
        }
        if let Some(cap) = max_or_number(memory_max)? {
            let used: u64 = memory_current
                .trim()
                .parse()
                .map_err(|e| format!("invalid memory.current: {e}"))?;
            self.memory_total_bytes = self.memory_total_bytes.min(cap);
            self.memory_available_bytes = self.memory_available_bytes.min(cap.saturating_sub(used));
        }
        let used: u64 = pids_current
            .trim()
            .parse()
            .map_err(|e| format!("invalid pids.current: {e}"))?;
        let cap = max_or_number(pids_max)?.unwrap_or(self.pid_capacity);
        self.pid_capacity = self.pid_capacity.min(cap);
        self.pids_available = self.pids_available.min(cap.saturating_sub(used));
        Ok(())
    }
}

#[derive(
    Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize, schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub enum PressureDimension {
    Memory,
    Cpu,
    Io,
}

#[derive(
    Clone, Copy, Debug, PartialEq, serde::Serialize, serde::Deserialize, schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case", tag = "kind", deny_unknown_fields)]
pub enum PressureBlocker {
    KernelLowMemory,
    Missing {
        dimension: PressureDimension,
    },
    Threshold {
        dimension: PressureDimension,
        observed: f64,
        limit: f64,
    },
    Unordered {
        dimension: PressureDimension,
    },
}

fn pressure_check(
    dimension: PressureDimension,
    observed: Option<f64>,
    limit: f64,
) -> Result<(), PressureBlocker> {
    match observed {
        None => Err(PressureBlocker::Missing { dimension }),
        Some(value) if value < limit => Ok(()),
        Some(value) if !value.is_finite() => Err(PressureBlocker::Unordered { dimension }),
        Some(value) => Err(PressureBlocker::Threshold {
            dimension,
            observed: value,
            limit,
        }),
    }
}

#[cfg(feature = "postgres-registry-admission")]
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize, schemars::JsonSchema,
)]
#[serde(
    rename_all = "snake_case",
    tag = "kind",
    content = "detail",
    deny_unknown_fields
)]
pub enum CapacityBlocker {
    MissingPidSupply,
    Fit(crate::resource_fit::FitBlocker),
}

impl NodeResources {
    #[cfg(not(windows))]
    pub fn observe() -> Result<Self, String> {
        let info = text("/proc/meminfo")?;
        let mem = |name: &str| -> Result<u64, String> {
            info.lines()
                .find(|l| l.starts_with(name))
                .and_then(|l| l.split_whitespace().nth(1))
                .and_then(|v| v.parse::<u64>().ok())
                .and_then(|v| v.checked_mul(1024))
                .ok_or_else(|| format!("missing {name}"))
        };
        let cpus = std::thread::available_parallelism()
            .map_err(|e| e.to_string())?
            .get() as u64;
        let kernel_pids = text("/proc/sys/kernel/pid_max")?
            .trim()
            .parse::<u64>()
            .map_err(|e| e.to_string())?;
        let mut bounds = ResourceBounds {
            cpu_millis: cpus.saturating_mul(1000),
            memory_total_bytes: mem("MemTotal:")?,
            memory_available_bytes: mem("MemAvailable:")?,
            pid_capacity: kernel_pids,
            pids_available: kernel_pids,
        };
        // The systemd-run transient units have no --slice override: they
        // execute as siblings of the manager in system.slice. Apply BOTH the
        // slice and root controller constraints, not the manager's narrower
        // and unrelated own service cgroup.
        for scope in ["/sys/fs/cgroup", "/sys/fs/cgroup/system.slice"] {
            let read = |name: &str| text(&format!("{scope}/{name}"));
            bounds.constrain(
                &read("cpu.max")?,
                &read("memory.max")?,
                &read("memory.current")?,
                &read("pids.max")?,
                &read("pids.current")?,
            )?;
        }
        Ok(Self {
            cpu_millis: bounds.cpu_millis,
            memory_total_bytes: bounds.memory_total_bytes,
            memory_available_bytes: bounds.memory_available_bytes,
            pid_capacity: Some(bounds.pid_capacity),
            pids_available: Some(bounds.pids_available),
            cpu_pressure: Some(pressure("cpu", "some")?),
            memory_pressure: Some(pressure("memory", "full")?),
            io_pressure: Some(pressure("io", "full")?),
            kernel_low_memory: None,
        })
    }
    #[cfg(windows)]
    pub fn observe() -> Result<Self, String> {
        Self::observe_windows().map(|supply| supply.node)
    }

    #[cfg(windows)]
    pub(crate) fn observe_windows() -> Result<WindowsSupply, String> {
        use windows_sys::Win32::Foundation::CloseHandle;
        use windows_sys::Win32::System::Memory::{
            CreateMemoryResourceNotification, LowMemoryResourceNotification,
            QueryMemoryResourceNotification,
        };
        use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
        let mut memory = MEMORYSTATUSEX {
            dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32,
            ..Default::default()
        };
        // SAFETY: correctly sized output storage, owned notification handle.
        if unsafe { GlobalMemoryStatusEx(&mut memory) } == 0 || memory.ullTotalPhys == 0 {
            return Err(std::io::Error::last_os_error().to_string());
        }
        let low = unsafe {
            let handle = CreateMemoryResourceNotification(LowMemoryResourceNotification);
            if handle.is_null() {
                return Err(std::io::Error::last_os_error().to_string());
            }
            let mut state = 0;
            let ok = QueryMemoryResourceNotification(handle, &mut state);
            let result = if ok != 0 {
                Ok(state != 0)
            } else {
                Err(std::io::Error::last_os_error().to_string())
            };
            CloseHandle(handle);
            result?
        };
        let cpu = std::thread::available_parallelism()
            .map_err(|e| e.to_string())?
            .get() as u64;
        let node = Self {
            cpu_millis: cpu.saturating_mul(1000),
            memory_total_bytes: memory.ullTotalPhys,
            memory_available_bytes: memory.ullAvailPhys.min(memory.ullAvailPageFile),
            pid_capacity: None,
            pids_available: None,
            cpu_pressure: None,
            memory_pressure: None,
            io_pressure: None,
            kernel_low_memory: Some(low),
        };
        Ok(WindowsSupply {
            memory_physical_available_bytes: memory.ullAvailPhys,
            memory_process_commit_available_bytes: memory.ullAvailPageFile,
            memory_reserve_bytes: node.memory_reserve_bytes(),
            node,
        })
    }

    #[cfg(any(windows, feature = "postgres-registry-admission"))]
    fn memory_reserve_bytes(&self) -> u64 {
        (self.memory_total_bytes / 20).max(64 * 1024 * 1024)
    }
    pub(crate) fn pressure_decision(&self, r: &ResourceRequest) -> Result<(), PressureBlocker> {
        match self.kernel_low_memory {
            Some(true) => Err(PressureBlocker::KernelLowMemory),
            Some(false) => Ok(()),
            None => {
                pressure_check(PressureDimension::Memory, self.memory_pressure, 5.0)?;
                if r.cpu_millis != 0 {
                    pressure_check(PressureDimension::Cpu, self.cpu_pressure, 70.0)?;
                }
                pressure_check(PressureDimension::Io, self.io_pressure, 40.0)
            }
        }
    }

    pub fn pressure_allows(&self, r: &ResourceRequest) -> bool {
        self.pressure_decision(r).is_ok()
    }
    /// Admit against the observed dimensions, not a fabricated Windows PID cap.
    /// Windows uses its native low-memory signal and CPU/memory; per-Job
    /// process ceilings remain a separate JobObject contract.
    #[cfg(feature = "postgres-registry-admission")]
    pub(crate) fn capacity_decision(
        &self,
        cpu: u64,
        r: &ResourceRequest,
        unspent_memory: u64,
        unspent_pids: u64,
    ) -> Result<(), CapacityBlocker> {
        let reserve = self.memory_reserve_bytes();
        let memory_free = self
            .memory_available_bytes
            .saturating_sub(reserve)
            .saturating_sub(unspent_memory);
        let (pids_request, pids_free) = match self.pids_available {
            Some(pids) => (
                u64::from(r.pids),
                pids.saturating_sub(unspent_pids).saturating_sub(64),
            ),
            None if self.kernel_low_memory.is_some() => (0, 0),
            None => return Err(CapacityBlocker::MissingPidSupply),
        };
        crate::resource_fit::fit_decision(
            cpu,
            u64::from(r.cpu_millis),
            self.cpu_millis,
            r.memory_bytes,
            memory_free,
            pids_request,
            pids_free,
        )
        .map_err(CapacityBlocker::Fit)
    }

    #[cfg(feature = "postgres-registry-admission")]
    pub fn fits(
        &self,
        cpu: u64,
        r: &ResourceRequest,
        unspent_memory: u64,
        unspent_pids: u64,
    ) -> bool {
        self.capacity_decision(cpu, r, unspent_memory, unspent_pids)
            .is_ok()
    }
}

#[cfg(test)]
mod native_allocation_scope_tests {
    use super::{max_or_number, ResourceBounds};

    #[test]
    fn execution_slice_takes_tightest_parent_limits() {
        let mut resources = ResourceBounds {
            cpu_millis: 16_000,
            memory_total_bytes: 16_384,
            memory_available_bytes: 10_000,
            pid_capacity: 1000,
            pids_available: 1000,
        };
        // Kernel-wide root has no quota but still accounts all used PIDs.
        resources
            .constrain("max 100000", "max", "20", "max", "20")
            .unwrap();
        assert_eq!(resources.pids_available, 980);
        // The actual systemd execution slice has a tighter quota.
        resources
            .constrain("150000 100000", "1024", "900", "80", "64")
            .unwrap();
        assert_eq!(resources.cpu_millis, 1500);
        assert_eq!(resources.memory_total_bytes, 1024);
        assert_eq!(resources.memory_available_bytes, 124);
        assert_eq!(resources.pid_capacity, 80);
        assert_eq!(resources.pids_available, 16);
        // An unconstrained ancestor/child cannot override that quota.
        resources
            .constrain("max 100000", "max", "0", "max", "0")
            .unwrap();
        assert_eq!(resources.cpu_millis, 1500);
        assert_eq!(resources.memory_available_bytes, 124);
        assert_eq!(resources.pids_available, 16);
    }

    #[cfg(feature = "postgres-registry-admission")]
    #[test]
    fn platform_projection_preserves_exact_capacity_predicate() {
        use super::{NodeResources, ResourceRequest};
        for pids_available in [None, Some(0), Some(64), Some(65), Some(u64::MAX)] {
            for kernel_low_memory in [None, Some(false), Some(true)] {
                let node = NodeResources {
                    cpu_millis: 1000,
                    memory_total_bytes: 128 * 1024 * 1024,
                    memory_available_bytes: 96 * 1024 * 1024,
                    pid_capacity: pids_available,
                    pids_available,
                    cpu_pressure: None,
                    memory_pressure: None,
                    io_pressure: None,
                    kernel_low_memory,
                };
                for cpu in [0, 999, 1000, u64::MAX] {
                    for cpu_millis in [0, 1, 1000, u32::MAX] {
                        for memory_bytes in [0, 1, 32 * 1024 * 1024, u64::MAX] {
                            for pids in [0, 1, 2, u32::MAX] {
                                for unspent_memory in [0, 1, u64::MAX] {
                                    for unspent_pids in [0, 1, u64::MAX] {
                                        let request = ResourceRequest {
                                            cpu_millis,
                                            memory_bytes,
                                            pids,
                                            io_intensive: false,
                                            exclusive_gpu_uuid: None,
                                        };
                                        let memory_free =
                                            (32_u64 * 1024 * 1024).saturating_sub(unspent_memory);
                                        let pid_ok = match pids_available {
                                            Some(available) => {
                                                u128::from(pids)
                                                    <= u128::from(available).saturating_sub(
                                                        u128::from(unspent_pids) + 64,
                                                    )
                                            }
                                            None => kernel_low_memory.is_some(),
                                        };
                                        let expected = u128::from(cpu) + u128::from(cpu_millis)
                                            <= 1000
                                            && memory_bytes <= memory_free
                                            && pid_ok;
                                        assert_eq!(
                                            node.fits(cpu, &request, unspent_memory, unspent_pids),
                                            expected,
                                            "{node:?}, {request:?}, {cpu}, {unspent_memory}, {unspent_pids}"
                                        );
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn severe_io_pressure_cannot_be_bypassed_by_unclassified_jobs() {
        use super::{NodeResources, ResourceRequest};
        let mut node = NodeResources {
            cpu_millis: 16000,
            memory_total_bytes: 10 * 1024 * 1024 * 1024,
            memory_available_bytes: 2 * 1024 * 1024 * 1024,
            pid_capacity: Some(10000),
            pids_available: Some(9000),
            cpu_pressure: Some(1.0),
            memory_pressure: Some(1.0),
            io_pressure: Some(40.0),
            kernel_low_memory: None,
        };
        assert!(!node.pressure_allows(&ResourceRequest::default()));
        node.io_pressure = Some(39.9);
        assert!(node.pressure_allows(&ResourceRequest::default()));
        node.io_pressure = None;
        assert!(!node.pressure_allows(&ResourceRequest::default()));
        node.kernel_low_memory = Some(false);
        assert!(node.pressure_allows(&ResourceRequest::default()));
    }

    #[test]
    fn cpu_max_parser_keeps_exact_two_token_contract() {
        for raw in ["", "100", "100 100 1", "max 100 extra"] {
            let mut resources = ResourceBounds {
                cpu_millis: 1000,
                memory_total_bytes: 100,
                memory_available_bytes: 90,
                pid_capacity: 100,
                pids_available: 90,
            };
            let before = resources;
            assert_eq!(
                resources.constrain(raw, "max", "0", "max", "1"),
                Err("invalid cgroup cpu.max".into())
            );
            assert_eq!(resources, before);
        }
    }

    #[test]
    fn absent_or_malformed_native_limits_are_not_false_free_capacity() {
        assert_eq!(max_or_number("max\n").unwrap(), None);
        assert!(max_or_number("unexpected").is_err());
        let mut resources = ResourceBounds {
            cpu_millis: 1000,
            memory_total_bytes: 100,
            memory_available_bytes: 90,
            pid_capacity: 100,
            pids_available: 90,
        };
        assert!(resources
            .constrain("100 0", "max", "0", "max", "1")
            .is_err());
        assert!(resources
            .constrain("unknown", "max", "0", "max", "1")
            .is_err());
    }
}

#[cfg(all(test, windows))]
mod native_windows_supply_tests {
    use super::*;
    #[test]
    fn windows_memory_supply_preserves_both_constraints_from_one_sample() {
        let sample = NodeResources::observe_windows().unwrap();
        let v = serde_json::to_value(&sample).unwrap();
        let phys = v["memoryPhysicalAvailableBytes"].as_u64().unwrap();
        let commit = v["memoryProcessCommitAvailableBytes"].as_u64().unwrap();
        let total = v["memoryTotalBytes"].as_u64().unwrap();
        assert!(phys <= total);
        assert_eq!(v["memoryAvailableBytes"], phys.min(commit));
        assert_eq!(v["memoryReserveBytes"], (total / 20).max(64 << 20));
        println!("{v}");
    }

    #[test]
    fn native_windows_observation_is_not_linux_procfs_or_fabricated_pid_budget() {
        let observed = NodeResources::observe().expect("actual Win32 supply observation");
        assert!(observed.cpu_millis > 0);
        assert!(observed.memory_total_bytes > 0);
        assert!(observed.memory_available_bytes <= observed.memory_total_bytes);
        assert!(observed.kernel_low_memory.is_some());
        assert_eq!(observed.pid_capacity, None);
        assert_eq!(observed.pids_available, None);
        assert_eq!(observed.cpu_pressure, None);
        assert_eq!(observed.memory_pressure, None);
        assert_eq!(observed.io_pressure, None);
        println!("{}", serde_json::to_string(&observed).unwrap());
    }
}
