// Workspace continuation is one owner-local deletion precondition. Apply it
// after the path-specific dirty/source diagnostics, but before *every* path
// that can physically remove an open Workspace. A caller assertion is not
// cryptographic proof of release; this guards accidental cleaners only.
fn require_recent_workspace_consumer_release(
    created_unix_ms: u128,
    consumer_released: bool,
) -> Result<(), UniversalExecError> {
    const CONTINUATION_HOLD_MS: u128 = 4 * 60 * 60 * 1000;
    if !consumer_released && now_unix_ms()? < created_unix_ms.saturating_add(CONTINUATION_HOLD_MS) {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::WorkspaceStateMismatch,
            "Workspace is inside the bounded consumer continuation window; explicit consumerReleased is required before close",
            Some("consumerReleased"),
            false,
        ));
    }
    Ok(())
}

#[cfg(target_os = "linux")]
fn installed_systemd_workspace_consumers_at(
    workspace_path: &Path,
    roots: &[&Path],
) -> Result<Vec<String>, UniversalExecError> {
    const MAX_UNIT_BYTES: u64 = 1024 * 1024;
    const MAX_ENTRIES: usize = 65536;
    const MAX_DEPTH: usize = 12;
    if !workspace_path.is_absolute() {
        return Err(external_unit_inspection_error("Workspace consumer path is not absolute"));
    }
    let workspace_id = workspace_path.file_name().and_then(|name| name.to_str())
        .ok_or_else(|| external_unit_inspection_error("Workspace ID is invalid"))?;
    let prefix = workspace_path.to_string_lossy().into_owned();
    let template_parent = workspace_path.parent()
        .ok_or_else(|| external_unit_inspection_error("Workspace root is invalid"))?;
    let template_i = format!("{}/%i", template_parent.display());
    let template_unescaped = format!("{}/%I", template_parent.display());
    let mut matches = Vec::new();
    let mut observed_entries = 0_usize;
    let mut pending = Vec::new();
    let mut canonical_roots = Vec::new();
    for root in roots {
        let metadata = match fs::symlink_metadata(root) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => continue,
            Err(_) => {
                return Err(external_unit_inspection_error(
                    "systemd unit root is unreadable",
                ));
            }
        };
        if !metadata.file_type().is_dir() {
            return Err(external_unit_inspection_error(
                "systemd unit root is not a regular directory",
            ));
        }
        canonical_roots.push(fs::canonicalize(root).map_err(|_| {
            external_unit_inspection_error("systemd unit root cannot be canonicalized")
        })?);
        pending.push(((*root).to_path_buf(), 0_usize));
    }
    while let Some((directory, depth)) = pending.pop() {
        if depth > MAX_DEPTH {
            return Err(external_unit_inspection_error(
                "unit directory depth exceeded limit",
            ));
        }
        let entries = fs::read_dir(&directory).map_err(|_| {
            external_unit_inspection_error("could not enumerate systemd unit directory")
        })?;
        for entry in entries {
            observed_entries += 1;
            if observed_entries > MAX_ENTRIES {
                return Err(external_unit_inspection_error(
                    "systemd unit inventory exceeded bound",
                ));
            }
            let entry = entry.map_err(|_| {
                external_unit_inspection_error("systemd unit inventory was unreadable")
            })?;
            let path = entry.path();
            let file_type = entry.file_type().map_err(|_| {
                external_unit_inspection_error("systemd unit file type was unreadable")
            })?;
            if file_type.is_dir() {
                pending.push((path, depth + 1));
                continue;
            }
            if !file_type.is_file() && !file_type.is_symlink() {
                continue;
            }
            let name = path.file_name().and_then(|s| s.to_str()).unwrap_or("");
            if ![
                ".service",
                ".timer",
                ".socket",
                ".path",
                ".mount",
                ".automount",
                ".conf",
            ]
            .iter()
            .any(|suffix| name.ends_with(suffix))
            {
                continue;
            }
            // A systemctl-linked unit may point outside every scanned unit
            // directory. Do not equate the link's identity with its content.
            let instance_alias = name.contains(&format!("@{workspace_id}."));
            if file_type.is_symlink() {
                let resolved = match fs::canonicalize(&path) {
                    Ok(resolved) => resolved,
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                        // An unrelated dangling link has no loadable source NOW;
                        // it cannot block every Workspace close in the system.
                        // An explicit Workspace link still preserves its root.
                        let target = fs::read_link(&path).map_err(|_| {
                            external_unit_inspection_error("systemd symlink cannot be read")
                        })?;
                        let next = if target.is_absolute() {
                            target
                        } else {
                            path.parent().unwrap_or(&directory).join(target)
                        };
                        // Missing unit files have no loaded bytes to inspect.
                        // Check the exact Workspace path component, not a
                        // substring: ws-target-copy must not retain ws-target.
                        let mut lexical = std::path::PathBuf::new();
                        for component in next.components() {
                            match component {
                                std::path::Component::ParentDir => {
                                    lexical.pop();
                                }
                                std::path::Component::CurDir => {}
                                other => lexical.push(other.as_os_str()),
                            }
                        }
                        if lexical.starts_with(Path::new(&prefix)) {
                            matches.push(path.display().to_string());
                            continue;
                        }
                        if let Ok(metadata) = fs::symlink_metadata(&next) {
                            if metadata.file_type().is_symlink() {
                                return Err(external_unit_inspection_error(
                                    "unresolved nested systemd symlink requires inspection",
                                ));
                            }
                        }
                        continue; // missing unrelated unit: no current file content
                    }
                    Err(_) => {
                        return Err(external_unit_inspection_error(
                            "systemd unit symlink target is not inspectable",
                        ));
                    }
                };
                if resolved == Path::new("/dev/null") {
                    continue; // systemd masked unit: cannot be activated
                }
                if resolved.starts_with(Path::new(&prefix)) {
                    matches.push(path.display().to_string());
                    continue;
                }
                if canonical_roots
                    .iter()
                    .any(|root| resolved.starts_with(root))
                    && !instance_alias
                {
                    // The same ordinary unit file is independently enumerated
                    // in a scanned root; only a named template instance needs
                    // this alias inspected for its %i expansion.
                    continue;
                }
            }
            let metadata = fs::metadata(&path).map_err(|_| {
                external_unit_inspection_error("systemd unit metadata is unreadable")
            })?;
            if !metadata.is_file() {
                return Err(external_unit_inspection_error(
                    "systemd unit alias is not a regular file",
                ));
            }
            if metadata.len() > MAX_UNIT_BYTES {
                return Err(external_unit_inspection_error(
                    "systemd unit file exceeds inspection bound",
                ));
            }
            let content = fs::read_to_string(&path)
                .map_err(|_| external_unit_inspection_error("systemd unit bytes are unreadable"))?;
            let consumes = content.lines().any(|line| {
                let line = line.trim_start();
                if line.is_empty() || line.starts_with('#') || line.starts_with(';') {
                    return false;
                }
                if instance_alias && (
                    line.contains(&template_i) || line.contains(&template_unescaped)
                ) {
                    // For installed agent@ws-id.service, systemd expands %i
                    // to ws-id; a literal-only source search misses it.
                    return true;
                }
                let mut suffix = line;
                while let Some(offset) = suffix.find(&prefix) {
                    let tail = &suffix[offset + prefix.len()..];
                    if tail.chars().next().is_none_or(|next| {
                        !next.is_ascii_alphanumeric() && next != '.' && next != '_' && next != '-'
                    }) {
                        return true;
                    }
                    suffix = tail;
                }
                false
            });
            if consumes {
                matches.push(path.display().to_string());
            }
        }
    }
    matches.sort();
    matches.dedup();
    Ok(matches)
}

// Installed file scanning cannot see a loaded manager's transient units or
// already-unlinked unit source. Query the native read-only manager projection;
// this is an additional bounded fence, never a completeness/TOCTOU proof.
#[cfg(target_os = "linux")]
fn manager_unit_consumers_at(
    properties: &str,
    workspace_path: &Path,
    expected_names: &[String],
) -> Result<Vec<String>, UniversalExecError> {
    use std::collections::HashSet;
    let expected: HashSet<&str> = expected_names.iter().map(String::as_str).collect();
    let mut seen = HashSet::new();
    let mut hits = Vec::new();
    if !workspace_path.is_absolute() {
        return Err(external_unit_inspection_error("Workspace consumer path is not absolute"));
    }
    let prefix = workspace_path.to_string_lossy().into_owned();
    for unit in properties.split("\n\n").filter(|unit| !unit.trim().is_empty()) {
        let mut name = None;
        let mut state = None;
        let mut consumes = false;
        for line in unit.lines() {
            if let Some(id) = line.strip_prefix("Id=") {
                name = Some(id);
            } else if let Some(value) = line.strip_prefix("LoadState=") {
                state = Some(value);
            } else if [
                "WorkingDirectory=", "ExecStart=", "ExecStartPre=",
                "ExecStartPost=", "ExecCondition=", "Environment=",
                "EnvironmentFiles=", "RootDirectory=", "RootImage=",
            ].iter().any(|field| line.starts_with(field)) {
                let mut remainder = line;
                while let Some(start) = remainder.find(&prefix) {
                    let suffix = &remainder[start + prefix.len()..];
                    if suffix.chars().next().is_none_or(|next| {
                        !next.is_ascii_alphanumeric() && next != '.' && next != '_' && next != '-'
                    }) {
                        consumes = true;
                        break;
                    }
                    remainder = suffix;
                }
            }
        }
        let name = name.ok_or_else(|| external_unit_inspection_error(
            "manager response lacks unit identity",
        ))?;
        // --all also includes retained failed/not-found and masked units.
        // Their normalized properties remain observable, even though there
        // may be no loadable unit file. Do not confuse LoadState with whether
        // the returned manager identity is valid or still has a reference.
        if !expected.contains(name)
            || !seen.insert(name)
            || !matches!(state, Some("loaded" | "not-found" | "masked"))
        {
            return Err(external_unit_inspection_error(
                "manager unit changed state or identity during inspection",
            ));
        }
        if consumes { hits.push(name.to_string()); }
    }
    if seen.len() != expected.len() {
        return Err(external_unit_inspection_error("manager omitted an enumerated unit"));
    }
    Ok(hits)
}

#[cfg(target_os = "linux")]
fn manager_read_only_query(args: &[&str]) -> Result<String, UniversalExecError> {
    // Native GNU timeout bounds a hung system bus; no shell or effectful verb.
    let result = std::process::Command::new("/usr/bin/timeout")
        .args(["-k", "1s", "8s", "/usr/bin/systemctl"])
        .args(args)
        .output()
        .map_err(|_| external_unit_inspection_error("native manager CLI unavailable"))?;
    if !result.status.success() || result.stdout.len() > 8 * 1024 * 1024 {
        return Err(external_unit_inspection_error("manager query failed or exceeded bounds"));
    }
    String::from_utf8(result.stdout)
        .map_err(|_| external_unit_inspection_error("manager query output invalid UTF-8"))
}

#[cfg(target_os = "linux")]
fn ensure_no_loaded_manager_consumer_at(workspace_path: &Path) -> Result<(), UniversalExecError> {
    // The system manager does not exist in non-systemd PID1 environments.
    // User manager / arbitrary process readsets remain outside this check.
    if !Path::new("/run/systemd/system").is_dir() {
        return Ok(());
    }
    let list = manager_read_only_query(&[
        "list-units", "--all", "--plain", "--no-legend", "--no-pager",
    ])?;
    let mut names = Vec::new();
    for line in list.lines().filter(|line| !line.trim().is_empty()) {
        let mut fields = line.split_whitespace();
        let first = fields.next().unwrap_or("");
        let name = if first == "●" { fields.next().unwrap_or("") } else { first };
        if name.is_empty() || !name.contains('.') {
            return Err(external_unit_inspection_error("invalid loaded manager unit name"));
        }
        names.push(name.to_string());
        if names.len() > 4096 {
            return Err(external_unit_inspection_error("loaded unit count exceeds bound"));
        }
    }
    if names.is_empty() {
        return Ok(());
    }
    let mut args = vec![
        "show", "--all", "--no-pager",
        "--property=Id,LoadState,WorkingDirectory,ExecStart,ExecStartPre,ExecStartPost,ExecCondition,Environment,EnvironmentFiles,RootDirectory,RootImage",
        "--", // -.mount is a valid live unit; never reinterpret it as a CLI flag.
    ];
    args.extend(names.iter().map(String::as_str));
    let properties = manager_read_only_query(&args)?;
    let consumers = manager_unit_consumers_at(&properties, workspace_path, &names)?;
    if !consumers.is_empty() {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::WorkspaceStateMismatch,
            format!("loaded systemd manager still consumes Workspace: {}", consumers.join(", ")),
            Some("workspaceId"),
            true,
        ));
    }
    Ok(())
}

#[cfg(all(test, target_os = "linux"))]
fn legacy_test_workspace(workspace_id: &str) -> std::path::PathBuf {
    Path::new("/var/lib/ordivon/runtime/workspaces").join(workspace_id)
}

#[cfg(all(test, target_os = "linux"))]
fn installed_systemd_workspace_consumers(
    workspace_id: &str, roots: &[&Path],
) -> Result<Vec<String>, UniversalExecError> {
    installed_systemd_workspace_consumers_at(&legacy_test_workspace(workspace_id), roots)
}

#[cfg(all(test, target_os = "linux"))]
fn manager_unit_consumers(
    properties: &str, workspace_id: &str, expected_names: &[String],
) -> Result<Vec<String>, UniversalExecError> {
    manager_unit_consumers_at(
        properties, &legacy_test_workspace(workspace_id), expected_names
    )
}

#[cfg(all(test, target_os = "linux"))]
fn ensure_no_loaded_manager_consumer(workspace_id: &str) -> Result<(), UniversalExecError> {
    ensure_no_loaded_manager_consumer_at(&legacy_test_workspace(workspace_id))
}

