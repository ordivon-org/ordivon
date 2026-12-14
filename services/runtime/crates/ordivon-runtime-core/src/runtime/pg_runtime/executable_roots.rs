//! Executable-root authority for one native execution store.
//!
//! The operator allowlist is a single flat array, so one experiment's private
//! Workspace path (`.../workspaces/ws-x/.venv/bin`) can sit next to `/usr/bin`.
//! That couples a global authorization boundary to a disposable Workspace:
//! once that Workspace is retired the entry authorizes nothing, every other
//! Workspace stays denied, and an entry that disappears makes every later
//! request fail instead of failing startup.
//!
//! Normalization therefore happens once, before the Runtime advertises itself:
//! an instance root that lives under the Workspace store is replaced by the
//! generic store root, the list is deduplicated in canonical form, and every
//! remaining root must exist as a directory. A broken allowlist is a startup
//! error, not a per-Job one.
use std::path::{Path, PathBuf};

/// Normalized executable-root authority.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExecutableRootsPolicy {
    /// Canonical, deduplicated roots in operator order.
    pub roots: Vec<PathBuf>,
    /// `(configured instance root, generic root that replaced it)`.
    pub collapsed: Vec<(PathBuf, PathBuf)>,
}

impl ExecutableRootsPolicy {
    /// Roots that were widened from an instance path to the generic store root.
    pub fn collapsed_instances(&self) -> impl Iterator<Item = &PathBuf> {
        self.collapsed.iter().map(|(instance, _)| instance)
    }
}

/// Normalize and validate one operator-configured allowlist.
///
/// `workspace_store` is the generic Workspace root (`<store>/workspaces`).
/// Entries strictly below it are collapsed to it; the store itself is kept.
pub fn normalize_executable_roots(
    configured: &[PathBuf],
    workspace_store: Option<&Path>,
) -> Result<ExecutableRootsPolicy, String> {
    if configured.is_empty() {
        return Err("at least one executable root is required".to_string());
    }
    let mut policy = ExecutableRootsPolicy {
        roots: Vec::new(),
        collapsed: Vec::new(),
    };
    for configured_root in configured {
        if !configured_root.is_absolute() {
            return Err(format!(
                "executable root must be absolute: {}",
                configured_root.display()
            ));
        }
        let root = normalize_one(configured_root, workspace_store, &mut policy)?;
        if !policy.roots.contains(&root) {
            policy.roots.push(root);
        }
    }
    Ok(policy)
}

fn normalize_one(
    configured_root: &Path,
    workspace_store: Option<&Path>,
    policy: &mut ExecutableRootsPolicy,
) -> Result<PathBuf, String> {
    let widened = match workspace_store {
        Some(store) if configured_root != store && configured_root.starts_with(store) => {
            Some(store)
        }
        _ => None,
    };
    let selected = widened.unwrap_or(configured_root);
    // Canonical form is the identity used by the request-time prefix check, so
    // validate and compare exactly what will later be authorized. `/bin` and
    // `/usr/bin` collapse here instead of silently depending on the caller.
    let canonical = std::fs::canonicalize(selected).map_err(|error| {
        format!(
            "executable root {} is not usable ({error})",
            selected.display()
        )
    })?;
    let metadata = std::fs::metadata(&canonical).map_err(|error| {
        format!(
            "executable root {} cannot be inspected ({error})",
            canonical.display()
        )
    })?;
    if !metadata.is_dir() {
        return Err(format!(
            "executable root {} is not a directory",
            canonical.display()
        ));
    }
    if widened.is_some() {
        policy
            .collapsed
            .push((configured_root.to_path_buf(), canonical.clone()));
    }
    Ok(canonical)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    struct Scratch {
        root: PathBuf,
    }

    impl Scratch {
        fn new(name: &str) -> Self {
            let root = std::env::temp_dir().join(format!(
                "ordivon-executable-roots-{}-{}",
                name,
                std::process::id()
            ));
            let _ = fs::remove_dir_all(&root);
            fs::create_dir_all(&root).expect("scratch root");
            Self { root }
        }

        fn dir(&self, relative: &str) -> PathBuf {
            let path = self.root.join(relative);
            fs::create_dir_all(&path).expect("scratch directory");
            path
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
    }

    #[test]
    fn instance_workspace_root_collapses_to_the_generic_store_root() {
        let scratch = Scratch::new("collapse");
        let store = scratch.dir("workspaces");
        let instance = scratch.dir("workspaces/ws-x/.venv/bin");
        let executor = scratch.dir("executor");

        let policy = normalize_executable_roots(
            &[executor.clone(), instance.clone()],
            Some(store.as_path()),
        )
        .expect("policy");

        let canonical_store = fs::canonicalize(&store).expect("canonical store");
        assert_eq!(
            policy.roots,
            vec![
                fs::canonicalize(&executor).expect("canonical executor"),
                canonical_store.clone(),
            ]
        );
        assert_eq!(policy.collapsed, vec![(instance, canonical_store)]);
        assert_eq!(policy.collapsed_instances().count(), 1);
    }

    #[test]
    fn a_sibling_of_the_store_is_not_collapsed() {
        let scratch = Scratch::new("sibling");
        let store = scratch.dir("workspaces");
        let sibling = scratch.dir("workspaces-archive/ws-x/.venv/bin");

        let policy =
            normalize_executable_roots(std::slice::from_ref(&sibling), Some(store.as_path()))
                .expect("policy");

        assert_eq!(
            policy.roots,
            vec![fs::canonicalize(&sibling).expect("canonical sibling")]
        );
        assert!(policy.collapsed.is_empty());
    }

    #[test]
    fn duplicate_roots_keep_operator_order_and_are_removed() {
        let scratch = Scratch::new("dedup");
        let first = scratch.dir("first");
        let second = scratch.dir("second");

        let policy =
            normalize_executable_roots(&[first.clone(), second.clone(), first.clone()], None)
                .expect("policy");

        assert_eq!(
            policy.roots,
            vec![
                fs::canonicalize(&first).expect("canonical first"),
                fs::canonicalize(&second).expect("canonical second"),
            ]
        );
    }

    #[test]
    fn a_missing_root_fails_before_any_request_is_served() {
        let scratch = Scratch::new("missing");
        let missing = scratch.root.join("never-created");

        let error = normalize_executable_roots(std::slice::from_ref(&missing), None)
            .expect_err("missing root must not normalize");

        assert!(error.contains("not usable"), "unexpected error: {error}");
        assert!(error.contains("never-created"), "unexpected error: {error}");
    }

    #[test]
    fn a_file_is_not_an_executable_root() {
        let scratch = Scratch::new("file");
        let file = scratch.root.join("not-a-directory");
        fs::write(&file, b"x").expect("scratch file");

        let error = normalize_executable_roots(&[file], None).expect_err("file root rejected");

        assert!(
            error.contains("not a directory"),
            "unexpected error: {error}"
        );
    }

    #[test]
    fn relative_root_is_rejected() {
        let error = normalize_executable_roots(&[PathBuf::from("usr/bin")], None)
            .expect_err("relative root rejected");

        assert_eq!(error, "executable root must be absolute: usr/bin");
    }

    #[test]
    fn an_empty_allowlist_is_rejected() {
        let error = normalize_executable_roots(&[], None).expect_err("empty allowlist rejected");

        assert_eq!(error, "at least one executable root is required");
    }
}
