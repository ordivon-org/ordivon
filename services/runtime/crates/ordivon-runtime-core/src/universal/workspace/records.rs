// Write a physical-effect intent into the EXISTING Workspace identity record
// before invoking Git. A crash in between is then recoverable without a second
// Registry, a new executor, or trusting an arbitrary unrecorded directory.
#[derive(Debug, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct OpeningWorkspaceRecord {
    schema_version: u32,
    state: String,
    source_repo: String,
    source_revision: String,
    requested_revision: String,
    created_unix_ms: u128,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    claim_birth_digest: Option<String>,
}

// Share the shape predicate between the read projection and dependency scan.
fn validated_opening_record(bytes: &[u8]) -> Option<OpeningWorkspaceRecord> {
    let opening = serde_json::from_slice::<OpeningWorkspaceRecord>(bytes).ok()?;
    (opening.state == "opening"
        && opening.schema_version == UNIVERSAL_EXEC_SCHEMA_VERSION
        && !opening.source_repo.is_empty()
        && !opening.requested_revision.is_empty()
        && matches!(opening.source_revision.len(), 40 | 64)
        && opening.source_revision.bytes().all(|byte| byte.is_ascii_hexdigit())
        && opening.claim_birth_digest.as_deref().is_none_or(|d| parse_sha256_digest(d).is_some()))
        .then_some(opening)
}

fn unfinished_open_error(reason: &str) -> UniversalExecError {
    UniversalExecError::new(
        UniversalExecErrorCode::MetadataCorrupt,
        format!("Workspace opening cannot be reconciled safely: {reason}"),
        Some("workspaceId"),
        false,
    )
}

// The persisted intent is necessary but not sufficient. Git must prove the
// exact detached worktree remains registered in the same source and is clean.
fn managed_physical_target(target: &Path) -> Result<PathBuf, UniversalExecError> {
    let parent = target.parent()
        .ok_or_else(|| unfinished_open_error("managed Workspace parent is missing"))?;
    let name = target.file_name()
        .ok_or_else(|| unfinished_open_error("managed Workspace ID is missing"))?;
    Ok(canonical_directory(parent, "workspaceRoot")?.join(name))
}

// The configured store root may be a symbolic alias, but the final Workspace
// directory itself must be a real directory inside the canonical managed root.
fn verified_interrupted_open(
    source: &Path,
    target: &Path,
    revision: &str,
) -> Result<PathBuf, UniversalExecError> {
    let metadata = fs::symlink_metadata(target)
        .map_err(|_| unfinished_open_error("target directory is not observable"))?;
    if private_git_reparse(&metadata) || !metadata.is_dir() {
        return Err(unfinished_open_error("target is not a regular directory"));
    }
    let actual = canonical_directory(target, "workspacePath")?;
    if actual != managed_physical_target(target)? {
        return Err(unfinished_open_error("target escaped its canonical managed path"));
    }
    let entries = git_output_bytes(source, ["worktree", "list", "--porcelain", "-z"])?;
    let mut registered = false;
    for item in entries.split(|b| *b == 0).collect::<Vec<_>>().split(|entry| entry.is_empty()) {
        let mut location = false;
        let mut head = false;
        let mut detached = false;
        let mut unsafe_registration = false;
        for line in item.iter().copied() {
            if let Some(path) = line.strip_prefix(b"worktree ") {
                location = git_registered_path_matches(path, &actual);
            } else if let Some(commit) = line.strip_prefix(b"HEAD ") {
                head = commit == revision.as_bytes();
            } else if line == b"detached" {
                detached = true;
            } else if line.starts_with(b"locked") || line.starts_with(b"prunable") {
                unsafe_registration = true;
            }
        }
        if location {
            registered = head && detached && !unsafe_registration;
            break;
        }
    }
    if !registered {
        return Err(unfinished_open_error("Git does not register the expected detached worktree"));
    }
    let actual_head = git_output(&actual, ["rev-parse", "HEAD"])?;
    let actual_common_dir = git_output(&actual, ["rev-parse", "--path-format=absolute", "--git-common-dir"])?;
    let source_common_dir = git_output(source, ["rev-parse", "--path-format=absolute", "--git-common-dir"])?;
    if actual_head.trim() != revision || actual_common_dir.trim() != source_common_dir.trim() {
        return Err(unfinished_open_error("actual Git HEAD or repository binding differs"));
    }
    if !git_output_bytes(
        &actual,
        ["status", "--porcelain=v1", "--untracked-files=all", "--ignored=matching"],
    )?.is_empty() {
        return Err(unfinished_open_error("worktree contains changes or ignored/untracked files"));
    }
    Ok(actual)
}


fn private_git_reparse(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        // Junctions as well as symlinks are namespace substitutions.
        return meta.file_attributes() & 0x400 != 0;
    }
    #[cfg(not(windows))]
    meta.file_type().is_symlink()
}

#[cfg(any(unix, windows))]
fn initialize_private_git_snapshot(
    private: &Path,
    source: &Path,
    revision: &str,
    workspace: &Path,
) -> Result<(), UniversalExecError> {
    let run = |label: &str, mut command: Command| -> Result<(), UniversalExecError> {
        let output = command.output().map_err(|e| tool_unavailable("git", e))?;
        if !output.status.success() {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::ToolFailed,
                format!("prepare independent Workspace Git {label}: {}", String::from_utf8_lossy(&output.stderr).trim()),
                Some("workspaceId"),
                false,
            ));
        }
        Ok(())
    };
    let mut init = workspace_git_command();
    init.args(["init", "--quiet", "--bare", "--initial-branch=agent-work"]).arg(git_cli_path(private));
    run("init", init)?;
    let mut fetch = workspace_git_command();
    fetch.arg("--git-dir").arg(git_cli_path(private)).args(["fetch", "--no-tags", "--depth=1"])
        .arg(git_cli_path(source)).arg(format!("{revision}:refs/heads/agent-work"));
    run("shallow exact revision", fetch)?;
    let mut index = workspace_git_command();
    index.arg("--git-dir").arg(git_cli_path(private)).arg("--work-tree").arg(git_cli_path(workspace))
        .args(["read-tree", "HEAD"]);
    run("private index", index)?;
    Ok(())
}

#[cfg(target_os = "linux")]
fn lock_private_git_pack_cache(shared: &Path) -> Result<Option<File>, UniversalExecError> {
    let lock = open_directory_nofollow(shared)
        .map_err(|e| io_error(shared, "open Pack seed cache", e))?;
    let root = lock.metadata().map_err(|e| io_error(shared, "inspect Pack seed cache", e))?;
    // Packs are readable by each admitted Agent through its private link;
    // the seed itself must never widen that source's read authority.
    if root.uid() != 0 || root.mode() & 0o077 != 0 {
        return Ok(None);
    }
    lock.lock().map_err(|e| io_error(shared, "lock Pack seed cache", e))?;
    Ok(Some(lock))
}

#[cfg(target_os = "linux")]
const PRIVATE_GIT_PACK_SEED: &str = "private-git-pack-seed-v1";
#[cfg(target_os = "linux")]
const PRIVATE_GIT_PACK_STAGING: &str = ".private-git-pack-link-v1";


#[cfg(target_os = "linux")]
const PRIVATE_GIT_PACK_PAIR: &str = "private-git-pack-seed-v1.pair";
#[cfg(target_os = "linux")]
const PRIVATE_GIT_PACK_INIT: &str = ".private-git-pack-init-v1";