#[cfg(all(test, target_os = "linux"))]
fn ensure_no_installed_systemd_consumer(
    workspace_id: &str, roots: &[&Path],
) -> Result<(), UniversalExecError> {
    ensure_no_installed_systemd_consumer_at(&legacy_test_workspace(workspace_id), roots)
}

#[cfg(target_os = "linux")]
fn external_unit_inspection_error(reason: &str) -> UniversalExecError {
    UniversalExecError::new(
        UniversalExecErrorCode::WorkspaceStateMismatch,
        format!("cannot prove installed systemd consumer absence: {reason}"),
        Some("workspaceId"),
        true,
    )
}

#[cfg(target_os = "linux")]
fn ensure_no_installed_systemd_consumer_at(
    workspace_path: &Path,
    roots: &[&Path],
) -> Result<(), UniversalExecError> {
    let matches = installed_systemd_workspace_consumers_at(workspace_path, roots)?;
    if matches.is_empty() {
        return Ok(());
    }
    Err(UniversalExecError::new(
        UniversalExecErrorCode::WorkspaceStateMismatch,
        format!(
            "installed systemd unit still consumes Workspace: {}",
            matches.join(", ")
        ),
        Some("workspaceId"),
        true,
    ))
}

// Never interpret a persisted CLOSING intent as a live Workspace. Its
// immutable source witness is what survives the non-atomic Git/record boundary.
fn decode_closing_workspace_record(
    bytes: &[u8],
) -> Result<Option<ClosingWorkspaceRecord>, UniversalExecError> {
    let value: serde_json::Value = serde_json::from_slice(bytes).map_err(|error| {
        UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            format!("invalid Workspace identity record: {error}"),
            Some("workspaceId"),
            false,
        )
    })?;
    if value.get("state").and_then(serde_json::Value::as_str) != Some("closing") {
        return Ok(None);
    }
    let closing: ClosingWorkspaceRecord = serde_json::from_value(value).map_err(|error| {
        UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            format!("invalid durable Workspace closing intent: {error}"),
            Some("workspaceId"),
            false,
        )
    })?;
    if closing.schema_version != UNIVERSAL_EXEC_SCHEMA_VERSION
        || closing.state != "closing"
        || !closing.source_state_digest.starts_with("sha256:")
        || closing.source_state_digest.len() != 71
        || !closing.source_state_digest[7..].bytes().all(|b| b.is_ascii_hexdigit())
        || !matches!(closing.final_head.len(), 40 | 64)
        || !closing.final_head.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            "durable Workspace closing intent has invalid identity or source witness",
            Some("workspaceId"),
            false,
        ));
    }
    Ok(Some(closing))
}

// Keep the existing installed + loaded systemd consumer fence on both first
// close and interrupted-close resume: no bypass for a still-present directory.
#[cfg(target_os = "linux")]
fn ensure_no_closing_workspace_systemd_consumer(target: &Path) -> Result<(), UniversalExecError> {
    if target.exists() {
        ensure_no_installed_systemd_consumer_at(
            target,
            &[
                Path::new("/etc/systemd/system.control"),
                Path::new("/run/systemd/system.control"),
                Path::new("/run/systemd/transient"),
                Path::new("/run/systemd/generator.early"),
                Path::new("/etc/systemd/system"),
                Path::new("/etc/systemd/system.attached"),
                Path::new("/run/systemd/system"),
                Path::new("/run/systemd/system.attached"),
                Path::new("/run/systemd/generator"),
                Path::new("/usr/local/lib/systemd/system"),
                Path::new("/usr/lib/systemd/system"),
                Path::new("/run/systemd/generator.late"),
            ],
        )?;
        if target.starts_with(Path::new("/var/lib/ordivon")) {
            ensure_no_loaded_manager_consumer_at(target)?;
        }
    }
    Ok(())
}

// A partially completed Git removal can leave empty directories behind.
// The original source CAS does not attest to the contents of a later residue.
// Never recursively delete files, symlinks or Windows junctions on replay.
fn remove_empty_closing_residue(target: &Path) -> Result<(), UniversalExecError> {
    let mut pending = vec![target.to_path_buf()];
    let mut directories = Vec::new();
    while let Some(path) = pending.pop() {
        let meta = fs::symlink_metadata(&path)
            .map_err(|e| io_error(&path, "inspect closing residue", e))?;
        if !meta.is_dir() || private_git_reparse(&meta) {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::WorkspaceDirty,
                "interrupted close retains files or redirected paths requiring fresh disposition",
                Some("workspaceId"),
                false,
            ));
        }
        for entry in fs::read_dir(&path).map_err(|e| io_error(&path, "list closing residue", e))? {
            let entry = entry.map_err(|e| io_error(&path, "read closing residue", e))?;
            pending.push(entry.path());
        }
        directories.push(path);
    }
    // remove_dir, unlike remove_dir_all, cannot delete new payload appearing
    // after the preflight; a nonempty directory leaves CLOSING recoverable.
    for path in directories.into_iter().rev() {
        fs::remove_dir(&path).map_err(|e| io_error(&path, "remove empty closing residue", e))?;
    }
    Ok(())
}

fn reconcile_closing_workspace(
    config: &UniversalExecutorConfig,
    request: &WorkspaceCloseRequest,
    record_path: &Path,
    target: &Path,
    closing: ClosingWorkspaceRecord,
) -> Result<WorkspaceCloseResult, UniversalExecError> {
    let workspace_id = &request.workspace_id;
    validate_open_identity(&closing.record, workspace_id)?;
    let record = bind_workspace_record_path(config, workspace_id, closing.record)?;
    if closing.force != request.force || closing.consumer_released != request.consumer_released
        || closing.age24_fence != request.age24_fence
    {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::WorkspaceStateMismatch,
            "Workspace closing reconciliation requires the originally admitted close parameters",
            Some("workspaceId"),
            false,
        ));
    }
    if let Some(expected) = &request.expected_source_state_digest {
        if expected != &closing.source_state_digest {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::RevisionMismatch,
                "interrupted Workspace closing source witness differs from expectedSourceStateDigest",
                Some("expectedSourceStateDigest"),
                false,
            ));
        }
    }
    let source_repo = Path::new(&record.source_repo);
    // The Git source is the sole authority for the original HEAD/rescue ref.
    // If it disappeared too, do not infer that no unique output remains.
    if !source_repo.is_dir() || canonical_directory(source_repo, "sourceRepo")?.to_string_lossy() != record.source_repo {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            "Workspace closing source repository is unavailable or changed identity",
            Some("workspaceId"),
            false,
        ));
    }
    // Same path is not enough if another Git repository was installed at
    // that path after the first physical removal. The original exact HEAD
    // must remain an object of the recorded source repository before
    // reconstructing a CLOSED tombstone from the persisted witness.
    let expected_commit = format!("{}^{{commit}}", closing.final_head);
    let verified_commit = workspace_git_command()
        .arg("-C")
        .arg(git_cli_path(source_repo))
        .args(["cat-file", "-e", &expected_commit])
        .output()
        .map_err(|error| tool_unavailable("git cat-file closing HEAD", error))?;
    if !verified_commit.status.success() {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::RevisionMismatch,
            "original Workspace closing HEAD is no longer present in its source Git repository",
            Some("workspaceId"),
            false,
        ));
    }
    let target_meta = match fs::symlink_metadata(target) {
        Ok(metadata) => Some(metadata),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
        Err(error) => return Err(io_error(target, "inspect interrupted Workspace close", error)),
    };
    if let Some(metadata) = &target_meta {
        if private_git_reparse(metadata) || !metadata.is_dir() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::MetadataCorrupt,
                "interrupted Workspace directory is not a regular managed directory",
                Some("workspaceId"),
                false,
            ));
        }
        #[cfg(target_os = "linux")]
        ensure_no_closing_workspace_systemd_consumer(target)?;
        let actual = canonical_directory(target, "workspacePath")?;
        if actual != Path::new(&record.workspace_path) {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::MetadataCorrupt,
                "interrupted Workspace path no longer matches original identity",
                Some("workspaceId"),
                false,
            ));
        }
        let git_marker = actual.join(".git");
        match fs::symlink_metadata(&git_marker) {
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                if request.expected_source_state_digest.as_deref()
                    != Some(closing.source_state_digest.as_str())
                    || registered_workspace_head(&record)?.is_some()
                {
                    return Err(UniversalExecError::new(
                        UniversalExecErrorCode::WorkspaceStateMismatch,
                        "partial Git removal requires exact original CAS and absent Git registration",
                        Some("workspaceId"),
                        false,
                    ));
                }
                if closing.final_head != record.source_revision {
                    ensure_rescue_ref(source_repo, workspace_id, &closing.final_head)?;
                }
                remove_empty_closing_residue(&actual)?;
                cleanup_workspace_caches(config, workspace_id)?;
                write_closed_workspace_record(
                    record_path,
                    Some(closing.source_state_digest.clone()),
                    closing.age24_fence,
                )?;
                return Ok(WorkspaceCloseResult {
                    workspace_id: workspace_id.clone(),
                    removed: true,
                    closure_disposition: WorkspaceClosureDisposition::Removed,
                    source_state_digest: Some(closing.source_state_digest),
                });
            }
            Err(error) => return Err(io_error(&git_marker, "inspect closing Git marker", error)),
            Ok(_) => {}
        }
        let current_head = git_output(&actual, ["rev-parse", "HEAD"])?;
        let observed_head = registered_workspace_head(&record)?;
        let current_source = workspace_source_state_digest_at(&actual)?;
        let common = git_output(&actual, ["rev-parse", "--path-format=absolute", "--git-common-dir"])?;
        let source_common = git_output(source_repo, ["rev-parse", "--path-format=absolute", "--git-common-dir"])?;
        if current_head.trim() != closing.final_head
            || observed_head.as_deref() != Some(closing.final_head.as_str())
            || common.trim() != source_common.trim()
            || current_source != closing.source_state_digest
        {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::RevisionMismatch,
                "interrupted Workspace Git identity or original source witness changed",
                Some("workspaceId"),
                false,
            ));
        }
        // The source digest does not include every ignored binary: even a
        // previously authorized FORCE must not erase a new artifact created
        // after CLOSING. Reconciliation of a still-present dirty worktree
        // needs a fresh owner decision; never replay the destructive FORCE.
        if !workspace_dirty_paths(&actual)?.sample.is_empty() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::WorkspaceDirty,
                "interrupted close contains output requiring fresh owner disposition",
                Some("workspaceId"),
                false,
            ));
        }
        if closing.final_head != record.source_revision {
            ensure_rescue_ref(&actual, workspace_id, &closing.final_head)?;
        }
        cleanup_workspace_caches(config, workspace_id)?;
        remove_git_worktree_from_workspace(&actual, request.force)?;
    } else {
        // Git removal completed before the process crashed writing CLOSED.
        // Never silently rewrite an OPEN record if Git still registers a
        // missing worktree: a partially removed Git effect remains UNKNOWN.
        if registered_workspace_head(&record)?.is_some() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::WorkspaceStateMismatch,
                "Git still registers interrupted Workspace despite absent physical directory",
                Some("workspaceId"),
                false,
            ));
        }
        // The original closing intent follows a completed rescue-ref check.
        if closing.final_head != record.source_revision {
            ensure_rescue_ref(source_repo, workspace_id, &closing.final_head)?;
        }
        cleanup_workspace_caches(config, workspace_id)?;
    }
    write_closed_workspace_record(record_path, Some(closing.source_state_digest.clone()), closing.age24_fence)?;
    Ok(WorkspaceCloseResult {
        workspace_id: workspace_id.clone(),
        removed: target_meta.is_some(),
        // Distinguish a physical removal completed by this replay from a
        // prior removal whose missing directory we merely reconciled.
        closure_disposition: if target_meta.is_some() {
            WorkspaceClosureDisposition::Removed
        } else {
            WorkspaceClosureDisposition::RecoveredMissing
        },
        source_state_digest: Some(closing.source_state_digest),
    })
}


/// Before the ORIGINAL Workspace CAS/close cleans caches, preserve any Git
/// content which exists ONLY in the unprivileged independent Git store.
/// This includes an empty Git commit (outer worktree clean), extra refs, or
/// a staged-only change. An ambiguous private repository is held, not GC'd.
#[cfg(any(unix, windows))]
fn workspace_private_git_has_outputs(
    private: &Path,
    original_sha: &str,
) -> Result<bool, UniversalExecError> {
    let meta = fs::symlink_metadata(private)
        .map_err(|e| io_error(private, "inspect private Git", e))?;
    if !meta.is_dir() || private_git_reparse(&meta) {
        return Ok(true);
    }
    let head_path = private.join("HEAD");
    let head_meta = fs::symlink_metadata(&head_path)
        .map_err(|e| io_error(&head_path, "inspect private Git HEAD", e))?;
    if !head_meta.is_file() || private_git_reparse(&head_meta) {
        return Ok(true);
    }
    let head = fs::read_to_string(&head_path)
        .map_err(|_| unfinished_open_error("private Git HEAD not readable"))?;
    if head.trim() != "ref: refs/heads/agent-work" {
        return Ok(true);
    }
    // Reject replaced paths without requiring one particular Git ref representation.
    // A packed ref need not have a loose file; Git resolves either representation.
    for (name, directory) in [("refs", true), ("refs/heads", true),
        ("refs/heads/agent-work", false), ("packed-refs", false)] {
        let path = private.join(name);
        match fs::symlink_metadata(&path) {
            Ok(meta) if !private_git_reparse(&meta)
                && if directory { meta.is_dir() } else { meta.is_file() } => {}
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(io_error(&path, "inspect private Git ref path", error)),
            _ => return Ok(true),
        }
    }
    // Native Git is the authority for the complete ref namespace, not
    // a filesystem scan of only branches/tags. Stash, notes, remote and
    // custom refs can retain a unique candidate while agent-work is clean.
    // At most two records are sufficient to disprove the exact-one claim.
    let refs = workspace_git_command()
        .arg("--git-dir")
        .arg(git_cli_path(private))
        .args(["for-each-ref", "--count=2", "--format=%(refname)%00%(objectname)%00%(symref)"])
        .output()
        .map_err(|e| tool_unavailable("git for-each-ref", e))?;
    if !refs.status.success() || !refs.stderr.is_empty() {
        return Err(unfinished_open_error("cannot prove complete private Git ref inventory"));
    }
    let expected = format!("refs/heads/agent-work\0{original_sha}\0\n");
    if refs.stdout != expected.as_bytes() {
        return Ok(true);
    }
    // A staged-only candidate changes this private Git index even if the
    // original root-owned linked Worktree's file digest is unchanged.
    let result = workspace_git_command()
        .arg("--git-dir")
        .arg(git_cli_path(private))
        .args(["-c", "core.fsmonitor=false", "diff-index", "--cached", "--quiet", "HEAD", "--"])
        .output()
        .map_err(|e| tool_unavailable("git", e))?;
    match result.status.code() {
        Some(0) => Ok(false),
        Some(1) => Ok(true),
        _ => Err(unfinished_open_error("cannot prove private Git index has no unique output")),
    }
}

