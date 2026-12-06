"""Immutable generation materialization for the existing native recovery timer.

No process of its own. Mutable recovery state remains outside the release tree.
"""
from __future__ import annotations
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

ROOT = Path("/usr/local/libexec/network-v2/gluetun-native")
RELEASE_LOCK = Path("/run/network-v2-gluetun-native-release.lock")
TOKEN = re.compile(r"[a-f0-9]{64}")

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

    @contextlib.contextmanager
    def lock(self, *, exclusive):
        fd = os.open(self.lock_file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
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

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--recover", action="store_true", required=True)
    parser.parse_args()
    store = GenerationStore()
    try:
        with store.lock(exclusive=False) as fd:
            script = store.snapshot() / "native_switch.py"
            # The new Python process holds the shared flock until it terminates.
            os.set_inheritable(fd, True)
            env = os.environ | {"ORDIVON_GLUE_RELEASE_LOCK_FD": str(fd), "PYTHONDONTWRITEBYTECODE": "1"}
            os.execve("/usr/bin/python3", ["/usr/bin/python3", "-B", str(script), "--recover"], env)
    except (OSError, ValueError) as exc:
        print(json.dumps({"standing": "HOLD_NATIVE_RECOVERY_GENERATION_UNAVAILABLE",
                          "effectAttempted": False, "reasonClass": type(exc).__name__}))
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