// Only the existing root-private cache lock authorizes this disposable stage.
// It never contains an admitted Workspace or consumer-owned output.
#[cfg(target_os = "linux")]
fn discard_private_git_prefill_stage(shared: &Path) -> Result<bool, UniversalExecError> {
    let stage = shared.join(PRIVATE_GIT_PACK_INIT);
    match fs::symlink_metadata(&stage) {
        Ok(meta) if meta.is_dir() && meta.uid() == 0 && meta.mode() & 0o022 == 0 => {
            fs::remove_dir_all(&stage).map_err(|e| io_error(&stage, "discard interrupted prefill", e))?;
        }
        Ok(_) => return Ok(false),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(e) => return Err(io_error(&stage, "inspect interrupted prefill", e)),
    }
    Ok(true)
}

// Recover only the atomic writer's own abandoned, unpublished file names.
#[cfg(target_os = "linux")]
fn retire_private_git_pair_stages(shared: &Path) -> Result<(), UniversalExecError> {
    let prefix = format!(".{PRIVATE_GIT_PACK_PAIR}.tmp-");
    for entry in fs::read_dir(shared).map_err(|e| io_error(shared, "inspect pair stages", e))? {
        let entry = entry.map_err(|e| io_error(shared, "inspect pair stage", e))?;
        if !entry.file_name().to_string_lossy().starts_with(&prefix) { continue; }
        let path = entry.path();
        let meta = fs::symlink_metadata(&path).map_err(|e| io_error(&path, "inspect pair stage", e))?;
        if meta.is_file() && meta.uid() == 0 && meta.nlink() == 1 && meta.mode() & 0o022 == 0 {
            fs::remove_file(&path).map_err(|e| io_error(&path, "retire interrupted pair stage", e))?;
        }
    }
    Ok(())
}

// A bounded derived receipt, not an authorization source. The two SHA256
// lines bind the exact native Pack and IDX bytes that Git verified at birth.
// The native IDX payload is copied privately; mutable consumer indexes
// never become a qualification source.
#[cfg(target_os = "linux")]
fn read_qualified_private_git_pair(shared: &Path, seed: &Path) -> Result<Option<Vec<u8>>, UniversalExecError> {
    let pair = shared.join(PRIVATE_GIT_PACK_PAIR);
    let meta = match fs::symlink_metadata(&pair) {
        Ok(meta) if meta.is_file() && meta.uid() == 0 && meta.nlink() == 1
            && meta.mode() & 0o022 == 0 && meta.len() <= 64 * 1024 * 1024 => meta,
        Ok(_) => return Ok(None),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(io_error(&pair, "inspect qualified pair", e)),
    };
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    let directory = open_directory_nofollow(shared).map_err(|e| io_error(shared, "open pair cache", e))?;
    let mut file = open_regular_file_beneath(&directory, Path::new(PRIVATE_GIT_PACK_PAIR), true)
        .map_err(|e| io_error(&pair, "open qualified pair", e))?;
    let held = file.metadata().map_err(|e| io_error(&pair, "inspect qualified pair descriptor", e))?;
    if (held.dev(), held.ino(), held.len(), held.uid(), held.mode(), held.nlink())
        != (meta.dev(), meta.ino(), meta.len(), meta.uid(), meta.mode(), meta.nlink()) { return Ok(None); }
    file.read_to_end(&mut bytes).map_err(|e| io_error(&pair, "read qualified pair", e))?;
    let mut parts = bytes.splitn(3, |b| *b == b'\n');
    let (Some(pack_sha), Some(idx_sha), Some(idx)) = (parts.next(), parts.next(), parts.next()) else {
        return Ok(None);
    };
    // This optional fast path supports native SHA-1 v2 indexes only.
    if idx.len() < 48 || !idx.starts_with(&[0xff, b't', b'O', b'c', 0, 0, 0, 2])
        || idx_sha != sha256_bytes(idx).as_bytes()
        || pack_sha != sha256_file(seed)?.as_bytes() { return Ok(None); }
    use std::io::{Seek, SeekFrom};
    let mut pack = File::open(seed).map_err(|e| io_error(seed, "open qualified Pack", e))?;
    let mut trailer = [0u8; 20];
    pack.seek(SeekFrom::End(-20)).and_then(|_| pack.read_exact(&mut trailer))
        .map_err(|e| io_error(seed, "read native Pack checksum", e))?;
    if trailer.as_slice() != &idx[idx.len()-40..idx.len()-20] { return Ok(None); }
    Ok(Some(idx.to_vec()))
}

#[cfg(target_os = "linux")]
fn publish_private_git_pair(shared: &Path, seed: &Path, pack: &Path) -> Result<(), UniversalExecError> {
    let idx = pack.with_extension("idx");
    let meta = fs::symlink_metadata(&idx).map_err(|e| io_error(&idx, "inspect fresh native index", e))?;
    if !meta.is_file() || meta.uid() != 0 || meta.nlink() != 1
        || meta.mode() & 0o022 != 0 || meta.len() > 64 * 1024 * 1024 { return Ok(()); }
    let output = workspace_git_command().arg("verify-pack").arg(git_cli_path(&idx))
        .output().map_err(|e| tool_unavailable("git verify-pack", e))?;
    if !output.status.success() { return Err(tool_failed("git verify-pack", &output.stderr)); }
    let native = fs::read(&idx).map_err(|e| io_error(&idx, "read fresh native index", e))?;
    // The caller holds the cache lock and both names refer to the same
    // immutable Pack. Sync bytes before atomically publishing the witness.
    File::open(seed).and_then(|f| f.sync_all()).map_err(|e| io_error(seed, "sync qualified Pack", e))?;
    let mut pair = format!("{}\n{}\n", sha256_file(seed)?, sha256_bytes(&native)).into_bytes();
    pair.extend_from_slice(&native);
    write_bytes_atomic(&shared.join(PRIVATE_GIT_PACK_PAIR), &pair)
}

/// Existing cache retirement owns the seed's name, never a consumer inode.
/// The filesystem's native link count is sufficient; no separate ref ledger.
#[cfg(target_os = "linux")]
fn retire_unreferenced_private_git_pack(config: &UniversalExecutorConfig) -> Result<(), UniversalExecError> {
    let shared = config.shared_caches_root();
    let Some(_lock) = lock_private_git_pack_cache(&shared)? else {
        return Ok(());
    };
    discard_private_git_prefill_stage(&shared)?;
    retire_private_git_pair_stages(&shared)?;
    for name in [PRIVATE_GIT_PACK_STAGING, PRIVATE_GIT_PACK_SEED] {
        let path = shared.join(name);
        match fs::symlink_metadata(&path) {
            Ok(meta) if immutable_root_pack(&meta)
                && (name == PRIVATE_GIT_PACK_STAGING || meta.nlink() == 1) => {
                fs::remove_file(&path).map_err(|e| io_error(&path, "retire Pack cache link", e))?;
            }
            Ok(_) => {}
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => return Err(io_error(&path, "inspect Pack cache link", e)),
        }
    }
    if !shared.join(PRIVATE_GIT_PACK_SEED).exists() {
        let pair = shared.join(PRIVATE_GIT_PACK_PAIR);
        match fs::symlink_metadata(&pair) {
            Ok(meta) if meta.is_file() && meta.uid() == 0 && meta.nlink() == 1 && meta.mode() & 0o022 == 0 => {
                fs::remove_file(&pair).map_err(|e| io_error(&pair, "retire qualified pair", e))?;
            }
            Ok(_) => {}
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => return Err(io_error(&pair, "inspect retired pair", e)),
        }
    }
    Ok(())
}