#[cfg(not(any(unix, windows)))]
fn workspace_private_git_has_outputs(
    _private: &Path, _original_sha: &str,
) -> Result<bool, UniversalExecError> {
    Ok(false)
}

fn require_no_unreceived_private_git_candidate(
    config: &UniversalExecutorConfig,
    workspace_id: &str,
) -> Result<(), UniversalExecError> {
    let private = config.workspace_private_git_path(workspace_id);
    match fs::symlink_metadata(&private) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            #[cfg(windows)]
            if config.workspace_root.is_some() && config.workspace_path(workspace_id).exists() {
                let bytes = read_workspace_record_bytes(&config.workspace_record_path(workspace_id))?;
                let record: serde_json::Value = serde_json::from_slice(&bytes)
                    .map_err(|_| unfinished_open_error("private Git record authority unavailable"))?;
                if record.get("state").and_then(serde_json::Value::as_str) != Some("closing") {
                    return Err(unfinished_open_error("admitted Windows private Git carrier missing"));
                }
            }
            return Ok(());
        },
        Err(error) => return Err(io_error(&private, "inspect private Git", error)),
        Ok(meta) if meta.is_dir() && !private_git_reparse(&meta) => {}
        Ok(_) => return Err(unfinished_open_error("private Git metadata replaced")),
    }
    let bytes = read_workspace_record_bytes(&config.workspace_record_path(workspace_id))?;
    let record: serde_json::Value = serde_json::from_slice(&bytes)
        .map_err(|_| unfinished_open_error("private Git record authority unavailable"))?;
    let revision = record
        .get("sourceRevision")
        .or_else(|| record.get("record").and_then(|r| r.get("sourceRevision")))
        .and_then(|r| r.as_str())
        .ok_or_else(|| unfinished_open_error("private Git SourceRevision missing"))?;
    if workspace_private_git_has_outputs(&private, revision)? {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::WorkspaceDirty,
            "private Git ref/index contains undelivered candidate; original Workspace must remain HELD",
            Some("workspaceId"),
            false,
        ));
    }
    Ok(())
}

pub(crate) fn remove_git_workspace(
    config: &UniversalExecutorConfig,
    request: &WorkspaceCloseRequest,
) -> Result<WorkspaceCloseResult, UniversalExecError> {
    remove_git_workspace_checked(config, request, None, false)
}

/// The optional precondition is evaluated for a new OPEN close before any
/// irreversible worktree/cache effect. Existing closing intents/tombstones
/// continue through the original reconciliation path.
pub(crate) fn remove_git_workspace_checked(
    config: &UniversalExecutorConfig,
    request: &WorkspaceCloseRequest,
    check_open: Option<&dyn Fn(u128) -> Result<(), UniversalExecError>>,
    pg_exact_source_close: bool,
) -> Result<WorkspaceCloseResult, UniversalExecError> {
    request.validate_shape()?;
    if request.age24_fence.is_some() != check_open.is_some() {
        return Err(invalid("age24Fence requires the native PG admission fence", "age24Fence"));
    }
    config.ensure_store()?;
    // Never inspect the private Git candidate before the existing lifecycle
    // quiescence fence; an already-running nonroot task could still commit
    // after an early read and before the physical cache is deleted.
    ensure_workspace_mutation_quiescent(config, &request.workspace_id)?;
    require_no_unreceived_private_git_candidate(config, &request.workspace_id)?;
    let record_path = config.workspace_record_path(&request.workspace_id);
    let target = config.workspace_path(&request.workspace_id);

    if !record_path.exists() {
        if check_open.is_some() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::RevisionMismatch,
                "cannot establish age-qualified retirement without Workspace identity",
                Some("workspaceId"),
                false,
            ));
        }
        if target.exists() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::MetadataCorrupt,
                "workspace directory exists without an identity record",
                Some("workspaceId"),
                false,
            ));
        }
        cleanup_workspace_caches(config, &request.workspace_id)?;
        if request.expected_source_state_digest.is_some() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::RevisionMismatch,
                "cannot prove the requested Workspace source state after identity loss",
                Some("expectedSourceStateDigest"),
                false,
            ));
        }
        return Ok(WorkspaceCloseResult {
            workspace_id: request.workspace_id.clone(),
            removed: false,
            closure_disposition: WorkspaceClosureDisposition::AlreadyAbsent,
            source_state_digest: None,
        });
    }

    let bytes = read_workspace_record_bytes(&record_path)?;
    if let Some(closed) = decode_closed_workspace_record(&bytes)? {
        validate_closed_identity(&closed, &request.workspace_id)?;
        if request.age24_fence.is_some() && request.age24_fence != closed.age24_fence {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::RevisionMismatch,
                "closed Workspace does not have the requested age24Fence",
                Some("age24Fence"),
                false,
            ));
        }
        if let Some(expected) = &request.expected_source_state_digest {
            if closed.source_state_digest.as_deref() != Some(expected.as_str()) {
                return Err(UniversalExecError::new(
                    UniversalExecErrorCode::RevisionMismatch,
                    "closed Workspace source state differs from expectedSourceStateDigest",
                    Some("expectedSourceStateDigest"),
                    false,
                ));
            }
        }
        cleanup_workspace_caches(config, &request.workspace_id)?;
        return Ok(WorkspaceCloseResult {
            workspace_id: request.workspace_id.clone(),
            removed: false,
            closure_disposition: WorkspaceClosureDisposition::AlreadyClosed,
            source_state_digest: closed.source_state_digest,
        });
    }
    if let Some(closing) = decode_closing_workspace_record(&bytes)? {
        return reconcile_closing_workspace(config, request, &record_path, &target, closing);
    }
    let record = bind_workspace_record_path(
        config,
        &request.workspace_id,
        decode_open_workspace_record(&bytes, &request.workspace_id)?,
    )?;
    if let Some(check) = check_open {
        check(record.created_unix_ms)?;
    }

    #[cfg(target_os = "linux")]
    ensure_no_closing_workspace_systemd_consumer(&target)?;

    if !target.exists() {
        if !workspace_record_path_matches_identity(
            config,
            &request.workspace_id,
            &record.workspace_path,
        ) {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::MetadataCorrupt,
                "workspace record path mismatch",
                Some("workspacePath"),
                false,
            ));
        }
        let final_head = recover_missing_workspace_head(&record)?;
        if let Some(head) = final_head
            .as_deref()
            .filter(|head| *head != record.source_revision)
        {
            let source_repo = Path::new(&record.source_repo);
            if source_repo.is_dir() {
                ensure_rescue_ref(source_repo, &request.workspace_id, head)?;
            }
        }
        if request.expected_source_state_digest.is_some() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::RevisionMismatch,
                "cannot prove expectedSourceStateDigest after Workspace directory loss",
                Some("expectedSourceStateDigest"),
                false,
            ));
        }
        cleanup_workspace_caches(config, &request.workspace_id)?;
        write_closed_workspace_record(&record_path, None, None)?;
        return Ok(WorkspaceCloseResult {
            workspace_id: request.workspace_id.clone(),
            removed: false,
            closure_disposition: WorkspaceClosureDisposition::RecoveredMissing,
            source_state_digest: None,
        });
    }

    let expected = canonical_directory(&target, "workspacePath")?;
    let recorded = canonical_directory(Path::new(&record.workspace_path), "workspacePath")?;
    if expected != recorded {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            "workspace record path mismatch",
            Some("workspacePath"),
            false,
        ));
    }

    if workspace_git_common_dir_at(&recorded).is_err() {
        let registered_head = registered_workspace_head(&record)?;
        if request.expected_source_state_digest.is_some() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::RevisionMismatch,
                "cannot prove expectedSourceStateDigest after Workspace Git metadata loss",
                Some("expectedSourceStateDigest"),
                false,
            ));
        }
        if !request.force {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::WorkspaceDirty,
                "cannot prove Workspace clean after Git worktree metadata loss; retry with force=true to recover the residual directory",
                Some("workspaceId"),
                false,
            ));
        }

        require_recent_workspace_consumer_release(
            record.created_unix_ms,
            request.consumer_released,
        )?;

        let final_head = recover_missing_workspace_head(&record)?;
        if let Some(head) = final_head
            .as_deref()
            .filter(|head| *head != record.source_revision)
        {
            let source_repo = Path::new(&record.source_repo);
            if source_repo.is_dir() {
                ensure_rescue_ref(source_repo, &request.workspace_id, head)?;
            }
        }

        cleanup_workspace_caches(config, &request.workspace_id)?;
        if registered_head.is_some() {
            remove_registered_workspace_with_broken_metadata(&record, &target, &recorded)?;
        } else {
            remove_residual_workspace_directory(&target)?;
        }
        write_closed_workspace_record(&record_path, None, None)?;
        return Ok(WorkspaceCloseResult {
            workspace_id: request.workspace_id.clone(),
            removed: true,
            closure_disposition: WorkspaceClosureDisposition::RecoveredMissing,
            source_state_digest: None,
        });
    }

    let source_state_digest = match workspace_source_state_digest_at(&recorded) {
        Ok(digest) => digest,
        Err(error) => {
            // A registered Git worktree with an unborn HEAD has no source
            // commit for the normal diff/digest path. Do not disguise this as
            // a verified clean state or manufacture a zero-OID rescue ref.
            let unborn_head = registered_workspace_head(&record)?.is_some_and(|head| {
                (head.len() == 40 || head.len() == 64) && head.bytes().all(|byte| byte == b'0')
            });
            if !unborn_head {
                return Err(error);
            }
            if request.expected_source_state_digest.is_some() {
                return Err(UniversalExecError::new(
                    UniversalExecErrorCode::RevisionMismatch,
                    "unborn Workspace HEAD cannot prove expectedSourceStateDigest",
                    Some("expectedSourceStateDigest"),
                    false,
                ));
            }
            if !request.force {
                return Err(UniversalExecError::new(
                    UniversalExecErrorCode::WorkspaceDirty,
                    "unborn Workspace HEAD cannot prove a clean source state; force=true is required",
                    Some("workspaceId"),
                    false,
                ));
            }
            require_recent_workspace_consumer_release(
                record.created_unix_ms,
                request.consumer_released,
            )?;
            cleanup_workspace_caches(config, &request.workspace_id)?;
            remove_git_worktree_from_workspace(&recorded, true)?;
            write_closed_workspace_record(&record_path, None, None)?;
            return Ok(WorkspaceCloseResult {
                workspace_id: request.workspace_id.clone(),
                removed: true,
                closure_disposition: WorkspaceClosureDisposition::RecoveredMissing,
                source_state_digest: None,
            });
        }
    };
    if let Some(expected) = &request.expected_source_state_digest {
        if expected != &source_state_digest {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::RevisionMismatch,
                "Workspace source state differs from expectedSourceStateDigest",
                Some("expectedSourceStateDigest"),
                false,
            ));
        }
    }
    if !request.force {
        let dirty = workspace_dirty_paths(&recorded)?.sample;
        if !dirty.is_empty() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::WorkspaceDirty,
                format!(
                    "workspace contains uncommitted or untracked paths: {}",
                    dirty.join(", ")
                ),
                Some("workspaceId"),
                false,
            ));
        }
    }

    // Only the native PG caller that has checked actual consumers and a
    // matching source CAS may retire immediately. Unqualified or damaged
    // recovery paths retain their original explicit-release requirement.
    if !pg_exact_source_close {
        require_recent_workspace_consumer_release(record.created_unix_ms, request.consumer_released)?;
    }

    let final_head = git_output(&recorded, ["rev-parse", "HEAD"])?
        .trim()
        .to_string();
    if final_head != record.source_revision {
        ensure_rescue_ref(&recorded, &request.workspace_id, &final_head)?;
    }
    // Before any irreversible cache/Git effects, persist the exact validated
    // OPEN identity and source-state CAS witness in the existing record.
    // This is a native file-side intent, not a second registry or PG transaction.
    let closing = ClosingWorkspaceRecord {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        state: "closing".to_string(),
        record: record.clone(),
        source_state_digest: source_state_digest.clone(),
        final_head,
        force: request.force,
        consumer_released: request.consumer_released,
        age24_fence: request.age24_fence.clone(),
    };
    write_json_atomic(&record_path, &closing)?;
    cleanup_workspace_caches(config, &request.workspace_id)?;
    remove_git_worktree_from_workspace(&recorded, request.force)?;
    write_closed_workspace_record(&record_path, Some(source_state_digest.clone()), request.age24_fence.clone())?;
    Ok(WorkspaceCloseResult {
        workspace_id: request.workspace_id.clone(),
        removed: true,
        closure_disposition: WorkspaceClosureDisposition::Removed,
        source_state_digest: Some(source_state_digest),
    })
}

