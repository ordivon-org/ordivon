"""Qualify existing unittest discovery results, without a second runner."""
from __future__ import annotations

import argparse
import os
import unittest


class QualificationResult(unittest.TextTestResult):
    """Count actual ordinary successes via unittest's native result callback."""

    passed = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    parser.add_argument("--pattern", default="test*.py")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    strict = args.strict or os.environ.get("ORDIVON_MEDIA_STRICT_TESTS") == "1"
    suite = unittest.TestLoader().discover(args.directory, pattern=args.pattern)
    result = unittest.TextTestRunner(verbosity=2, resultclass=QualificationResult).run(suite)
    print(
        f"qualification={'strict' if strict else 'bounded'} "
        f"started={result.testsRun} passed={result.passed} skipped={len(result.skipped)} "
        f"expectedFailures={len(result.expectedFailures)}"
    )
    if not result.testsRun or not result.wasSuccessful():
        return 1
    if strict and (result.skipped or result.expectedFailures):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
