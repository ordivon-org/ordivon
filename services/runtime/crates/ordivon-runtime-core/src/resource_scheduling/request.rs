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
}
impl Default for ResourceRequest {
    fn default() -> Self {
        Self {
            cpu_millis: 100,
            memory_bytes: 128 * 1024 * 1024,
            pids: 16,
            io_intensive: false,
        }
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize, JsonSchema, PartialEq, Eq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ResourceScheduling {
    #[serde(default)]
    pub resources: ResourceRequest,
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
                    io_intensive: false,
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
            spec.resources = ResourceRequest { cpu_millis: cpu, memory_bytes: memory, pids, io_intensive: false };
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

    }

    // Exhaust the finite structural boundary classes instead of sampling them.
    #[test]
    fn structural_boundaries_are_exact() {
        let max = i64::MAX as u64;
        for (memory, valid) in [
            (0, false),
            (1, true),
            (max - 1, true),
            (max, true),
            (max + 1, false),
            (max + 2, false),
            (u64::MAX, false),
        ] {
            let mut spec = baseline();
            spec.resources.memory_bytes = memory;
            assert_eq!(spec.validate().is_ok(), valid);
        }
        for pids in [0, 1, u32::MAX] {
            let mut spec = baseline();
            spec.resources.pids = pids;
            assert_eq!(spec.validate().is_ok(), pids != 0);
        }
        for (owner, valid) in [
            ("a".repeat(128), true),
            ("a".repeat(129), false),
            ("bad\0owner".into(), false),
            ("bad\nowner".into(), false),
        ] {
            let mut spec = baseline();
            spec.owner = owner;
            assert_eq!(spec.validate().is_ok(), valid);
        }
    }
}
