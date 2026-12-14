import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PROBE = Path(__file__).resolve().parents[2] / "research/programme/tools/currentness_probe.py"


class ResearchCurrentnessProbeTests(unittest.TestCase):
    def test_native_git_horizon_distinguishes_missing_commit_from_non_ancestor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", directory, *args], text=True, stderr=subprocess.DEVNULL
                ).strip()

            def commit(message):
                git("-c", "user.name=probe", "-c", "user.email=probe@example.invalid",
                    "commit", "--allow-empty", "-qm", message)
                return git("rev-parse", "HEAD")

            git("init", "-q")
            base = commit("base")
            tip = commit("tip")
            git("checkout", "-q", "--detach", base)
            other = commit("other")
            git("checkout", "-q", "--detach", tip)
            authority = root / "research/authority"
            publications = authority / "publications"
            publications.mkdir(parents=True)
            for source, expected, exit_code in (
                (tip, "SOURCE_FENCE_EQUALS_OBSERVED_TIP", 0),
                (base, "SOURCE_FENCE_ANCESTOR_OF_OBSERVED_TIP", 0),
                (other, "SOURCE_FENCE_DIVERGED_FROM_OBSERVED_TIP", 3),
                ("0" * 40, "SOURCE_FENCE_RELATION_UNKNOWN", 4),
            ):
                with self.subTest(source=source):
                    payload = json.dumps({"source": {"sourceRevision": source}}).encode()
                    digest = hashlib.sha256(payload).hexdigest()
                    (publications / f"{digest}.json").write_bytes(payload)
                    (authority / "CURRENT.json").write_text(json.dumps({
                        "authorityRef": "test",
                        "currentAuthorityVersionRef": f"sha256:{digest}",
                    }))
                    result = subprocess.run(
                        [sys.executable, str(PROBE), "--root", directory],
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, exit_code, result.stderr)
                    observation = json.loads(result.stdout)
                    self.assertEqual(observation["sourceHorizonRelation"], expected)
                    self.assertTrue(observation["publicationDigestValid"])


if __name__ == "__main__":
    unittest.main()
