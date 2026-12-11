"""Archived-result consumer checks using a small synthetic R2-shaped fixture."""

import hashlib
import json
import unittest

from ordivon_capital.research.fomc_observed_path_study import replay_fomc_r2


class FomcObservedPathStudyTests(unittest.TestCase):
    def test_digest_and_series_identity(self):
        raw = json.dumps({
            "hits": ["a", "b"],
            "rows": {
                "a": {"spot": [0, 20] + [-30] * 19, "lever": [0, 20] + [-30] * 19},
                "b": {"spot": [0, -30] + [-30] * 19, "lever": None},
            },
        }).encode()
        digest = hashlib.sha256(raw).hexdigest()
        r = replay_fomc_r2(raw, digest)
        self.assertEqual(r["effectBoundary"], "RESEARCH_ONLY")
        self.assertEqual(len(r["matrix"]), 16)
        self.assertEqual(r["matrix"][4]["positive_terminal_stopped"], 1)
        self.assertEqual(r["matrix"][4]["n"], 2)
        self.assertEqual(r["matrix"][12]["n"], 1)
        with self.assertRaises(ValueError):
            replay_fomc_r2(raw + b" ", digest)

    def test_duplicate_event_rejected(self):
        raw = b'{"hits":["a","a"],"rows":{}}'
        with self.assertRaises(ValueError):
            replay_fomc_r2(raw, hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    unittest.main()
