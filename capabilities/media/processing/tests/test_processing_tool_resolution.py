from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

MEDIA = Path(__file__).resolve().parents[2]
PROCESSING = MEDIA / "processing"


class ProcessingOwnerToolResolutionTests(unittest.TestCase):
    def test_tool_wrappers_use_media_owner_uv_not_host_uv(self) -> None:
        # Execute the whole wrapper, replacing only the final exec boundary.
        # Actual provider execution is covered by the native smoke suite.
        cases = (
            ("otiotool-pinned.sh", "opentimelineio==0.18.1", "otiotool", "3.13"),
            ("ttconv-pinned.sh", "ttconv==1.2.3", "tt", ""),
        )
        arguments = ["--help", "two words", ""]
        for script, package, command, python in cases:
            with self.subTest(script=script), tempfile.TemporaryDirectory() as temp:
                capture = Path(temp) / "capture-exec.sh"
                capture.write_text(
                    'exec() { printf "%s\\0" "${UV_PYTHON-}" "$@"; exit 0; }\n',
                    encoding="utf-8",
                )
                env = dict(os.environ, BASH_ENV=str(capture))
                env.pop("UV_PYTHON", None)
                proc = subprocess.run(
                    ["/usr/bin/bash", str(PROCESSING / "bin" / script), *arguments],
                    cwd=temp,
                    env=env,
                    capture_output=True,
                    timeout=8,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                expected = [
                    python,
                    "/usr/bin/mise",
                    "-C",
                    str(MEDIA),
                    "exec",
                    "--",
                    "uv",
                    "tool",
                    "run",
                    "--from",
                    package,
                    command,
                    *arguments,
                ]
                self.assertEqual(proc.stdout, b"".join(os.fsencode(arg) + b"\0" for arg in expected))


if __name__ == "__main__":
    unittest.main()
