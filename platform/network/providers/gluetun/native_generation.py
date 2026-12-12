"""Immutable generation materialization for the existing native recovery timer.

No process of its own. Mutable recovery state remains outside the release tree.
"""
from __future__ import annotations
import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path("/usr/local/libexec/network-v2/gluetun-native")
RELEASE_LOCK = Path("/run/network-v2-gluetun-native-release.lock")
TOKEN = re.compile(r"[a-f0-9]{64}")
SVC_NAME = "network-v2-gluetun-owned-reconcile.service"
TIMER_NAME = "network-v2-gluetun-owned-reconcile.timer"
UNIT_DIR = Path("/etc/systemd/system")
PENDING_PUT = Path("/run/network-v2-gluetun-native-pending-put")
EFFECT_LOCK = Path("/run/network-v2-gluetun-native-switch.lock")
RECEIPT_LIMIT = 1048576

def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()

def digest(buf):
    return hashlib.sha256(buf).hexdigest()

def directory_sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def atomic_file(path, data, mode=0o644, *, owner=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            if owner is not None:
                os.fchown(f.fileno(), *owner)
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
            os.replace(temp, path)
            directory_sync(path.parent)
        finally:
            temp.unlink(missing_ok=True)

def relative(text):
    p = Path(text)
    if p.is_absolute() or not p.parts or ".." in p.parts or p.name == "manifest.json":
        raise ValueError("Illegal recovery payload path")
    return p

class GenerationStore:
    def __init__(self, root=ROOT, lock_file=RELEASE_LOCK):
        self.root = Path(root)
        self.lock_file = Path(lock_file)
        self.generations = self.root / "generations"
        self.publication = self.root / ".publication.json"

    @contextlib.contextmanager
    def lock(self, *, exclusive, wait=False):
        fd = os.open(self.lock_file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(fd, mode if wait else mode | fcntl.LOCK_NB)
            yield fd
        finally:
            os.close(fd)

    def setup(self):
        for p in (self.root, self.generations):
            p.mkdir(mode=0o755, exist_ok=True)
            if p.is_symlink() or not p.is_dir():
                raise ValueError("Unexpected native recovery directory")

    def verify(self, snapshot, token):
        if not TOKEN.fullmatch(token) or snapshot.is_symlink() or not snapshot.is_dir():
            raise ValueError("Invalid recovery generation")
        paths = list(snapshot.rglob("*"))
        if any(p.is_symlink() or not (p.is_dir() or p.is_file()) for p in paths):
            raise ValueError("Invalid recovery generation tree")
        raw = (snapshot / "manifest.json").read_bytes()
        if digest(raw) != token:
            raise ValueError("Recovery generation manifest digest mismatch")
        manifest = json.loads(raw)
        found = {p.relative_to(snapshot).as_posix() for p in paths if p.is_file()}
        if not manifest or found != set(manifest) | {"manifest.json"}:
            raise ValueError("Incomplete recovery generation")
        for k, h in manifest.items():
            if digest((snapshot / relative(k)).read_bytes()) != h:
                raise ValueError("Recovery generation payload digest mismatch")
        return snapshot

    def stage(self, files):
        self.setup()
        m = {relative(k).as_posix(): digest(v) for k, v in files.items()}
        token = digest(canonical(m))
        snapshot = self.generations / token
        if snapshot.exists():
            self.verify(snapshot, token)
            return token
        temp = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.generations))
        try:
            for k, v in files.items():
                target = temp / relative(k)
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_file(target, v, 0o444)
            atomic_file(temp / "manifest.json", canonical(m), 0o444)
            self.verify(temp, token)
            os.chmod(temp, 0o755)
            for directory, _, _ in os.walk(temp, topdown=False):
                directory_sync(directory)
            os.replace(temp, snapshot)
            directory_sync(self.generations)
        finally:
            if temp.exists():
                shutil.rmtree(temp)
        return token

    def token(self):
        try:
            return (self.root / "active").read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return None

    def snapshot(self):
        token = self.token()
        if token is None:
            raise ValueError("No published recovery generation")
        return self.verify_generation(token)

    def verify_generation(self, token):
        # Named immutable content can be verified separately from publication.
        if not TOKEN.fullmatch(token):
            raise ValueError("Invalid recovery generation")
        if self.generations.is_symlink() or self.root.is_symlink():
            raise ValueError("Invalid recovery root")
        return self.verify(self.generations / token, token)

    def activate(self, token):
        self.verify(self.generations / token, token)
        atomic_file(self.root / "active", (token + "\n").encode("ascii"))

    def restore_pointer(self, previous):
        if previous is not None:
            self.activate(previous)
        else:
            (self.root / "active").unlink(missing_ok=True)
            directory_sync(self.root)

