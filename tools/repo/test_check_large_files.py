from __future__ import annotations

import hashlib
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("check_large_files.py")
SPEC = importlib.util.spec_from_file_location("check_large_files", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)

LIMIT = 100


class CheckTests(unittest.TestCase):
    def test_small_files_pass(self) -> None:
        self.assertEqual(module.check({"a": 100, "b": 1}, LIMIT, {}), [])

    def test_unlisted_large_file_fails(self) -> None:
        errors = module.check({"big.bin": 101}, LIMIT, {})
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0], module.SizeViolation(module.SizeViolationKind.UNLISTED, "big.bin", 101, LIMIT))

    def test_listed_file_within_max_passes(self) -> None:
        self.assertEqual(module.check({"big.bin": 150}, LIMIT, {"big.bin": 150}), [])

    def test_listed_file_that_grew_fails(self) -> None:
        errors = module.check({"big.bin": 151}, LIMIT, {"big.bin": 150})
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0], module.SizeViolation(module.SizeViolationKind.GROWTH, "big.bin", 151, 150))

    def test_stale_entry_for_missing_file_fails(self) -> None:
        errors = module.check({}, LIMIT, {"gone.bin": 150})
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0], module.SizeViolation(module.SizeViolationKind.MISSING, "gone.bin", None, 150))

    def test_stale_entry_for_shrunk_file_fails(self) -> None:
        errors = module.check({"small.bin": 50}, LIMIT, {"small.bin": 150})
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0], module.SizeViolation(module.SizeViolationKind.WITHIN_LIMIT, "small.bin", 50, LIMIT))

    def test_ordered_multiple_violations(self) -> None:
        self.assertEqual(
            module.check({"b": 151, "a": 101, "small": 50}, LIMIT, {"b": 150, "gone": 150, "small": 150}),
            [
                module.SizeViolation(module.SizeViolationKind.UNLISTED, "a", 101, LIMIT),
                module.SizeViolation(module.SizeViolationKind.GROWTH, "b", 151, 150),
                module.SizeViolation(module.SizeViolationKind.MISSING, "gone", None, 150),
                module.SizeViolation(module.SizeViolationKind.WITHIN_LIMIT, "small", 50, LIMIT),
            ],
        )

    def test_cli_projection_is_not_the_decision_authority(self) -> None:
        cases = (
            (module.SizeViolationKind.UNLISTED, "a", 101, 100,
             "a: 101 bytes exceeds 100; keep large files out of Git (artifact store or release asset) or add a typed allowlist entry"),
            (module.SizeViolationKind.GROWTH, "a", 151, 150,
             "a: grew to 151 bytes, allowlisted up to 150"),
            (module.SizeViolationKind.MISSING, "a", None, 150,
             "a: allowlist entry is stale (file is not tracked)"),
            (module.SizeViolationKind.WITHIN_LIMIT, "a", 50, 100,
             "a: allowlist entry is stale (file is within 100 bytes)"),
        )
        for kind, path, actual, bound, expected in cases:
            with self.subTest(kind=kind):
                self.assertEqual(module.render_violation(module.SizeViolation(kind, path, actual, bound)), expected)


