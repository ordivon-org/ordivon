//! Narrow native cache retirement subtransaction, not an MCP capability.
//! The caller is the qualified local operator. No source/Artifact deletion.
use super::*;
use crate::runtime::storage_incremental::{
    inspect_incremental_cache, inspect_incremental_crate, valid_crate_name,
    validate_crate_contents, validate_incremental_contents, validate_mount_boundary,
    MAX_CRATE_BUDGET,
};
use serde::{Deserialize, Serialize};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct CrateSelection {
    name: String,
    budget: u64,
}

impl CrateSelection {
    fn validate(&self) -> RuntimeResult<()> {
        if !valid_crate_name(&self.name) || self.budget == 0 || self.budget > MAX_CRATE_BUDGET {
            return Err(uncertain("invalid incremental crate scope or budget"));
        }
        Ok(())
    }
}

fn live_path(build: &Path, selection: Option<&CrateSelection>) -> RuntimeResult<PathBuf> {
    let mut live = build.join("cargo/debug/incremental");
    if let Some(selection) = selection {
        selection.validate()?;
        live.push(&selection.name);
    }
    Ok(live)
}

fn measure_scope(build: &Path, selection: Option<&CrateSelection>) -> RuntimeResult<Option<u64>> {
    match selection {
        Some(selection) => {
            selection.validate()?;
            Ok(Some(
                inspect_incremental_crate(build, &selection.name, selection.budget)
                    .map_err(io)?
                    .1,
            ))
        }
        None => {
            inspect_incremental_cache(build).map_err(io)?;
            Ok(None)
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    operation: Uuid,
    workspace: String,
    source_digest: String,
    head: String,
    device: u64,
    inode: u64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    crate_selection: Option<CrateSelection>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    allocated_bytes: Option<u64>,
}

fn uncertain(message: &str) -> RuntimeError {
    RuntimeError::new(
        RuntimeErrorCode::DispatchOutcomeUnknown,
        message,
        Some("workspaceId"),
        false,
    )
}

fn identity(path: &Path) -> RuntimeResult<Option<(u64, u64)>> {
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_dir() => Ok(Some((m.dev(), m.ino()))),
        Ok(_) => Err(uncertain(
            "cache directory identity is not a direct directory",
        )),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(io(e)),
    }
}

fn trusted_directory(path: &Path, private: bool) -> RuntimeResult<()> {
    let m = fs::symlink_metadata(path).map_err(io)?;
    let prohibited = if private { 0o077 } else { 0o022 };
    if !m.is_dir()
        || m.mode() & prohibited != 0
        || m.uid() != unsafe { libc::geteuid() }
        || path.canonicalize().map_err(io)? != path
    {
        return Err(uncertain("retirement journal directory is not trusted"));
    }
    Ok(())
}

fn private_dir(path: &Path) -> RuntimeResult<()> {
    let parent = path.parent().ok_or_else(|| uncertain("missing parent"))?;
    trusted_directory(parent, false)?;
    match fs::DirBuilder::new().mode(0o700).create(path) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
        Err(e) => return Err(io(e)),
    }
    trusted_directory(path, true)?;
    universal::sync_directory(parent).map_err(io)
}

fn operation_lock(journal: &Path) -> RuntimeResult<fs::File> {
    let lease = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(journal.join("dispose.lock"))
        .map_err(io)?;
    let meta = lease.metadata().map_err(io)?;
    if !meta.is_file() || meta.nlink() != 1 || meta.uid() != unsafe { libc::geteuid() } {
        return Err(uncertain("invalid cache retirement lock"));
    }
    lease.try_lock().map_err(io)?;
    Ok(lease)
}

fn immutable(path: &Path, bytes: &[u8]) -> RuntimeResult<()> {
    if !universal::write_bytes_atomic_if_absent(path, bytes).map_err(io)?
        && read_receipt(path)?.as_deref() != Some(bytes)
    {
        return Err(uncertain(
            "retirement receipt conflicts with original intent",
        ));
    }
    Ok(())
}

