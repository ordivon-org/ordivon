#!/usr/bin/env python3
"""Publish flat Parquet only after the existing Artifact verifier accepts the bytes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

MEDIA = Path(__file__).resolve().parents[1]
VERIFIER = MEDIA.parent / "artifact/scripts/artifact_dataset.py"


def verify(candidate: Path, contract: bytes) -> None:
    # Use Studio's already-materialized jsonschema environment, not the isolated
    # PyArrow writer interpreter. Both reader processes belong to Artifact.
    with tempfile.TemporaryDirectory(dir=candidate.parent) as scratch:
        snapshot = Path(scratch) / "contract.json"
        snapshot.write_bytes(contract)
        result = subprocess.run(
            [
                MEDIA / ".venv/bin/python",
                "-I",
                "-B",
                VERIFIER,
                candidate,
                "--contract",
                snapshot,
                "--evidence-directory",
                scratch,
            ],
            stdout=subprocess.PIPE,
            check=False,
        )
        report = json.loads(result.stdout)
        if result.returncode or report["status"] != "PASS":
            raise ValueError(f"Artifact rejected Parquet: {report.get('failures')}")
        with candidate.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if (
            report["artifact"]["sha256"] != digest
            or report["contract"]["sha256"] != hashlib.sha256(contract).hexdigest()
        ):
            raise ValueError("Artifact receipt does not match staged bytes or contract")


def publish(output: Path, contract: bytes, write: Callable[[BinaryIO], None]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=output.parent, prefix=".parquet-", suffix=".tmp")
    candidate = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            write(stream)
            stream.flush()
            os.fsync(stream.fileno())
        verify(candidate, contract)
        candidate.replace(output)
    except BaseException:
        candidate.unlink(missing_ok=True)
        raise


def main() -> int:
    import pyarrow as pa
    import pyarrow.parquet as pq

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("output", "schema", "rows"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    contract = args.schema.read_bytes()
    types = {
        "int64": pa.int64(),
        "string": pa.string(),
        "float64": pa.float64(),
        "boolean": pa.bool_(),
    }
    fields = []
    for col in json.loads(contract)["columns"]:
        if not isinstance(col["nullable"], bool):
            raise ValueError("nullable must be a JSON boolean")
        fields.append(pa.field(col["name"], types[col["type"]], nullable=col["nullable"]))
    table = pa.Table.from_pylist(json.loads(args.rows.read_bytes()), schema=pa.schema(fields))
    publish(
        args.output,
        contract,
        lambda stream: pq.write_table(table, stream, compression="zstd", version="2.6"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
