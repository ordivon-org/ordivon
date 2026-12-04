//! Recognize only Rust compiler incremental state. This is an observation,
//! not a release grant; the caller still owns the PG effect fence.
use std::fs;
use std::os::unix::{ffi::OsStringExt, fs::MetadataExt};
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

fn compiler_file(name: &str) -> bool {
    matches!(
        name,
        "dep-graph.bin" | "query-cache.bin" | "work-products.bin"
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

/// Return the exact recognized subtree, never perform a write or remove.
pub fn inspect_incremental_cache(cache: &Path) -> Result<PathBuf, &'static str> {
    if !cache.is_absolute() || cache.canonicalize().map_err(|_| PATH_ERROR)? != cache {
        return Err(PATH_ERROR);
    }
    direct(cache)?;
    let mut target = cache.to_owned();
    for name in ["cargo", "debug", "incremental"] {
        target.push(name);
        direct(&target)?;
    }
    reject_mounts(
        cache,
        &target,
        &fs::read_to_string("/proc/self/mountinfo").map_err(|_| MOUNT_ERROR)?,
    )?;
    validate_incremental_contents(&target)?;
    Ok(target)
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
    reject_mounts(
        target,
        target,
        &fs::read_to_string("/proc/self/mountinfo").map_err(|_| MOUNT_ERROR)?,
    )?;
    for crate_dir in fs::read_dir(target).map_err(|_| CONTENT_ERROR)? {
        let crate_dir = crate_dir.map_err(|_| CONTENT_ERROR)?;
        let name = crate_dir.file_name();
        let (prefix, hash) = name
            .to_str()
            .and_then(|s| s.rsplit_once('-'))
            .ok_or(CONTENT_ERROR)?;
        if !ascii_name(prefix, true) || !lower_token(hash) {
            return Err(CONTENT_ERROR);
        }
        direct(&crate_dir.path())?;
        for session in fs::read_dir(crate_dir.path()).map_err(|_| CONTENT_ERROR)? {
            let session = session.map_err(|_| CONTENT_ERROR)?;
            let name = session.file_name();
            let name = name.to_str().ok_or(CONTENT_ERROR)?;
            if let Some(stem) = name.strip_suffix(".lock") {
                if !session_name(stem, 2) || regular(&session.path())?.len() != 0 {
                    return Err(CONTENT_ERROR);
                }
                continue;
            }
            if !session_name(name, 3) {
                return Err(CONTENT_ERROR);
            }
            direct(&session.path())?;
            for entry in fs::read_dir(session.path()).map_err(|_| CONTENT_ERROR)? {
                let entry = entry.map_err(|_| CONTENT_ERROR)?;
                if !entry.file_name().to_str().is_some_and(compiler_file) {
                    return Err(CONTENT_ERROR);
                }
                regular(&entry.path())?;
            }
        }
    }
    Ok(())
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