fn read_receipt(path: &Path) -> RuntimeResult<Option<Vec<u8>>> {
    use std::io::Read;
    let file = match fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
    {
        Ok(file) => file,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(io(e)),
    };
    let m = file.metadata().map_err(io)?;
    if !m.is_file() || m.nlink() != 1 || m.len() > 65536 {
        return Err(uncertain(
            "retirement receipt is not a bounded regular file",
        ));
    }
    let mut bytes = Vec::new();
    file.take(65537).read_to_end(&mut bytes).map_err(io)?;
    if bytes.len() > 65536 {
        return Err(uncertain("retirement receipt too large"));
    }
    Ok(Some(bytes))
}

// A path observation is not a semantic consumer-release assertion. The PG
// Claim/Job fence is independent; unreadable process state fails closed.
fn vanished(e: &std::io::Error) -> bool {
    e.kind() == std::io::ErrorKind::NotFound || e.raw_os_error() == Some(libc::ESRCH)
}

// Distinguish an incomplete OS observation from registry/transaction I/O
// without changing its fail-closed error code or exposing process paths.
fn observation_io(cause: std::io::Error) -> RuntimeError {
    let mut error = io(&cause);
    error.message = match cause.kind() {
        std::io::ErrorKind::PermissionDenied => "CACHE_OS_OBSERVATION_PERMISSION_DENIED",
        _ => "CACHE_OS_OBSERVATION_IO",
    }
    .into();
    error
}

fn process_consumer(proc_root: &Path, cache: &Path, presentation: bool) -> RuntimeResult<bool> {
    use std::os::unix::ffi::{OsStrExt, OsStringExt};
    let stable = Path::new("/run/ordivon/cargo-target");
    let backing = if presentation {
        Some(fs::metadata(cache.join("cargo")).map_err(io)?)
    } else {
        None
    };
    let matches = |proc: &Path, location: &Path| -> RuntimeResult<bool> {
        let bytes = location.as_os_str().as_bytes();
        let location = PathBuf::from(std::ffi::OsString::from_vec(
            bytes.strip_suffix(b" (deleted)").unwrap_or(bytes).to_vec(),
        ));
        if location.starts_with(cache) {
            return Ok(true);
        }
        if let Some(backing) = &backing {
            if location.starts_with(stable) {
                match fs::metadata(proc.join("root/run/ordivon/cargo-target")) {
                    Ok(m) => return Ok((m.dev(), m.ino()) == (backing.dev(), backing.ino())),
                    Err(e) if vanished(&e) => {}
                    Err(e) => return Err(observation_io(e)),
                }
            }
        }
        Ok(false)
    };
    // A positive witness can refuse retirement even if another observation
    // was incomplete. Only a complete negative permits retirement.
    let mut incomplete = None;
    let mut observed = |result: RuntimeResult<bool>| match result {
        Ok(active) => active,
        Err(error) => {
            incomplete.get_or_insert(error);
            false
        }
    };
    for entry in fs::read_dir(proc_root).map_err(observation_io)? {
        let entry = match entry {
            Ok(entry) => entry,
            Err(error) => {
                observed(Err(observation_io(error)));
                continue;
            }
        };
        let name = entry.file_name();
        if name.as_bytes().is_empty() || !name.as_bytes().iter().all(|b| b.is_ascii_digit()) {
            continue;
        }
        let proc = entry.path();
        let mut paths = vec![proc.join("cwd"), proc.join("exe")];
        match fs::read_dir(proc.join("fd")) {
            Ok(entries) => {
                for e in entries {
                    match e {
                        Ok(e) => paths.push(e.path()),
                        Err(e) if vanished(&e) => {}
                        Err(e) => {
                            observed(Err(observation_io(e)));
                        }
                    }
                }
            }
            Err(e) if vanished(&e) => continue,
            Err(e) => {
                observed(Err(observation_io(e)));
            }
        }
        for link in paths {
            match fs::read_link(link) {
                Ok(path) => {
                    if observed(matches(&proc, &path)) {
                        return Ok(true);
                    }
                }
                Err(e) if vanished(&e) => {}
                Err(e) => {
                    observed(Err(observation_io(e)));
                }
            }
        }
        // A mapping can remain after the original descriptor was closed.
        // Linux proc maps encodes newlines as the literal sequence \012.
        use std::io::{BufRead, BufReader};
        let maps = match fs::File::open(proc.join("maps")) {
            Ok(file) => file,
            Err(e) if vanished(&e) => continue,
            Err(e) => {
                observed(Err(observation_io(e)));
                continue;
            }
        };
        for line in BufReader::new(maps).split(b'\n') {
            let line = match line {
                Ok(line) => line,
                Err(e) if vanished(&e) => break,
                Err(e) => {
                    observed(Err(observation_io(e)));
                    break;
                }
            };
            let mut fields = line.as_slice();
            for _ in 0..5 {
                let Some(end) = fields.iter().position(|b| b.is_ascii_whitespace()) else {
                    fields = &[];
                    break;
                };
                fields = &fields[end..];
                let start = fields
                    .iter()
                    .position(|b| !b.is_ascii_whitespace())
                    .unwrap_or(fields.len());
                fields = &fields[start..];
            }
            if !fields.starts_with(b"/") {
                continue;
            }
            let path = PathBuf::from(std::ffi::OsString::from_vec(fields.to_vec()));
            if observed(matches(&proc, &path)) {
                return Ok(true);
            }
            // Check both representations; a literal backslash in a path can
            // be indistinguishable from the kernel's newline escape.
            let mut decoded = Vec::with_capacity(fields.len());
            let mut pos = 0;
            while pos < fields.len() {
                if fields[pos..].starts_with(b"\\012") {
                    decoded.push(b'\n');
                    pos += 4;
                } else {
                    decoded.push(fields[pos]);
                    pos += 1;
                }
            }
            if observed(matches(
                &proc,
                &PathBuf::from(std::ffi::OsString::from_vec(decoded)),
            )) {
                return Ok(true);
            }
        }
    }
    match incomplete {
        Some(error) => Err(error),
        None => Ok(false),
    }
}