fn cleanup_workspace_caches(
    config: &UniversalExecutorConfig,
    workspace_id: &str,
) -> Result<(), UniversalExecError> {
    let tmp_backing = config.workspace_tmp_path(workspace_id);
    let canonical_tmp_backing = config.canonical_workspace_tmp_path(workspace_id)?;
    let tmp_presentation = config.workspace_tmp_presentation_path(workspace_id)?;
    match fs::symlink_metadata(&tmp_presentation) {
        Ok(metadata) => {
            if !metadata.file_type().is_symlink() {
                return Err(UniversalExecError::new(
                    UniversalExecErrorCode::MetadataCorrupt,
                    format!(
                        "Workspace temporary presentation {} is not a symlink",
                        tmp_presentation.display()
                    ),
                    Some("workspaceId"),
                    false,
                ));
            }
            let target = fs::read_link(&tmp_presentation).map_err(|error| {
                io_error(
                    &tmp_presentation,
                    "read Workspace temporary presentation",
                    error,
                )
            })?;
            if target != canonical_tmp_backing {
                return Err(UniversalExecError::new(
                    UniversalExecErrorCode::MetadataCorrupt,
                    format!(
                        "Workspace temporary presentation {} points at {}, expected {}",
                        tmp_presentation.display(),
                        target.display(),
                        canonical_tmp_backing.display()
                    ),
                    Some("workspaceId"),
                    false,
                ));
            }
            fs::remove_file(&tmp_presentation).map_err(|error| {
                io_error(
                    &tmp_presentation,
                    "remove Workspace temporary presentation",
                    error,
                )
            })?;
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Err(error) => {
            return Err(io_error(
                &tmp_presentation,
                "inspect Workspace temporary presentation",
                error,
            ));
        }
    }
    #[cfg(windows)]
    if config.workspace_root.is_some() {
        let private = config.workspace_private_git_path(workspace_id);
        match fs::symlink_metadata(&private) {
            Ok(meta) if meta.is_dir() && !private_git_reparse(&meta) => {
                fs::remove_dir_all(&private).map_err(|e| io_error(&private, "remove qualified private Git", e))?;
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            _ => return Err(unfinished_open_error("private Git cleanup identity changed")),
        }
    }
    for path in [
        config.workspace_cache_path(workspace_id),
        config.workspace_build_cache_path(workspace_id),
        tmp_backing,
    ] {
        match fs::remove_dir_all(&path) {
            Ok(()) => {}
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
            Err(error) => return Err(io_error(&path, "remove Workspace cache", error)),
        }
    }
    #[cfg(target_os = "linux")]
    if let Err(error) = retire_unreferenced_private_git_pack(config) {
        tracing::warn!(?error, "optional Pack cache retirement unavailable");
    }
    Ok(())
}

fn write_closed_workspace_record(
    record_path: &Path,
    source_state_digest: Option<String>,
    age24_fence: Option<WorkspaceAge24Fence>,
) -> Result<(), UniversalExecError> {
    let closed = ClosedWorkspaceRecord {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        state: "closed".to_string(),
        legacy_workspace_id: String::new(),
        _legacy_source_repo: None,
        _legacy_source_revision: None,
        _legacy_final_head: None,
        source_state_digest,
        age24_fence,
        _legacy_closed_unix_ms: None,
        _legacy_removal_result: None,
    };
    write_json_atomic(record_path, &closed)
}

// A rescue ref is a durable, immutable Workspace identity. Checking first
// and then updating unconditionally is a TOCTOU overwrite under concurrent
// closures. Git's expected-absent old oid is the atomic authority; the empty
// string also works in SHA-256 repositories without hardcoding the hash width.
fn try_create_rescue_ref_if_absent(
    git_root: &Path,
    reference: &str,
    final_head: &str,
) -> Result<std::process::Output, UniversalExecError> {
    workspace_git_command()
        .arg("-C")
        .arg(git_root)
        .args(["update-ref", reference, final_head, ""])
        .output()
        .map_err(|error| tool_unavailable("git update-ref", error))
}

fn ensure_rescue_ref(
    git_root: &Path,
    workspace_id: &str,
    final_head: &str,
) -> Result<(), UniversalExecError> {
    let reference = format!("refs/ordivon/closed/{workspace_id}");
    let created = try_create_rescue_ref_if_absent(git_root, &reference, final_head)?;
    if created.status.success() {
        return Ok(());
    }
    // A simultaneous closure may have won the creation transaction. Accept
    // only the exact same immutable HEAD; never turn a losing CAS into a write.
    let existing = workspace_git_command()
        .arg("-C")
        .arg(git_root)
        .args(["rev-parse", "--verify", "--quiet", &reference])
        .output()
        .map_err(|error| tool_unavailable("git rev-parse rescue ref", error))?;
    if !existing.status.success() {
        return Err(tool_failed("git update-ref", &created.stderr));
    }
    let observed = String::from_utf8(existing.stdout).map_err(|error| {
        UniversalExecError::new(
            UniversalExecErrorCode::ToolFailed,
            format!("git rescue ref output is not UTF-8: {error}"),
            None,
            false,
        )
    })?;
    if observed.trim() == final_head {
        return Ok(());
    }
    Err(UniversalExecError::new(
        UniversalExecErrorCode::RevisionMismatch,
        "workspace rescue ref already points to a different commit",
        Some("workspaceId"),
        false,
    ))
}

fn remove_residual_workspace_directory(target: &Path) -> Result<(), UniversalExecError> {
    let metadata = fs::symlink_metadata(target)
        .map_err(|error| io_error(target, "inspect residual Workspace directory", error))?;
    if metadata.file_type().is_symlink() || !metadata.is_dir() {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            "residual Workspace path must remain a non-symlink directory",
            Some("workspaceId"),
            false,
        ));
    }
    fs::remove_dir_all(target)
        .map_err(|error| io_error(target, "remove residual Workspace directory", error))
}

fn remove_registered_workspace_with_broken_metadata(
    record: &WorkspaceRecord,
    target: &Path,
    recorded: &Path,
) -> Result<(), UniversalExecError> {
    let source_repo = Path::new(&record.source_repo);
    if remove_git_worktree(source_repo, recorded, true).is_ok() {
        return Ok(());
    }

    let git_marker = target.join(".git");
    match fs::symlink_metadata(&git_marker) {
        Ok(metadata) if metadata.is_file() || metadata.file_type().is_symlink() => {
            fs::remove_file(&git_marker).map_err(|error| {
                io_error(&git_marker, "remove invalid Workspace .git marker", error)
            })?;
        }
        Ok(_) => {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::MetadataCorrupt,
                "broken registered Workspace has a non-file .git marker",
                Some("workspaceId"),
                false,
            ));
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Err(error) => {
            return Err(io_error(
                &git_marker,
                "inspect invalid Workspace .git marker",
                error,
            ));
        }
    }

    let output = workspace_git_command()
        .arg("-C")
        .arg(git_cli_path(source_repo))
        .args(["worktree", "prune", "--expire", "now"])
        .output()
        .map_err(|error| tool_unavailable("git worktree prune", error))?;
    if !output.status.success() {
        return Err(tool_failed("git worktree prune", &output.stderr));
    }
    if registered_workspace_head(record)?.is_some() {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::ToolFailed,
            "git worktree prune did not release the broken registered Workspace",
            Some("workspaceId"),
            false,
        ));
    }
    remove_residual_workspace_directory(target)
}

fn registered_workspace_head(
    record: &WorkspaceRecord,
) -> Result<Option<String>, UniversalExecError> {
    let source_repo = Path::new(&record.source_repo);
    if !source_repo.is_dir() {
        return Ok(None);
    }
    let output = workspace_git_command()
        .arg("-C")
        .arg(git_cli_path(source_repo))
        .args(["worktree", "list", "--porcelain"])
        .output()
        .map_err(|error| tool_unavailable("git worktree list", error))?;
    if !output.status.success() {
        return Err(tool_failed("git worktree list", &output.stderr));
    }
    let wanted = Path::new(&record.workspace_path);
    let text = String::from_utf8(output.stdout).map_err(|error| {
        UniversalExecError::new(
            UniversalExecErrorCode::ToolFailed,
            format!("git worktree list output is not UTF-8: {error}"),
            None,
            false,
        )
    })?;
    let mut matched = false;
    for line in text.lines() {
        if let Some(path) = line.strip_prefix("worktree ") {
            matched = git_registered_path_matches(path.as_bytes(), wanted);
        } else if matched {
            if let Some(head) = line.strip_prefix("HEAD ") {
                return Ok(Some(head.to_string()));
            }
            if line.is_empty() {
                matched = false;
            }
        }
    }
    Ok(None)
}

fn recover_missing_workspace_head(
    record: &WorkspaceRecord,
) -> Result<Option<String>, UniversalExecError> {
    let source_repo = Path::new(&record.source_repo);
    if !source_repo.is_dir() {
        return Ok(None);
    }
    let rescue_ref = format!("refs/ordivon/closed/{}", record.workspace_id);
    let rescued = workspace_git_command()
        .arg("-C")
        .arg(git_cli_path(source_repo))
        .args(["rev-parse", "--verify", "--quiet", &rescue_ref])
        .output()
        .map_err(|error| tool_unavailable("git rev-parse rescue ref", error))?;
    if rescued.status.success() {
        return String::from_utf8(rescued.stdout)
            .map(|value| Some(value.trim().to_string()))
            .map_err(|error| {
                UniversalExecError::new(
                    UniversalExecErrorCode::ToolFailed,
                    format!("git rescue ref output is not UTF-8: {error}"),
                    None,
                    false,
                )
            });
    }
    let output = workspace_git_command()
        .arg("-C")
        .arg(git_cli_path(source_repo))
        .args(["worktree", "list", "--porcelain"])
        .output()
        .map_err(|error| tool_unavailable("git worktree list", error))?;
    if !output.status.success() {
        return Err(tool_failed("git worktree list", &output.stderr));
    }
    let wanted = Path::new(&record.workspace_path);
    let text = String::from_utf8(output.stdout).map_err(|error| {
        UniversalExecError::new(
            UniversalExecErrorCode::ToolFailed,
            format!("git worktree list output is not UTF-8: {error}"),
            None,
            false,
        )
    })?;
    let mut matched = false;
    for line in text.lines() {
        if let Some(path) = line.strip_prefix("worktree ") {
            matched = git_registered_path_matches(path.as_bytes(), wanted);
        } else if matched {
            if let Some(head) = line.strip_prefix("HEAD ") {
                return Ok(Some(head.to_string()));
            }
            if line.is_empty() {
                matched = false;
            }
        }
    }
    Ok(None)
}

fn remove_git_worktree_from_workspace(
    workspace: &Path,
    force: bool,
) -> Result<(), UniversalExecError> {
    let common_dir = git_output(
        workspace,
        ["rev-parse", "--path-format=absolute", "--git-common-dir"],
    )?;
    let common_dir = PathBuf::from(common_dir.trim());
    let mut command = workspace_git_command();
    command
        .arg("--git-dir")
        .arg(git_cli_path(&common_dir))
        .args(["worktree", "remove"]);
    if force {
        command.arg("--force");
    }
    let output = command
        .arg(git_cli_path(workspace))
        .output()
        .map_err(|error| tool_unavailable("git worktree remove", error))?;
    if output.status.success() {
        Ok(())
    } else {
        Err(tool_failed("git worktree remove", &output.stderr))
    }
}

#[cfg(test)]
mod rescue_ref_atomicity_tests {
    use super::*;

    fn git(root: &Path, args: &[&str]) -> String {
        let output = workspace_git_command()
            .arg("-C")
            .arg(git_cli_path(root))
            .args(args)
            .output()
            .expect("native Git must run");
        assert!(
            output.status.success(),
            "Git {:?} failed: {}",
            args,
            String::from_utf8_lossy(&output.stderr)
        );
        String::from_utf8(output.stdout)
            .expect("Git output is UTF-8")
            .trim()
            .to_string()
    }

    #[test]
    fn rescue_ref_create_if_absent_does_not_overwrite_interleaved_commit() {
        // The Git ref transaction, not an Agent-side preflight read,
        // atomically decides whether the immutable rescue slot is free.
        for algorithm in ["sha1", "sha256"] {
            let path = std::env::temp_dir().join(format!(
                "ordivon-rescue-cas-{}-{algorithm}-{}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .expect("clock")
                    .as_nanos()
            ));
            std::fs::create_dir(&path).expect("create test repository");
            git(
                &path,
                &[
                    "init",
                    "-q",
                    "-b",
                    "main",
                    &format!("--object-format={algorithm}"),
                ],
            );
            git(&path, &["config", "user.name", "Ordivon Test"]);
            git(&path, &["config", "user.email", "test@example.invalid"]);
            std::fs::write(path.join("state"), b"first").expect("first source");
            git(&path, &["add", "."]);
            git(&path, &["commit", "-qm", "first"]);
            let first_head = git(&path, &["rev-parse", "HEAD"]);
            std::fs::write(path.join("state"), b"second").expect("second source");
            git(&path, &["add", "."]);
            git(&path, &["commit", "-qm", "second"]);
            let second_head = git(&path, &["rev-parse", "HEAD"]);
            let reference = "refs/ordivon/closed/one-slot";
            let first = try_create_rescue_ref_if_absent(&path, reference, &first_head)
                .expect("atomic Git transaction");
            assert!(first.status.success());
            let collision = try_create_rescue_ref_if_absent(&path, reference, &second_head)
                .expect("atomic Git transaction");
            assert!(
                !collision.status.success(),
                "an occupied slot must never be replaced"
            );
            assert_eq!(git(&path, &["rev-parse", reference]), first_head);
            ensure_rescue_ref(&path, "one-slot", &first_head).expect("same HEAD is idempotent");
            let mismatch = ensure_rescue_ref(&path, "one-slot", &second_head)
                .expect_err("a different HEAD must fail closed");
            assert_eq!(mismatch.code, UniversalExecErrorCode::RevisionMismatch);
            assert_eq!(git(&path, &["rev-parse", reference]), first_head);
            std::fs::remove_dir_all(path).expect("remove temporary test repository");
        }
    }
}