/// A bounded, optional native inode cache. The exact shallow fetch remains
/// the object-scope authority: only a byte-identical freshly fetched Pack is
/// eligible. A single seed link has no consumer-reference registry or GC
/// dependency; replacing the seed cannot invalidate any private Git object.
#[cfg(target_os = "linux")]
fn reuse_private_git_pack(
    config: &UniversalExecutorConfig,
    private: &Path,
) -> Result<(), UniversalExecError> {
    let shared = config.shared_caches_root();
    let Some(_lock) = lock_private_git_pack_cache(&shared)? else {
        return Ok(());
    };
    retire_private_git_pair_stages(&shared)?;
    let pack_dir = private.join("objects/pack");
    let mut packs = fs::read_dir(&pack_dir).map_err(|e| io_error(&pack_dir, "read private Packs", e))?
        .filter_map(|entry| match entry {
            Ok(entry) if entry.path().extension().is_some_and(|ext| ext == "pack") => Some(Ok(entry.path())),
            Ok(_) => None,
            Err(e) => Some(Err(e)),
        });
    let Some(pack) = packs.next().transpose().map_err(|e| io_error(&pack_dir, "read Pack entry", e))? else {
        return Ok(());
    };
    // Do not introduce a new multi-pack representation or a variable-size pool.
    if packs.next().is_some() {
        return Ok(());
    }
    let mut fresh = fs::symlink_metadata(&pack).map_err(|e| io_error(&pack, "inspect fresh Pack", e))?;
    // Production systemd UMask=0077 masks Git's read-only 0444 Pack to
    // 0400. Qualify only the fresh, exclusive root-owned inode inside the
    // protected private cache, before any consumer or seed can reference it.
    if fresh.is_file() && fresh.uid() == 0 && fresh.nlink() == 1
        && fresh.mode() & 0o7777 == 0o400
    {
        let dir = open_directory_nofollow(&pack_dir)
            .map_err(|e| io_error(&pack_dir, "open fresh Pack directory", e))?;
        let file = open_regular_file_beneath(&dir, Path::new(pack.file_name().unwrap()), true)
            .map_err(|e| io_error(&pack, "open fresh Pack", e))?;
        let held = file.metadata().map_err(|e| io_error(&pack, "inspect held Pack", e))?;
        if (held.dev(), held.ino(), held.uid(), held.nlink(), held.mode())
            != (fresh.dev(), fresh.ino(), fresh.uid(), fresh.nlink(), fresh.mode())
        {
            return Ok(());
        }
        file.set_permissions(fs::Permissions::from_mode(0o444))
            .map_err(|e| io_error(&pack, "qualify immutable Pack mode", e))?;
        fresh = file.metadata().map_err(|e| io_error(&pack, "inspect qualified Pack", e))?;
    }
    if !immutable_root_pack(&fresh) {
        return Ok(());
    }
    let seed = shared.join(PRIVATE_GIT_PACK_SEED);
    let staging = shared.join(PRIVATE_GIT_PACK_STAGING);
    let seed_meta = match fs::symlink_metadata(&seed) {
        Ok(meta) if immutable_root_pack(&meta) => Some(meta),
        Ok(_) => return Ok(()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(e) => return Err(io_error(&seed, "inspect Pack seed", e)),
    };
    match fs::symlink_metadata(&staging) {
        Ok(meta) if immutable_root_pack(&meta) => {
            fs::remove_file(&staging).map_err(|e| io_error(&staging, "retire interrupted Pack link", e))?;
        }
        Ok(_) => return Ok(()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(e) => return Err(io_error(&staging, "inspect staged Pack link", e)),
    }
    if seed_meta.as_ref().is_some_and(|m| m.dev() == fresh.dev() && m.ino() == fresh.ino()) {
        return Ok(());
    }
    let identical = seed_meta.as_ref().is_some_and(|m| m.len() == fresh.len())
        && sha256_file(&seed)? == sha256_file(&pack)?;
    let (from, to) = if identical { (&seed, &pack) } else { (&pack, &seed) };
    fs::hard_link(from, &staging).map_err(|e| io_error(&staging, "link immutable Pack", e))?;
    if let Err(e) = fs::rename(&staging, to) {
        // No partial replacement of an admitted private object is possible.
        let _ = fs::remove_file(&staging);
        return Err(io_error(to, "publish immutable Pack link", e));
    }
    // No pair is required for ordinary cold storage sharing. A failed
    // publication leaves the native cold path intact.
    publish_private_git_pair(&shared, &seed, &pack)?;
    Ok(())
}

/// Optional bounded prefill of a fresh native Git carrier. The previous
/// qualified root-private seed is not an authority for source admission:
/// prove exact object scope before exposing any object to the payload, and
/// keep native fetch as the ref/shallow/FETCH_HEAD authority.
#[cfg(target_os = "linux")]
fn try_initialize_private_git_from_seed(
    config: &UniversalExecutorConfig,
    private: &Path,
    source: &Path,
    revision: &str,
    workspace: &Path,
) -> Result<bool, UniversalExecError> {
    if revision.len() != 40 {
        return Ok(false); // unchanged native fallback for other formats
    }
    let shared = config.shared_caches_root();
    let Some(_lock) = lock_private_git_pack_cache(&shared)? else {
        return Ok(false);
    };
    let seed = shared.join(PRIVATE_GIT_PACK_SEED);
    match fs::symlink_metadata(&seed) {
        Ok(meta) if immutable_root_pack(&meta) => {}
        _ => return Ok(false),
    }
    // Only apply to a known non-root revision. Native fetch from a root
    // commit need not create a shallow file at all.
    let parents = git_output(source, ["rev-list", "--parents", "-n", "1", revision])?;
    if parents.split_whitespace().count() < 2 {
        return Ok(false);
    }
    retire_private_git_pair_stages(&shared)?;
    let Some(native_idx) = read_qualified_private_git_pair(&shared, &seed)? else {
        return Ok(false);
    };
    if !discard_private_git_prefill_stage(&shared)? { return Ok(false); }
    let stage = shared.join(PRIVATE_GIT_PACK_INIT);
    match fs::create_dir(&stage) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => return Ok(false),
        Err(e) => return Err(io_error(&stage, "create Pack initialization scratch", e)),
    }
    let attempt = || -> Result<bool, UniversalExecError> {
        let run = |label: &str, mut cmd: Command| -> Result<Vec<u8>, UniversalExecError> {
            let out = cmd.output().map_err(|e| tool_unavailable("git", e))?;
            if !out.status.success() {
                return Err(tool_failed(label, &out.stderr));
            }
            Ok(out.stdout)
        };
        let mut init = workspace_git_command();
        init.args(["init", "--quiet", "--bare", "--initial-branch=agent-work"]).arg(git_cli_path(&stage));
        run("initialize prefilled private Git", init)?;
        let pack_dir = stage.join("objects/pack");
        let oid = hex::encode(&native_idx[native_idx.len()-40..native_idx.len()-20]);
        let pack = pack_dir.join(format!("pack-{oid}.pack"));
        let idx = pack_dir.join(format!("pack-{oid}.idx"));
        fs::hard_link(&seed, &pack).map_err(|e| io_error(&pack, "link qualified Pack", e))?;
        fs::write(&idx, &native_idx).map_err(|e| io_error(&idx, "copy independent native index", e))?;
        // The authoritative source, not a cached index, defines the exact
        // shallow object scope. Never admit a superset or a subset.
        let expected = run("enumerate exact source scope", {
            let mut command = workspace_git_command();
            command.arg("--no-replace-objects").env("GIT_NO_LAZY_FETCH", "1")
                .arg("-C").arg(git_cli_path(source))
                .args(["rev-list", "--objects", "--no-object-names", "--max-count=1", revision]);
            command
        })?;
        fs::write(stage.join("shallow"), format!("{revision}
"))
            .map_err(|e| io_error(&stage, "prepare native shallow boundary", e))?;
        let mut update = workspace_git_command();
        update.arg("--git-dir").arg(git_cli_path(&stage)).args(["update-ref", "refs/heads/agent-work", revision]);
        run("bind exact prefilled revision", update)?;
        let reachable = git_output_bytes(&stage, ["rev-list", "--objects", "--no-object-names", revision])?;
        let present = git_output_bytes(&stage, ["cat-file", "--batch-all-objects", "--batch-check=%(objectname)"])?;
        let objects = |raw: &[u8]| -> BTreeSet<Vec<u8>> {
            raw.split(|b| *b == b'\n').filter(|x| !x.is_empty()).map(|x| x.to_vec()).collect()
        };
        let expected = objects(&expected);
        if expected.is_empty() || objects(&reachable) != expected || objects(&present) != expected {
            return Ok(false);
        }
        // Native fetch preserves the existing ref and FETCH_HEAD contract;
        // with the exact object set present it need not transfer a new Pack.
        let mut fetch = workspace_git_command();
        fetch.arg("--git-dir").arg(git_cli_path(&stage)).args(["fetch", "--no-tags", "--depth=1"])
            .arg(git_cli_path(source)).arg(format!("{revision}:refs/heads/agent-work"));
        run("native prefilled fetch", fetch)?;
        let mut index = workspace_git_command();
        index.arg("--git-dir").arg(git_cli_path(&stage)).arg("--work-tree").arg(git_cli_path(workspace)).args(["read-tree", "HEAD"]);
        run("native prefilled index", index)?;
        let present = git_output_bytes(&stage, ["cat-file", "--batch-all-objects", "--batch-check=%(objectname)"])?;
        if objects(&present) != expected || workspace_private_git_has_outputs(&stage, revision)? {
            return Ok(false);
        }
        // No consumer is admitted until the existing OPENING settles.
        if fs::symlink_metadata(private).is_ok() {
            return Ok(false);
        }
        super::rename_path_durable(&stage, private, false, "publish prefilled Git")?;
        Ok(true)
    };
    let result = attempt();
    if !matches!(result, Ok(true)) {
        // Only the scratch created in this invocation is cleaned, under
        // the existing lock. The original seed and source remain intact.
        if stage.exists() {
            fs::remove_dir_all(&stage).map_err(|e| io_error(&stage, "discard prefilled Git scratch", e))?;
        }
    }
    result
}

/// Each unprivileged Workspace uses its own exact-SourceRevision shallow Git
/// objects/index/refs; the original root-owned linked Worktree stays the
/// physical Runtime source-digest/CAS owner. No alternates or new service.
/// This runs under the existing durable Workspace OPENING identity, before
/// any ordinary Agent can write the Workspace or its separate cache.
#[cfg(any(unix, windows))]
fn create_workspace_private_git_snapshot(
    config: &UniversalExecutorConfig,
    workspace_id: &str,
    source: &Path,
    revision: &str,
    workspace: &Path,
) -> Result<(), UniversalExecError> {
    #[cfg(unix)]
    let (uid, gid) = {
        let (Some(uid), Some(gid)) = (config.workspace_uid, config.workspace_gid) else {
            return Ok(());
        };
        if uid == 0 || gid == 0 {
            return Err(unfinished_open_error("private Git requires a nonroot Workspace identity"));
        }
        (uid, gid)
    };
    // Legacy Windows retains the old linked Worktree behavior. Only the
    // explicit PG presentation root selects this service-owned Git carrier.
    #[cfg(windows)]
    if config.workspace_root.is_none() {
        return Ok(());
    }
    let private = config.workspace_private_git_path(workspace_id);
    let cache = private.parent().ok_or_else(|| unfinished_open_error("private Git parent missing"))?;
    match fs::symlink_metadata(cache) {
        Ok(meta) if meta.is_dir() && !private_git_reparse(&meta) => {}
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            fs::create_dir(cache).map_err(|e| io_error(cache, "create Workspace Git cache", e))?;
        }
        _ => return Err(unfinished_open_error("Workspace Git cache is not a real directory")),
    }
    match fs::symlink_metadata(&private) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            #[cfg(target_os = "linux")]
            let prefilled = match try_initialize_private_git_from_seed(config, &private, source, revision, workspace) {
                Ok(value) => value,
                Err(error) => {
                    if fs::symlink_metadata(&private).is_ok() { return Err(error); }
                    tracing::warn!(?error, "native Pack prefill unavailable");
                    false
                }
            };
            #[cfg(not(target_os = "linux"))]
            let prefilled = false;
            if !prefilled {
                initialize_private_git_snapshot(&private, source, revision, workspace)?;
            }
            if workspace_private_git_has_outputs(&private, revision)? {
                return Err(unfinished_open_error("fresh private Git differs from exact source revision"));
            }
            #[cfg(target_os = "linux")]
            if let Err(error) = reuse_private_git_pack(config, &private) {
                // Sharing is an optimization, never a new opening authority.
                tracing::warn!(?error, "private Git Pack reuse unavailable");
            }
        }
        Ok(meta) if meta.is_dir() && !private_git_reparse(&meta) => {
            // Only a partially completed OPENING can retry. Never fetch
            // after an Agent obtained a normal active Workspace record.
            if workspace_private_git_has_outputs(&private, revision)? {
                return Err(unfinished_open_error("interrupted private Git has unknown output"));
            }
        }
        _ => return Err(unfinished_open_error("private Git is not a real directory")),
    }
    // Only this new cache tree, not the shared source repository, is writable
    // by the ordinary Agent. Existing native ownership traversal is reused.
    #[cfg(unix)]
    transfer_workspace_ownership(&private, uid, gid, true)?;
    Ok(())
}