fn require_no_os_consumers(path: &Path, presentation: bool) -> RuntimeResult<()> {
    if process_consumer(Path::new("/proc"), path, presentation)? {
        return Err(uncertain("observed an active cache process consumer"));
    }
    Ok(())
}

impl PgRuntime {
    /// Local native owner API for the existing scoped cache operator. No
    /// generic privileged command, MCP route, or caller-supplied path/guard.
    /// A retry uses the same operation UUID, never a new deletion identity.
    pub fn retire_incremental_cache(
        &self,
        workspace: &str,
        head: &str,
        source_digest: &str,
        operation: Uuid,
    ) -> RuntimeResult<serde_json::Value> {
        self.retire_incremental_selection(workspace, head, source_digest, operation, None)
    }

    /// One compiler crate, with a caller-supplied remaining-cycle budget
    /// bounded by the fixed maximum. The native effect remeasures under PG.
    pub fn retire_incremental_crate(
        &self,
        workspace: &str,
        head: &str,
        source_digest: &str,
        operation: Uuid,
        crate_name: &str,
        budget: u64,
    ) -> RuntimeResult<serde_json::Value> {
        let selection = CrateSelection {
            name: crate_name.into(),
            budget,
        };
        selection.validate()?;
        self.retire_incremental_selection(
            workspace,
            head,
            source_digest,
            operation,
            Some(selection),
        )
    }

