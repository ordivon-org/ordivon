use super::*;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

struct Sandbox {
    root: PathBuf,
}

impl Sandbox {
    fn new(label: &str) -> Self {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root = std::env::temp_dir().join(format!(
            "ordivon-universal-{label}-{}-{unique}",
            std::process::id()
        ));
        fs::create_dir_all(&root).unwrap();
        Self { root }
    }

    fn config(&self) -> UniversalExecutorConfig {
        UniversalExecutorConfig {
            store_root: self.root.join("store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some(real_executable("/usr/bin/true")),
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 10_000,
            max_output_bytes: 1024 * 1024,
        }
    }
}

impl Drop for Sandbox {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn init_git_repo(path: &Path) {
    fs::create_dir_all(path).unwrap();
    run_git(path, ["init", "-q"]);
    run_git(path, ["config", "user.name", "Ordivon Test"]);
    run_git(path, ["config", "user.email", "ordivon@example.invalid"]);
    fs::write(path.join("README.md"), "baseline\n").unwrap();
    run_git(path, ["add", "README.md"]);
    run_git(path, ["commit", "-qm", "baseline"]);
}

fn git_text<'a>(path: &Path, args: impl IntoIterator<Item = &'a str>) -> String {
    let output = Command::new("git")
        .arg("-C")
        .arg(path)
        .args(args)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "git failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    String::from_utf8(output.stdout).unwrap().trim().to_string()
}

fn run_git<'a>(path: &Path, args: impl IntoIterator<Item = &'a str>) {
    let output = Command::new("git")
        .arg("-C")
        .arg(path)
        .args(args)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "git failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
}

fn real_executable(path: &str) -> PathBuf {
    fs::canonicalize(path).unwrap()
}

mod resource_evidence;
mod runner_execution;
mod runner_input_continuity;
mod workspace_close;
mod workspace_content;
mod workspace_inventory;
mod workspace_mutation;
mod workspace_open;