#[cfg(all(test, target_os = "linux"))]
mod installed_unit_consumer_tests {
    use super::*;

    #[test]
    fn linked_systemd_unit_outside_scanned_roots_is_not_safe_to_ignore() {
        let temp = TestUnitRoot::new();
        let root = temp.path().join("units");
        let external = temp.path().join("external");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(&external).unwrap();
        let source = external.join("remote.service");
        fs::write(
            &source,
            "[Service]\nWorkingDirectory=/var/lib/ordivon/runtime/workspaces/ws-linked\n",
        )
        .unwrap();
        let link = root.join("remote.service");
        symlink(&source, &link).unwrap();
        let result = installed_systemd_workspace_consumers("ws-linked", &[&root]);
        assert!(
            result.is_err() || !result.unwrap().is_empty(),
            "CANDIDATE_FALSE_GREEN: systemctl link supports an external service file"
        );
    }

    #[test]
    fn instantiated_systemd_unit_specifier_is_not_safe_to_treat_as_absent() {
        let temp = TestUnitRoot::new();
        let root = temp.path().join("units");
        let wanted = root.join("multi-user.target.wants");
        fs::create_dir_all(&wanted).unwrap();
        let source = root.join("agent@.service");
        fs::write(
            &source,
            "[Service]\nWorkingDirectory=/var/lib/ordivon/runtime/workspaces/%i\n",
        )
        .unwrap();
        symlink(&source, wanted.join("agent@ws-instance.service")).unwrap();
        let result = installed_systemd_workspace_consumers("ws-instance", &[&root]);
        assert!(
            result.is_err() || !result.unwrap().is_empty(),
            "CANDIDATE_FALSE_GREEN: systemd template %i can resolve to the live workspace"
        );
    }
    #[test]
    fn unescaped_instance_specifier_is_a_workspace_consumer() {
        let temp = TestUnitRoot::new();
        let root = temp.path().join("units");
        let wants = root.join("multi-user.target.wants");
        fs::create_dir_all(&wants).unwrap();
        let template = root.join("agent@.service");
        fs::write(&template,
            "[Service]\nWorkingDirectory=/var/lib/ordivon/runtime/workspaces/%I\n"
        ).unwrap();
        symlink(&template, wants.join("agent@ws-raw.service")).unwrap();
        let found = installed_systemd_workspace_consumers("ws-raw", &[&root]).unwrap();
        assert_eq!(found, vec![wants.join("agent@ws-raw.service").display().to_string()]);
    }

    use std::os::unix::fs::symlink;
    struct TestUnitRoot(std::path::PathBuf);

    impl TestUnitRoot {
        fn new() -> Self {
            let nonce = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let root = std::env::temp_dir().join(format!(
                "ordivon-systemd-consumer-{}-{nonce}",
                std::process::id()
            ));
            fs::create_dir(&root).unwrap();
            Self(root)
        }

