"""Exercise the three native single-file entrypoints without installing or executing a provider."""

import hashlib
import json
import runpy
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

PROVIDERS = Path(__file__).resolve().parents[1] / "workstation/providers"


def run_in_fixture() -> None:
    # In the child, redirect only the two Windows destinations. Keep the original
    # __main__, CLI, dataclass implementation, file operations and exit status.
    sys.argv = sys.argv[2:]
    entry = Path(sys.argv[0])
    sys.path.insert(0, str(entry.parents[1]))
    import single_file_materialization as owner

    build = owner.SingleFileProviderMaterializer

    def in_fixture(**kwargs):
        for field in ("root", "receipt"):
            relative = kwargs[field].relative_to("/mnt/c/ProgramData/Ordivon/Workstation/Providers")
            kwargs[field] = Path.cwd() / relative
        return build(**kwargs)

    def no_activation(event, args):
        if event in ("subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.startfile"):
            raise AssertionError("materialization must not launch a process")

    sys.addaudithook(no_activation)
    owner.SingleFileProviderMaterializer = in_fixture
    runpy.run_path(str(entry), run_name="__main__")


class ProviderCli(unittest.TestCase):
    def test_windows_wsl(self):
        self.check_provider(
            "windows_wsl",
            "WindowsWslProvider",
            "windows-wsl-provider",
            {"mutationCapabilityAdvertised": False},
        )

    def test_authority_validation(self):
        self.check_provider(
            "authority_validation",
            "AuthorityValidationProvider",
            "authority-validation-provider",
            {"issuesAuthority": False, "renewsAuthority": False},
        )

    def test_windows_wsl_service(self):
        self.check_provider(
            "windows_wsl_service",
            "WindowsWslServiceControlProvider",
            "windows-wsl-service-control-provider",
            {"targetNodeIds": ["linux-local"]},
        )

    def check_provider(self, provider: str, basename: str, slug: str, extra: dict[str, object]):
        root = Path(self.enterContext(TemporaryDirectory()))
        entry = root / "providers" / provider / "materialize.py"
        entry.parent.mkdir(parents=True)
        source = entry.with_name(f"{basename}.ps1")
        helper = "single_file_materialization.py"
        shutil.copyfile(PROVIDERS / helper, entry.parents[1] / helper)
        for path in (entry, source):
            shutil.copyfile(PROVIDERS / provider / path.name, path)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        target = root / basename / digest / source.name
        receipt = root / "receipts" / f"{slug}.json"
        common = {"schemaVersion": 1, "sourceSha256": f"sha256:{digest}", "target": str(target)}
        materialized = {
            **common,
            **extra,
            "kind": f"ordivon.workstation.{slug}-materialization",
            "targetSha256": f"sha256:{digest}",
        }
        status = common.copy()
        if provider == "windows_wsl":
            materialized["source"] = str(source)
            status["kind"] = f"ordivon.workstation.{slug}-status"

        def check_json(actual: bytes, expected: dict):
            # JSON booleans are not interchangeable with Python's 0/1.
            self.assertEqual(
                json.dumps(json.loads(actual), sort_keys=True), json.dumps(expected, sort_keys=True)
            )

        def invoke(*args: str, expected: dict | None = None, code: int = 0, error: bytes = b""):
            run = subprocess.run(
                [sys.executable, "-I", "-B", __file__, "--in-fixture", str(entry), *args],
                cwd=root,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(run.returncode, code, run.stderr)
            if expected is not None:
                self.assertFalse(run.stderr)
                check_json(run.stdout, expected)
            else:
                self.assertFalse(run.stdout)
                self.assertIn(error, run.stderr)

        invoke(code=2, error=b"command")
        invoke("status", expected={**status, "present": False, "matches": False})
        self.assertFalse(target.exists() or receipt.exists())
        for _ in range(2):
            invoke("materialize", expected=materialized)
            self.assertEqual(source.read_bytes(), target.read_bytes())
            check_json(receipt.read_bytes(), materialized)
        invoke("status", expected={**status, "present": True, "matches": True})
        committed = receipt.read_bytes()
        target.write_bytes(b"other bytes")
        invoke("status", expected={**status, "present": True, "matches": False})
        invoke("materialize", code=1, error=b"RuntimeError:")
        self.assertEqual(target.read_bytes(), b"other bytes")
        source.unlink()
        invoke("materialize", code=1, error=b"FileNotFoundError:")
        self.assertEqual(receipt.read_bytes(), committed)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--in-fixture"]:
        run_in_fixture()
    else:
        unittest.main()
