//! Recognize only Rust compiler incremental state. This is an observation,
//! not a release grant; the caller still owns the PG effect fence.
use std::fs;
use std::io::Read;
use std::os::unix::{
    ffi::OsStringExt,
    fs::{MetadataExt, OpenOptionsExt},
};
use std::path::{Path, PathBuf};

const PATH_ERROR: &str = "incremental cache path is unqualified";
const CONTENT_ERROR: &str = "incremental cache contains unqualified entries";
const MOUNT_ERROR: &str = "incremental cache contains a mount";

fn direct(path: &Path) -> Result<(), &'static str> {
    let m = fs::symlink_metadata(path).map_err(|_| PATH_ERROR)?;
    if !m.is_dir() {
        return Err(PATH_ERROR);
    }
    Ok(())
}

fn ascii_name(name: &str, underscore: bool) -> bool {
    !name.is_empty()
        && name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || (underscore && c == b'_'))
}

fn lower_token(name: &str) -> bool {
    !name.is_empty()
        && name
            .bytes()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
}

fn session_name(name: &str, count: usize) -> bool {
    let Some(body) = name.strip_prefix("s-") else {
        return false;
    };
    let tokens: Vec<_> = body.split('-').collect();
    tokens.len() == count && tokens.into_iter().all(lower_token)
}

fn regular(path: &Path) -> Result<fs::Metadata, &'static str> {
    let m = fs::symlink_metadata(path).map_err(|_| CONTENT_ERROR)?;
    if !m.is_file() || m.nlink() != 1 {
        return Err(CONTENT_ERROR);
    }
    Ok(m)
}

// Preserve the installed pressure controller's stricter compiler proof for
// budgeted crate effects, not merely a filename extension.
fn strict_compiler_file(
    path: &Path,
    name: &str,
    expected: &fs::Metadata,
) -> Result<(), &'static str> {
    if matches!(
        name,
        "dep-graph.bin" | "dep-graph.part.bin" | "query-cache.bin" | "work-products.bin"
    ) {
        return Ok(());
    }
    let magic = if name == "metadata.rmeta" {
        b"rust"
    } else if name
        .strip_suffix(".o")
        .is_some_and(|stem| (16..=32).contains(&stem.len()) && lower_token(stem))
    {
        b"\x7fELF"
    } else {
        return Err(CONTENT_ERROR);
    };
    let mut file = fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .map_err(|_| CONTENT_ERROR)?;
    let m = file.metadata().map_err(|_| CONTENT_ERROR)?;
    if !m.is_file() || m.nlink() != 1 || (m.dev(), m.ino()) != (expected.dev(), expected.ino()) {
        return Err(CONTENT_ERROR);
    }
    let mut header = [0u8; 4];
    file.read_exact(&mut header).map_err(|_| CONTENT_ERROR)?;
    if &header != magic {
        return Err(CONTENT_ERROR);
    }
    Ok(())
}

fn compiler_file(name: &str) -> bool {
    matches!(
        name,
        "dep-graph.bin" | "dep-graph.part.bin" | "query-cache.bin" | "work-products.bin"
    ) || name.rsplit_once('.').is_some_and(|(stem, extension)| {
        matches!(extension, "o" | "rmeta")
            && !stem.is_empty()
            && stem
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
    })
}

// Linux mountinfo escapes path bytes using octal; match decoded path
// components rather than textual prefixes. A malformed observation fails closed.
fn mount_path(encoded: &str) -> Result<PathBuf, &'static str> {
    let src = encoded.as_bytes();
    let mut out = Vec::new();
    let mut i = 0;
    while i < src.len() {
        if src[i] != b'\\' {
            out.push(src[i]);
            i += 1;
            continue;
        }
        let digits = src.get(i + 1..i + 4).ok_or(MOUNT_ERROR)?;
        if !digits.iter().all(|c| matches!(c, b'0'..=b'7')) || digits[0] > b'3' {
            return Err(MOUNT_ERROR);
        }
        out.push((digits[0] - b'0') * 64 + (digits[1] - b'0') * 8 + (digits[2] - b'0'));
        i += 4;
    }
    let path = PathBuf::from(std::ffi::OsString::from_vec(out));
    if !path.is_absolute() {
        return Err(MOUNT_ERROR);
    }
    Ok(path)
}

fn reject_mounts(cache: &Path, target: &Path, mountinfo: &str) -> Result<(), &'static str> {
    if mountinfo.is_empty() {
        return Err(MOUNT_ERROR);
    }
    for line in mountinfo.lines() {
        let mount = mount_path(line.split_whitespace().nth(4).ok_or(MOUNT_ERROR)?)?;
        if mount.starts_with(cache) && (target.starts_with(&mount) || mount.starts_with(target)) {
            return Err(MOUNT_ERROR);
        }
    }
    Ok(())
}