def read_preimage(path: Path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > RECEIPT_LIMIT:
            raise ValueError("Unexpected native release preimage")
        data = stream.read(RECEIPT_LIMIT + 1)
        if len(data) > RECEIPT_LIMIT:
            raise ValueError("Native release preimage exceeds receipt limit")
        return data, stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid


def restore_preimage(path: Path, saved):
    if saved is None:
        if os.path.lexists(path):
            path.unlink()
            directory_sync(path.parent)
        return
    data, mode, uid, gid = saved
    atomic_file(path, data, mode, owner=(uid, gid))


def write_publication(store, saved):
    files = [None if item is None else [base64.b64encode(item[0]).decode("ascii"), *item[1:]]
             for item in saved]
    contents = canonical({"version": 1, "preimages": files})
    if len(contents) > RECEIPT_LIMIT:
        raise ValueError("Native release preimages exceed receipt limit")
    atomic_file(store.publication, contents, 0o600)


def read_publication(store):
    item = read_preimage(store.publication)
    if item is None:
        return None
    raw, mode, uid, _ = item
    if mode != 0o600 or uid != 0:
        raise ValueError("Native release receipt must be root private")
    document = json.loads(raw)
    if (not isinstance(document, dict) or set(document) != {"version", "preimages"}
            or type(document["version"]) is not int or document["version"] != 1
            or not isinstance(document["preimages"], list) or len(document["preimages"]) != 4):
        raise ValueError("Invalid native release receipt")
    result = []
    for entry in document["preimages"]:
        if entry is None:
            result.append(None)
            continue
        if (not isinstance(entry, list) or len(entry) != 4 or not isinstance(entry[0], str)
                or any(type(v) is not int or v < 0 for v in entry[1:])
                or entry[1] > 0o7777 or any(v >= 2**32 - 1 for v in entry[2:])):
            raise ValueError("Invalid native release preimage metadata")
        result.append((base64.b64decode(entry[0], validate=True), *entry[1:]))
    return result


def finish_publication(store):
    store.publication.unlink()
    directory_sync(store.root)


def systemctl(*argv):
    return subprocess.run(["/usr/bin/systemctl", *argv], check=True,
                          capture_output=True, text=True, timeout=25).stdout.strip()


def drain_recovery_service(command=systemctl):
    deadline = time.monotonic() + 15
    while command("show", SVC_NAME, "-p", "ActiveState", "--value") not in ("inactive", "failed"):
        if time.monotonic() >= deadline:
            raise ValueError("Recovery service has not drained")
        time.sleep(0.25)


def restore_release(preimages, command=systemctl):
    # Restore the pointer and units before retiring the boot recovery entry.
    for path, saved in reversed(preimages.items()):
        restore_preimage(path, saved)
    command("daemon-reload")


def resume_recovery_timer(command=systemctl):
    command("start", TIMER_NAME)
    if command("show", TIMER_NAME, "-p", "ActiveState", "--value") != "active":
        raise ValueError("Recovery timer did not resume")


def rollback_publication(store, *, from_timer=False):
    if not os.path.lexists(store.publication):
        return False
    with store.lock(exclusive=True, wait=not from_timer):
        saved = read_publication(store)
        if saved is None:
            return False
        if from_timer and systemctl("show", SVC_NAME, "-p", "ControlPID", "--value") != str(os.getpid()):
            raise ValueError("Publication condition is outside the reconcile service")
        launcher = store.root / "native_generation.py"
        pointer = store.root / "active"
        paths = (launcher, UNIT_DIR / SVC_NAME, UNIT_DIR / TIMER_NAME, pointer)
        if saved[-1] is not None:
            store.verify_generation(saved[-1][0].decode("ascii").strip())
        systemctl("stop", TIMER_NAME)
        if not from_timer:
            drain_recovery_service()
        fd = os.open(EFFECT_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            restore_release(dict(zip(paths, saved, strict=True)), systemctl)
            if saved[-1] is not None or not os.path.lexists(PENDING_PUT):
                resume_recovery_timer(systemctl)
            finish_publication(store)
        finally:
            os.close(fd)
    return True


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--recover", action="store_true")
    modes.add_argument("--recover-publication", action="store_true", help=argparse.SUPPRESS)
    modes.add_argument("--rollback-install", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    store = GenerationStore()
    try:
        if args.recover_publication or args.rollback_install:
            restored = rollback_publication(store, from_timer=args.recover_publication)
            # A condition running from the replaced unit skips this invocation.
            return int(args.recover_publication and restored)
        with store.lock(exclusive=False) as fd:
            if os.path.lexists(store.publication):
                raise ValueError("Native release publication is unfinished")
            script = store.snapshot() / "native_switch.py"
            # The new Python process holds the shared flock until it terminates.
            os.set_inheritable(fd, True)
            env = os.environ | {"ORDIVON_GLUE_RELEASE_LOCK_FD": str(fd), "PYTHONDONTWRITEBYTECODE": "1"}
            os.execve("/usr/bin/python3", ["/usr/bin/python3", "-B", str(script), "--recover"], env)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"standing": "HOLD_NATIVE_RECOVERY_GENERATION_UNAVAILABLE",
                          "effectAttempted": False, "reasonClass": type(exc).__name__}))
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
