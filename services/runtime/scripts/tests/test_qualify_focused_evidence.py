from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qualify_focused_evidence import archive_receipt, qualify_archive_receipt, digest, qualified_report, qualify_carrier, selected_tests, unique_object  # noqa: E402


def inventory():
    return {"test-count": 2, "rust-suites": {"binary": {"binary-id": "binary", "status": "listed", "testcases": {
        "run": {"kind": "test", "ignored": False, "filter-match": {"status": "matches"}},
        "held": {"kind": "test", "ignored": True, "filter-match": {"status": "mismatch", "reason": "expression"}},
    }}}}


def report():
    return ET.fromstring(
        '<testsuites tests="1" skipped="0" failures="0" errors="0" uuid="1deda4b7-8a89-4301-a31f-c6ef43e2586e">'
        '<testsuite name="binary" tests="1" skipped="0" failures="0" errors="0">'
        '<testcase name="run" classname="binary"/></testsuite></testsuites>'
    )


class FocusedEvidenceTests(unittest.TestCase):
    def test_changed_build_carrier_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            carrier = Path(directory) / "tests.tar.zst"
            carrier.write_bytes(b"original")
            original = digest(carrier)
            self.assertEqual(qualify_carrier(carrier, original), original)
            carrier.write_bytes(b"replaced")
            with self.assertRaisesRegex(ValueError, "carrier changed"):
                qualify_carrier(carrier, original)

    def test_oci_archive_requires_exact_current_basis_and_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            carrier = Path(directory) / "tests.tar.zst"
            carrier.write_bytes(b"native archive")
            basis = {"sourceTree": "current", "buildArgs": ["--lib"], "toolDigests": {"rustc": "exact"}}
            receipt = archive_receipt(carrier, basis)
            qualify_archive_receipt(carrier, receipt, basis)
            for key in basis:
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "basis mismatch"):
                    qualify_archive_receipt(carrier, receipt, {**basis, key: "other"})
            carrier.write_bytes(b"other native archive")
            with self.assertRaisesRegex(ValueError, "bytes or receipt mismatch"):
                qualify_archive_receipt(carrier, receipt, basis)

    def test_exact_native_identity(self):
        self.assertEqual(qualified_report(selected_tests(inventory()), report()),
                         ("1deda4b7-8a89-4301-a31f-c6ef43e2586e", {"binary": ["run"]}))

    def test_native_total_covers_filtered_rows_and_binary_status(self):
        data = inventory()
        data["rust-suites"]["other"] = {"binary-id": "other", "status": "skipped", "testcases": {}}
        self.assertEqual(selected_tests(data), {("binary", "run")})
        for change in ("drop-filtered", "drop-matched", "skip-with-rows", "invalid-status", "invalid-total"):
            with self.subTest(change=change), self.assertRaises(ValueError):
                changed = copy.deepcopy(data)
                suite = changed["rust-suites"]["binary"]
                if change.startswith("drop"):
                    del suite["testcases"]["held" if change == "drop-filtered" else "run"]
                elif change == "invalid-total":
                    changed["test-count"] = 2.0
                else:
                    suite["status"] = "skipped" if change == "skip-with-rows" else "invalid"
                selected_tests(changed)

    def test_selected_ignored_rejected_but_unrelated_ignored_allowed(self):
        data = inventory()
        self.assertEqual(selected_tests(data), {("binary", "run")})
        data["rust-suites"]["binary"]["testcases"]["held"]["filter-match"] = {"status": "matches"}
        with self.assertRaisesRegex(ValueError, "selected ignored"):
            selected_tests(data)

    def test_extended_reference_model_requires_exact_eight_opt_in_identities(self):
        binary = "ordivon-runtime-core"
        prefix = ("runtime::tests::registry_reference_model_properties::"
                  "request_identity_and_terminal_winner_match_reference_model_shard_")
        cases = {
            f"{prefix}{index}": {
                "kind": "test", "ignored": True, "filter-match": {"status": "matches"}
            } for index in range(8)
        }
        data = {"test-count": 8, "rust-suites": {binary: {"binary-id": binary, "status": "listed", "testcases": cases}}}
        self.assertEqual(selected_tests(data, reference_model=True),
                         {(binary, name) for name in cases})
        with self.assertRaisesRegex(ValueError, "selected ignored"):
            selected_tests(data)
        for mutation in ("missing", "wrong-name", "not-ignored", "extra"):
            with self.subTest(mutation=mutation):
                changed = copy.deepcopy(data)
                tests = changed["rust-suites"][binary]["testcases"]
                if mutation == "missing":
                    del tests[prefix + "7"]
                elif mutation == "wrong-name":
                    tests[prefix + "8"] = tests.pop(prefix + "7")
                elif mutation == "not-ignored":
                    tests[prefix + "7"]["ignored"] = False
                else:
                    tests[prefix + "8"] = copy.deepcopy(tests[prefix + "7"])
                changed["test-count"] = len(tests)
                with self.assertRaisesRegex(ValueError, "all eight exact"):
                    selected_tests(changed, reference_model=True)

    def test_duplicate_json_identity(self):
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            json.loads('{"a":1,"a":2}', object_pairs_hook=unique_object)

    def test_unknown_native_match_standing(self):
        data = inventory()
        data["rust-suites"]["binary"]["testcases"]["run"]["filter-match"] = {"status": "unknown"}
        with self.assertRaises(ValueError):
            selected_tests(data)

    def test_nonempty_exact_selection_required(self):
        for expected in (set(), {("binary", "other")}, {("binary", "run"), ("binary", "extra")}):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                qualified_report(expected, report())

    def test_suite_grammar_and_binary_partition_are_exact(self):
        for change in ("suite-error", "unknown-child", "duplicate-binary", "empty-foreign-suite"):
            with self.subTest(change=change):
                root = report()
                suite = root[0]
                suite.append(ET.Element("testcase", name="second", classname="binary"))
                suite.set("tests", "2")
                root.set("tests", "2")
                expected = {("binary", "run"), ("binary", "second")}
                self.assertTrue(qualified_report(expected, root))
                if change == "suite-error":
                    ET.SubElement(suite, "error").text = "setup failed"
                elif change == "unknown-child":
                    ET.SubElement(suite, "unknown-verdict")
                elif change == "duplicate-binary":
                    second = suite[1]
                    suite.remove(second)
                    suite.set("tests", "1")
                    ET.SubElement(root, "testsuite", dict(suite.attrib)).append(second)
                else:
                    ET.SubElement(root, "testsuite", name="foreign", tests="0",
                                  skipped="0", failures="0", errors="0")
                with self.assertRaises(ValueError):
                    qualified_report(expected, root)

    def test_mutated_report_cannot_be_qualified(self):
        expected = selected_tests(inventory())
        verdicts = ("skipped", "failure", "error", "flakyFailure", "rerunError", "rerunFailure")
        for change in (*verdicts, "duplicate", "version", "wrong-class", "wrong-count", "wrong-id", "missing"):
            with self.subTest(change=change):
                root = report()
                suite, case = root[0], root[0][0]
                if change == "duplicate":
                    suite.append(copy.deepcopy(case))
                    suite.set("tests", "2")
                    root.set("tests", "2")
                elif change in verdicts:
                    ET.SubElement(case, change)
                elif change == "version":
                    root.set("version", "unsupported")
                elif change == "wrong-class":
                    case.set("classname", "other")
                elif change == "wrong-count":
                    root.set("tests", "0")
                elif change == "wrong-id":
                    root.set("uuid", "not-a-uuid")
                elif change == "missing":
                    suite.remove(case)
                    root.set("tests", "0")
                    suite.set("tests", "0")
                with self.assertRaises(ValueError):
                    qualified_report(expected, root)


if __name__ == "__main__":
    unittest.main()