#[cfg(not(any(unix, windows)))]
fn create_workspace_private_git_snapshot(
    _config: &UniversalExecutorConfig, _workspace_id: &str, _source: &Path,
    _revision: &str, _workspace: &Path,
) -> Result<(), UniversalExecError> {
    Ok(())
}

pub(crate) fn create_git_workspace_record(
    config: &UniversalExecutorConfig,
    request: &GitWorkspaceCreateRequest,
) -> Result<WorkspaceRecord, UniversalExecError> {
    let record = prepare_git_workspace_record(config, request, None)?;
    publish_prepared_git_workspace(config, &record, None)?;
    Ok(record)
}

/// Materialize the original durable OPENING intent without exposing an OPEN
/// Workspace. A combined birth binds that intent to its original Claim key.
pub(crate) fn prepare_git_workspace_record(
    config: &UniversalExecutorConfig,
    request: &GitWorkspaceCreateRequest,
    claim_birth_digest: Option<&str>,
) -> Result<WorkspaceRecord, UniversalExecError> {
    if claim_birth_digest.is_some_and(|d| parse_sha256_digest(d).is_none()) {
        return Err(unfinished_open_error("invalid Claim birth identity"));
    }
    config.ensure_store()?;
    request.validate_shape()?;
    let target = config.workspace_path(&request.workspace_id);
    let record_path = config.workspace_record_path(&request.workspace_id);
    let source_repo = canonical_directory(Path::new(&request.source_repo), "sourceRepo")?;
    let resuming_opening = record_path.exists();
    let opening = if resuming_opening {
        let content = read_workspace_record_bytes(&record_path)?;
        let value: serde_json::Value = serde_json::from_slice(&content)
            .map_err(|_| unfinished_open_error("existing identity is unreadable"))?;
        if value.get("state").and_then(serde_json::Value::as_str) != Some("opening") {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::WorkspaceExists,
                "workspace already exists",
                Some("workspaceId"),
                false,
            ));
        }
        let existing: OpeningWorkspaceRecord = serde_json::from_value(value)
            .map_err(|_| unfinished_open_error("opening intent is malformed"))?;
        if existing.schema_version != UNIVERSAL_EXEC_SCHEMA_VERSION
            || existing.source_repo != source_repo.to_string_lossy()
            || existing.requested_revision != request.source_revision
            || existing.claim_birth_digest.as_deref() != claim_birth_digest
        {
            return Err(unfinished_open_error("request does not match the durable opening intent"));
        }
        existing
    } else {
        if target.exists() {
            return Err(unfinished_open_error("directory exists without a durable opening intent"));
        }
        // Resolve the symbolic ref exactly ONCE, at the original intent.
        // Retrying HEAD after source branches move must recover the recorded
        // physical revision, never rebind an accepted effect to a new source.
        let revision = resolve_git_commit(&source_repo, &request.source_revision)?;
        if revision.len() != 40 && revision.len() != 64 {
            return Err(UniversalExecError::new(
                UniversalExecErrorCode::RevisionNotFound,
                "source revision did not resolve to a commit",
                Some("sourceRevision"),
                false,
            ));
        }
        let opening = OpeningWorkspaceRecord {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            state: "opening".to_string(),
            source_repo: source_repo.to_string_lossy().into_owned(),
            source_revision: revision,
            requested_revision: request.source_revision.clone(),
            created_unix_ms: now_unix_ms()?,
            claim_birth_digest: claim_birth_digest.map(str::to_owned),
        };
        write_json_atomic(&record_path, &opening)?;
        opening
    };
    let revision = opening.source_revision.clone();
    let canonical_target = if target.exists() {
        if !resuming_opening {
            return Err(unfinished_open_error("unrecorded physical worktree appeared during opening"));
        }
        verified_interrupted_open(&source_repo, &target, &revision)?
    } else {
        // A missing physical directory is safe to create only when Git also
        // has no still-registered, possibly interrupted worktree at that path.
        if resuming_opening {
            let inventory = git_output_bytes(&source_repo, ["worktree", "list", "--porcelain", "-z"])?;
            let physical_target = managed_physical_target(&target)?;
            if inventory.split(|b| *b == 0).any(|line| {
                line.strip_prefix(b"worktree ").is_some_and(|raw| git_registered_path_matches(raw, &physical_target))
            }) {
                return Err(unfinished_open_error("Git still registers an absent worktree"));
            }
        }
        let output = workspace_git_command()
            .arg("-C")
            .arg(git_cli_path(&source_repo))
            .args(["worktree", "add", "--detach"])
            .arg(git_cli_path(&target))
            .arg(&revision)
            .output()
            .map_err(|error| tool_unavailable("git worktree add", error))?;
        if !output.status.success() {
            return Err(tool_failed("git worktree add", &output.stderr));
        }
        // Git itself completed a fresh native add. Keep the normal hot path
        // to the established HEAD check; expensive porcelain/status checks
        // are reserved for a resumed UNKNOWN physical effect.
        let created = canonical_directory(&target, "workspacePath")?;
        if created != managed_physical_target(&target)? {
            return Err(unfinished_open_error("new worktree escaped managed workspace root"));
        }
        if git_output(&created, ["rev-parse", "HEAD"])?.trim() != revision {
            return Err(unfinished_open_error("created worktree HEAD differs from intent"));
        }
        created
    };
    if let (Some(uid), Some(gid)) = (config.workspace_uid, config.workspace_gid) {
        transfer_workspace_ownership(&canonical_target, uid, gid, false)?;
    }
    create_workspace_private_git_snapshot(
        config, &request.workspace_id, &source_repo, &revision, &canonical_target,
    )?;
    let record = WorkspaceRecord {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: request.workspace_id.clone(),
        source_repo: opening.source_repo,
        source_revision: opening.source_revision,
        workspace_path: canonical_target.to_string_lossy().into_owned(),
        created_unix_ms: opening.created_unix_ms,
    };
    Ok(record)
}

