"""Exercise the Rust writer through the existing independent Artifact CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ARTIFACT = Path(__file__).resolve().parents[2] / "artifact"
CONTRACT = ARTIFACT / "artifact-delivery/shadow-contracts/dataset-parquet-flat-smoke-r1.json"
VERIFIER = ARTIFACT / "scripts/artifact_dataset.py"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        schema = root / "schema.json"
        rows_file = root / "rows.json"
        output = root / "data.parquet"
        command = [
            str(binary), "--schema", str(schema),
            "--rows", str(rows_file), "--output", str(output),
        ]
        base = json.loads(CONTRACT.read_text())
        cases = {
            "existing_contract": [
                {"id": 2, "name": "beta", "score": None, "active": False},
                {"id": 1, "name": "alpha", "score": 1.25, "active": True},
                {"id": 3, "name": "gamma", "score": -4.5, "active": True},
            ],
            "decoder_batch_boundary": [
                {"id": i, "name": f"row-{i}", "score": None if i % 3 == 0 else i + 0.25,
                 "active": i % 2 == 0}
                for i in range(8193, 0, -1)
            ],
        }
        for label, rows in cases.items():
            contract = dict(base)
            if label == "decoder_batch_boundary":
                contract["minimumRows"] = len(rows)
                contract["maximumRows"] = len(rows)
            schema.write_text(json.dumps(contract))
            rows_file.write_text(json.dumps(rows))
            subprocess.run(command, check=True)
            report = root / f"{label}.json"
            subprocess.run(
                [sys.executable, str(VERIFIER), str(output), "--contract", str(schema),
                 "--evidence-directory", str(root / label), "--output", str(report)],
                check=True,
            )
            observed = json.loads(report.read_text())
            canonical = json.dumps(sorted(rows, key=lambda row: row["id"]), ensure_ascii=False,
                                   sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
            assert observed["status"] == "PASS", observed
            assert observed["readerAgreement"]["rowCount"] == len(rows), observed
            assert observed["readerAgreement"]["pyarrowRowsSha256"] == digest(canonical), observed
            assert observed["readerAgreement"]["duckdbRowsSha256"] == digest(canonical), observed
            print(json.dumps({"case": label, "rows": len(rows), "status": "PASS",
                              "sha256": digest(output.read_bytes())}))
        prior = digest(output.read_bytes())
        for bad in (
            [{"id": None, "name": "invalid", "score": None, "active": True}],
            [{"id": 1, "name": None, "score": None, "active": True}],
        ):
            rows_file.write_text(json.dumps(bad))
            result = subprocess.run(command, capture_output=True, check=False)
            assert result.returncode != 0, "non-nullable null accepted"
            assert digest(output.read_bytes()) == prior, "rejected input changed existing file"
        print(json.dumps({"non_nullable_rejections": 2, "existing_bytes_preserved": True}))


if __name__ == "__main__":
    main()