fn incremental_root(cache: &Path) -> Result<PathBuf, &'static str> {
    if !cache.is_absolute() || cache.canonicalize().map_err(|_| PATH_ERROR)? != cache {
        return Err(PATH_ERROR);
    }
    direct(cache)?;
    let mut target = cache.to_owned();
    for name in ["cargo", "debug", "incremental"] {
        target.push(name);
        direct(&target)?;
    }
    validate_mount_boundary(cache, &target)?;
    Ok(target)
}

/// Return the exact recognized subtree, never perform a write or remove.
pub fn inspect_incremental_cache(cache: &Path) -> Result<PathBuf, &'static str> {
    let target = incremental_root(cache)?;
    validate_incremental_contents(&target)?;
    Ok(target)
}

pub(super) fn valid_crate_name(name: &str) -> bool {
    name.len() <= 255
        && name
            .rsplit_once('-')
            .is_some_and(|(prefix, hash)| ascii_name(prefix, true) && lower_token(hash))
}

pub(super) const MAX_CRATE_BUDGET: u64 = 2 * 1024 * 1024 * 1024;

/// Allocation is the sum of the observed st_blocks, not a promise about
/// reclaimed free space. Bound each measurement, including directory blocks.
fn charge(total: &mut u64, m: &fs::Metadata, budget: u64) -> Result<(), &'static str> {
    *total = total
        .checked_add(m.blocks().checked_mul(512).ok_or(CONTENT_ERROR)?)
        .ok_or(CONTENT_ERROR)?;
    if *total > budget {
        return Err("incremental crate exceeds allocated byte budget");
    }
    Ok(())
}

pub(super) fn inspect_incremental_crate(
    cache: &Path,
    name: &str,
    budget: u64,
) -> Result<(PathBuf, u64), &'static str> {
    if !valid_crate_name(name) || budget == 0 || budget > MAX_CRATE_BUDGET {
        return Err("invalid incremental crate scope or budget");
    }
    let target = incremental_root(cache)?.join(name);
    let bytes = validate_crate_contents(&target, budget, true, true)?;
    if bytes == 0 {
        return Err("incremental crate has no allocated bytes");
    }
    Ok((target, bytes))
}

pub(super) fn validate_mount_boundary(cache: &Path, target: &Path) -> Result<(), &'static str> {
    reject_mounts(
        cache,
        target,
        &fs::read_to_string("/proc/self/mountinfo").map_err(|_| MOUNT_ERROR)?,
    )
}

pub(super) fn validate_incremental_contents(target: &Path) -> Result<(), &'static str> {
    direct(target)?;
    validate_mount_boundary(target, target)?;
    for crate_dir in fs::read_dir(target).map_err(|_| CONTENT_ERROR)? {
        let crate_dir = crate_dir.map_err(|_| CONTENT_ERROR)?;
        if !crate_dir.file_name().to_str().is_some_and(valid_crate_name) {
            return Err(CONTENT_ERROR);
        }
        validate_crate_contents(&crate_dir.path(), u64::MAX, false, false)?;
    }
    Ok(())
}