class AllowlistTests(unittest.TestCase):
    def write(self, text: str) -> Path:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "allow.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_valid_allowlist(self) -> None:
        path = self.write(
            'limit_bytes = 10\n[[file]]\npath = "a"\nmax_bytes = 20\nbasis = "production_output"\nreferences = ["evidence.json"]\n'
        )
        self.assertEqual(module.load_allowlist(path), (10, {"a": 20}))

    def test_basis_and_references_are_required(self) -> None:
        path = self.write('limit_bytes = 10\n[[file]]\npath = "a"\nmax_bytes = 20\n')
        with self.assertRaises(module.AllowlistError):
            module.load_allowlist(path)

    def test_invalid_typed_retention_basis_is_rejected(self) -> None:
        for fields in (
            'basis = "anything"\nreferences = ["evidence.json"]\n',
            'basis = "production_output"\nreferences = []\n',
            'basis = "production_output"\nreferences = ["../escape"]\n',
            'basis = "production_output"\nreferences = ["evidence.json", "evidence.json"]\n',
            'basis = "production_output"\nreferences = ["a"]\n',
            'reason = "why"\n',
        ):
            with self.subTest(fields=fields):
                path = self.write('limit_bytes = 10\n[[file]]\npath = "a"\nmax_bytes = 20\n' + fields)
                with self.assertRaises(module.AllowlistError):
                    module.load_allowlist(path)

    def test_reference_must_be_tracked(self) -> None:
        path = self.write(
            'limit_bytes = 10\n[[file]]\npath = "a"\nmax_bytes = 20\n'
            'basis = "production_output"\nreferences = ["evidence.json"]\n'
        )
        with self.assertRaises(module.AllowlistError):
            module.load_allowlist(path, tracked_paths={"a"})
        self.assertEqual(
            module.load_allowlist(path, tracked_paths={"a", "evidence.json"}),
            (10, {"a": 20}),
        )

    def test_top_level_prose_and_invalid_container_are_rejected(self) -> None:
        for text in (
            'limit_bytes = 10\ndescription = "anything"\n',
            'limit_bytes = 10\nfile = ""\n',
            'limit_bytes = 10\nfile = [1]\n',
            'limit_bytes = 10\n[file]\npath = "a"\n',
        ):
            with self.subTest(text=text), self.assertRaises(module.AllowlistError):
                module.load_allowlist(self.write(text))

    def test_manifest_member_requires_exact_path_and_digest(self) -> None:
        config = self.write(
            'limit_bytes = 10\n[[file]]\npath = "render/a.bin"\nmax_bytes = 20\n'
            'basis = "manifest_member"\nreferences = ["manifest.sha256"]\n'
        )
        root = config.parent
        (root / "render").mkdir()
        (root / "render/a.bin").write_bytes(b"x" * 20)
        manifest = root / "manifest.sha256"
        digest = hashlib.sha256(b"x" * 20).hexdigest()
        line = f"{digest}  render/a.bin\n"
        tracked = {"render/a.bin", "manifest.sha256"}
        manifest.write_text(line)
        self.assertEqual(module.load_allowlist(config, tracked_paths=tracked, root=root), (10, {"render/a.bin": 20}))
        for content in (
            f"{digest}  render/b.bin\n",
            f"{'0' * 64}  render/a.bin\n",
            line + line,
            f"{digest}  elsewhere/a.bin\n",
        ):
            manifest.write_text(content)
            with self.subTest(content=content), self.assertRaises(module.AllowlistError):
                module.load_allowlist(config, tracked_paths=tracked, root=root)

    def test_empty_allowlist_is_valid(self) -> None:
        self.assertEqual(module.load_allowlist(self.write("limit_bytes = 10\n")), (10, {}))
        self.assertEqual(module.load_allowlist(self.write("limit_bytes = 10\nfile = []\n")), (10, {}))

    def test_duplicate_path_is_rejected(self) -> None:
        entry = '[[file]]\npath = "a"\nmax_bytes = 20\nbasis = "production_output"\nreferences = ["evidence.json"]\n'
        path = self.write("limit_bytes = 10\n" + entry + entry)
        with self.assertRaises(module.AllowlistError):
            module.load_allowlist(path)

    def test_boolean_limit_is_rejected(self) -> None:
        path = self.write("limit_bytes = true\n")
        with self.assertRaises(module.AllowlistError):
            module.load_allowlist(path)

    def test_boolean_max_bytes_is_rejected(self) -> None:
        path = self.write('limit_bytes = 10\n[[file]]\npath = "a"\nmax_bytes = true\nbasis = "production_output"\nreferences = ["evidence.json"]\n')
        with self.assertRaises(module.AllowlistError):
            module.load_allowlist(path)

    def test_limit_must_be_positive(self) -> None:
        path = self.write("limit_bytes = 0\n")
        with self.assertRaises(module.AllowlistError):
            module.load_allowlist(path)


class TrackedSizesTests(unittest.TestCase):
    def test_only_tracked_regular_files_are_measured(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.check_call(["git", "init", "-q", str(root)])
            (root / "tracked.bin").write_bytes(b"x" * 7)
            (root / "untracked.bin").write_bytes(b"x" * 9)
            (root / "link").symlink_to("tracked.bin")
            subprocess.check_call(["git", "-C", str(root), "add", "tracked.bin", "link"])
            self.assertEqual(module.tracked_sizes(root), {"tracked.bin": 7})


class CurrentTreeTests(unittest.TestCase):
    def test_current_tree_satisfies_the_allowlist(self) -> None:
        sizes = module.tracked_sizes(module.ROOT)
        limit, allowed = module.load_allowlist(module.ALLOWLIST, tracked_paths=sizes)
        self.assertEqual(module.check(sizes, limit, allowed), [])


if __name__ == "__main__":
    unittest.main()