/// The existing identity file is the publication boundary. A different
/// caller cannot convert a Claim-bound interrupted birth into an ordinary
/// OPEN. The PG owner calls this only after the exact Claim is durable.
pub(crate) fn publish_prepared_git_workspace(
    config: &UniversalExecutorConfig,
    record: &WorkspaceRecord,
    claim_birth_digest: Option<&str>,
) -> Result<(), UniversalExecError> {
    let record_path = config.workspace_record_path(&record.workspace_id);
    let bytes = read_workspace_record_bytes(&record_path)?;
    let opening = validated_opening_record(&bytes)
        .ok_or_else(|| unfinished_open_error("publication requires original OPENING intent"))?;
    if opening.source_repo != record.source_repo
        || opening.source_revision != record.source_revision
        || opening.created_unix_ms != record.created_unix_ms
        || opening.claim_birth_digest.as_deref() != claim_birth_digest
    {
        return Err(unfinished_open_error("publication identity differs from original OPENING"));
    }
    write_json_atomic(&record_path, record)?;
    Ok(())
}

pub(crate) fn load_workspace_record(
    config: &UniversalExecutorConfig,
    workspace_id: &str,
) -> Result<WorkspaceRecord, UniversalExecError> {
    let mut record = load_workspace_record_metadata(config, workspace_id)?;
    let expected = canonical_directory(&config.workspace_path(workspace_id), "workspacePath")?;
    record.workspace_path = expected.to_string_lossy().into_owned();
    Ok(record)
}

fn load_workspace_record_metadata(
    config: &UniversalExecutorConfig,
    workspace_id: &str,
) -> Result<WorkspaceRecord, UniversalExecError> {
    super::validate_id(workspace_id, "workspaceId")?;
    let path = config.workspace_record_path(workspace_id);
    // Keep the healthy list/get path to one record read: consult the physical
    // Workspace directory only after a missing identity record, not on every
    // item in a potentially large Workspace inventory.
    let bytes = read_workspace_record_bytes(&path).map_err(|error| {
        if error.code == UniversalExecErrorCode::WorkspaceNotFound
            && !path.exists()
            && config.workspace_path(workspace_id).exists()
        {
            return UniversalExecError::new(
                UniversalExecErrorCode::MetadataCorrupt,
                "workspace directory exists without an identity record",
                Some("workspaceId"),
                false,
            );
        }
        error
    })?;
    if let Some(closed) = decode_closed_workspace_record(&bytes)? {
        validate_closed_identity(&closed, workspace_id)?;
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::WorkspaceNotFound,
            "workspace is closed",
            Some("workspaceId"),
            false,
        ));
    }
    let record = decode_open_workspace_record(&bytes, workspace_id)?;
    bind_workspace_record_path(config, workspace_id, record)
}