    fn retire_incremental_selection(
        &self,
        workspace: &str,
        head: &str,
        source_digest: &str,
        operation: Uuid,
        selection: Option<CrateSelection>,
    ) -> RuntimeResult<serde_json::Value> {
        universal::validate_id(workspace, "workspaceId").map_err(io)?;
        let hex = |s: &str| {
            s.bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        };
        if head.len() != 40
            || !hex(head)
            || !source_digest
                .strip_prefix("sha256:")
                .is_some_and(|d| d.len() == 64 && hex(d))
            || operation.is_nil()
        {
            return Err(uncertain("invalid incremental retirement identity"));
        }
        let root = self.config.executor.canonical_store_root().map_err(io)?;
        let journal_root = root.join("lifecycle-receipts");
        let journal = journal_root.join(format!("native-incremental-{operation}"));
        let already_detached = match fs::symlink_metadata(&journal) {
            Ok(_) => {
                trusted_directory(&journal_root, true)?;
                trusted_directory(&journal, true)?;
                let _lease = operation_lock(&journal)?;
                match read_receipt(&journal.join("detached.json"))? {
                    Some(marker) => {
                        let plan = read_receipt(&journal.join("plan.json"))?
                            .ok_or_else(|| uncertain("missing original intent"))?;
                        let p: Plan = serde_json::from_slice(&plan).map_err(io)?;
                        if p.operation != operation
                            || p.workspace != workspace
                            || p.head != head
                            || p.source_digest != source_digest
                            || p.crate_selection != selection
                            || marker != plan
                        {
                            return Err(uncertain("recovery identity differs from durable intent"));
                        }
                        true
                    }
                    None => false,
                }
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => false,
            Err(e) => return Err(io(e)),
        };
        if !already_detached {
            self.detach_incremental_selection(
                workspace,
                head,
                source_digest,
                operation,
                selection.as_ref(),
                |path| require_no_os_consumers(path, true),
            )?;
        }
        self.dispose_detached_incremental_cache(operation, |path| {
            require_no_os_consumers(path, false)
        })?;
        let plan: Plan = serde_json::from_slice(
            &read_receipt(&journal.join("result.json"))?
                .ok_or_else(|| uncertain("missing completion receipt"))?,
        )
        .map_err(io)?;
        if plan.operation != operation
            || plan.workspace != workspace
            || plan.head != head
            || plan.source_digest != source_digest
            || plan.crate_selection != selection
        {
            return Err(uncertain("completed operation identity mismatch"));
        }
        let mut result = json!({"kind":"ordivon.pg-native-incremental-cache-retirement",
            "schemaVersion":1,"operationId":operation,"workspaceId":workspace,
            "effect":"evicted","cacheScope":"cargo-debug-incremental",
            "sourceHead":head,"sourceStateDigest":source_digest,
            "receipt":journal,"sourceAndArtifactsPreserved":true});
        if let Some(selection) = selection {
            let bytes = plan
                .allocated_bytes
                .ok_or_else(|| uncertain("missing crate allocation witness"))?;
            if bytes == 0 || bytes > selection.budget {
                return Err(uncertain("invalid completion allocation witness"));
            }
            result["cacheScope"] = json!("cargo-debug-incremental-crate");
            result["crateName"] = json!(selection.name);
            result["budgetBytes"] = json!(selection.budget);
            result["allocatedBytes"] = json!(bytes);
        }
        Ok(result)
    }

    /// Native local-owner subtransaction. Requires a fresh physical consumer
    /// observation under the exact PG fence, never an externally supplied flag.
    /// No public RPC/CLI is registered by this module.
    #[cfg(test)]
    pub(crate) fn detach_incremental_cache(
        &self,
        workspace: &str,
        head: &str,
        source_digest: &str,
        operation: Uuid,
        observe_no_external_consumers: impl FnOnce(&Path) -> RuntimeResult<()>,
    ) -> RuntimeResult<PathBuf> {
        self.detach_incremental_selection(
            workspace,
            head,
            source_digest,
            operation,
            None,
            observe_no_external_consumers,
        )
    }

    // Test-binary-only boundary: the child executes the actual native
    // scoped detachment with real OS observation, then the parent can
    // terminate it before disposal without a racy timer or production hook.
    #[cfg(test)]
    pub(crate) fn detach_crate_for_crash_test(
        &self,
        workspace: &str,
        head: &str,
        digest: &str,
        operation: Uuid,
        name: &str,
        budget: u64,
    ) -> RuntimeResult<PathBuf> {
        let selection = CrateSelection {
            name: name.into(),
            budget,
        };
        self.detach_incremental_selection(
            workspace,
            head,
            digest,
            operation,
            Some(&selection),
            |path| require_no_os_consumers(path, true),
        )
    }

    fn detach_incremental_selection(
        &self,
        workspace: &str,
        head: &str,
        source_digest: &str,
        operation: Uuid,
        selection: Option<&CrateSelection>,
        observe_no_external_consumers: impl FnOnce(&Path) -> RuntimeResult<()>,
    ) -> RuntimeResult<PathBuf> {
        universal::validate_id(workspace, "workspaceId").map_err(io)?;
        let root = self.config.executor.canonical_store_root().map_err(io)?;
        let build = self.config.executor.workspace_build_cache_path(workspace);
        let live = live_path(&build, selection)?;
        let mut db = self.store()?;
        let mut tx = self.begin_workspace_effect_tx(&mut db)?;
        // The native Job/Claim and continuation predicates are the same as close.
        self.require_no_workspace_consumers(&mut tx, workspace)?;
        super::retirement::require_recent_pg_job_consumer_continuation(&mut tx, workspace)?;
        // Preserve the stricter cache actuator's successful latest Job requirement.
        let last: Option<String> = tx.query_opt("SELECT resolution FROM jobs WHERE workspace_id=$1 ORDER BY created_at_ms DESC,job_id DESC LIMIT 1",&[&workspace]).map_err(io)?.and_then(|r|r.get(0));
        if last.as_deref() != Some("succeeded") {
            return Err(uncertain(
                "incremental cache lacks a settled successful Job witness",
            ));
        }
        let record = universal::load_workspace_record(&self.config.executor, workspace)
            .map_err(super::super::super::error::map_universal_error)?;
        let (observed_head, _, _) =
            universal::workspace_head_and_dirty_at(Path::new(&record.workspace_path))
                .map_err(super::super::super::error::map_universal_error)?;
        let digest = universal::workspace_source_state_digest(&self.config.executor, workspace)
            .map_err(io)?;
        if observed_head != head || digest != source_digest {
            return Err(uncertain("Workspace source witness changed"));
        }
        observe_no_external_consumers(&build)?;
        let journal_root = root.join("lifecycle-receipts");
        private_dir(&journal_root)?;
        let journal = journal_root.join(format!("native-incremental-{operation}"));
        private_dir(&journal)?;
        let _lease = operation_lock(&journal)?;
        let detached_root = root.join("cache").join(".native-incremental-detached");
        validate_mount_boundary(&root.join("cache"), &detached_root).map_err(io)?;
        private_dir(&detached_root)?;
        let detached = detached_root.join(operation.to_string());
        let plan_path = journal.join("plan.json");
        let marker = journal.join("detached.json");
        let plan = if let Some(bytes) = read_receipt(&plan_path)? {
            let p: Plan = serde_json::from_slice(&bytes).map_err(io)?;
            if p.operation != operation
                || p.workspace != workspace
                || p.head != head
                || p.source_digest != source_digest
                || p.crate_selection.as_ref() != selection
            {
                return Err(uncertain("operation identity differs from durable intent"));
            }
            p
        } else {
            let allocated_bytes = measure_scope(&build, selection)?;
            let (device, inode) =
                identity(&live)?.ok_or_else(|| uncertain("incremental cache vanished"))?;
            let p = Plan {
                operation,
                workspace: workspace.into(),
                source_digest: source_digest.into(),
                head: head.into(),
                device,
                inode,
                crate_selection: selection.cloned(),
                allocated_bytes,
            };
            immutable(&plan_path, &serde_json::to_vec(&p).map_err(io)?)?;
            p
        };
        let expected = Some((plan.device, plan.inode));
        let bytes = serde_json::to_vec(&plan).map_err(io)?;
        if let Some(result) = read_receipt(&journal.join("result.json"))? {
            if result == bytes
                && read_receipt(&marker)?.as_deref() == Some(bytes.as_slice())
                && identity(&detached)?.is_none()
                && identity(&live)? != expected
            {
                workspace_effect_commit(tx.commit(), "incremental cache completed replay")?;
                return Ok(detached);
            }
            return Err(uncertain(
                "completed cache receipt disagrees with physical identity",
            ));
        }
        if read_receipt(&marker)?.is_some() {
            if read_receipt(&marker)?.as_deref() != Some(bytes.as_slice())
                || identity(&detached)? != expected
                || identity(&live)? == expected
            {
                return Err(uncertain("detached marker and physical identity disagree"));
            }
        } else if identity(&detached)? == expected && identity(&live)? != expected {
            // Recovery after rename but before durable marker. Never rename a
            // regenerated live cache; recover only the original directory inode.
            universal::sync_directory(&detached_root).map_err(io)?;
            universal::sync_directory(
                live.parent()
                    .ok_or_else(|| uncertain("missing cache parent"))?,
            )
            .map_err(io)?;
            immutable(&marker, &bytes)?;
        } else if identity(&detached)?.is_none() && identity(&live)? == expected {
            if measure_scope(&build, selection)? != plan.allocated_bytes {
                return Err(uncertain(
                    "incremental cache allocation changed before detachment",
                ));
            }
            universal::rename_path_durable(&live, &detached, false, "detach incremental cache")
                .map_err(io)?;
            if identity(&detached)? != expected {
                return Err(uncertain("detached directory identity mismatch"));
            }
            immutable(&marker, &bytes)?;
        } else {
            return Err(uncertain(
                "cache intent requires reconciliation; no effect repeated",
            ));
        }
        workspace_effect_commit(tx.commit(), "incremental cache detach")?;
        Ok(detached)
    }

    /// Disposal/replay of the already-detached inode, never the live cache.
    /// Called only after native detach returned success. An immutable marker
    /// commits the detach before disposal, including the response-loss case.
    pub(crate) fn dispose_detached_incremental_cache(
        &self,
        operation: Uuid,
        observe_no_external_consumers: impl FnOnce(&Path) -> RuntimeResult<()>,
    ) -> RuntimeResult<()> {
        let root = self.config.executor.canonical_store_root().map_err(io)?;
        let journal = root
            .join("lifecycle-receipts")
            .join(format!("native-incremental-{operation}"));
        trusted_directory(&root.join("lifecycle-receipts"), true)?;
        trusted_directory(&journal, true)?;
        let _lease = operation_lock(&journal)?;
        let bytes = read_receipt(&journal.join("plan.json"))?
            .ok_or_else(|| uncertain("missing retirement intent"))?;
        let p: Plan = serde_json::from_slice(&bytes).map_err(io)?;
        if p.operation != operation
            || read_receipt(&journal.join("detached.json"))?.as_deref() != Some(bytes.as_slice())
        {
            return Err(uncertain("no durable detached witness"));
        }
        universal::validate_id(&p.workspace, "workspaceId").map_err(io)?;
        let detached_root = root.join("cache").join(".native-incremental-detached");
        validate_mount_boundary(&root.join("cache"), &detached_root).map_err(io)?;
        trusted_directory(&detached_root, true)?;
        let detached = detached_root.join(operation.to_string());
        let expected = Some((p.device, p.inode));
        let live = live_path(
            &self
                .config
                .executor
                .workspace_build_cache_path(&p.workspace),
            p.crate_selection.as_ref(),
        )?;
        if identity(&live)? == expected {
            return Err(uncertain("original inode still visible at live cache"));
        }
        let current = identity(&detached)?;
        if let Some(result) = read_receipt(&journal.join("result.json"))? {
            if result == bytes && current.is_none() {
                return Ok(());
            }
            return Err(uncertain("disposal result disagrees with physical state"));
        }
        if current.is_some() {
            if current != expected {
                return Err(uncertain("detached directory replaced"));
            }
            observe_no_external_consumers(&detached)?;
            // A partially unlinked rustc tree remains a subset of the
            // qualified grammar; unknown content or mount blocks recovery.
            if let Some(selection) = &p.crate_selection {
                let bytes = p
                    .allocated_bytes
                    .ok_or_else(|| uncertain("missing crate allocation witness"))?;
                if bytes == 0 || bytes > selection.budget {
                    return Err(uncertain("invalid crate allocation witness"));
                }
                validate_crate_contents(&detached, bytes, false, true).map_err(io)?;
            } else {
                validate_incremental_contents(&detached).map_err(io)?;
            }
            fs::remove_dir_all(&detached).map_err(io)?;
        }
        universal::sync_directory(&detached_root).map_err(io)?;
        immutable(&journal.join("result.json"), &bytes)?;
        Ok(())
    }
}

#[cfg(test)]
mod physical_process_observation_tests {
    use super::*;
    #[test]
    fn positive_witness_dominates_incomplete_observation_but_not_clear() {
        let root = tempfile::tempdir().unwrap();
        let cache = root.path().join("cache");
        fs::create_dir(&cache).unwrap();
        let proc_root = root.path().join("proc");
        fs::create_dir(&proc_root).unwrap();
        let entry = proc_root.join("1");
        fs::create_dir(&entry).unwrap();
        // Deterministic non-vanished error, even when the test runs as root.
        fs::write(entry.join("fd"), b"not a directory").unwrap();
        std::os::unix::fs::symlink(&cache, entry.join("cwd")).unwrap();
        assert!(process_consumer(&proc_root, &cache, false).unwrap());
        fs::remove_file(entry.join("cwd")).unwrap();
        let error = process_consumer(&proc_root, &cache, false).unwrap_err();
        assert_eq!(error.code, io("incomplete observation").code);
        assert_eq!(error.message, "CACHE_OS_OBSERVATION_IO");
        fs::remove_file(entry.join("fd")).unwrap();
        fs::create_dir(entry.join("fd")).unwrap();
        fs::write(entry.join("maps"), b"").unwrap();
        assert!(!process_consumer(&proc_root, &cache, false).unwrap());
    }
    #[test]
    fn incomplete_observation_origin_is_bounded_and_preserves_failure() {
        for (kind, expected) in [
            (
                std::io::ErrorKind::PermissionDenied,
                "CACHE_OS_OBSERVATION_PERMISSION_DENIED",
            ),
            (std::io::ErrorKind::Other, "CACHE_OS_OBSERVATION_IO"),
        ] {
            let error = observation_io(std::io::Error::new(kind, "private fixture"));
            let original = io(std::io::Error::new(kind, "private fixture"));
            assert_eq!(error.code, original.code);
            assert_eq!(error.retryable, original.retryable);
            assert_eq!(error.message, expected);
        }
    }
    #[test]
    fn real_kernel_open_descriptor_blocks_exact_cache_but_not_neighbor() {
        let root = tempfile::tempdir().unwrap();
        let cache = root.path().join("cache");
        let neighbor = root.path().join("neighbor");
        fs::create_dir(&cache).unwrap();
        fs::create_dir(&neighbor).unwrap();
        fs::write(cache.join("graph"), b"data").unwrap();
        let proc_root = root.path().join("proc");
        fs::create_dir(&proc_root).unwrap();
        let pid = std::process::id().to_string();
        std::os::unix::fs::symlink(Path::new("/proc").join(&pid), proc_root.join(&pid)).unwrap();
        let file = fs::File::open(cache.join("graph")).unwrap();
        assert!(process_consumer(&proc_root, &cache, false).unwrap());
        assert!(!process_consumer(&proc_root, &neighbor, false).unwrap());
        drop(file);
        assert!(!process_consumer(&proc_root, &cache, false).unwrap());
    }
}