        fn path(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for TestUnitRoot {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn installed_consumer_matches_exact_workspace_not_comments_or_prefix_aliases() {
        let temp = TestUnitRoot::new();
        let root = temp.path().join("units");
        fs::create_dir(&root).unwrap();
        let service = root.join("durable.service");
        fs::write(
            &service,
            "# WorkingDirectory=/var/lib/ordivon/runtime/workspaces/ws-target\n\
             WorkingDirectory=/var/lib/ordivon/runtime/workspaces/ws-target-copy\n",
        )
        .unwrap();
        assert!(
            installed_systemd_workspace_consumers("ws-target", &[&root])
                .unwrap()
                .is_empty()
        );
        fs::write(
            &service,
            "WorkingDirectory=/var/lib/ordivon/runtime/workspaces/ws-target\n",
        )
        .unwrap();
        assert_eq!(
            installed_systemd_workspace_consumers("ws-target", &[&root]).unwrap(),
            vec![service.display().to_string()]
        );
        let err = ensure_no_installed_systemd_consumer("ws-target", &[&root]).unwrap_err();
        assert_eq!(err.code, UniversalExecErrorCode::WorkspaceStateMismatch);
        assert!(err.message.contains("durable.service"));
        assert!(err.retryable);
        fs::remove_file(&service).unwrap();
        ensure_no_installed_systemd_consumer("ws-target", &[&root]).unwrap();
    }

    #[test]
    fn installed_service_dropin_is_consumer_and_symlink_is_not_followed() {
        let temp = TestUnitRoot::new();
        let root = temp.path().join("units");
        let dropin = root.join("durable.service.d");
        fs::create_dir_all(&dropin).unwrap();
        let file = dropin.join("30-override.conf");
        fs::write(
            &file,
            "ExecStartPre=/usr/bin/test -d /var/lib/ordivon/runtime/workspaces/ws-root/.git\n",
        )
        .unwrap();
        let symlink_path = root.join("old.service");
        symlink(&file, &symlink_path).unwrap();
        assert_eq!(
            installed_systemd_workspace_consumers("ws-root", &[&root]).unwrap(),
            vec![file.display().to_string()]
        );
        assert!(
            installed_systemd_workspace_consumers("ws-other", &[&root])
                .unwrap()
                .is_empty()
        );
    }

    #[test]
    fn unrelated_broken_unit_link_must_not_block_every_workspace_close() {
        // A missing unrelated source cannot currently load a Workspace.
        // Absence in this filesystem readset is not proof of the live manager.
        let temp = TestUnitRoot::new();
        let root = temp.path().join("units");
        fs::create_dir(&root).unwrap();
        let absent = temp.path().join("no-such-unrelated.service");
        symlink(&absent, root.join("unrelated.service")).unwrap();
        assert!(
            ensure_no_installed_systemd_consumer("ws-target", &[&root]).is_ok(),
            "broken unrelated systemd alias globally blocked clean closure",
        );
        // A dangling link to a DIFFERENT workspace whose name has this
        // Workspace as a prefix is not a consumer of this Workspace.
        let different = root.join("similar-name.service");
        symlink(
            "/var/lib/ordivon/runtime/workspaces/ws-target-copy/linked.service",
            &different,
        ).unwrap();
        assert!(
            ensure_no_installed_systemd_consumer("ws-target", &[&root]).is_ok(),
            "a different Workspace prefix alias must not block close",
        );
        let link = root.join("target.service");
        symlink(
            "/var/lib/ordivon/runtime/workspaces/ws-target/linked.service",
            &link,
        ).unwrap();
        assert!(
            ensure_no_installed_systemd_consumer("ws-target", &[&root]).is_err(),
            "even a broken symlink explicitly pointing to this Workspace is a consumer root",
        );
    }

    #[test]
    fn oversized_or_symlinked_unit_roots_fail_closed() {
        let temp = TestUnitRoot::new();
        let root = temp.path().join("units");
        fs::create_dir(&root).unwrap();
        fs::write(root.join("oversize.service"), vec![b'a'; 1024 * 1024 + 1]).unwrap();
        let err = installed_systemd_workspace_consumers("ws-target", &[&root]).unwrap_err();
        assert_eq!(err.code, UniversalExecErrorCode::WorkspaceStateMismatch);
        assert!(err.message.contains("inspection bound"));
        let alias = temp.path().join("alias");
        symlink(&root, &alias).unwrap();
        let err = installed_systemd_workspace_consumers("ws-target", &[&alias]).unwrap_err();
        assert!(err.message.contains("not a regular directory"));
    }
    #[test]
    fn loaded_transient_unit_retains_workspace_even_without_installed_unit_file() {
        let temp = TestUnitRoot::new();
        let root = temp.path().join("units");
        fs::create_dir(&root).unwrap();
        assert!(installed_systemd_workspace_consumers("ws-live", &[&root])
            .unwrap().is_empty());
        let names = vec!["transient.service".to_string()];
        let show = "Id=transient.service\nLoadState=loaded\nWorkingDirectory=/var/lib/ordivon/runtime/workspaces/ws-live\n\n";
        assert_eq!(manager_unit_consumers(show, "ws-live", &names).unwrap(), names);
        assert!(manager_unit_consumers(show, "ws-live-copy", &names).unwrap().is_empty());
    }

    #[test]
    fn changing_or_partial_manager_snapshot_is_not_a_negative_consumer_proof() {
        let names = vec!["one.service".to_string(), "two.scope".to_string()];
        let one = "Id=one.service\nLoadState=loaded\nWorkingDirectory=\n\n";
        assert!(manager_unit_consumers(one, "ws-root", &names).is_err());
        let missing = "Id=one.service\nLoadState=not-found\nWorkingDirectory=\n\n";
        assert!(manager_unit_consumers(missing, "ws-root", &names[..1]).unwrap().is_empty());
        let masked = "Id=one.service\nLoadState=masked\nWorkingDirectory=\n\n";
        assert!(manager_unit_consumers(masked, "ws-root", &names[..1]).unwrap().is_empty());
        let unknown = "Id=one.service\nLoadState=future-unknown\nWorkingDirectory=\n\n";
        assert!(manager_unit_consumers(unknown, "ws-root", &names[..1]).is_err());
        assert!(manager_unit_consumers(&format!("{one}{one}"), "ws-root", &names[..1]).is_err());
    }

    #[test]
    fn systemd_manager_real_readonly_query_is_not_vacuous_when_booted() {
        if !Path::new("/run/systemd/system").is_dir() {
            return; // Non-systemd CI has no PID1 system manager to query.
        }
        let list = manager_read_only_query(&[
            "list-units", "--all", "--plain", "--no-legend", "--no-pager",
        ]).expect("real systemd manager unit inventory");
        assert!(!list.trim().is_empty(), "real manager must expose units");
        // The real manager commonly includes a unit named '-.mount';
        // the exact native probe must handle names beginning with a dash.
        ensure_no_loaded_manager_consumer("ws-nonexistent-ordivon-gpt6-probe-20261101")
            .expect("no unrelated loaded manager consumer");
    }

    #[test]
    fn pg_native_workspace_consumer_uses_bound_path_and_exact_instance() {
        let temp = TestUnitRoot::new();
        let root = temp.path().join("units");
        fs::create_dir_all(&root).unwrap();
        let expected = Path::new("/var/lib/ordivon/pg-candidate/workspaces/ws-pg");
        let neighbor = Path::new("/var/lib/ordivon/pg-candidate/workspaces/ws-pg-copy");
        let service = root.join("pg-runner.service");
        fs::write(
            &service,
            format!("[Service]\nWorkingDirectory={neighbor:?}\n"),
        ).unwrap();
        assert!(installed_systemd_workspace_consumers_at(expected, &[&root]).unwrap().is_empty());
        fs::write(
            &service,
            format!("[Service]\nExecStart=/bin/sh {}/run.sh\n", expected.display()),
        ).unwrap();
        let hits = installed_systemd_workspace_consumers_at(expected, &[&root]).unwrap();
        assert_eq!(hits, vec![service.display().to_string()]);
        assert!(ensure_no_installed_systemd_consumer_at(expected, &[&root]).is_err());
        let names = vec!["transient-pg.service".to_string()];
        let manager = format!(
            "Id=transient-pg.service\nLoadState=loaded\nWorkingDirectory={}\n\n",
            expected.display()
        );
        assert_eq!(manager_unit_consumers_at(&manager, expected, &names).unwrap(), names);
        assert!(manager_unit_consumers_at(&manager, neighbor, &names).unwrap().is_empty());
        let template = root.join("runner@ws-pg.service");
        fs::write(&template,
            "[Service]\nWorkingDirectory=/var/lib/ordivon/pg-candidate/workspaces/%i\n"
        ).unwrap();
        assert!(installed_systemd_workspace_consumers_at(expected, &[&root])
            .unwrap().contains(&template.display().to_string()));
    }

    #[test]
    fn loaded_manager_properties_cover_scope_environment_and_exec() {
        let names = vec!["one.scope".to_string(), "two.service".to_string()];
        let show = "Id=one.scope\nLoadState=loaded\nEnvironment=ROOT=/var/lib/ordivon/runtime/workspaces/ws-scope/bin\n\nId=two.service\nLoadState=loaded\nExecStart={ path=/bin/sh ; argv[]=/bin/sh /var/lib/ordivon/runtime/workspaces/ws-scope/job; }\n\n";
        assert_eq!(manager_unit_consumers(show, "ws-scope", &names).unwrap(), names);
        assert!(manager_unit_consumers(show, "ws-other", &names).unwrap().is_empty());
    }

}


#[cfg(test)]
mod durable_closing_intent_tests {
    use super::*;

    fn git(root: &Path, args: &[&str]) -> String {
        let output = workspace_git_command()
            .arg("-C")
            .arg(git_cli_path(root))
            .args(args)
            .output()
            .expect("Git must execute in isolated disposable repo");
        assert!(
            output.status.success(),
            "{:?}: {}",
            args,
            String::from_utf8_lossy(&output.stderr)
        );
        String::from_utf8(output.stdout)
            .expect("test Git output")
            .trim()
            .to_string()
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn private_git_open_reuses_only_identical_immutable_pack_and_closes_independently() {
        if unsafe { libc::geteuid() } != 0 {
            eprintln!("native root ownership fixture requires root");
            return;
        }
        let tmp = tempfile::tempdir().unwrap();
        let source = tmp.path().join("source");
        fs::create_dir(&source).unwrap();
        git(&source, &["init", "-q"]);
        git(&source, &["config", "user.name", "Native Pack Test"]);
        git(&source, &["config", "user.email", "fixture@example.invalid"]);
        let mut state = 3418u32;
        for i in 0..160 {
            let payload: Vec<u8> = (0..8192).map(|_| {
                state ^= state << 13;
                state ^= state >> 17;
                state ^= state << 5;
                state as u8
            }).collect();
            fs::write(source.join(format!("blob-{i}")), payload).unwrap();
        }
        git(&source, &["add", "."]);
        git(&source, &["commit", "-qm", "initial"]);
        let rev = git(&source, &["rev-parse", "HEAD"]);
        let cfg = UniversalExecutorConfig {
            store_root: tmp.path().join("store"),
            workspace_root: None,
            workspace_uid: Some(65534),
            workspace_gid: Some(65534),
            runner_path: Some(PathBuf::from("/usr/bin/true")),
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 10000,
            max_output_bytes: 1048576,
        };
        let open = |id: &str, revision: &str| {
            create_git_workspace_record(&cfg, &GitWorkspaceCreateRequest {
                schema_version: 1, workspace_id: id.to_owned(),
                source_repo: source.to_string_lossy().into_owned(),
                source_revision: revision.to_owned(),
            }).unwrap()
        };
        let pack = |id: &str| {
            let path = cfg.workspace_private_git_path(id).join("objects/pack");
            let files: Vec<_> = fs::read_dir(&path).unwrap()
                .map(|e| e.unwrap().path())
                .filter(|p| p.extension().is_some_and(|ext| ext == "pack")).collect();
            assert_eq!(files.len(), 1, "{path:?}");
            files[0].clone()
        };
        cfg.ensure_store().unwrap();
        let shared = cfg.shared_caches_root();
        fs::set_permissions(&shared, fs::Permissions::from_mode(0o755)).unwrap();
        let isolated = open("ws-pack-no-public-seed", &rev);
        assert!(!shared.join(PRIVATE_GIT_PACK_SEED).exists());
        let digest = workspace_source_state_digest_at(Path::new(&isolated.workspace_path)).unwrap();
        assert!(remove_git_workspace(&cfg, &WorkspaceCloseRequest {
            age24_fence: None, schema_version: 1, workspace_id: isolated.workspace_id.clone(),
            expected_source_state_digest: Some(digest), force: false, consumer_released: true,
        }).unwrap().removed);
        fs::set_permissions(&shared, fs::Permissions::from_mode(0o700)).unwrap();
        // Explicitly reproduce the production Git UMask=0077 Pack mode
        // even when this native test is launched under a different mask.
        let fixture = tmp.path().join("private-mode-fixture");
        initialize_private_git_snapshot(&fixture, &source, &rev, &source).unwrap();
        let fixture_pack = fs::read_dir(fixture.join("objects/pack")).unwrap()
            .map(|e| e.unwrap().path()).find(|p| p.extension().is_some_and(|ext| ext == "pack")).unwrap();
        fs::set_permissions(&fixture_pack, fs::Permissions::from_mode(0o400)).unwrap();
        reuse_private_git_pack(&cfg, &fixture).unwrap();
        let qualified = fs::metadata(&fixture_pack).unwrap();
        assert!(immutable_root_pack(&qualified));
        assert_eq!(qualified.nlink(), 2);
        fs::remove_dir_all(&fixture).unwrap();
        retire_unreferenced_private_git_pack(&cfg).unwrap();
        assert!(!shared.join(PRIVATE_GIT_PACK_SEED).exists());
        let a = open("ws-pack-a", &rev);
        let seed = cfg.shared_caches_root().join(PRIVATE_GIT_PACK_SEED);
        let pair = cfg.shared_caches_root().join(PRIVATE_GIT_PACK_PAIR);
        let old_pair = fs::read(&pair).unwrap();
        let staging = cfg.shared_caches_root().join(PRIVATE_GIT_PACK_STAGING);
        // Simulate interruption before publication of the cache link.
        fs::hard_link(&seed, &staging).unwrap();
        let (b, d) = std::thread::scope(|scope| {
            let b = scope.spawn(|| open("ws-pack-b", &rev));
            let d = scope.spawn(|| open("ws-pack-d", &rev));
            (b.join().unwrap(), d.join().unwrap())
        });
        assert!(!staging.exists());
        let pa = pack(&a.workspace_id);
        let pb = pack(&b.workspace_id);
        let ma = fs::metadata(&pa).unwrap();
        let mb = fs::metadata(&pb).unwrap();
        assert_eq!((ma.dev(), ma.ino()), (mb.dev(), mb.ino()));
        assert_eq!(ma.nlink(), 4);
        assert_eq!(fs::metadata(pack(&d.workspace_id)).unwrap().ino(), ma.ino());
        assert!(immutable_root_pack(&ma));
        assert_eq!(ma.uid(), 0);
        assert_eq!(fs::metadata(pa.parent().unwrap()).unwrap().mode() & 0o7777, 0o770);
        assert_eq!(fs::metadata(&a.workspace_path).unwrap().mode() & 0o7777, 0o1770);
        let sha = sha256_file(&pa).unwrap();
        let allocated = ma.blocks() * 512;
        // A different exact source revision must not acquire the old Pack.
        fs::write(source.join("blob-new"), b"different source").unwrap();
        git(&source, &["add", "."]);
        git(&source, &["commit", "-qm", "second"]);
        let next = git(&source, &["rev-parse", "HEAD"]);
        let c = open("ws-pack-c", &next);
        let pc = pack(&c.workspace_id);
        assert_ne!(fs::metadata(&pc).unwrap().ino(), ma.ino());
        assert_ne!(sha256_file(&pc).unwrap(), sha);
        let current_pair = fs::read(&pair).unwrap();
        assert_ne!(old_pair, current_pair);
        let probe = tmp.path().join("prefill-native-probe");
        write_bytes_atomic(&pair, &old_pair).unwrap();
        assert!(!try_initialize_private_git_from_seed(&cfg, &probe, &source, &next,
            Path::new(&c.workspace_path)).unwrap());
        assert!(!probe.exists());
        write_bytes_atomic(&pair, &current_pair).unwrap();
        // Simulate a process dying with a derived, unadmitted scratch.
        let scratch = cfg.shared_caches_root().join(PRIVATE_GIT_PACK_INIT);
        fs::create_dir(&scratch).unwrap();
        fs::write(scratch.join("partial"), b"derived scratch").unwrap();
        assert!(try_initialize_private_git_from_seed(&cfg, &probe, &source, &next,
            Path::new(&c.workspace_path)).unwrap());
        assert!(!scratch.exists());
        let probe_pack = fs::read_dir(probe.join("objects/pack")).unwrap()
            .map(|e| e.unwrap().path()).find(|p| p.extension().is_some_and(|s| s == "pack")).unwrap();
        assert_eq!(fs::metadata(&probe_pack).unwrap().ino(), fs::metadata(&pc).unwrap().ino());
        assert_ne!(fs::metadata(probe_pack.with_extension("idx")).unwrap().ino(),
            fs::metadata(pc.with_extension("idx")).unwrap().ino());
        let private_c = cfg.workspace_private_git_path(&c.workspace_id);
        for name in ["shallow", "FETCH_HEAD", "index"] {
            assert_eq!(fs::read(probe.join(name)).unwrap(), fs::read(private_c.join(name)).unwrap());
        }
        fs::remove_dir_all(&probe).unwrap();
        assert_eq!(fs::metadata(&pa).unwrap().nlink(), 3);
        for record in [&a, &b, &c, &d] {
            let private = cfg.workspace_private_git_path(&record.workspace_id);
            assert_eq!(git(&private, &["rev-parse", "HEAD"]), record.source_revision);
            git(&private, &["fsck", "--connectivity-only", "--no-reflogs"]);
        }
        let close = |record: &WorkspaceRecord| {
            let digest = workspace_source_state_digest_at(Path::new(&record.workspace_path)).unwrap();
            assert!(remove_git_workspace(&cfg, &WorkspaceCloseRequest {
                age24_fence: None, schema_version: 1, workspace_id: record.workspace_id.clone(),
                expected_source_state_digest: Some(digest), force: false, consumer_released: true,
            }).unwrap().removed);
        };
        let old_commit = workspace_git_command().arg("--git-dir")
            .arg(cfg.workspace_private_git_path(&c.workspace_id))
            .args(["cat-file", "-e", &rev]).output().unwrap();
        assert!(!old_commit.status.success(), "new shallow snapshot unexpectedly contains old commit");
        // Exercise the exact resumed private-snapshot ownership subroutine.
        create_workspace_private_git_snapshot(&cfg, &b.workspace_id, &source, &rev,
            Path::new(&b.workspace_path)).unwrap();
        assert!(immutable_root_pack(&fs::metadata(&pb).unwrap()));
        assert_eq!(fs::metadata(&pb).unwrap().ino(), ma.ino());
        close(&a);
        assert!(!pa.exists());
        assert_eq!(sha256_file(&pb).unwrap(), sha);
        assert_eq!(fs::metadata(&pb).unwrap().nlink(), 2);
        close(&d);
        assert_eq!(fs::metadata(&pb).unwrap().nlink(), 1);
        git(&cfg.workspace_private_git_path(&b.workspace_id), &["fsck", "--connectivity-only", "--no-reflogs"]);
        close(&b);
        assert!(!pb.exists());
        assert!(seed.exists()); // revision c still consumes it
        close(&c);
        assert!(!seed.exists());
        assert!(!pair.exists());
        eprintln!("native Pack duplicate allocated bytes avoided={}; three consumer inode identity and last-link retirement verified", 2 * allocated);
    }

    #[cfg(unix)]
    #[test]
    fn private_git_close_is_independent_of_native_ref_packing() {
        let (_tmp, cfg, record, digest) = source_workspace("ws-private-packed-refs");
        let source = Path::new(&record.source_repo);
        let workspace = Path::new(&record.workspace_path);
        let private = cfg.workspace_private_git_path(&record.workspace_id);
        fs::create_dir_all(private.parent().unwrap()).unwrap();
        initialize_private_git_snapshot(&private, source, &record.source_revision, workspace).unwrap();
        git(&private, &["pack-refs", "--all", "--prune"]);
        assert!(private.join("packed-refs").is_file());
        assert!(!private.join("refs/heads/agent-work").exists());
        assert!(!workspace_private_git_has_outputs(&private, &record.source_revision).unwrap());
        let packed = private.join("packed-refs");
        let saved = private.join("packed-refs.fixture");
        fs::rename(&packed, &saved).unwrap();
        std::os::unix::fs::symlink(&saved, &packed).unwrap();
        assert!(workspace_private_git_has_outputs(&private, &record.source_revision).unwrap());
        fs::remove_file(&packed).unwrap();
        fs::rename(&saved, &packed).unwrap();

        let request = WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: 1,
            workspace_id: record.workspace_id.clone(),
            expected_source_state_digest: Some(digest),
            force: false,
            consumer_released: true,
        };
        git(&private, &["update-ref", "refs/ordivon/retained", &record.source_revision]);
        git(&private, &["pack-refs", "--all", "--prune"]);
        assert_eq!(remove_git_workspace(&cfg, &request).unwrap_err().code, UniversalExecErrorCode::WorkspaceDirty);
        git(&private, &["update-ref", "-d", "refs/ordivon/retained"]);

        let staged = workspace_git_command().arg("--git-dir").arg(&private)
            .arg("--work-tree").arg(workspace).args(["rm", "--cached", "--", "tracked.txt"])
            .output().unwrap();
        assert!(staged.status.success(), "{}", String::from_utf8_lossy(&staged.stderr));
        assert_eq!(remove_git_workspace(&cfg, &request).unwrap_err().code, UniversalExecErrorCode::WorkspaceDirty);
        git(&private, &["read-tree", "HEAD"]);
        assert!(remove_git_workspace(&cfg, &request).unwrap().removed);
        assert!(!private.exists());
        assert_eq!(git(source, &["rev-parse", "HEAD"]), record.source_revision);
    }

    #[cfg(unix)]
    #[test]
    fn private_git_close_holds_all_native_ref_namespaces() {
        // Ordinary close must not delete unique private Git outputs just
        // because the original linked worktree is clean. Reuse real Git
        // to construct objects/refs outside heads and tags.
        for namespace in [
            "refs/stash",
            "refs/notes/agent",
            "refs/remotes/local/candidate",
            "refs/ordivon/candidate",
        ] {
            for force in [false, true] {
                let (_tmp, cfg, record, digest) = source_workspace("ws-private-ref-retention");
                let source = Path::new(&record.source_repo);
                let workspace = Path::new(&record.workspace_path);
                let private = cfg.workspace_private_git_path(&record.workspace_id);
                fs::create_dir_all(private.parent().unwrap()).unwrap();
                let run = |args: &[&str]| {
                    let output = workspace_git_command()
                        .arg("--git-dir")
                        .arg(&private)
                        .arg("--work-tree")
                        .arg(workspace)
                        .args(args)
                        .output()
                        .unwrap();
                    assert!(output.status.success(), "{args:?}: {}", String::from_utf8_lossy(&output.stderr));
                    String::from_utf8(output.stdout).unwrap().trim().to_owned()
                };
                initialize_private_git_snapshot(&private, source, &record.source_revision, workspace).unwrap();
                assert!(!workspace_private_git_has_outputs(&private, &record.source_revision).unwrap());
                run(&["-c", "user.name=Private Witness", "-c", "user.email=witness@example.invalid",
                    "commit", "--allow-empty", "-qm", "private witness"]);
                let candidate = run(&["rev-parse", "HEAD"]);
                assert_ne!(candidate, record.source_revision);
                run(&["update-ref", namespace, &candidate]);
                run(&["update-ref", "refs/heads/agent-work", &record.source_revision]);
                assert_eq!(git(workspace, &["rev-parse", "HEAD"]), record.source_revision);
                assert_eq!(workspace_source_state_digest_at(workspace).unwrap(), digest);
                let request = WorkspaceCloseRequest {
                    age24_fence: None,
                    schema_version: 1,
                    workspace_id: record.workspace_id.clone(),
                    expected_source_state_digest: Some(digest.clone()),
                    force,
                    consumer_released: true,
                };
                let result = remove_git_workspace(&cfg, &request);
                assert_eq!(
                    result.unwrap_err().code, UniversalExecErrorCode::WorkspaceDirty,
                    "{namespace} (force={force}) must protect the only private candidate",
                );
                assert_eq!(run(&["rev-parse", namespace]), candidate);
                assert!(workspace.is_dir());
                run(&["update-ref", "-d", namespace]);
                assert!(!workspace_private_git_has_outputs(&private, &record.source_revision).unwrap());
                assert!(remove_git_workspace(&cfg, &request).unwrap().removed);
                assert!(!private.exists());
                assert_eq!(git(source, &["rev-parse", "HEAD"]), record.source_revision);
            }
        }
    }

    #[cfg(unix)]
    #[test]
    fn private_git_independent_recipient_survives_exact_normal_close() {
        let (tmp, cfg, record, original_digest) = source_workspace("ws-private-recipient");
        let source = Path::new(&record.source_repo);
        let workspace = Path::new(&record.workspace_path);
        let private = cfg.workspace_private_git_path(&record.workspace_id);
        fs::create_dir_all(private.parent().unwrap()).unwrap();
        let private_git = |args: &[&str]| {
            workspace_git_command()
                .arg("--git-dir")
                .arg(&private)
                .arg("--work-tree")
                .arg(workspace)
                .args(args)
                .output()
                .unwrap()
        };
        let run = |args: &[&str]| {
            let result = private_git(args);
            assert!(result.status.success(), "{args:?}: {}", String::from_utf8_lossy(&result.stderr));
            String::from_utf8(result.stdout).unwrap().trim().to_owned()
        };
        initialize_private_git_snapshot(&private, source, &record.source_revision, workspace).unwrap();
        let payload = b"independent recipient proof\nunique committed bytes\n";
        fs::write(workspace.join("tracked.txt"), payload).unwrap();
        run(&["add", "tracked.txt"]);
        run(&["-c", "user.name=Private Witness", "-c", "user.email=witness@example.invalid",
            "commit", "-qm", "unique content"]);
        let candidate = run(&["rev-parse", "HEAD"]);
        let tree = run(&["rev-parse", "HEAD^{tree}"]);
        assert_ne!(candidate, record.source_revision);
        let changed_digest = workspace_source_state_digest_at(workspace).unwrap();
        assert_ne!(changed_digest, original_digest);
        let mut request = WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: 1,
            workspace_id: record.workspace_id.clone(),
            expected_source_state_digest: Some(changed_digest.clone()),
            force: true,
            consumer_released: true,
        };
        // A caller's consumerReleased assertion and a valid linked-source CAS
        // are NOT independent proof that a private-only commit was delivered.
        assert_eq!(remove_git_workspace(&cfg, &request).unwrap_err().code,
            UniversalExecErrorCode::WorkspaceDirty);

        // A different Git object store is the actual recipient. Fetch by exact
        // admitted branch into its own ref; never give it an alternate store.
        let recipient = tmp.path().join("independent-recipient");
        fs::create_dir(&recipient).unwrap();
        git(&recipient, &["init", "--bare", "-q"]);
        git(&recipient, &["fetch", "--no-tags", "--update-shallow",
            private.to_str().unwrap(), "refs/heads/agent-work:refs/heads/delivered"]);
        let readback = || {
            assert_eq!(git(&recipient, &["rev-parse", "refs/heads/delivered"]), candidate);
            assert_eq!(git(&recipient, &["rev-parse", "refs/heads/delivered^{tree}"]), tree);
            let blob = workspace_git_command().arg("-C").arg(&recipient)
                .args(["cat-file", "blob", "refs/heads/delivered:tracked.txt"]).output().unwrap();
            assert!(blob.status.success());
            assert_eq!(blob.stdout, payload);
            assert!(!recipient.join("objects/info/alternates").exists());
        };
        readback();
        // Delivery itself is not a destructive release authorization.
        assert_eq!(remove_git_workspace(&cfg, &request).unwrap_err().code,
            UniversalExecErrorCode::WorkspaceDirty);
        assert!(!private_git(&["update-ref", "refs/heads/agent-work",
            &record.source_revision, &record.source_revision]).status.success());
        assert_eq!(run(&["rev-parse", "HEAD"]), candidate);

        // In this disposable fixture only, the owner explicitly disposes the
        // exact accepted candidate after independent readback. Production
        // callers must obtain their own independent recipient and disposition.
        run(&["update-ref", "refs/heads/agent-work", &record.source_revision, &candidate]);
        run(&["read-tree", "--reset", "-u", "HEAD"]);
        assert_eq!(workspace_source_state_digest_at(workspace).unwrap(), original_digest);
        assert!(!workspace_private_git_has_outputs(&private, &record.source_revision).unwrap());
        request.force = false;
        assert_eq!(remove_git_workspace(&cfg, &request).unwrap_err().code,
            UniversalExecErrorCode::RevisionMismatch);
        request.expected_source_state_digest = Some(original_digest);
        assert!(remove_git_workspace(&cfg, &request).unwrap().removed);
        assert!(!private.exists());
        assert!(!workspace.exists());
        assert_eq!(git(source, &["rev-parse", "HEAD"]), record.source_revision);
        // Independent recipient must actually remain readable AFTER deletion.
        readback();
    }

    fn source_workspace(
        id: &str,
    ) -> (tempfile::TempDir, UniversalExecutorConfig, WorkspaceRecord, String) {
        let tmp = tempfile::tempdir().expect("disposable native store");
        let source = tmp.path().join("repository");
        fs::create_dir(&source).expect("source directory");
        git(&source, &["init", "-q"]);
        git(&source, &["config", "user.name", "Workspace Crash Test"]);
        git(&source, &["config", "user.email", "test@example.invalid"]);
        fs::write(source.join("tracked.txt"), b"durable tracked payload")
            .expect("write repository fixture");
        git(&source, &["add", "tracked.txt"]);
        git(&source, &["commit", "-qm", "initial"]);
        let head = git(&source, &["rev-parse", "HEAD"]);
        let cfg = UniversalExecutorConfig {
            store_root: tmp.path().join("runtime-store"),
            workspace_root: None,
            workspace_uid: None,
            workspace_gid: None,
            runner_path: Some(PathBuf::from("/usr/bin/true")),
            allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
            max_runtime_ms: 10000,
            max_output_bytes: 1024 * 1024,
        };
        let request = GitWorkspaceCreateRequest {
            schema_version: 1,
            workspace_id: id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: head.clone(),
        };
        let record = create_git_workspace_record(&cfg, &request)
            .expect("native workspace opening under durable record");
        let digest = workspace_source_state_digest_at(Path::new(&record.workspace_path))
            .expect("exact physical source witness");
        (tmp, cfg, record, digest)
    }

    fn closing_fixture(
        config: &UniversalExecutorConfig,
        record: &WorkspaceRecord,
        source_digest: &str,
    ) -> WorkspaceCloseRequest {
        let closing = ClosingWorkspaceRecord {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            state: "closing".to_string(),
            record: record.clone(),
            source_state_digest: source_digest.to_string(),
            final_head: git(Path::new(&record.workspace_path), &["rev-parse", "HEAD"]),
            force: false,
            consumer_released: true,
            age24_fence: None,
        };
        write_json_atomic(
            &config.workspace_record_path(&record.workspace_id),
            &closing,
        )
        .expect("durably recorded first-class close intent");
        WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: 1,
            workspace_id: record.workspace_id.clone(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: Some(source_digest.to_string()),
        }
    }

    #[test]
    fn record_only_closing_is_discoverable_without_auto_release_and_resumable_by_exact_request() {
        let (_temp, config, record, digest) =
            source_workspace("ws-close-record-only-inventory");
        let request = closing_fixture(&config, &record, &digest);
        remove_git_worktree_from_workspace(Path::new(&record.workspace_path), false)
            .expect("simulate Git physical removal before CLOSED tombstone");
        assert!(!Path::new(&record.workspace_path).exists());
        assert!(config.workspace_record_path(&record.workspace_id).exists());
        let inventory = list_open_workspace_record_inventory(&config)
            .expect("native inventory must enumerate durable record-only closing");
        assert!(inventory.records.is_empty(), "CLOSING is not an OPEN worktree");
        let issue = inventory.issues.iter()
            .find(|issue| issue.workspace_id == record.workspace_id)
            .expect("record-only CLOSING must be diagnosable without the Git directory");
        assert_eq!(issue.error.code, UniversalExecErrorCode::WorkspaceStateMismatch, "{}", issue.error.message);
        assert!(issue.error.message.contains("CLOSING"));

        let unauthorized = WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: 1,
            workspace_id: record.workspace_id.clone(),
            force: false,
            consumer_released: false,
            expected_source_state_digest: Some(digest.clone()),
        };
        let denied = remove_git_workspace(&config, &unauthorized)
            .expect_err("inventory cannot confer missing original release authority");
        assert_eq!(denied.code, UniversalExecErrorCode::WorkspaceStateMismatch);
        assert!(config.workspace_record_path(&record.workspace_id).exists());

        let recovered = remove_git_workspace(&config, &request)
            .expect("only original exact request can finish native reconciliation");
        assert_eq!(recovered.closure_disposition, WorkspaceClosureDisposition::RecoveredMissing);
        let after = list_open_workspace_record_inventory(&config)
            .expect("closed tombstone no longer needs recovery");
        assert!(after.records.is_empty());
        assert!(after.issues.is_empty(), "CLOSED tombstone is not a pending CLOSING");
    }

