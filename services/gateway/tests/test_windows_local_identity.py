from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from ordivon_gateway.security.access_auth import AccessAuthError, _read_private_token_file

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging/windows/materialize_credentials.ps1"


@unittest.skipUnless(os.name == "nt", "native Windows private identity")
@unittest.skipUnless(
    os.environ.get("ORDIVON_GATEWAY_WINDOWS_SCM_TEST") == "1",
    "ORDIVON_GATEWAY_WINDOWS_SCM_TEST=1 requires SCM fixture creation",
)
class WindowsLocalIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import win32con
        import win32service as scm

        cls.service = f"OrdivonGatewayFixture{uuid4().hex}"
        manager = scm.OpenSCManager(None, None, scm.SC_MANAGER_CREATE_SERVICE)
        cls.addClassCleanup(scm.CloseServiceHandle, manager)
        # Only a stopped service identity is needed. No image is installed or started.
        image = Path(os.environ["SystemRoot"]) / "System32" / f"{cls.service}.exe"
        service = scm.CreateService(
            manager,
            cls.service,
            cls.service,
            win32con.DELETE,
            scm.SERVICE_WIN32_OWN_PROCESS,
            scm.SERVICE_DISABLED,
            scm.SERVICE_ERROR_NORMAL,
            f'"{image}"',
            None,
            0,
            None,
            r"NT AUTHORITY\LocalService",
            None,
        )
        cls.addClassCleanup(scm.CloseServiceHandle, service)
        cls.addClassCleanup(scm.DeleteService, service)

    def test_generated_identity_is_private_and_readable_by_gateway(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            prefix = Path(temporary)
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "RemoteSigned",
                    "-File",
                    str(SCRIPT),
                    "-Prefix",
                    str(prefix),
                    "-ServiceName",
                    self.service,
                    "-CreateLocalServiceBearer",
                ],
                capture_output=True,
                encoding="mbcs",
            )
            self.assertEqual(result.returncode, 0, "credential owner helper failed")
            receipt = json.loads(result.stdout.lstrip("\ufeff"))
            self.assertEqual(len(receipt["credentials"]), 1)
            self.assertEqual(receipt["credentials"][0]["label"], "local-service-bearer")
            credential = prefix / "credentials/local-service-bearer"
            with patch.dict(os.environ, {"ORDIVON_GATEWAY_WINDOWS_SERVICE_NAME": self.service}):
                value = _read_private_token_file(str(credential))
                self.assertEqual(len(value), 64)
                self.assertTrue(all(c in "0123456789abcdef" for c in value))
                # Windows mode bits cannot prove a DACL. A broad explicit ACE must fail.
                result = subprocess.run(
                    ["icacls.exe", str(credential), "/grant", "*S-1-1-0:(R)"],
                    capture_output=True,
                )
                self.assertEqual(result.returncode, 0)
                with self.assertRaises(AccessAuthError):
                    _read_private_token_file(str(credential))

    def test_locked_source_failure_removes_private_temporary_file(self) -> None:
        import win32con
        import win32file

        with tempfile.TemporaryDirectory() as temporary:
            prefix = Path(temporary)
            source = prefix / "source-fixture"
            source.write_text("test-only-value-" * 4)
            handle = win32file.CreateFile(
                str(source),
                win32con.GENERIC_READ,
                0,
                None,
                win32con.OPEN_EXISTING,
                win32con.FILE_ATTRIBUTE_NORMAL,
                None,
            )
            try:
                command = [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "RemoteSigned",
                    "-File",
                    str(SCRIPT),
                    "-Prefix",
                    str(prefix),
                    "-ServiceName",
                    self.service,
                    "-HostBearerSource",
                    str(source),
                ]
                result = subprocess.run(command, capture_output=True)
            finally:
                handle.Close()
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((prefix / "credentials").is_dir())
            self.assertFalse(list((prefix / "credentials").glob(".host-bearer.tmp-*")))
            self.assertFalse((prefix / "credentials/host-bearer").exists())
            retry = subprocess.run(command, capture_output=True)
            self.assertEqual(retry.returncode, 0, "same source must succeed after unlock")
            self.assertEqual((prefix / "credentials/host-bearer").read_bytes(), source.read_bytes())


if __name__ == "__main__":
    unittest.main()