// Detached crates have an operation UUID rather than their original basename.
// Partial disposal may have removed compiler markers; their durable Plan
// supplies the original validated scope, and remaining entries are rechecked.
pub(super) fn validate_crate_contents(
    target: &Path,
    budget: u64,
    require_markers: bool,
    strict: bool,
) -> Result<u64, &'static str> {
    direct(target)?;
    let mut total = 0;
    let mut graph = false;
    let mut products = false;
    charge(
        &mut total,
        &fs::symlink_metadata(target).map_err(|_| CONTENT_ERROR)?,
        budget,
    )?;
    for session in fs::read_dir(target).map_err(|_| CONTENT_ERROR)? {
        let session = session.map_err(|_| CONTENT_ERROR)?;
        let name = session.file_name();
        let name = name.to_str().ok_or(CONTENT_ERROR)?;
        if let Some(stem) = name.strip_suffix(".lock") {
            let metadata = regular(&session.path())?;
            if !session_name(stem, 2) || metadata.len() != 0 {
                return Err(CONTENT_ERROR);
            }
            charge(&mut total, &metadata, budget)?;
            continue;
        }
        if !session_name(name, 3) {
            return Err(CONTENT_ERROR);
        }
        direct(&session.path())?;
        charge(
            &mut total,
            &fs::symlink_metadata(session.path()).map_err(|_| CONTENT_ERROR)?,
            budget,
        )?;
        for entry in fs::read_dir(session.path()).map_err(|_| CONTENT_ERROR)? {
            let entry = entry.map_err(|_| CONTENT_ERROR)?;
            let file = entry.file_name();
            let name = file.to_str().ok_or(CONTENT_ERROR)?;
            if !compiler_file(name) {
                return Err(CONTENT_ERROR);
            }
            let metadata = regular(&entry.path())?;
            if strict {
                strict_compiler_file(&entry.path(), name, &metadata)?;
            }
            charge(&mut total, &metadata, budget)?;
            graph |= name == "dep-graph.bin";
            products |= name == "work-products.bin";
        }
    }
    if require_markers && !(graph && products) {
        return Err("incremental crate lacks required compiler markers");
    }
    Ok(total)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_scope_rejects_payload_links_and_redirected_ancestors() {
        let temp = tempfile::tempdir().unwrap();
        let cache = temp.path().join("cache");
        let session =
            cache.join("cargo/debug/incremental/test_crate-123abc/s-123abc-456def-789ghi");
        fs::create_dir_all(&session).unwrap();
        let file = session.join("dep-graph.bin");
        fs::write(&file, b"graph").unwrap();
        assert_eq!(
            inspect_incremental_cache(&cache).unwrap(),
            cache.join("cargo/debug/incremental")
        );
        let unknown = session.join("unique-report.json");
        fs::write(&unknown, b"preserve").unwrap();
        assert!(inspect_incremental_cache(&cache).is_err());
        fs::remove_file(unknown).unwrap();
        let linked = session.join("linked.o");
        fs::hard_link(&file, &linked).unwrap();
        assert!(inspect_incremental_cache(&cache).is_err());
        fs::remove_file(linked).unwrap();
        std::os::unix::fs::symlink(&file, session.join("alias.o")).unwrap();
        assert!(inspect_incremental_cache(&cache).is_err());
        assert_eq!(fs::read(&file).unwrap(), b"graph");
        let alias = temp.path().join("alias");
        std::os::unix::fs::symlink(&cache, &alias).unwrap();
        assert!(inspect_incremental_cache(&alias).is_err());
    }

    #[test]
    fn crate_scope_and_allocated_budget_exclude_other_crates() {
        let temp = tempfile::tempdir().unwrap();
        let cache = temp.path().join("cache");
        let incremental = cache.join("cargo/debug/incremental");
        let session = incremental.join("fixture-123abc/s-123abc-456def-789ghi");
        fs::create_dir_all(&session).unwrap();
        fs::write(session.join("dep-graph.bin"), vec![1; 8192]).unwrap();
        assert!(inspect_incremental_crate(&cache, "fixture-123abc", MAX_CRATE_BUDGET).is_err());
        fs::write(session.join("work-products.bin"), b"products").unwrap();
        let object = session.join("abcdefghijklmnop.o");
        fs::write(&object, b"not-a-compiler-object").unwrap();
        assert!(inspect_incremental_crate(&cache, "fixture-123abc", MAX_CRATE_BUDGET).is_err());
        fs::write(&object, b"\x7fELF").unwrap();
        fs::write(session.join("metadata.rmeta"), b"rust").unwrap();
        fs::write(session.join("dep-graph.part.bin"), b"partial").unwrap();

        fs::create_dir_all(incremental.join("neighbor-456def")).unwrap();
        fs::write(
            incremental.join("neighbor-456def/unique-report.json"),
            b"keep",
        )
        .unwrap();
        let (path, bytes) =
            inspect_incremental_crate(&cache, "fixture-123abc", MAX_CRATE_BUDGET).unwrap();
        assert_eq!(path, incremental.join("fixture-123abc"));
        assert!(bytes >= 8192);
        assert!(inspect_incremental_crate(&cache, "fixture-123abc", bytes - 1).is_err());
        assert!(inspect_incremental_crate(&cache, "fixture-123abc", bytes).is_ok());
        for name in ["../fixture-123abc", "neighbor-456def", "/fixture-123abc"] {
            assert!(inspect_incremental_crate(&cache, name, MAX_CRATE_BUDGET).is_err());
        }
        assert!(inspect_incremental_crate(&cache, "fixture-123abc", MAX_CRATE_BUDGET + 1).is_err());
        assert_eq!(
            fs::read(incremental.join("neighbor-456def/unique-report.json")).unwrap(),
            b"keep"
        );
    }

    #[test]
    fn mountinfo_rejects_cache_ancestor_descendant_and_escaped_path() {
        let cache = Path::new("/store/build/cache name");
        let target = cache.join("cargo/debug/incremental");
        for path in [
            "/store/build/cache\\040name",
            "/store/build/cache\\040name/cargo",
            "/store/build/cache\\040name/cargo/debug/incremental/crate",
        ] {
            assert_eq!(
                reject_mounts(
                    cache,
                    &target,
                    &format!("1 0 0:1 / {path} rw - tmpfs tmpfs rw")
                ),
                Err(MOUNT_ERROR)
            );
        }
        assert!(reject_mounts(
            cache,
            &target,
            "1 0 0:1 / /store/build/cache-other rw - tmpfs tmpfs rw"
        )
        .is_ok());
        assert!(reject_mounts(cache, &target, "bad").is_err());
    }
}