    #[test]
    fn corrupt_record_only_closing_is_reported_not_silently_dropped() {
        let (_temp, config, record, digest) = source_workspace("ws-close-record-corrupt");
        closing_fixture(&config, &record, &digest);
        remove_git_worktree_from_workspace(Path::new(&record.workspace_path), false)
            .expect("disposable Git removal");
        fs::write(config.workspace_record_path(&record.workspace_id), b"{not-json")
            .expect("simulate corrupt native record after crash");
        let inventory = list_open_workspace_record_inventory(&config).unwrap();
        assert!(inventory.records.is_empty());
        assert_eq!(inventory.issues.len(), 1);
        assert_eq!(inventory.issues[0].workspace_id, record.workspace_id);
        assert_eq!(inventory.issues[0].error.code, UniversalExecErrorCode::MetadataCorrupt);
    }

    #[cfg(unix)]
    #[test]
    fn record_only_symlink_cannot_import_foreign_record_authority() {
        let (temp, config, record, digest) = source_workspace("ws-close-record-symlink");
        closing_fixture(&config, &record, &digest);
        remove_git_worktree_from_workspace(Path::new(&record.workspace_path), false)
            .expect("disposable Git removal");
        let path = config.workspace_record_path(&record.workspace_id);
        let foreign = temp.path().join("foreign-record.json");
        fs::rename(&path, &foreign).expect("move only disposable fixture record");
        std::os::unix::fs::symlink(&foreign, &path)
            .expect("simulate record file substituted with symlink");
        let inventory = list_open_workspace_record_inventory(&config).unwrap();
        assert!(inventory.records.is_empty());
        assert_eq!(inventory.issues.len(), 1);
        assert_eq!(inventory.issues[0].workspace_id, record.workspace_id);
        assert_eq!(inventory.issues[0].error.code, UniversalExecErrorCode::MetadataCorrupt);
        assert!(foreign.exists(), "inventory must not consume or delete external record");
    }

    #[test]
    fn crash_after_git_removal_retains_original_digest_and_closed_tombstone() {
        let (_temp, config, record, digest) = source_workspace("ws-close-crash-after-git");
        let request = closing_fixture(&config, &record, &digest);
        let interim = load_workspace_record(&config, &record.workspace_id)
            .expect_err("CLOSING must not be visible as OPEN to any new Job or Agent");
        assert_eq!(interim.code, UniversalExecErrorCode::WorkspaceStateMismatch);
        remove_git_worktree_from_workspace(Path::new(&record.workspace_path), false)
            .expect("simulate process crash after physical Git effect");
        let recovered = remove_git_workspace(&config, &request)
            .expect("exact expected digest survives physical path loss");
        assert_eq!(recovered.closure_disposition, WorkspaceClosureDisposition::RecoveredMissing);
        assert!(!recovered.removed);
        assert_eq!(recovered.source_state_digest.as_deref(), Some(digest.as_str()));
        let repeat = remove_git_workspace(&config, &request)
            .expect("closed tombstone remains idempotent with exact original digest");
        assert_eq!(repeat.closure_disposition, WorkspaceClosureDisposition::AlreadyClosed);
        assert_eq!(repeat.source_state_digest.as_deref(), Some(digest.as_str()));
    }

    #[test]
    fn partial_git_close_empty_residue_settles_without_erasing_new_payload() {
        let (_temp, config, record, digest) = source_workspace("ws-close-partial-residue");
        let request = closing_fixture(&config, &record, &digest);
        let target = Path::new(&record.workspace_path);
        remove_git_worktree_from_workspace(target, false).unwrap();
        assert!(registered_workspace_head(&record).unwrap().is_none());
        let leaf = target.join("cache").join("nested");
        fs::create_dir_all(&leaf).unwrap();
        let payload = leaf.join("new-output.bin");
        fs::write(&payload, b"new output after close intent").unwrap();
        let err = remove_git_workspace(&config, &request).unwrap_err();
        assert_eq!(err.code, UniversalExecErrorCode::WorkspaceDirty);
        assert_eq!(fs::read(&payload).unwrap(), b"new output after close intent");
        fs::remove_file(&payload).unwrap();
        let weak = WorkspaceCloseRequest {
            expected_source_state_digest: None,
            ..request.clone()
        };
        assert!(remove_git_workspace(&config, &weak).is_err());
        assert!(leaf.is_dir());
        let settled = remove_git_workspace(&config, &request).unwrap();
        assert!(settled.removed);
        assert_eq!(settled.source_state_digest.as_deref(), Some(digest.as_str()));
        assert!(!target.exists());
        let replay = remove_git_workspace(&config, &request).unwrap();
        assert_eq!(replay.closure_disposition, WorkspaceClosureDisposition::AlreadyClosed);
    }

