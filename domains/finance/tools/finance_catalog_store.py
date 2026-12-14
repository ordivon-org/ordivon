"""Atomic file publication. The scheduled writer owns mutation, readers open snapshots."""

from __future__ import annotations

import fcntl
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from finance_catalog_state import Snapshot
from pydantic import ValidationError

StorageState = Literal["AVAILABLE", "UNINITIALIZED", "CORRUPT", "UNREADABLE"]


def catalog_path() -> Path:
    return Path(
        os.getenv("ORDIVON_FINANCE_CATALOG", "/var/lib/ordivon-finance-catalog/catalog.json")
    )


def read_snapshot(path: Path) -> tuple[Snapshot, StorageState]:
    try:
        return Snapshot.model_validate_json(path.read_bytes()), "AVAILABLE"
    except FileNotFoundError:
        return Snapshot(), "UNINITIALIZED"
    except ValidationError:
        return Snapshot(), "CORRUPT"
    except OSError:
        return Snapshot(), "UNREADABLE"


@contextmanager
def writer_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def publish(path: Path, snapshot: Snapshot) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".catalog-", delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(snapshot.model_dump_json().encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp, path)
            folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        finally:
            temp.unlink(missing_ok=True)
