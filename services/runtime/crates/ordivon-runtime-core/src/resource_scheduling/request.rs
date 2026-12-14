//! Original caller resource estimates and validation; native hard budgets live elsewhere.
use super::workspace_access::WorkspaceAccess;
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use std::path::{Component, Path};

#[derive(Clone, Debug, Deserialize, Serialize, JsonSchema, PartialEq, Eq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ResourceRequest {
    pub cpu_millis: u32,
    pub memory_bytes: u64,
    pub pids: u32,
    #[serde(default)]
    pub io_intensive: bool,
    /// Exclusive named NVIDIA GPU reservation among declared Runtime Jobs.
    /// Native occupancy is advisory for non-participating processes.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub exclusive_gpu_uuid: Option<String>,
}
impl ResourceRequest {
    pub(crate) fn gpu_conflicts(&self, other: &Self) -> bool {
        self.exclusive_gpu_uuid
            .as_ref()
            .is_some_and(|id| other.exclusive_gpu_uuid.as_ref() == Some(id))
    }
}

fn canonical_gpu_uuid(s: &str) -> bool {
    let Some(id) = s.strip_prefix("GPU-") else {
        return false;
    };
    id.len() == 36
        && id.bytes().enumerate().all(|(i, c)| {
            if matches!(i, 8 | 13 | 18 | 23) {
                c == b'-'
            } else {
                c.is_ascii_digit() || (b'a'..=b'f').contains(&c)
            }
        })
}