fn bind_workspace_record_path(
    config: &UniversalExecutorConfig,
    workspace_id: &str,
    mut record: WorkspaceRecord,
) -> Result<WorkspaceRecord, UniversalExecError> {
    let legacy_path = record.workspace_path.clone();
    if !legacy_path.is_empty()
        && !workspace_record_path_matches_identity(config, workspace_id, &legacy_path)
    {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            "workspace record path does not match its identity",
            Some("workspacePath"),
            false,
        ));
    }
    let expected = config.workspace_path(workspace_id);
    let derived = if expected.exists() {
        canonical_directory(&expected, "workspacePath")?
    } else {
        expected
    };
    record.workspace_path = derived.to_string_lossy().into_owned();
    Ok(record)
}

fn workspace_record_path_matches_identity(
    config: &UniversalExecutorConfig,
    workspace_id: &str,
    recorded_path: &str,
) -> bool {
    let expected = config.workspace_path(workspace_id);
    let recorded = Path::new(recorded_path);
    if recorded == expected {
        return true;
    }
    if let (Ok(expected), Ok(recorded)) = (
        canonical_directory(&expected, "workspacePath"),
        canonical_directory(recorded, "workspacePath"),
    ) {
        return expected == recorded;
    }
    if expected.exists() || recorded.exists() {
        return false;
    }
    if recorded.file_name() != expected.file_name() {
        return false;
    }
    let (Some(expected_parent), Some(recorded_parent)) = (expected.parent(), recorded.parent())
    else {
        return false;
    };
    match (
        canonical_directory(expected_parent, "workspaceRoot"),
        canonical_directory(recorded_parent, "workspaceRoot"),
    ) {
        (Ok(expected_parent), Ok(recorded_parent)) => expected_parent == recorded_parent,
        _ => false,
    }
}

fn read_workspace_record_bytes(path: &Path) -> Result<Vec<u8>, UniversalExecError> {
    fs::read(path).map_err(|error| {
        UniversalExecError::new(
            UniversalExecErrorCode::WorkspaceNotFound,
            format!("cannot read workspace record: {error}"),
            Some("workspaceId"),
            false,
        )
    })
}

fn decode_closed_workspace_record(
    bytes: &[u8],
) -> Result<Option<ClosedWorkspaceRecord>, UniversalExecError> {
    let value: serde_json::Value = serde_json::from_slice(bytes).map_err(|error| {
        UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            format!("invalid workspace record: {error}"),
            Some("workspaceId"),
            false,
        )
    })?;
    if value.get("state").and_then(serde_json::Value::as_str) != Some("closed") {
        return Ok(None);
    }
    serde_json::from_value(value).map(Some).map_err(|error| {
        UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            format!("invalid closed workspace record: {error}"),
            Some("workspaceId"),
            false,
        )
    })
}

fn decode_open_workspace_record(
    bytes: &[u8],
    workspace_id: &str,
) -> Result<WorkspaceRecord, UniversalExecError> {
    let mut record: WorkspaceRecord = serde_json::from_slice(bytes).map_err(|error| {
        if validated_opening_record(bytes).is_some() {
            return UniversalExecError::new(
                UniversalExecErrorCode::WorkspaceStateMismatch,
                "Workspace opening is pending native Git reconciliation; retry exact original workspace.open with the same workspaceId",
                Some("workspaceId"),
                true,
            );
        }
        // A crash during native Git removal must not expose the worktree to
        // a new Job/Run while the durable close intent awaits reconciliation.
        if serde_json::from_slice::<serde_json::Value>(bytes)
            .ok()
            .and_then(|value| value.get("state").and_then(|state| state.as_str()).map(str::to_owned))
            .as_deref() == Some("closing")
        {
            return UniversalExecError::new(
                UniversalExecErrorCode::WorkspaceStateMismatch,
                "Workspace close is pending native Git reconciliation",
                Some("workspaceId"),
                true,
            );
        }
        UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            format!("invalid workspace record: {error}"),
            Some("workspaceId"),
            false,
        )
    })?;
    validate_open_identity(&record, workspace_id)?;
    record.workspace_id = workspace_id.to_string();
    Ok(record)
}

fn validate_open_identity(
    record: &WorkspaceRecord,
    workspace_id: &str,
) -> Result<(), UniversalExecError> {
    if record.schema_version != UNIVERSAL_EXEC_SCHEMA_VERSION
        || (!record.workspace_id.is_empty() && record.workspace_id != workspace_id)
    {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            "workspace record identity mismatch",
            Some("workspaceId"),
            false,
        ));
    }
    Ok(())
}

fn validate_closed_identity(
    record: &ClosedWorkspaceRecord,
    workspace_id: &str,
) -> Result<(), UniversalExecError> {
    if record.schema_version != UNIVERSAL_EXEC_SCHEMA_VERSION
        || record.state != "closed"
        || (!record.legacy_workspace_id.is_empty()
            && record.legacy_workspace_id != workspace_id)
    {
        return Err(UniversalExecError::new(
            UniversalExecErrorCode::MetadataCorrupt,
            "closed workspace record identity mismatch",
            Some("workspaceId"),
            false,
        ));
    }
    Ok(())
}

#[derive(Debug)]
pub(crate) struct WorkspaceRecordInventoryIssue {
    pub workspace_id: String,
    pub error: UniversalExecError,
}

#[derive(Debug)]
pub(crate) struct WorkspaceRecordInventory {
    pub records: Vec<WorkspaceRecord>,
    pub issues: Vec<WorkspaceRecordInventoryIssue>,
}

// Private Git carriers are part of an existing Workspace, not additional
// Workspaces. Do not hide orphaned, malformed, or redirected siblings.
fn is_owned_private_git_sibling(
    config: &UniversalExecutorConfig,
    entry: &fs::DirEntry,
    name: &str,
) -> bool {
    let Some(owner) = name.strip_prefix('.').and_then(|v| v.strip_suffix(".agent-git")) else {
        return false;
    };
    if super::validate_id(owner, "workspaceId").is_err()
        || config.workspace_private_git_path(owner) != entry.path()
    {
        return false;
    }
    let real_directory = |path: &Path| {
        fs::symlink_metadata(path).is_ok_and(|meta| meta.is_dir() && !private_git_reparse(&meta))
    };
    if !real_directory(&entry.path()) || !real_directory(&config.workspace_path(owner)) {
        return false;
    }
    if !fs::symlink_metadata(config.workspace_record_path(owner))
        .is_ok_and(|meta| meta.is_file() && !private_git_reparse(&meta))
    {
        return false;
    }
    load_workspace_record_metadata(config, owner).is_ok_and(|record| {
        workspace_record_path_matches_identity(config, owner, &record.workspace_path)
    })
}