    #[test]
    fn partial_git_close_with_registration_is_not_empty_residue_proof() {
        let (_temp, config, record, digest) = source_workspace("ws-close-partial-registered");
        let request = closing_fixture(&config, &record, &digest);
        let target = Path::new(&record.workspace_path);
        fs::remove_file(target.join(".git")).unwrap();
        fs::remove_file(target.join("tracked.txt")).unwrap();
        assert!(registered_workspace_head(&record).unwrap().is_some());
        let err = remove_git_workspace(&config, &request).unwrap_err();
        assert_eq!(err.code, UniversalExecErrorCode::WorkspaceStateMismatch);
        assert!(target.is_dir());
    }

    #[test]
    fn crash_before_git_removal_replays_only_unchanged_original_source() {
        let (_temp, config, record, digest) = source_workspace("ws-close-crash-before-git");
        let request = closing_fixture(&config, &record, &digest);
        let completed = remove_git_workspace(&config, &request)
            .expect("idempotent exact replay of authorized physical Git close");
        assert_eq!(completed.closure_disposition, WorkspaceClosureDisposition::Removed);
        assert!(completed.removed);
        assert_eq!(completed.source_state_digest.as_deref(), Some(digest.as_str()));
        assert!(!Path::new(&record.workspace_path).exists());
    }

    #[test]
    fn altered_source_or_changed_release_assertion_cannot_resume_closing() {
        let (_temp, config, record, digest) = source_workspace("ws-close-crash-mutated");
        let request = closing_fixture(&config, &record, &digest);
        let weaker = WorkspaceCloseRequest { consumer_released: false, ..request.clone() };
        let err = remove_git_workspace(&config, &weaker)
            .expect_err("resume must preserve original caller assertion");
        assert_eq!(err.code, UniversalExecErrorCode::WorkspaceStateMismatch);
        let wrong_digest = WorkspaceCloseRequest {
            expected_source_state_digest: Some(format!("sha256:{}", "0".repeat(64))),
            ..request.clone()
        };
        let err = remove_git_workspace(&config, &wrong_digest)
            .expect_err("resume must preserve original immutable physical CAS");
        assert_eq!(err.code, UniversalExecErrorCode::RevisionMismatch);
        fs::write(Path::new(&record.workspace_path).join("tracked.txt"), "modified after intent")
            .expect("introduce new tracked data after interruption");
        let err = remove_git_workspace(&config, &request)
            .expect_err("reconciliation may not overwrite later changed payload");
        assert_eq!(err.code, UniversalExecErrorCode::RevisionMismatch);
        assert!(Path::new(&record.workspace_path).exists());
    }

    #[test]
    fn force_replay_does_not_destroy_new_ignored_binary_after_original_intent() {
        let (_temp, config, record, digest) = source_workspace("ws-close-crash-ignored");
        let request = closing_fixture(&config, &record, &digest);
        let record_path = config.workspace_record_path(&record.workspace_id);
        let mut closing = decode_closing_workspace_record(
            &fs::read(&record_path).expect("closing intent bytes"),
        )
        .expect("read durable record")
        .expect("state is closing");
        closing.force = true;
        write_json_atomic(&record_path, &closing).expect("simulate original authorized forced close");
        let ignored = Path::new(&record.workspace_path).join("delivery.bin");
        fs::write(&ignored, b"unique unshipped binary").expect("new ignored output");
        git(Path::new(&record.workspace_path), &["config", "core.excludesfile", "/dev/null"]);
        // Exact Git ignored status rather than a filename guess.
        fs::write(Path::new(&record.workspace_path).join(".gitignore"), b"delivery.bin\n")
            .expect("mark the binary as ignored");
        let candidate = WorkspaceCloseRequest { force: true, ..request };
        let denied = remove_git_workspace(&config, &candidate)
            .expect_err("forced crash replay cannot delete unexpected ignored output");
        assert!(
            matches!(denied.code, UniversalExecErrorCode::WorkspaceDirty | UniversalExecErrorCode::RevisionMismatch),
            "the new data must block automatic destructive reconciliation"
        );
        assert_eq!(fs::read(&ignored).unwrap(), b"unique unshipped binary");
    }

    #[test]
    fn missing_directory_still_registered_in_git_is_not_a_proven_closed_effect() {
        let (_temp, config, record, digest) = source_workspace("ws-close-crash-registered");
        let request = closing_fixture(&config, &record, &digest);
        let original = create_git_workspace_record(
            &config,
            &GitWorkspaceCreateRequest {
                schema_version: 1,
                workspace_id: record.workspace_id.clone(),
                source_repo: record.source_repo.clone(),
                source_revision: record.source_revision.clone(),
            },
        )
        .expect_err("same WorkspaceId cannot be reopened while closing");
        assert_eq!(original.code, UniversalExecErrorCode::WorkspaceExists);
        // Simulate a crash/foreign filesystem loss without the Git native
        // worktree deregistration side effect having completed.
        fs::remove_dir_all(&record.workspace_path)
            .expect("remove only self-owned disposable test worktree directory");
        assert!(registered_workspace_head(&record).unwrap().is_some());
        let denied = remove_git_workspace(&config, &request)
            .expect_err("missing physical tree is not sufficient to mark closed");
        assert_eq!(denied.code, UniversalExecErrorCode::WorkspaceStateMismatch);
        assert!(
            decode_closing_workspace_record(&fs::read(config.workspace_record_path(&record.workspace_id)).unwrap())
                .unwrap()
                .is_some(),
            "unfinished close intent remains for operator reconciliation"
        );
    }

    #[test]
    fn replaced_source_git_repository_cannot_validate_missing_worktree_recovery() {
        let (_temp, config, record, digest) = source_workspace("ws-close-replaced-source");
        let request = closing_fixture(&config, &record, &digest);
        remove_git_worktree_from_workspace(Path::new(&record.workspace_path), false)
            .expect("simulate completed Git removal and crash before CLOSED record");
        let source = Path::new(&record.source_repo);
        fs::remove_dir_all(source.join(".git"))
            .expect("only disposable test repository Git metadata may be replaced");
        git(source, &["init", "-q"]);
        git(source, &["config", "user.name", "Replacement Repository"]);
        git(source, &["config", "user.email", "replacement@example.invalid"]);
        fs::write(source.join("unrelated.txt"), b"different Git source content")
            .expect("replacement repository commit payload");
        git(source, &["add", "unrelated.txt"]);
        git(source, &["commit", "-qm", "unrelated replacement"]);
        assert_ne!(git(source, &["rev-parse", "HEAD"]), record.source_revision);
        let denied = remove_git_workspace(&config, &request)
            .expect_err("a new Git repository at the old path is not the original source");
        assert_eq!(denied.code, UniversalExecErrorCode::RevisionMismatch);
        assert!(
            decode_closing_workspace_record(&fs::read(config.workspace_record_path(&record.workspace_id)).unwrap())
                .unwrap()
                .is_some(),
            "the durable closing intent must survive a source authority mismatch"
        );
    }

    #[test]
    fn closing_unrelated_workspace_must_not_block_dependent_scan_globally() {
        let (_temp, config, record, _digest) = source_workspace("ws-close-independent-a");
        let peer = create_git_workspace_record(
            &config,
            &GitWorkspaceCreateRequest {
                schema_version: 1,
                workspace_id: "ws-close-independent-b".to_string(),
                source_repo: record.source_repo.clone(),
                source_revision: record.source_revision.clone(),
            },
        )
        .expect("independent second native Git worktree");
        let peer_digest =
            workspace_source_state_digest_at(Path::new(&peer.workspace_path)).unwrap();
        closing_fixture(&config, &peer, &peer_digest);
        assert!(
            workspace_cleanup_dependents(&config, &record.workspace_id)
                .expect("CLOSING of another worktree must not globally block safe close")
                .is_empty(),
            "independent worktree closure is not a Git dependent"
        );
    }

    #[test]
    fn closing_peer_still_blocks_removal_of_its_actual_git_source_parent() {
        let (_temp, config, parent, _digest) =
            source_workspace("ws-close-dependent-parent");
        // A real independent source repository lives INSIDE this parent
        // worktree. Removing parent would destroy the peer Git authority.
        let nested_source = Path::new(&parent.workspace_path).join("nested-source-repository");
        fs::create_dir_all(&nested_source).unwrap();
        git(&nested_source, &["init", "-q"]);
        git(&nested_source, &["config", "user.name", "Dependent Peer"]);
        git(&nested_source, &["config", "user.email", "dependent@example.invalid"]);
        fs::write(nested_source.join("source.txt"), b"peer owns a nested Git repository")
            .unwrap();
        git(&nested_source, &["add", "source.txt"]);
        git(&nested_source, &["commit", "-qm", "peer original source"]);
        let peer = create_git_workspace_record(
            &config,
            &GitWorkspaceCreateRequest {
                schema_version: 1,
                workspace_id: "ws-close-dependent-peer".to_string(),
                source_repo: nested_source.to_string_lossy().into_owned(),
                source_revision: git(&nested_source, &["rev-parse", "HEAD"]),
            },
        )
        .expect("native peer Git worktree within same Runtime store");
        let before = workspace_cleanup_dependents(&config, &parent.workspace_id).unwrap();
        assert!(before.contains(&peer.workspace_id));
        let peer_digest =
            workspace_source_state_digest_at(Path::new(&peer.workspace_path)).unwrap();
        closing_fixture(&config, &peer, &peer_digest);
        let after = workspace_cleanup_dependents(&config, &parent.workspace_id)
            .expect("CLOSING peer must still count as a real source dependency");
        assert_eq!(after, before);
        assert!(after.contains(&peer.workspace_id));
    }

    #[test]
    fn linked_source_path_is_a_dependency_even_with_external_common_dir() {
        let (_temp, config, parent, _digest) = source_workspace("ws-linked-source-parent");
        let peer = create_git_workspace_record(
            &config,
            &GitWorkspaceCreateRequest {
                schema_version: 1,
                workspace_id: "ws-linked-source-peer".to_string(),
                source_repo: parent.workspace_path.clone(),
                source_revision: parent.source_revision.clone(),
            },
        )
        .expect("peer from an actual linked worktree");
        let common = workspace_git_common_dir_at(Path::new(&peer.workspace_path)).unwrap();
        assert!(!common.starts_with(Path::new(&parent.workspace_path)));
        let expected = vec![peer.workspace_id.clone()];
        assert_eq!(
            workspace_cleanup_dependents(&config, &parent.workspace_id).unwrap(),
            expected
        );
        let peer_digest =
            workspace_source_state_digest_at(Path::new(&peer.workspace_path)).unwrap();
        let request = closing_fixture(&config, &peer, &peer_digest);
        assert_eq!(
            workspace_cleanup_dependents(&config, &parent.workspace_id).unwrap(),
            expected
        );
        remove_git_workspace(&config, &request).expect("finish original peer close");
        assert!(workspace_cleanup_dependents(&config, &parent.workspace_id)
            .unwrap()
            .is_empty());
    }

    #[test]
    fn age24_close_persists_generation_and_replay_requires_exact_witness() {
        let (_temp, config, mut record, digest) = source_workspace("ws-age24-replay");
        record.created_unix_ms = now_unix_ms().unwrap() - 25 * 60 * 60 * 1000;
        let path = config.workspace_record_path(&record.workspace_id);
        write_json_atomic(&path, &record).unwrap();
        let fence = WorkspaceAge24Fence {
            created_ms: record.created_unix_ms,
            activity_generation: 0,
            last_created_ms: None,
        };
        let request = WorkspaceCloseRequest {
            schema_version: 1,
            workspace_id: record.workspace_id.clone(),
            force: false,
            consumer_released: false,
            expected_source_state_digest: Some(digest.clone()),
            age24_fence: Some(fence.clone()),
        };
        // Legacy execution cannot silently ignore the age precondition.
        assert!(remove_git_workspace(&config, &request).is_err());
        assert!(Path::new(&record.workspace_path).is_dir());
        let check = |created| {
            assert_eq!(created, fence.created_ms);
            Ok(())
        };
        let closed = remove_git_workspace_checked(&config, &request, Some(&check), false).unwrap();
        assert!(closed.removed);
        let stored = decode_closed_workspace_record(&read_workspace_record_bytes(&path).unwrap())
            .unwrap().unwrap();
        assert_eq!(stored.age24_fence, Some(fence));
        // Once closed, replay uses the original persisted witness rather than
        // an open-record timestamp or a reconstructed current Job count.
        let never_check = |_| -> Result<(), UniversalExecError> {
            panic!("closed replay must not evaluate an OPEN precondition")
        };
        let replay = remove_git_workspace_checked(&config, &request, Some(&never_check), false).unwrap();
        assert_eq!(replay.closure_disposition, WorkspaceClosureDisposition::AlreadyClosed);
        let mut wrong = request.clone();
        wrong.age24_fence.as_mut().unwrap().activity_generation = 1;
        wrong.age24_fence.as_mut().unwrap().last_created_ms = Some(1);
        assert!(remove_git_workspace_checked(&config, &wrong, Some(&never_check), false).is_err());
    }

    #[test]
    fn normal_close_produces_exact_closed_record_not_intermediate_closing() {
        let (_temp, config, record, digest) = source_workspace("ws-close-uninterrupted");
        let request = WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: 1,
            workspace_id: record.workspace_id.clone(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: Some(digest.clone()),
        };
        let closed = remove_git_workspace(&config, &request)
            .expect("normal native worktree close");
        assert!(closed.removed);
        assert_eq!(closed.closure_disposition, WorkspaceClosureDisposition::Removed);
        let again = remove_git_workspace(&config, &request)
            .expect("closed exact digest remains recoverable");
        assert_eq!(again.closure_disposition, WorkspaceClosureDisposition::AlreadyClosed);
        assert_eq!(again.source_state_digest.as_deref(), Some(digest.as_str()));
    }
}
