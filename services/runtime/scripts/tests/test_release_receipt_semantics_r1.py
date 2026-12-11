"""Read-only receipt contract tests against the existing Runtime Release owner.

Uses unittest, which is the native Runtime owner CI discovery contract.
No pytest dependency, duplicate receipt implementation or deployment side effects.
"""

from __future__ import annotations

import itertools
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "ordivon-runtime-deploy"
sys.path.insert(0, str(SCRIPT.parent))
try:
    RECEIPT_READ = runpy.run_path(str(SCRIPT))["existing_structured_release_result"]
finally:
    sys.path.remove(str(SCRIPT.parent))


def request() -> dict[str, object]:
    return {
        "contract": "release-v1",
        "effectId": "e" * 64,
        "requestDigest": "runtime-release-v1:sha256:" + "a" * 64,
    }


def make_receipt(root: Path, *, terminal: bool = True) -> Path:
    receipt = root / ("effect-" + "e" * 64)
    receipt.mkdir()
    (receipt / "effect-request.json").write_text(json.dumps(request()), encoding="utf-8")
    if terminal:
        (receipt / "result.json").write_text(
            json.dumps({"releaseEffect": request(), "status": "deployed"}),
            encoding="utf-8",
        )
    return receipt


def receipt_bytes(root: Path) -> dict[str, bytes]:
    receipt = root / ("effect-" + "e" * 64)
    return {path.name: path.read_bytes() for path in receipt.iterdir() if path.is_file()}


class ReleaseReceiptSemanticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)

    def test_shared_receipt_reader_does_not_require_posix_lock_module(self) -> None:
        # Run a fresh interpreter so a cached import cannot hide the platform
        # dependency. Lock-taking calls must still fail before creating paths.
        receipt = make_receipt(self.root)
        before = receipt_bytes(self.root)
        code = '''
import json
import runpy
import sys
from pathlib import Path
sys.modules["fcntl"] = None
script, root = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(script.parent))
owner = runpy.run_path(str(script))
receipt = root / ("effect-" + "e" * 64)
request = json.loads((receipt / "effect-request.json").read_text(encoding="utf-8"))
assert owner["existing_structured_release_result"](receipt, request)["replayed"] is True
lock = root / "not-created" / "operator.lock"
for acquire in (
    lambda: owner["exclusive_lock"](lock).__enter__(),
    lambda: owner["acquire_exclusive_admission_fence"](lock),
):
    try:
        acquire()
    except ModuleNotFoundError as error:
        assert error.name == "fcntl"
    else:
        raise AssertionError("POSIX lock must not silently succeed without fcntl")
    assert not lock.parent.exists()
'''
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, str(SCRIPT), str(self.root)],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(receipt_bytes(self.root), before)

    def test_missing_receipt_is_not_claimed_successful(self) -> None:
        self.assertIsNone(RECEIPT_READ(self.root / "absent", request()))

    def test_exact_replay_preserves_historical_receipt_bytes(self) -> None:
        receipt = make_receipt(self.root)
        before = receipt_bytes(self.root)
        self.assertEqual(
            RECEIPT_READ(receipt, request()),
            {"releaseEffect": request(), "status": "deployed", "replayed": True},
        )
        self.assertEqual(receipt_bytes(self.root), before)

    def test_bounded_receipt_state_machine_all_60_combinations(self) -> None:
        """2 dirs x 3 request files x 2 intents x 5 terminal forms.

        Bounded owner-source check, not a claim of physical exactly-once.
        """
        variants = itertools.product(
            ("safe", "symlink"),
            ("valid", "missing", "symlink"),
            ("same", "changed"),
            ("matching", "missing", "different", "scalar", "symlink"),
        )
        visited = 0
        accepted = 0
        for directory, req_file, intent, terminal in variants:
            with self.subTest(directory=directory, request=req_file, intent=intent, terminal=terminal):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    receipt = make_receipt(root)
                    request_file = receipt / "effect-request.json"
                    terminal_file = receipt / "result.json"
                    if req_file == "missing":
                        request_file.unlink()
                    elif req_file == "symlink":
                        target = root / "request-content.json"
                        target.write_bytes(request_file.read_bytes())
                        request_file.unlink()
                        request_file.symlink_to(target)
                    if terminal == "missing":
                        terminal_file.unlink()
                    elif terminal == "different":
                        terminal_file.write_text(
                            json.dumps({"releaseEffect": {**request(), "effectId": "f" * 64}}),
                            encoding="utf-8",
                        )
                    elif terminal == "scalar":
                        terminal_file.write_text("null", encoding="utf-8")
                    elif terminal == "symlink":
                        target = root / "terminal-content.json"
                        target.write_bytes(terminal_file.read_bytes())
                        terminal_file.unlink()
                        terminal_file.symlink_to(target)
                    if directory == "symlink":
                        link = root / "receipt-link"
                        link.symlink_to(receipt, target_is_directory=True)
                        receipt = link
                    expected = request()
                    if intent == "changed":
                        expected["requestDigest"] = "runtime-release-v1:sha256:" + "b" * 64
                    before = receipt_bytes(root)
                    # Preserve the existing refusal categories without fixing
                    # the internal order of checks for multiply-invalid inputs.
                    obligations = (
                        (directory == "safe", "not a safe directory"),
                        (req_file == "valid", "lacks its effect request"),
                        (intent == "same", "different release request"),
                        (terminal != "missing", "reconcile it instead of repeating apply"),
                        (terminal != "symlink", "terminal result is unsafe"),
                        (terminal != "scalar", "terminal result is invalid"),
                        (terminal != "different", "does not match its effect request"),
                    )
                    rejections = [reason for holds, reason in obligations if not holds]
                    if not rejections:
                        self.assertEqual(
                            RECEIPT_READ(receipt, expected),
                            {"releaseEffect": expected, "status": "deployed", "replayed": True},
                        )
                        accepted += 1
                    else:
                        with self.assertRaises(RuntimeError) as error:
                            RECEIPT_READ(receipt, expected)
                        self.assertTrue(any(reason in str(error.exception) for reason in rejections))
                    self.assertEqual(receipt_bytes(root), before)
                    visited += 1
        self.assertEqual(visited, 60)
        self.assertEqual(accepted, 1)
