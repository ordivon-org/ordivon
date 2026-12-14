"""Real equipment proposal -> PyArrow producer -> independent Artifact readers."""

from __future__ import annotations

import hashlib
import json
import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ordivon_studio.equipment import compile_operation

MEDIA = Path(__file__).resolve().parents[1]
CONTRACT = (
    MEDIA.parent / "artifact/artifact-delivery/shadow-contracts/dataset-parquet-flat-smoke-r1.json"
)


class PublicationBoundary(unittest.TestCase):
    def test_rejects_partial_writer_and_failed_or_mismatched_receipts(self):
        publish = runpy.run_path(str(MEDIA / "scripts/produce-parquet.py"))["publish"]
        contract = b"{}"
        sha = lambda data: hashlib.sha256(data).hexdigest()
        ok = {
            "status": "PASS",
            "contract": {"sha256": sha(contract)},
            "artifact": {"sha256": sha(b"candidate")},
        }

        def partial(stream):
            stream.write(b"partial")
            raise OSError("injected write failure")

        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "prior.parquet"
            output.write_bytes(b"prior")
            with self.assertRaises(OSError):
                publish(output, contract, partial)
            self.assertEqual(output.read_bytes(), b"prior")
            self.assertEqual(list(output.parent.iterdir()), [output])
            for code, report in (
                (1, ok),
                (0, dict(ok, status="FAIL")),
                (0, dict(ok, artifact={"sha256": sha(b"wrong")})),
                (0, dict(ok, contract={"sha256": sha(b"wrong")})),
            ):
                response = subprocess.CompletedProcess([], code, json.dumps(report))
                with (
                    self.subTest(code=code, report=report),
                    mock.patch("subprocess.run", return_value=response),
                    self.assertRaises(ValueError),
                ):
                    publish(output, contract, lambda stream: stream.write(b"candidate"))
                self.assertEqual(output.read_bytes(), b"prior")
                self.assertEqual(list(output.parent.iterdir()), [output])


class ParquetPublication(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for tool in (
            "/opt/ordivon/external/pyarrow/25.0.1/python",
            "/opt/ordivon/external/duckdb/1.5.5-1/duckdb",
        ):
            if not Path(tool).is_file():
                self.skipTest(f"native dataset dependency unavailable: {tool}")
        self.contract = json.loads(CONTRACT.read_bytes())
        self.schema = root / "contract.json"
        self.rows = root / "rows.json"
        self.output = root / "test space" / "data.parquet"
        self.output.parent.mkdir()
        self.plan = compile_operation(
            "pyarrow",
            "dataset.export.parquet",
            {"output": str(self.output), "schema": str(self.schema), "rows": str(self.rows)},
        )
        self.row = {"id": 1, "name": "测试", "score": None, "active": False}

    def write(self, rows, *, success, **env):
        self.schema.write_text(json.dumps(self.contract))
        self.rows.write_text(json.dumps(rows))
        before = self.digest()
        result = subprocess.run(
            [self.plan.executable, *self.plan.args],
            cwd=self.output.parent,
            env={**os.environ, **dict(self.plan.environment), **env},
            capture_output=True,
            text=True,
            timeout=30,
        )
        after = self.digest()
        self.assertEqual(set(self.output.parent.iterdir()), {self.output} if after else set())
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIsNotNone(after)
            self.assertNotEqual(after, before)
        else:
            self.assertEqual(after, before, result.stderr)
            self.assertNotEqual(result.returncode, 0)
        return result

    def digest(self):
        if self.output.exists():
            return hashlib.sha256(self.output.read_bytes()).digest()
        return None

    def test_qualified_replacement_and_no_partial_first_publish(self):
        self.write([self.row, self.row], success=False)
        self.write([self.row], success=True)
        self.write([self.row, dict(self.row, id=2)], success=True)
        self.write([dict(self.row, id=None)], success=False)
        self.write([self.row, self.row], success=False)
        self.write([], success=False)
        self.write([self.row], success=False, ARTIFACT_DUCKDB="/does/not/exist")
        self.write([self.row], success=False, ARTIFACT_PYARROW_PYTHON="/does/not/exist")

    def test_nullability_is_a_boolean_not_truthiness(self):
        for invalid in ("false", "0", 0, 1, None):
            with self.subTest(nullable=invalid):
                self.contract["columns"][0]["nullable"] = invalid
                self.write([self.row], success=False)
