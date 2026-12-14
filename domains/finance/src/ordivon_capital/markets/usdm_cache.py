import sqlite3
from enum import Enum
from pathlib import Path
from typing import Literal


class Cache(Enum):
    TAPE_CREATE = ("tape.sqlite", "rwc", 5)
    TAPE_READ = ("tape.sqlite", "ro", 3)
    TAPE_UPDATE = ("tape.sqlite", "rw", 4)
    PRINTS_CREATE = ("prints.sqlite", "rwc", 2)
    PRINTS_READ = ("prints.sqlite", "ro", 2)
    PRINTS_WORKER = ("prints.sqlite", "rwc", 3)

    def connect(self, root: Path) -> sqlite3.Connection:
        name: Literal["tape.sqlite", "prints.sqlite"]
        mode: Literal["ro", "rw", "rwc"]
        name, mode, timeout = self.value
        path = root.resolve() / name
        if path.is_symlink():
            raise ValueError("CACHE_PATH")
        return sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=timeout)
