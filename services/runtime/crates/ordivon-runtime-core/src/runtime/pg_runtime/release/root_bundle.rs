//! Linux namespace subtransaction for the independent release control plane.
//!
//! The outer release owner must hold the existing exclusive release lock,
//! fence PG admission, settle outstanding effects and quiesce the dispatcher.
//! This is not an MCP effect, a release qualification, or a service health
//! receipt. Never invoke it as an alternative to those outer obligations.

use crate::universal::{
    open_directory_nofollow, open_regular_file_beneath, parse_sha256_digest, sha256_bytes,
    write_bytes_atomic_if_absent,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    ffi::CString,
    fs::{self, File},
    io::{self, Read},
    os::fd::{AsRawFd, FromRawFd},
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

const FILES: [(&str, u32); 5] = [
    ("ordivon-runtime-deploy", 0o755),
    ("ordivon-runtime-pg-operator", 0o755),
    ("ordivon-runtime-pg-release-dispatch", 0o755),
    ("ordivon_runtime_pg_operator.py", 0o644),
    ("mcp_probe.py", 0o644),
];
const MANIFEST: &str = "ordivon-root-bundle-candidate.json";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RootBundlePhase {
    Prepared,
    Exchanged,
    RollbackPending,
    RolledBack,
    Unknown,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RootBundleIntent {
    live: PathBuf,
    staged: PathBuf,
    old: BTreeMap<String, String>,
    candidate: BTreeMap<String, String>,
    live_identity: (u64, u64),
    staged_identity: (u64, u64),
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct DispatcherDrainPreimage {
    journal_digest: String,
    unit: crate::runtime::platform::linux::DispatcherUnitIdentity,
    timer_enabled: bool,
    timer_active: bool,
}

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message)
}

fn other(error: impl std::fmt::Display) -> io::Error {
    io::Error::other(error.to_string())
}

fn name(path: &Path) -> io::Result<CString> {
    CString::new(
        path.file_name()
            .ok_or_else(|| invalid("missing sibling name"))?
            .as_encoded_bytes(),
    )
    .map_err(|_| invalid("NUL in sibling name"))
}

fn parent_for(live: &Path, staged: &Path, journal: &Path) -> io::Result<File> {
    let parent = live.parent().ok_or_else(|| invalid("missing parent"))?;
    if !live.is_absolute()
        || !staged.is_absolute()
        || !journal.is_absolute()
        || staged.parent() != Some(parent)
        || journal.parent() != Some(parent)
        || live == staged
        || live == journal
        || staged == journal
        || fs::canonicalize(parent)? != parent
    {
        return Err(invalid(
            "expected distinct direct siblings in a canonical parent",
        ));
    }
    open_directory_nofollow(parent)
}

fn child_dir(parent: &File, path: &Path) -> io::Result<File> {
    let n = name(path)?;
    // SAFETY: parent owns a live directory fd and the name is NUL-terminated.
    let fd = unsafe {
        libc::openat(
            parent.as_raw_fd(),
            n.as_ptr(),
            libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC,
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: a successful openat returns a newly owned fd.
    Ok(unsafe { File::from_raw_fd(fd) })
}

fn identity(dir: &File) -> io::Result<(u64, u64)> {
    let m = dir.metadata()?;
    Ok((m.dev(), m.ino()))
}

fn valid_artifacts(map: &BTreeMap<String, String>) -> bool {
    map.len() == FILES.len()
        && FILES.iter().all(|(n, _)| {
            map.get(*n)
                .is_some_and(|d| parse_sha256_digest(d).is_some())
        })
}

fn bundle(
    parent: &File,
    path: &Path,
    closed: bool,
    sync: bool,
) -> io::Result<((u64, u64), BTreeMap<String, String>)> {
    let dir = child_dir(parent, path)?;
    let id = identity(&dir)?;
    if closed {
        // Enumerate through the opened directory rather than a possibly
        // replaced pathname. The caller owns the outer exclusive lock.
        let root = PathBuf::from(format!("/proc/self/fd/{}", dir.as_raw_fd()));
        for entry in fs::read_dir(root)? {
            let n = entry?.file_name();
            if n == MANIFEST {
                let f = open_regular_file_beneath(&dir, Path::new(MANIFEST), true)?;
                if f.metadata()?.nlink() != 1 {
                    return Err(invalid("candidate manifest is aliased"));
                }
                if sync {
                    f.sync_all()?;
                }
            } else if !FILES.iter().any(|(expected, _)| n == *expected) {
                return Err(invalid("candidate namespace has an extra entry"));
            }
        }
    }
    let mut hashes = BTreeMap::new();
    for (n, mode) in FILES {
        let mut file = open_regular_file_beneath(&dir, Path::new(n), true)?;
        let m = file.metadata()?;
        if !m.is_file() || m.mode() & 0o7777 != mode || m.nlink() != 1 {
            return Err(invalid("bundle file mode/type/link mismatch"));
        }
        let mut h = Sha256::new();
        let mut buf = [0u8; 65536];
        loop {
            let count = file.read(&mut buf)?;
            if count == 0 {
                break;
            }
            h.update(&buf[..count]);
        }
        hashes.insert(
            n.to_owned(),
            format!("sha256:{}", hex::encode(h.finalize())),
        );
        if sync {
            file.sync_all()?;
        }
    }
    if sync {
        dir.sync_all()?;
    }
    Ok((id, hashes))
}

fn rollback_path(journal: &Path) -> io::Result<PathBuf> {
    let mut n = journal
        .file_name()
        .ok_or_else(|| invalid("missing journal name"))?
        .to_os_string();
    n.push(".rollback");
    Ok(journal.with_file_name(n))
}

fn read_private(parent: &File, path: &Path) -> io::Result<Vec<u8>> {
    let mut f = open_regular_file_beneath(
        parent,
        Path::new(
            path.file_name()
                .ok_or_else(|| invalid("missing journal name"))?,
        ),
        true,
    )?;
    let meta = f.metadata()?;
    if !meta.is_file() || meta.nlink() != 1 || meta.mode() & 0o022 != 0 || meta.len() > 65536 {
        return Err(invalid(
            "journal must be a bounded single-link regular file",
        ));
    }
    let mut bytes = Vec::new();
    f.read_to_end(&mut bytes)?;
    Ok(bytes)
}

fn publish_exact(parent: &File, path: &Path, bytes: &[u8]) -> io::Result<()> {
    write_bytes_atomic_if_absent(path, bytes).map_err(other)?;
    if read_private(parent, path)? != bytes {
        return Err(invalid("immutable journal identity mismatch"));
    }
    // Ensure an observed record is durable even if a previous publication
    // returned an ambiguous error after rename.
    parent.sync_all()
}

impl RootBundleIntent {
    /// Qualify both byte sets and persist the immutable intent before any exchange.
    /// The caller supplies independently qualified Git candidate and live hashes.
    pub fn prepare(
        live: &Path,
        staged: &Path,
        journal: &Path,
        old: BTreeMap<String, String>,
        candidate: BTreeMap<String, String>,
    ) -> io::Result<Self> {
        let parent = parent_for(live, staged, journal)?;
        let rollback = rollback_path(journal)?;
        if rollback == live
            || rollback == staged
            || !valid_artifacts(&old)
            || !valid_artifacts(&candidate)
            || old == candidate
        {
            return Err(invalid("invalid or identical bundle identities"));
        }
        let (live_identity, observed_old) = bundle(&parent, live, false, true)?;
        let (staged_identity, observed_candidate) = bundle(&parent, staged, true, true)?;
        if live_identity.0 != staged_identity.0
            || live_identity == staged_identity
            || observed_old != old
            || observed_candidate != candidate
        {
            return Err(invalid("bundle preimage mismatch"));
        }
        let intent = Self {
            live: live.to_owned(),
            staged: staged.to_owned(),
            old,
            candidate,
            live_identity,
            staged_identity,
        };
        publish_exact(
            &parent,
            journal,
            &serde_json::to_vec(&intent).map_err(other)?,
        )?;
        Ok(intent)
    }

    /// Read the exact durable intent. Never infer a fresh intent from current bytes.
    pub fn read(journal: &Path) -> io::Result<Self> {
        let parent = open_directory_nofollow(
            journal
                .parent()
                .ok_or_else(|| invalid("missing journal parent"))?,
        )?;
        let intent: Self =
            serde_json::from_slice(&read_private(&parent, journal)?).map_err(other)?;
        parent_for(&intent.live, &intent.staged, journal)?;
        if !valid_artifacts(&intent.old)
            || !valid_artifacts(&intent.candidate)
            || intent.old == intent.candidate
            || intent.live_identity == intent.staged_identity
            || intent.live_identity.0 != intent.staged_identity.0
        {
            return Err(invalid("invalid durable intent"));
        }
        Ok(intent)
    }

    fn phase(&self, parent: &File) -> RootBundlePhase {
        let old = (self.live_identity, self.old.clone());
        let new = (self.staged_identity, self.candidate.clone());
        if bundle(parent, &self.live, false, false).ok().as_ref() == Some(&old)
            && bundle(parent, &self.staged, true, false).ok().as_ref() == Some(&new)
        {
            RootBundlePhase::Prepared
        } else if bundle(parent, &self.live, true, false).ok().as_ref() == Some(&new)
            && bundle(parent, &self.staged, false, false).ok().as_ref() == Some(&old)
        {
            RootBundlePhase::Exchanged
        } else {
            RootBundlePhase::Unknown
        }
    }

    pub fn observe(journal: &Path) -> io::Result<RootBundlePhase> {
        let intent = Self::read(journal)?;
        let parent = parent_for(&intent.live, &intent.staged, journal)?;
        let phase = intent.phase(&parent);
        let marker = rollback_path(journal)?;
        let digest = sha256_bytes(&read_private(&parent, journal)?);
        match read_private(&parent, &marker) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(phase),
            Ok(bytes) if bytes == digest.as_bytes() => Ok(match phase {
                RootBundlePhase::Prepared => RootBundlePhase::RolledBack,
                RootBundlePhase::Exchanged => RootBundlePhase::RollbackPending,
                _ => RootBundlePhase::Unknown,
            }),
            Ok(_) => Ok(RootBundlePhase::Unknown),
            Err(e) => Err(e),
        }
    }

    fn exchange(
        &self,
        parent: &File,
        before: RootBundlePhase,
        after: RootBundlePhase,
    ) -> io::Result<RootBundlePhase> {
        if self.phase(parent) != before {
            return Err(invalid("namespace precondition unknown or changed"));
        }
        let a = name(&self.live)?;
        let b = name(&self.staged)?;
        // SAFETY: both names are direct children of the same live directory fd.
        let rc = unsafe {
            libc::syscall(
                libc::SYS_renameat2,
                parent.as_raw_fd(),
                a.as_ptr(),
                parent.as_raw_fd(),
                b.as_ptr(),
                libc::RENAME_EXCHANGE,
            )
        };
        if rc != 0 {
            return Err(io::Error::last_os_error());
        }
        // Errors from here are after-effect ambiguities: recover via observe,
        // never blindly toggle the namespace again.
        parent
            .sync_all()
            .map_err(|e| other(format!("RECONCILIATION_REQUIRED: {e}")))?;
        if self.phase(parent) != after {
            return Err(other(
                "RECONCILIATION_REQUIRED: post-exchange identity mismatch",
            ));
        }
        Ok(after)
    }

    /// Read the immutable journal identity, not a caller-supplied digest.
    pub fn journal_digest(journal: &Path) -> io::Result<String> {
        let intent = Self::read(journal)?;
        let parent = parent_for(&intent.live, &intent.staged, journal)?;
        Ok(sha256_bytes(&read_private(&parent, journal)?))
    }

    /// Recover physical namespace truth only for the exact journal owning the
    /// durable PG upgrade fence. A replacement connection must not interpret a
    /// locally readable journal as ownership of a disabled qualification row.
    /// This observation neither exchanges directories nor restores admission.
    pub fn observe_fenced(
        store: &mut crate::pg_admission::PgAdmissionStore,
        expected_source: &str,
        journal: &Path,
    ) -> Result<io::Result<RootBundlePhase>, crate::pg_admission::PgAdmissionError> {
        let digest = match Self::journal_digest(journal) {
            Ok(digest) => digest,
            Err(error) => return Ok(Err(error)),
        };
        store.with_release_operator_upgrade_fence(expected_source, &digest, || {
            let phase = Self::observe(journal)?;
            if Self::journal_digest(journal)? != digest {
                return Err(invalid(
                    "upgrade journal identity changed during observation",
                ));
            }
            Ok(phase)
        })
    }

    fn drain_marker(journal: &Path) -> io::Result<PathBuf> {
        let intent = Self::read(journal)?;
        let mut name = journal
            .file_name()
            .ok_or_else(|| invalid("missing journal name"))?
            .to_os_string();
        name.push(".dispatcher-drain");
        let marker = journal.with_file_name(name);
        if marker == intent.live || marker == intent.staged || marker == rollback_path(journal)? {
            return Err(invalid("dispatcher drain marker aliases bundle"));
        }
        Ok(marker)
    }

    fn drain_preimage(
        journal: &Path,
        digest: &str,
        initial: Option<(
            bool,
            bool,
            crate::runtime::platform::linux::DispatcherUnitIdentity,
        )>,
    ) -> io::Result<DispatcherDrainPreimage> {
        let intent = Self::read(journal)?;
        let parent = parent_for(&intent.live, &intent.staged, journal)?;
        let marker = Self::drain_marker(journal)?;
        if Self::journal_digest(journal)? != digest {
            return Err(invalid("dispatcher drain intent identity mismatch"));
        }
        let record: DispatcherDrainPreimage = match read_private(&parent, &marker) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(other)?,
            Err(error) if error.kind() == io::ErrorKind::NotFound => {
                let (timer_enabled, timer_active, unit) =
                    initial.ok_or_else(|| invalid("dispatcher drain preimage not published"))?;
                if Self::observe(journal)? != RootBundlePhase::Prepared {
                    return Err(invalid("cannot invent dispatcher preimage after exchange"));
                }
                let record = DispatcherDrainPreimage {
                    journal_digest: digest.to_owned(),
                    unit,
                    timer_enabled,
                    timer_active,
                };
                publish_exact(
                    &parent,
                    &marker,
                    &serde_json::to_vec(&record).map_err(other)?,
                )?;
                record
            }
            Err(error) => return Err(error),
        };
        if record.journal_digest != digest || Self::journal_digest(journal)? != digest {
            return Err(invalid("dispatcher drain intent identity mismatch"));
        }
        // An earlier publication can have returned an ambiguous error
        // after rename. Re-establish the same immutable durable bytes.
        publish_exact(
            &parent,
            &marker,
            &serde_json::to_vec(&record).map_err(other)?,
        )?;
        Ok(record)
    }

    /// Persist the exact timer preimage and drive one bounded native drain
    /// step under the existing PG upgrade fence. The independent owner must
    /// already hold the existing exclusive release lock. A false result means
    /// further readback is needed; it is not authority to stop the service.
    /// Never wait for the dispatcher while holding the PG admission lock.
    pub fn drain_dispatcher_fenced(
        store: &mut crate::pg_admission::PgAdmissionStore,
        expected_source: &str,
        journal: &Path,
    ) -> Result<io::Result<bool>, crate::pg_admission::PgAdmissionError> {
        use crate::runtime::platform::linux::{
            release_dispatcher_drain_state, release_dispatcher_drain_step, DispatcherDrainStep,
        };
        let digest = match Self::journal_digest(journal) {
            Ok(digest) => digest,
            Err(error) => return Ok(Err(error)),
        };
        store.with_release_operator_upgrade_fence(expected_source, &digest, || {
            if Self::observe(journal)? == RootBundlePhase::Unknown {
                return Err(invalid("namespace is unknown; dispatcher unchanged"));
            }
            let observed = release_dispatcher_drain_state().map_err(other)?;
            let preimage = Self::drain_preimage(
                journal,
                &digest,
                Some((observed.timer_enabled, observed.timer_active, observed.unit)),
            )?;
            if observed.unit != preimage.unit
                || (observed.timer_enabled && !preimage.timer_enabled)
                || (observed.timer_active && !preimage.timer_active)
            {
                return Err(invalid(
                    "dispatcher timer was unexpectedly enabled or started",
                ));
            }
            let next = release_dispatcher_drain_step(observed).map_err(other)?;
            Ok(next.step == DispatcherDrainStep::Quiescent)
        })
    }

    /// Join the native PG admission fence to the existing durable namespace
    /// transaction. The existing independent release owner must still verify
    /// source authorization, hold its exclusive lock and quiesce systemd before
    /// calling this method. This does not restore qualification or start units.
    pub fn apply_fenced(
        store: &mut crate::pg_admission::PgAdmissionStore,
        expected_source: &str,
        journal: &Path,
    ) -> Result<io::Result<RootBundlePhase>, crate::pg_admission::PgAdmissionError> {
        let digest = match Self::journal_digest(journal) {
            Ok(digest) => digest,
            Err(error) => return Ok(Err(error)),
        };
        Self::apply_fenced_after_quiescence(store, expected_source, journal, &digest, false, || {
            Self::drain_preimage(journal, &digest, None)?;
            crate::runtime::platform::linux::release_dispatcher_quiescent().map_err(other)
        })
    }

    /// Reverse only the namespace belonging to the same durable PG fence.
    /// Unknown results remain fenced until independent observation.
    pub fn rollback_fenced(
        store: &mut crate::pg_admission::PgAdmissionStore,
        expected_source: &str,
        journal: &Path,
    ) -> Result<io::Result<RootBundlePhase>, crate::pg_admission::PgAdmissionError> {
        let digest = match Self::journal_digest(journal) {
            Ok(digest) => digest,
            Err(error) => return Ok(Err(error)),
        };
        Self::apply_fenced_after_quiescence(store, expected_source, journal, &digest, true, || {
            Self::drain_preimage(journal, &digest, None)?;
            crate::runtime::platform::linux::release_dispatcher_quiescent().map_err(other)
        })
    }

    // A test seam for the independent service observation, not a public
    // mutation API. The production wrappers always use actual systemd.
    fn apply_fenced_after_quiescence(
        store: &mut crate::pg_admission::PgAdmissionStore,
        expected_source: &str,
        journal: &Path,
        digest: &str,
        rollback: bool,
        observe_quiescence: impl FnOnce() -> io::Result<bool>,
    ) -> Result<io::Result<RootBundlePhase>, crate::pg_admission::PgAdmissionError> {
        store.with_release_operator_upgrade_fence(expected_source, digest, || {
            if Self::journal_digest(journal)? != digest {
                return Err(invalid("upgrade journal identity changed"));
            }
            if !observe_quiescence()? {
                return Err(invalid("release dispatcher is not persistently quiescent"));
            }
            if rollback {
                Self::rollback(journal)
            } else {
                Self::apply(journal)
            }
        })
    }

    #[cfg(test)]
    pub(crate) fn fixture_fenced_exchange(
        store: &mut crate::pg_admission::PgAdmissionStore,
        expected_source: &str,
        journal: &Path,
        rollback: bool,
        quiescent: bool,
    ) -> Result<io::Result<RootBundlePhase>, crate::pg_admission::PgAdmissionError> {
        let digest = Self::journal_digest(journal).unwrap();
        Self::apply_fenced_after_quiescence(
            store,
            expected_source,
            journal,
            &digest,
            rollback,
            || Ok(quiescent),
        )
    }

    /// Resume one install intent. An already exchanged namespace is not toggled.
    pub fn apply(journal: &Path) -> io::Result<RootBundlePhase> {
        let intent = Self::read(journal)?;
        let parent = parent_for(&intent.live, &intent.staged, journal)?;
        let rollback = rollback_path(journal)?;
        match fs::symlink_metadata(&rollback) {
            Ok(_) => return Err(invalid("rollback intent exists; install replay forbidden")),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {}
            Err(e) => return Err(e),
        }
        match intent.phase(&parent) {
            RootBundlePhase::Prepared => intent.exchange(
                &parent,
                RootBundlePhase::Prepared,
                RootBundlePhase::Exchanged,
            ),
            RootBundlePhase::Exchanged => {
                parent.sync_all()?;
                Ok(RootBundlePhase::Exchanged)
            }
            _ => Err(invalid("unknown namespace; no exchange")),
        }
    }

    /// Persist rollback direction before reversal; replay cannot redo installation.
    pub fn rollback(journal: &Path) -> io::Result<RootBundlePhase> {
        let intent = Self::read(journal)?;
        let parent = parent_for(&intent.live, &intent.staged, journal)?;
        let marker = rollback_path(journal)?;
        if marker == intent.live || marker == intent.staged {
            return Err(invalid("rollback marker aliases bundle"));
        }
        let digest = sha256_bytes(&read_private(&parent, journal)?);
        match read_private(&parent, &marker) {
            Ok(bytes) if bytes == digest.as_bytes() => {}
            Ok(_) => return Err(invalid("rollback intent identity mismatch")),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                if intent.phase(&parent) != RootBundlePhase::Exchanged {
                    return Err(invalid("cannot start rollback without exchanged preimage"));
                }
                publish_exact(&parent, &marker, digest.as_bytes())?;
            }
            Err(e) => return Err(e),
        }
        match intent.phase(&parent) {
            RootBundlePhase::Exchanged => {
                intent.exchange(
                    &parent,
                    RootBundlePhase::Exchanged,
                    RootBundlePhase::Prepared,
                )?;
                Ok(RootBundlePhase::RolledBack)
            }
            RootBundlePhase::Prepared => {
                parent.sync_all()?;
                Ok(RootBundlePhase::RolledBack)
            }
            _ => Err(invalid("unknown namespace; no rollback exchange")),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    fn fixture() -> (
        tempfile::TempDir,
        PathBuf,
        PathBuf,
        PathBuf,
        BTreeMap<String, String>,
        BTreeMap<String, String>,
    ) {
        let root = tempfile::tempdir().unwrap();
        let live = root.path().join("live");
        let staged = root.path().join("staged");
        let journal = root.path().join("intent.json");
        let mut old = BTreeMap::new();
        let mut new = BTreeMap::new();
        for (d, map, bytes) in [
            (&live, &mut old, b"old".as_slice()),
            (&staged, &mut new, b"new".as_slice()),
        ] {
            fs::create_dir(d).unwrap();
            for (n, mode) in FILES {
                fs::write(d.join(n), bytes).unwrap();
                fs::set_permissions(d.join(n), fs::Permissions::from_mode(mode)).unwrap();
                map.insert(n.to_owned(), sha256_bytes(bytes));
            }
        }
        (root, live, staged, journal, old, new)
    }

    #[test]
    fn dispatcher_preimage_survives_replay_and_cannot_be_invented_after_exchange() {
        let (_r, live, staged, journal, old, new) = fixture();
        RootBundleIntent::prepare(&live, &staged, &journal, old, new).unwrap();
        let digest = RootBundleIntent::journal_digest(&journal).unwrap();
        assert!(RootBundleIntent::drain_preimage(&journal, &digest, None).is_err());
        let preimage = RootBundleIntent::drain_preimage(
            &journal,
            &digest,
            Some((
                true,
                true,
                crate::runtime::platform::linux::DispatcherUnitIdentity::Legacy,
            )),
        )
        .unwrap();
        assert!(preimage.timer_enabled && preimage.timer_active);
        assert_eq!(
            RootBundleIntent::drain_preimage(
                &journal,
                &digest,
                Some((
                    false,
                    false,
                    crate::runtime::platform::linux::DispatcherUnitIdentity::Candidate
                ))
            )
            .unwrap(),
            preimage
        );
        assert!(RootBundleIntent::drain_preimage(&journal, &sha256_bytes(b"wrong"), None).is_err());
        RootBundleIntent::apply(&journal).unwrap();
        assert_eq!(
            RootBundleIntent::drain_preimage(&journal, &digest, None).unwrap(),
            preimage
        );
        fs::remove_file(RootBundleIntent::drain_marker(&journal).unwrap()).unwrap();
        assert!(RootBundleIntent::drain_preimage(
            &journal,
            &digest,
            Some((
                false,
                false,
                crate::runtime::platform::linux::DispatcherUnitIdentity::Candidate
            ))
        )
        .is_err());
    }

    #[test]
    fn physical_exchange_and_rollback_are_replay_safe() {
        let (_r, live, staged, j, old, new) = fixture();
        fs::write(live.join("historical-extra"), b"preserved").unwrap();
        RootBundleIntent::prepare(&live, &staged, &j, old, new).unwrap();
        assert_eq!(
            RootBundleIntent::observe(&j).unwrap(),
            RootBundlePhase::Prepared
        );
        assert_eq!(
            RootBundleIntent::apply(&j).unwrap(),
            RootBundlePhase::Exchanged
        );
        assert_eq!(
            RootBundleIntent::apply(&j).unwrap(),
            RootBundlePhase::Exchanged
        );
        assert_eq!(fs::read(live.join(FILES[0].0)).unwrap(), b"new");
        assert_eq!(
            fs::read(staged.join("historical-extra")).unwrap(),
            b"preserved"
        );
        assert_eq!(
            RootBundleIntent::rollback(&j).unwrap(),
            RootBundlePhase::RolledBack
        );
        assert_eq!(
            RootBundleIntent::rollback(&j).unwrap(),
            RootBundlePhase::RolledBack
        );
        assert!(RootBundleIntent::apply(&j).is_err());
        assert_eq!(
            RootBundleIntent::observe(&j).unwrap(),
            RootBundlePhase::RolledBack
        );
        assert_eq!(
            fs::read(live.join("historical-extra")).unwrap(),
            b"preserved"
        );
    }

    #[test]
    fn observation_and_replay_fail_closed_on_drift() {
        let (_r, live, staged, j, old, new) = fixture();
        RootBundleIntent::prepare(&live, &staged, &j, old, new).unwrap();
        fs::write(staged.join("unexpected"), b"extra").unwrap();
        assert_eq!(
            RootBundleIntent::observe(&j).unwrap(),
            RootBundlePhase::Unknown
        );
        assert!(RootBundleIntent::apply(&j).is_err());
        assert_eq!(fs::read(live.join(FILES[0].0)).unwrap(), b"old");
    }

    #[test]
    fn rollback_recovers_after_intent_publication_before_effect() {
        let (_r, live, staged, j, old, new) = fixture();
        RootBundleIntent::prepare(&live, &staged, &j, old, new).unwrap();
        RootBundleIntent::apply(&j).unwrap();
        let parent = parent_for(&live, &staged, &j).unwrap();
        let digest = sha256_bytes(&read_private(&parent, &j).unwrap());
        publish_exact(&parent, &rollback_path(&j).unwrap(), digest.as_bytes()).unwrap();
        assert_eq!(
            RootBundleIntent::observe(&j).unwrap(),
            RootBundlePhase::RollbackPending
        );
        assert!(RootBundleIntent::apply(&j).is_err());
        assert_eq!(
            RootBundleIntent::rollback(&j).unwrap(),
            RootBundlePhase::RolledBack
        );
    }

    #[test]
    fn candidate_symlink_and_alias_are_rejected_before_journal() {
        let (_r, live, staged, j, old, new) = fixture();
        fs::remove_file(staged.join(FILES[0].0)).unwrap();
        std::os::unix::fs::symlink(live.join(FILES[0].0), staged.join(FILES[0].0)).unwrap();
        assert!(RootBundleIntent::prepare(&live, &staged, &j, old.clone(), new.clone()).is_err());
        assert!(!j.exists());
        fs::remove_file(staged.join(FILES[0].0)).unwrap();
        let external = staged.parent().unwrap().join("duplicate");
        fs::write(&external, b"new").unwrap();
        fs::set_permissions(&external, fs::Permissions::from_mode(FILES[0].1)).unwrap();
        fs::hard_link(&external, staged.join(FILES[0].0)).unwrap();
        assert!(RootBundleIntent::prepare(&live, &staged, &j, old, new).is_err());
        assert!(!j.exists());
    }
}
