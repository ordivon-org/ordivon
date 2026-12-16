//! Owner admission for the private wake socket; the systemd manager owns identity.
//! No PID lookup derived from caller bytes, persistent roster, or auth process.
use std::{
    ffi::{c_char, c_int, c_void, CStr, CString},
    fs, io,
    os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd},
    ptr::{self, NonNull},
    sync::Arc,
};
use tokio::net::UnixStream;

type Result<T> = io::Result<T>;
type BusPtr = *mut c_void;
type MsgPtr = *mut c_void;
type Str = *const c_char;
const OWNER: &CStr = c"org.freedesktop.systemd1";
const MANAGER: &CStr = c"/org/freedesktop/systemd1";
const MANAGER_IF: &CStr = c"org.freedesktop.systemd1.Manager";
const UNIT: &CStr = c"org.freedesktop.systemd1.Unit";
const SERVICE: &CStr = c"org.freedesktop.systemd1.Service";
const SO_PEERPIDFD_LINUX: c_int = 77;

fn denied() -> io::Error {
    io::Error::new(
        io::ErrorKind::PermissionDenied,
        "native wake owner standing unavailable",
    )
}
fn check(code: c_int) -> Result<()> {
    if code < 0 {
        Err(denied())
    } else {
        Ok(())
    }
}