pub(crate) fn list_open_workspace_record_inventory(
    config: &UniversalExecutorConfig,
) -> Result<WorkspaceRecordInventory, UniversalExecError> {
    let workspaces_root = config.workspaces_root();
    let mut records = Vec::new();
    let mut issues = Vec::new();
    for entry in
        fs::read_dir(&workspaces_root).map_err(|error| io_error(&workspaces_root, "list", error))?
    {
        let entry =
            entry.map_err(|error| io_error(&workspaces_root, "read directory entry", error))?;
        let workspace_id = entry.file_name().to_string_lossy().into_owned();
        if is_owned_private_git_sibling(config, &entry, &workspace_id) {
            continue;
        }
        if let Err(error) = super::validate_id(&workspace_id, "workspaceId") {
            issues.push(WorkspaceRecordInventoryIssue {
                workspace_id,
                error,
            });
            continue;
        }
        let file_type = entry
            .file_type()
            .map_err(|error| io_error(&entry.path(), "inspect", error))?;
        if !file_type.is_dir() || file_type.is_symlink() {
            issues.push(WorkspaceRecordInventoryIssue {
                workspace_id,
                error: UniversalExecError::new(
                    UniversalExecErrorCode::MetadataCorrupt,
                    "workspace target must be a non-symlink directory",
                    Some("workspaceId"),
                    false,
                ),
            });
            continue;
        }
        let record = match load_workspace_record_metadata(config, &workspace_id) {
            Ok(record) => record,
            Err(error) => {
                issues.push(WorkspaceRecordInventoryIssue {
                    workspace_id,
                    error,
                });
                continue;
            }
        };
        if !workspace_record_path_matches_identity(config, &workspace_id, &record.workspace_path) {
            issues.push(WorkspaceRecordInventoryIssue {
                workspace_id,
                error: UniversalExecError::new(
                    UniversalExecErrorCode::MetadataCorrupt,
                    "workspace record path does not match its identity",
                    Some("workspaceId"),
                    false,
                ),
            });
            continue;
        }
        records.push(record);
    }
    // A crash after native Git removal may leave only the durable CLOSING
    // record. Scanning workspaces_root alone would make this incomplete close
    // invisible to workspace.list and to its natural lifecycle consumer.
    // This is an observation, NOT permission to replay close or release a Run.
    let records_root = config.workspace_records_root();
    for entry in
        fs::read_dir(&records_root).map_err(|error| io_error(&records_root, "list", error))?
    {
        let entry =
            entry.map_err(|error| io_error(&records_root, "read directory entry", error))?;
        let path = entry.path();
        if path.extension().and_then(|value| value.to_str()) != Some("json") {
            continue;
        }
        let Some(workspace_id) = path.file_stem().and_then(|value| value.to_str()) else {
            continue;
        };
        if let Err(error) = super::validate_id(workspace_id, "workspaceId") {
            issues.push(WorkspaceRecordInventoryIssue {
                workspace_id: workspace_id.to_string(),
                error,
            });
            continue;
        }
        // The physical first pass already reported this identity, including
        // corrupt/closing records. A record-only entry is a separate exception.
        if config.workspace_path(workspace_id).exists() {
            continue;
        }
        let error = match entry.file_type() {
            Ok(file_type) if file_type.is_file() && !file_type.is_symlink() => {
                match read_workspace_record_bytes(&path) {
                    Ok(bytes) => match decode_closed_workspace_record(&bytes) {
                        Ok(Some(closed)) => {
                            // Valid CLOSED tombstones are intentional and must
                            // not be returned as unfinished physical work.
                            validate_closed_identity(&closed, workspace_id).err()
                        }
                        Ok(None) => match decode_closing_workspace_record(&bytes) {
                            Ok(Some(closing)) => {
                                if let Err(error) =
                                    validate_open_identity(&closing.record, workspace_id)
                                {
                                    Some(error)
                                } else if let Err(error) =
                                    bind_workspace_record_path(config, workspace_id, closing.record)
                                {
                                    // Use the SAME legacy/modern source-path binder
                                    // as exact native close reconciliation.
                                    Some(error)
                                } else {
                                    Some(UniversalExecError::new(
                                        UniversalExecErrorCode::WorkspaceStateMismatch,
                                        "record-only CLOSING needs the original close request and native/PG owner reconciliation; do not auto-release or delete",
                                        Some("workspaceId"),
                                        true,
                                    ))
                                }
                            }
                            // Preserve historical OPEN/OPENING inventory semantics;
                            // this repair only makes durable CLOSING visible.
                            // The existing NativeClose protocol remains the sole
                            // authority for recovering other record states.
                            Ok(None) => None,
                            Err(error) => Some(error),
                        },
                        Err(error) => Some(error),
                    },
                    Err(error) => Some(error),
                }
            }
            Ok(_) => Some(UniversalExecError::new(
                UniversalExecErrorCode::MetadataCorrupt,
                "record-only Workspace identity is not a regular non-symlink JSON file",
                Some("workspaceId"),
                false,
            )),
            Err(error) => Some(io_error(&path, "inspect record-only Workspace", error)),
        };
        if let Some(error) = error {
            issues.push(WorkspaceRecordInventoryIssue {
                workspace_id: workspace_id.to_string(),
                error,
            });
        }
    }

    records.sort_by(|left, right| {
        right
            .created_unix_ms
            .cmp(&left.created_unix_ms)
            .then_with(|| left.workspace_id.cmp(&right.workspace_id))
    });
    issues.sort_by(|left, right| left.workspace_id.cmp(&right.workspace_id));
    Ok(WorkspaceRecordInventory { records, issues })
}

// Read-only proof for an interrupted OPENING: retain both the original
// source path (needed for replay) and the actual shared Git authority.
// An absent target still registered by Git, or an unverified physical
// target, remains UNKNOWN and blocks destructive reconciliation.
fn opening_dependency_authorities(
    config: &UniversalExecutorConfig,
    workspace_id: &str,
    opening: &OpeningWorkspaceRecord,
) -> Result<[PathBuf; 2], UniversalExecError> {
    let source = canonical_directory(Path::new(&opening.source_repo), "sourceRepo")?;
    if source != Path::new(&opening.source_repo)
        || resolve_git_commit(&source, &opening.source_revision)? != opening.source_revision
    {
        return Err(unfinished_open_error("opening source authority changed"));
    }
    let common = workspace_git_common_dir_at(&source)?;
    let target = config.workspace_path(workspace_id);
    match fs::symlink_metadata(&target) {
        Ok(_) => {
            verified_interrupted_open(&source, &target, &opening.source_revision)?;
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            let physical_target = managed_physical_target(&target)?;
            let entries = git_output_bytes(&source, ["worktree", "list", "--porcelain", "-z"])?;
            if entries.split(|b| *b == 0).any(|line| {
                line.strip_prefix(b"worktree ").is_some_and(|raw| git_registered_path_matches(raw, &physical_target))
            }) {
                return Err(unfinished_open_error("Git still registers an absent worktree"));
            }
        }
        Err(e) => return Err(io_error(&target, "inspect opening target", e)),
    }
    Ok([source, common])
}