impl Default for ResourceRequest {
    fn default() -> Self {
        Self {
            cpu_millis: 100,
            memory_bytes: 128 * 1024 * 1024,
            pids: 16,
            io_intensive: false,
            exclusive_gpu_uuid: None,
        }
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, JsonSchema, PartialEq, Eq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ResourceScheduling<R: Default = ResourceRequest> {
    #[serde(default)]
    pub resources: R,
    #[serde(default)]
    pub workspace_access: WorkspaceAccess,
    /// Trusted operator accounting label, not an authentication identity.
    #[serde(default)]
    pub owner: String,
    #[serde(default)]
    pub priority: i16,
    #[serde(default)]
    pub memory_high_bytes: Option<u64>,
    #[serde(default)]
    pub io_weight: Option<u16>,
}
/// A proposal preserves omission separately from an explicit resource estimate.
pub type ResourceSchedulingProposal = ResourceScheduling<Option<ResourceRequest>>;

impl ResourceSchedulingProposal {
    pub(crate) fn resolve(&self, fallback: ResourceRequest) -> ResourceScheduling {
        ResourceScheduling {
            resources: self.resources.clone().unwrap_or(fallback),
            workspace_access: self.workspace_access.clone(),
            owner: self.owner.clone(),
            priority: self.priority,
            memory_high_bytes: self.memory_high_bytes,
            io_weight: self.io_weight,
        }
    }
}

impl From<ResourceScheduling> for ResourceSchedulingProposal {
    fn from(value: ResourceScheduling) -> Self {
        Self {
            resources: Some(value.resources),
            workspace_access: value.workspace_access,
            owner: value.owner,
            priority: value.priority,
            memory_high_bytes: value.memory_high_bytes,
            io_weight: value.io_weight,
        }
    }
}

impl ResourceScheduling {
    pub fn validate(&self) -> Result<(), String> {
        if self.resources.memory_bytes == 0
            || self.resources.memory_bytes > i64::MAX as u64
            || self.resources.pids == 0
            || self.owner.len() > 128
            || self.owner.contains(['\0', '\n'])
        {
            return Err("invalid resource request or accounting owner".into());
        }
        if self
            .resources
            .exclusive_gpu_uuid
            .as_deref()
            .is_some_and(|id| !canonical_gpu_uuid(id))
        {
            return Err("exclusiveGpuUuid must be a canonical NVIDIA GPU UUID".into());
        }
        #[cfg(windows)]
        if self.resources.exclusive_gpu_uuid.is_some() {
            return Err("exclusiveGpuUuid currently requires the Linux NVIDIA provider".into());
        }
        if self.memory_high_bytes == Some(0)
            || self.io_weight.is_some_and(|w| !(1..=10000).contains(&w))
        {
            return Err("invalid soft native resource control".into());
        }
        let a = &self.workspace_access;
        if a.read_only && !a.write_paths.is_empty() {
            return Err("readOnly conflicts with writePaths".into());
        }
        if a.read_paths.len() > 64 || a.write_paths.len() > 64 {
            return Err("too many Workspace access paths".into());
        }
        for path in a.read_paths.iter().chain(&a.write_paths) {
            if path.is_empty()
                || Path::new(path).is_absolute()
                || path.contains(['\0', ':', '\n', ' '])
                || Path::new(path)
                    .components()
                    .any(|p| !matches!(p, Component::Normal(_) | Component::CurDir))
                || path.split('/').any(|p| p == ".git")
            {
                return Err(
                    "Workspace access paths must be contained relative paths outside .git".into(),
                );
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod resource_request_business_tests {
    use super::*;

    #[test]
    fn scoped_writer_may_use_normal_subtrees_but_never_git_metadata() {
        let mut scheduling = ResourceScheduling::default();
        scheduling.workspace_access.write_paths = vec!["docs".to_string()];
        assert!(scheduling.validate().is_ok());
        scheduling.workspace_access.write_paths = vec!["docs/.git/objects".to_string()];
        assert!(scheduling.validate().is_err());
        scheduling.workspace_access.write_paths = vec!["../foreign".to_string()];
        assert!(scheduling.validate().is_err());
    }
}

#[cfg(test)]
mod property_tests {
    use super::*;
    use proptest::prelude::*;

    fn arb_text() -> impl Strategy<Value = String> {
        proptest::collection::vec(any::<char>(), 0..40)
            .prop_map(|chars| chars.into_iter().collect())
    }

    fn arb_paths() -> impl Strategy<Value = Vec<String>> {
        proptest::collection::vec(arb_text(), 0..4)
    }

    fn baseline() -> ResourceScheduling {
        ResourceScheduling {
            resources: ResourceRequest {
                cpu_millis: 10,
                memory_bytes: 1024,
                pids: 1,
                io_intensive: false,
                exclusive_gpu_uuid: None,
            },
            workspace_access: WorkspaceAccess::default(),
            owner: "owner".to_string(),
            priority: 0,
            memory_high_bytes: None,
            io_weight: None,
        }
    }

    proptest! {
        /// Untrusted admission input: validation must be total (no panic) on
        /// arbitrary Unicode, including NUL, newlines, ':' and separators.
        #[test]
        fn validation_is_total(
            owner in arb_text(),
            read_only in any::<bool>(),
            reads in arb_paths(),
            writes in arb_paths(),
            memory in any::<u64>(),
            pids in any::<u32>(),
        ) {
            let spec = ResourceScheduling {
                resources: ResourceRequest {
                    cpu_millis: 0,
                    memory_bytes: memory,
                    pids,
                    io_intensive: false, exclusive_gpu_uuid: None,
                },
                workspace_access: WorkspaceAccess {
                    read_only,
                    read_paths: reads,
                    write_paths: writes,
                },
                owner,
                priority: 0,
                memory_high_bytes: None,
                io_weight: None,
            };
            let _ = spec.validate();
        }

        /// Absolute paths are never accepted, whatever the suffix.
        #[test]
        fn absolute_paths_are_rejected(suffix in arb_text()) {
            let mut spec = baseline();
            spec.workspace_access.read_only = true;
            spec.workspace_access.read_paths = vec![format!("/{suffix}")];
            prop_assert!(spec.validate().is_err());
        }

        /// `.git` and parent traversal are rejected inside any prefix.
        #[test]
        fn dotgit_and_parent_traversal_are_rejected(prefix in "[a-z]{0,6}") {
            let mut spec = baseline();
            spec.workspace_access.write_paths = vec![format!("{prefix}/.git")];
            prop_assert!(spec.validate().is_err());
            spec.workspace_access.write_paths = vec![format!("{prefix}/../foreign")];
            prop_assert!(spec.validate().is_err());
        }

        /// A canonical request is accepted; validation is not vacuously false.
        #[test]
        fn canonical_request_is_accepted(cpu in 0u32..10_000, memory in 1u64..(1u64 << 40), pids in 1u32..1_000) {
            let mut spec = baseline();
            spec.resources = ResourceRequest { cpu_millis: cpu, memory_bytes: memory, pids, io_intensive: false, exclusive_gpu_uuid: None };
            spec.workspace_access.read_only = true;
            spec.workspace_access.read_paths = vec!["src".to_string(), "docs/api".to_string()];
            prop_assert!(spec.validate().is_ok());
        }

        /// readOnly is mutually exclusive with declared writes.
        #[test]
        fn read_only_rejects_writes(path in "[a-z]{1,6}") {
            let mut spec = baseline();
            spec.workspace_access.read_only = true;
            spec.workspace_access.write_paths = vec![path];
            prop_assert!(spec.validate().is_err());
        }

        /// The memory bound is exactly `<= i64::MAX`; 0 and MAX+1 are rejected.
        #[test]
        fn memory_boundary_is_exact(delta in 0u64..2u64) {
            let max = i64::MAX as u64;
            let mut spec = baseline();
            spec.resources.memory_bytes = max - delta;
            prop_assert!(spec.validate().is_ok());
            spec.resources.memory_bytes = max + 1 + delta;
            prop_assert!(spec.validate().is_err());
            spec.resources.memory_bytes = 0;
            prop_assert!(spec.validate().is_err());
        }

        /// One invalid field is enough. This pins the OR structure of the
        /// structural check instead of only the all-invalid case.
        #[test]
        fn single_invalid_field_is_rejected(kind in 0u8..6) {
            let mut spec = baseline();
            match kind {
                0 => spec.resources.memory_bytes = 0,
                1 => spec.resources.memory_bytes = i64::MAX as u64 + 1,
                2 => spec.resources.pids = 0,
                3 => spec.owner = "a".repeat(129),
                4 => spec.owner = "bad\0owner".to_string(),
                _ => spec.owner = "bad\nowner".to_string(),
            }
            prop_assert!(spec.validate().is_err());
        }
    }
}