#[derive(Clone)]
pub(super) struct Peer {
    pid: i32,
    uid: u32,
    gid: u32,
    fd: Arc<OwnedFd>,
}
impl Peer {
    pub(super) fn from_accepted(socket: &UnixStream) -> Result<Self> {
        let credentials = socket.peer_cred().map_err(|_| denied())?;
        let pid = credentials.pid().filter(|p| *p > 0).ok_or_else(denied)?;
        let (uid, gid) = (credentials.uid(), credentials.gid());
        if uid == 0 || gid == 0 {
            return Err(denied());
        }
        let mut raw: RawFd = -1;
        let mut len = std::mem::size_of::<RawFd>() as libc::socklen_t;
        // SAFETY: known Linux getsockopt ABI; the result is an owned kernel fd.
        let ok = unsafe {
            libc::getsockopt(
                socket.as_raw_fd(),
                libc::SOL_SOCKET,
                SO_PEERPIDFD_LINUX,
                (&mut raw as *mut RawFd).cast(),
                &mut len,
            )
        };
        check(ok)?;
        if raw < 0 {
            return Err(denied());
        }
        let fd = unsafe { OwnedFd::from_raw_fd(raw) };
        if len as usize != std::mem::size_of::<RawFd>()
            || unsafe { libc::fcntl(fd.as_raw_fd(), libc::F_SETFD, libc::FD_CLOEXEC) } < 0
        {
            return Err(denied());
        }
        let identity = Self {
            pid,
            uid,
            gid,
            fd: Arc::new(fd),
        };
        if !identity.alive() {
            return Err(denied());
        }
        Ok(identity)
    }
    fn alive(&self) -> bool {
        let mut item = libc::pollfd {
            fd: self.fd.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        // A readable or otherwise invalid pidfd must never be newly admitted.
        unsafe { libc::poll(&mut item, 1, 0) == 0 }
    }
}

#[derive(Clone, PartialEq, Eq)]
pub(super) struct Standing {
    generation: [u8; 16],
    pid: i32,
    uid: u32,
    gid: u32,
    cgroup: Vec<u8>,
}
#[derive(Clone)]
pub(super) struct Authority {
    unit: Arc<CString>,
    api: Arc<Api>,
}
impl Authority {
    pub(super) fn new(unit: &str) -> Result<Self> {
        if !unit.starts_with("ordivon-")
            || !unit.ends_with(".service")
            || unit.len() > 120
            || !unit
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-' | b'.'))
        {
            return Err(denied());
        }
        Ok(Self {
            unit: Arc::new(CString::new(unit).map_err(|_| denied())?),
            api: Arc::new(Api::open()?),
        })
    }
    pub(super) fn observe(&self, peer: &Peer) -> Result<Standing> {
        if !peer.alive() {
            return Err(denied());
        }
        let bus = self.api.bus()?;
        let (path, unit, invocation) = bus.lookup_by_pidfd(peer.fd.as_raw_fd())?;
        if unit.as_c_str() != self.unit.as_c_str()
            || invocation == [0; 16]
            || bus.triv::<u32>(&path, SERVICE, c"MainPID", b'u')? != peer.pid as u32
            || bus.triv::<c_int>(&path, SERVICE, c"DynamicUser", b'b')? != 1
            || bus.string(&path, UNIT, c"ActiveState")?.as_bytes() != b"active"
        {
            return Err(denied());
        }
        let cgroup = bus
            .string(&path, SERVICE, c"ControlGroup")?
            .as_bytes()
            .to_vec();
        if cgroup.first() != Some(&b'/') || cgroup.len() > 4096 {
            return Err(denied());
        }
        let status =
            fs::read_to_string(format!("/proc/{}/status", peer.pid)).map_err(|_| denied())?;
        let eid = |name: &str| {
            status
                .lines()
                .find_map(|l| l.strip_prefix(name))?
                .split_ascii_whitespace()
                .nth(1)?
                .parse::<u32>()
                .ok()
        };
        let readback = fs::read(format!("/proc/{}/cgroup", peer.pid)).map_err(|_| denied())?;
        let mut expected = b"0::".to_vec();
        expected.extend(&cgroup);
        expected.push(b'\n');
        if eid("Uid:") != Some(peer.uid)
            || eid("Gid:") != Some(peer.gid)
            || readback != expected
            || bus.invocation(&path)? != invocation
            || bus.triv::<u32>(&path, SERVICE, c"MainPID", b'u')? != peer.pid as u32
            || !peer.alive()
        {
            return Err(denied());
        }
        Ok(Standing {
            generation: invocation,
            pid: peer.pid,
            uid: peer.uid,
            gid: peer.gid,
            cgroup,
        })
    }
    pub(super) fn still_current(&self, peer: &Peer, previous: &Standing) -> bool {
        self.observe(peer).is_ok_and(|s| &s == previous)
    }
}

struct Library(NonNull<c_void>);
// Symbols remain loaded for the entire owner lifetime. Each observation has a
// separate bus and message; no mutable sd-bus connection is shared.
unsafe impl Send for Library {}
unsafe impl Sync for Library {}
impl Library {
    fn open() -> Result<Self> {
        NonNull::new(unsafe {
            libc::dlopen(
                c"libsystemd.so.0".as_ptr(),
                libc::RTLD_NOW | libc::RTLD_LOCAL,
            )
        })
        .map(Self)
        .ok_or_else(denied)
    }
    unsafe fn symbol<T: Copy>(&self, name: &CStr) -> Result<T> {
        let raw = unsafe { libc::dlsym(self.0.as_ptr(), name.as_ptr()) };
        if raw.is_null() || std::mem::size_of::<T>() != std::mem::size_of_val(&raw) {
            return Err(denied());
        }
        // SAFETY: callers provide a symbol's exact installed sd-bus C ABI.
        Ok(unsafe { std::mem::transmute_copy(&raw) })
    }
}
impl Drop for Library {
    fn drop(&mut self) {
        unsafe {
            libc::dlclose(self.0.as_ptr());
        }
    }
}

macro_rules! api {
    ($($field:ident : $sig:ty),+ $(,)?) => {
        struct Api { _library: Library, $($field: $sig),+ }
        impl Api {
            fn open() -> Result<Self> {
                let library = Library::open()?;
                $(let $field = unsafe { library.symbol(CStr::from_bytes_with_nul(concat!(stringify!($field),"\0").as_bytes()).map_err(|_| denied())?)? };)+
                Ok(Self { _library: library, $($field),+ })
            }
        }
    };
}
api! {
    sd_bus_open_system: unsafe extern "C" fn(*mut BusPtr) -> c_int,
    sd_bus_unref: unsafe extern "C" fn(BusPtr) -> BusPtr,
    sd_bus_message_unref: unsafe extern "C" fn(MsgPtr) -> MsgPtr,
    sd_bus_set_method_call_timeout: unsafe extern "C" fn(BusPtr, u64) -> c_int,
    sd_bus_message_new_method_call: unsafe extern "C" fn(BusPtr,*mut MsgPtr,Str,Str,Str,Str) -> c_int,
    sd_bus_message_set_auto_start: unsafe extern "C" fn(MsgPtr,c_int) -> c_int,
    sd_bus_message_set_allow_interactive_authorization: unsafe extern "C" fn(MsgPtr,c_int) -> c_int,
    sd_bus_message_append_basic: unsafe extern "C" fn(MsgPtr,c_char,*const c_void) -> c_int,
    sd_bus_call: unsafe extern "C" fn(BusPtr,MsgPtr,u64,*mut c_void,*mut MsgPtr) -> c_int,
    sd_bus_message_read_basic: unsafe extern "C" fn(MsgPtr,c_char,*mut c_void) -> c_int,
    sd_bus_message_read_array: unsafe extern "C" fn(MsgPtr,c_char,*mut *const c_void,*mut usize) -> c_int,
    sd_bus_get_property: unsafe extern "C" fn(BusPtr,Str,Str,Str,Str,*mut c_void,*mut MsgPtr,Str) -> c_int,
    sd_bus_get_property_string: unsafe extern "C" fn(BusPtr,Str,Str,Str,Str,*mut c_void,*mut *mut c_char) -> c_int,
    sd_bus_get_property_trivial: unsafe extern "C" fn(BusPtr,Str,Str,Str,Str,*mut c_void,c_char,*mut c_void) -> c_int,
}
struct Bus<'a>(&'a Api, NonNull<c_void>);
struct Message<'a>(&'a Api, NonNull<c_void>);
impl Drop for Bus<'_> {
    fn drop(&mut self) {
        unsafe {
            (self.0.sd_bus_unref)(self.1.as_ptr());
        }
    }
}
impl Drop for Message<'_> {
    fn drop(&mut self) {
        unsafe {
            (self.0.sd_bus_message_unref)(self.1.as_ptr());
        }
    }
}
impl Api {
    fn bus(&self) -> Result<Bus<'_>> {
        let mut p = ptr::null_mut();
        check(unsafe { (self.sd_bus_open_system)(&mut p) })?;
        let bus = Bus(self, NonNull::new(p).ok_or_else(denied)?);
        check(unsafe { (self.sd_bus_set_method_call_timeout)(bus.1.as_ptr(), 350000) })?;
        Ok(bus)
    }
}
impl Bus<'_> {
    fn lookup_by_pidfd(&self, fd: RawFd) -> Result<(CString, CString, [u8; 16])> {
        let api = self.0;
        let mut req = ptr::null_mut();
        check(unsafe {
            (api.sd_bus_message_new_method_call)(
                self.1.as_ptr(),
                &mut req,
                OWNER.as_ptr(),
                MANAGER.as_ptr(),
                MANAGER_IF.as_ptr(),
                c"GetUnitByPIDFD".as_ptr(),
            )
        })?;
        let req = Message(api, NonNull::new(req).ok_or_else(denied)?);
        let mut reply = ptr::null_mut();
        let r = req.1.as_ptr();
        unsafe {
            check((api.sd_bus_message_set_auto_start)(r, 0))?;
            check((api.sd_bus_message_set_allow_interactive_authorization)(
                r, 0,
            ))?;
            // Type h carries the same open pidfd over SCM_RIGHTS to systemd.
            check((api.sd_bus_message_append_basic)(
                r,
                b'h' as c_char,
                (&fd as *const RawFd).cast(),
            ))?;
            check((api.sd_bus_call)(
                self.1.as_ptr(),
                r,
                350000,
                ptr::null_mut(),
                &mut reply,
            ))?;
        }
        let reply = Message(api, NonNull::new(reply).ok_or_else(denied)?);
        Ok((
            reply.string(b'o')?,
            reply.string(b's')?,
            reply.generation()?,
        ))
    }
    fn invocation(&self, path: &CStr) -> Result<[u8; 16]> {
        let mut r = ptr::null_mut();
        check(unsafe {
            (self.0.sd_bus_get_property)(
                self.1.as_ptr(),
                OWNER.as_ptr(),
                path.as_ptr(),
                UNIT.as_ptr(),
                c"InvocationID".as_ptr(),
                ptr::null_mut(),
                &mut r,
                c"ay".as_ptr(),
            )
        })?;
        Message(self.0, NonNull::new(r).ok_or_else(denied)?).generation()
    }
    fn string(&self, path: &CStr, iface: &CStr, name: &CStr) -> Result<CString> {
        let mut p = ptr::null_mut();
        check(unsafe {
            (self.0.sd_bus_get_property_string)(
                self.1.as_ptr(),
                OWNER.as_ptr(),
                path.as_ptr(),
                iface.as_ptr(),
                name.as_ptr(),
                ptr::null_mut(),
                &mut p,
            )
        })?;
        let p = NonNull::new(p).ok_or_else(denied)?;
        let value = unsafe { CStr::from_ptr(p.as_ptr()).to_owned() };
        unsafe {
            libc::free(p.as_ptr().cast());
        }
        Ok(value)
    }
    fn triv<T: Default>(&self, path: &CStr, iface: &CStr, name: &CStr, tag: u8) -> Result<T> {
        let mut v = T::default();
        // The only instantiated calls are u32 for D-Bus u and c_int for b.
        check(unsafe {
            (self.0.sd_bus_get_property_trivial)(
                self.1.as_ptr(),
                OWNER.as_ptr(),
                path.as_ptr(),
                iface.as_ptr(),
                name.as_ptr(),
                ptr::null_mut(),
                tag as c_char,
                (&mut v as *mut T).cast(),
            )
        })?;
        Ok(v)
    }
}
impl Message<'_> {
    fn string(&self, tag: u8) -> Result<CString> {
        let mut p: Str = ptr::null();
        check(unsafe {
            (self.0.sd_bus_message_read_basic)(
                self.1.as_ptr(),
                tag as c_char,
                (&mut p as *mut Str).cast(),
            )
        })?;
        if p.is_null() {
            return Err(denied());
        }
        Ok(unsafe { CStr::from_ptr(p).to_owned() })
    }
    fn generation(&self) -> Result<[u8; 16]> {
        let mut p = ptr::null();
        let mut n = 0usize;
        check(unsafe {
            (self.0.sd_bus_message_read_array)(self.1.as_ptr(), b'y' as c_char, &mut p, &mut n)
        })?;
        if n != 16 || p.is_null() {
            return Err(denied());
        }
        let mut a = [0; 16];
        a.copy_from_slice(unsafe { std::slice::from_raw_parts(p.cast(), 16) });
        Ok(a)
    }
}