pub(crate) fn workspace_cleanup_dependents(
    config: &UniversalExecutorConfig,
    workspace_id: &str,
) -> Result<Vec<String>, UniversalExecError> {
    super::validate_id(workspace_id, "workspaceId")?;
    config.ensure_store()?;
    let destructive_roots = [
        config.workspace_path(workspace_id),
        config.workspace_cache_path(workspace_id),
        config.workspace_private_git_path(workspace_id),
        config.workspace_build_cache_path(workspace_id),
        config.workspace_tmp_path(workspace_id),
    ]
    .into_iter()
    .filter(|root| root.exists())
    .map(|root| canonical_directory(&root, "workspaceCleanupRoot"))
    .collect::<Result<Vec<_>, _>>()?;
    let records_root = config.workspace_records_root();
    let mut dependents = Vec::new();
    for entry in
        fs::read_dir(&records_root).map_err(|error| io_error(&records_root, "list", error))?
    {
        let entry =
            entry.map_err(|error| io_error(&records_root, "read directory entry", error))?;
        let path = entry.path();
        if path.extension().and_then(|value| value.to_str()) != Some("json") {
            continue;
        }
        let Some(candidate_id) = path.file_stem().and_then(|value| value.to_str()) else {
            continue;
        };
        if candidate_id == workspace_id {
            continue;
        }
        let record = match load_workspace_record_metadata(config, candidate_id) {
            Ok(record) => record,
            Err(error) if error.code == UniversalExecErrorCode::WorkspaceNotFound => continue,
            Err(error) if error.code == UniversalExecErrorCode::WorkspaceStateMismatch => {
                // A peer with a durable CLOSING intent is not an OPEN worktree,
                // but it can still own a dependency of the directory being
                // removed. Inspect its ORIGINAL source identity instead of
                // globally blocking every unrelated Workspace close.
                let bytes = read_workspace_record_bytes(&path)?;
                if let Some(opening) = validated_opening_record(&bytes) {
                    let authorities = opening_dependency_authorities(config, candidate_id, &opening)?;
                    if destructive_roots.iter().any(|root| {
                        authorities.iter().any(|authority| authority.starts_with(root))
                    }) {
                        dependents.push(candidate_id.to_string());
                    }
                    continue;
                }
                let Some(closing) = decode_closing_workspace_record(&bytes)? else {
                    return Err(error);
                };
                validate_open_identity(&closing.record, candidate_id)?;
                let mut original =
                    bind_workspace_record_path(config, candidate_id, closing.record)?;
                original.workspace_id = candidate_id.to_string();
                original
            }
            Err(error) => return Err(error),
        };
        // The original source path is needed by interrupted close recovery,
        // even when a linked worktree shares a Git common-dir outside that path.
        // A direct source edge also avoids an unnecessary Git probe.
        let source = Path::new(&record.source_repo);
        let workspace_path = Path::new(&record.workspace_path);
        if destructive_roots.iter().any(|root| source.starts_with(root)) {
            dependents.push(record.workspace_id);
            continue;
        }
        let authority = workspace_git_common_dir_at(workspace_path)
            .unwrap_or_else(|_| source.to_path_buf());
        if destructive_roots
            .iter()
            .any(|root| authority.starts_with(root))
        {
            dependents.push(record.workspace_id);
        }
    }
    dependents.sort();
    dependents.dedup();
    Ok(dependents)
}

#[cfg(all(test, windows))]
mod windows_pg_private_git_tests {
    use super::*;
    fn git(cwd: &Path, args: &[&str]) -> String {
        let output=workspace_git_command().arg("-C").arg(git_cli_path(&cwd)).args(args).output().unwrap();
        assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
        String::from_utf8(output.stdout).unwrap().trim().to_string()
    }
    #[test]
    fn windows_pg_private_git_snapshot_holds_unreceived_candidate_and_cleans_exact_leaf() {
        let temp=tempfile::tempdir().unwrap();
        let src=temp.path().join("source");
        let presentation=temp.path().join("presentation");
        fs::create_dir(&src).unwrap();
        fs::create_dir(&presentation).unwrap();
        git(&src,&["init","-q"]);
        git(&src,&["config","user.name","Workspace witness"]);
        git(&src,&["config","user.email","workspace@example.invalid"]);
        fs::write(src.join("marker"),"source").unwrap();
        git(&src,&["add","marker"]);
        git(&src,&["commit","-qm","source"]);
        let rev=git(&src,&["rev-parse","HEAD"]);
        let config=UniversalExecutorConfig {
            store_root:temp.path().join("private-store"),
            workspace_root:Some(presentation.clone()),workspace_uid:None,workspace_gid:None,
            runner_path:None,allowed_executable_roots:vec![temp.path().to_path_buf()],
            max_runtime_ms:60000,max_output_bytes:1048576,
        };
        fs::create_dir(&config.store_root).unwrap();
        let id="winpg-private-git";
        let target=config.workspace_path(id);
        let output=workspace_git_command().arg("-C").arg(git_cli_path(&src)).args(["worktree","add","--detach"]).arg(git_cli_path(&target)).arg(&rev).output().unwrap();
        assert!(output.status.success(), "{}",String::from_utf8_lossy(&output.stderr));
        create_workspace_private_git_snapshot(&config,id,&src,&rev,&target).unwrap();
        let private=config.workspace_private_git_path(id);
        assert_eq!(private,presentation.join(".winpg-private-git.agent-git"));
        // Exercise the real inventory projection with this existing Git carrier.
        fs::create_dir_all(config.workspace_records_root()).unwrap();
        let record = WorkspaceRecord {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: id.to_owned(),
            source_repo: src.to_string_lossy().into_owned(),
            source_revision: rev.clone(),
            workspace_path: target.to_string_lossy().into_owned(),
            created_unix_ms: 1,
        };
        write_json_atomic(&config.workspace_record_path(id), &record).unwrap();
        let orphan = presentation.join(".orphan.agent-git");
        fs::create_dir(&orphan).unwrap();
        let malformed = presentation.join(".invalid!.agent-git");
        fs::create_dir(&malformed).unwrap();
        let inventory = list_open_workspace_record_inventory(&config).unwrap();
        assert_eq!(inventory.records.len(), 1);
        assert_eq!(inventory.records[0].workspace_id, id);
        let issues: Vec<_> = inventory.issues.iter().map(|issue| issue.workspace_id.as_str()).collect();
        assert_eq!(issues, vec![".invalid!.agent-git", ".orphan.agent-git"]);
        assert!(orphan.is_dir() && malformed.is_dir() && private.is_dir());
        assert!(!private.join("objects/info/alternates").exists());
        assert!(!workspace_private_git_has_outputs(&private,&rev).unwrap());
        // A private-only empty commit is undelivered even though worktree bytes
        // are clean and the original source is still at the opening revision.
        let output=workspace_git_command().arg("--git-dir").arg(git_cli_path(&private)).arg("--work-tree").arg(git_cli_path(&target))
            .args(["-c","user.name=Workspace witness","-c","user.email=workspace@example.invalid","commit","--allow-empty","-qm","private-only"]).output().unwrap();
        assert!(output.status.success(), "{}",String::from_utf8_lossy(&output.stderr));
        assert!(workspace_private_git_has_outputs(&private,&rev).unwrap());
        assert_eq!(git(&src,&["rev-parse","HEAD"]),rev);
        assert_eq!(git(&target,&["rev-parse","HEAD"]),rev);
        let candidate=workspace_git_command().arg("--git-dir").arg(git_cli_path(&private)).args(["rev-parse","HEAD"]).output().unwrap();
        assert!(candidate.status.success());
        assert_ne!(String::from_utf8(candidate.stdout).unwrap().trim(),rev);
        // Returning to the admitted base permits cleanup; do not mutate shared Git.
        let output=workspace_git_command().arg("--git-dir").arg(git_cli_path(&private)).args(["update-ref","refs/heads/agent-work",&rev]).output().unwrap();
        assert!(output.status.success());
        assert!(!workspace_private_git_has_outputs(&private,&rev).unwrap());
        // Isolated sibling must remain untouched by private leaf cleanup.
        let sibling=presentation.join("foreign");
        fs::create_dir(&sibling).unwrap();
        fs::write(sibling.join("marker"),"foreign").unwrap();
        cleanup_workspace_caches(&config,id).unwrap();
        assert!(!private.exists());
        assert_eq!(fs::read_to_string(sibling.join("marker")).unwrap(),"foreign");
        assert!(target.exists());
        assert_eq!(git(&src,&["rev-parse","HEAD"]),rev);
    }
}
