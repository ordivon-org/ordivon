//! A step's process group and signal identity come from its own launch.
//! Whole-attempt cancellation remains with systemd.
use std::io;
use std::process::Child;

use super::{UniversalExecError, UniversalExecErrorCode};

#[derive(Clone, Copy)]
pub(super) struct PayloadIdentity {
    uid: libc::uid_t,
    gid: libc::gid_t,
}

impl PayloadIdentity {
    fn from_ids(uid: u32, gid: u32) -> Option<Self> {
        if matches!(uid, 0 | u32::MAX) || matches!(gid, 0 | u32::MAX) {
            return None;
        }
        Some(Self { uid, gid })
    }

    pub(super) fn new(uid: u32, gid: u32) -> Result<Self, UniversalExecError> {
        Self::from_ids(uid, gid)
            .ok_or_else(|| super::runner_error("payload identity must be non-root"))
    }

    // SAFETY: only in a fork child, before exec or _exit. Never change the
    // Runner or its stream readers. Keep this path allocation and lock free.
    pub(super) unsafe fn enter(self) -> io::Result<()> {
        if unsafe {
            libc::setgroups(0, std::ptr::null()) != 0
                || libc::setgid(self.gid) != 0
                || libc::setuid(self.uid) != 0
                || libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0
        } {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

fn group_id(pid: u32) -> Option<libc::pid_t> {
    match libc::pid_t::try_from(pid) {
        Ok(id) if id > 1 => Some(id),
        _ => None,
    }
}

fn signal_group(pgid: libc::pid_t) -> io::Result<()> {
    if unsafe { libc::killpg(pgid, libc::SIGKILL) } == 0 {
        return Ok(());
    }
    let error = io::Error::last_os_error();
    if error.raw_os_error() == Some(libc::ESRCH) {
        return Ok(());
    }
    Err(error)
}

fn signal_as_payload(pgid: libc::pid_t, identity: PayloadIdentity) -> io::Result<()> {
    // The contained Runner can start a payload but cannot signal another UID.
    // Apply the same irreversible drop for this one syscall. No external
    // executable, new capability, group enumeration or caller-provided PID.
    let helper = unsafe { libc::fork() };
    if helper == -1 {
        return Err(io::Error::last_os_error());
    }
    if helper == 0 {
        // SAFETY: no allocation, logging, unwinding or inherited destructors.
        let result = unsafe { identity.enter() }.and_then(|()| signal_group(pgid));
        let code = match result {
            Ok(()) => 0,
            Err(err) => match err.raw_os_error() {
                Some(n @ 1..=255) => n,
                _ => libc::EIO,
            },
        };
        unsafe { libc::_exit(code) }
    }
    let mut status = 0;
    loop {
        if unsafe { libc::waitpid(helper, &mut status, 0) } == helper {
            break;
        }
        let error = io::Error::last_os_error();
        if error.kind() != io::ErrorKind::Interrupted {
            return Err(error);
        }
    }
    if !libc::WIFEXITED(status) {
        return Err(io::Error::other(
            "step cleanup did not return a signal result",
        ));
    }
    match libc::WEXITSTATUS(status) {
        0 => Ok(()),
        code => Err(io::Error::from_raw_os_error(code)),
    }
}

// The caller keeps the original group leader unreaped until this returns.
pub(super) fn terminate(
    child: &Child,
    identity: Option<PayloadIdentity>,
    step_id: &str,
) -> Result<(), UniversalExecError> {
    group_id(child.id())
        .ok_or_else(|| io::Error::from_raw_os_error(libc::EINVAL))
        .and_then(|pgid| match identity {
            None => signal_group(pgid),
            Some(payload) => signal_as_payload(pgid, payload),
        })
        .map_err(|error| {
            UniversalExecError::new(
                UniversalExecErrorCode::ToolFailed,
                format!("cannot terminate process group for step {step_id}: {error}"),
                None,
                false,
            )
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn payload_never_adopts_the_supervisor_or_an_unset_identity() {
        for reserved in [0, u32::MAX] {
            assert!(PayloadIdentity::new(reserved, 1).is_err());
            assert!(PayloadIdentity::new(1, reserved).is_err());
        }
        let id = PayloadIdentity::new(65534, 65533).unwrap();
        assert_eq!((id.uid, id.gid), (65534, 65533));
    }

    #[test]
    fn only_a_positive_step_group_can_be_targeted() {
        for id in [0, 1, i32::MAX as u32 + 1, u32::MAX] {
            assert_eq!(group_id(id), None);
        }
        for id in [2, i32::MAX as u32] {
            assert_eq!(group_id(id).unwrap() as u32, id);
        }
    }
}

// Only identifier selection is proved here. Permission, pipe lifetime,
// actual signal delivery and resource release require the native fixture.
#[cfg(kani)]
#[kani::proof]
fn proof_step_signal_preserves_exact_ids() {
    let pid: u32 = kani::any();
    let uid: u32 = kani::any();
    let gid: u32 = kani::any();
    let group = group_id(pid);
    assert_eq!(group.is_some(), pid >= 2 && pid <= i32::MAX as u32);
    if let Some(group) = group {
        assert!(group > 1 && group as u32 == pid);
    }
    let identity = PayloadIdentity::from_ids(uid, gid);
    assert_eq!(
        identity.is_some(),
        uid > 0 && uid < u32::MAX && gid > 0 && gid < u32::MAX
    );
    if let Some(id) = identity {
        assert!(id.uid == uid && id.gid == gid);
    }
}
