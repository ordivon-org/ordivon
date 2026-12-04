import importlib.machinery
import importlib.util
import json
from pathlib import Path
import py_compile
import runpy
import sys
from unittest.mock import patch
import tempfile
import unittest

PATH = Path(__file__).resolve().parents[1] / "ordivon-runtime-pg-cache-pressure"


def load():
    loader = importlib.machinery.SourceFileLoader("pg_cache_pressure", str(PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class PressureCacheCycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = load()

    def test_unrelated_or_linked_file_prevents_detach(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)
            cache = p / "python-bytecode"
            cache.mkdir()
            source = p / "input.py"
            source.write_text("answer = 42\n")
            py_compile.compile(str(source), str(cache / "input.pyc"), doraise=True)
            self.assertGreater(self.g.prove_leaf(cache, "python-bytecode"), 0)
            (cache / "unexpected.txt").touch()
            with self.assertRaises(ValueError):
                self.g.prove_leaf(cache, "python-bytecode")
            (cache / "unexpected.txt").unlink()
            (cache / "outside.pyc").symlink_to(source)
            with self.assertRaises(ValueError):
                self.g.prove_leaf(cache, "python-bytecode")
            self.assertEqual(source.read_text(), "answer = 42\n")

    def test_compiler_leaf_rejects_renamed_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)
            c = p / "incremental"
            c.mkdir()
            (c / "dep-graph.bin").write_bytes(b"rust-graph")
            (c / "work-products.bin").write_bytes(b"rust-work")
            (c / "abcdefghijklmnop.o").write_bytes(b"\x7fELF")
            self.assertGreater(self.g.prove_leaf(c, "rust-incremental"), 0)
            (c / "abcdefghijklmnop.o").write_bytes(b"not-a-compiler-object")
            with self.assertRaises(ValueError):
                self.g.prove_leaf(c, "rust-incremental")

    def test_idle_above_trigger_and_budget_and_plan(self):
        calls = []
        candidates = [(7, "a"), (4, "b"), (3, "c"), (1, "d")]
        def evict(candidate, apply, remaining):
            calls.append((candidate, apply))
            return candidate[0]
        self.assertEqual(self.g.cycle(lambda: 50, lambda: candidates, evict, 48, 60, 6, True)["evicted"], 0)
        self.assertEqual(calls, [])
        result = self.g.cycle(lambda: 33, lambda: candidates, evict, 48, 60, 6, False)
        self.assertEqual(calls, [((4,"b"),False), ((1,"d"),False)])
        self.assertEqual(result["evicted"], 0)
        self.assertEqual(result["eligibleBytes"], 5)

    def test_held_candidate_does_not_spend_budget(self):
        def evict(row, apply, remaining):
            if row[1] == "held":
                raise ValueError("held-claim")
            return row[0]
        result = self.g.cycle(lambda: 33, lambda: [(6,"held"),(5,"safe")], evict, 48, 60, 6, True)
        self.assertEqual(result["evicted"], 1)
        self.assertEqual(result["eligibleBytes"], 5)


    def test_reports_why_the_largest_candidates_are_skipped(self):
        def evict(row, apply, remaining):
            reasons = {"held": "held-workspace-claim", "not-public": "opaque diagnostic"}
            if row[1] in reasons:
                raise ValueError(reasons[row[1]])
            return row[0]
        result = self.g.cycle(lambda: 33, lambda: [(11,"big"),(7,"held"),(6,"not-public"),(5,"safe")], evict, 48, 60, 8, False)
        self.assertEqual(result["eligibleBytes"], 5)
        self.assertEqual(result["protected"], 2)
        self.assertEqual(result["skipReasons"], {"over-cycle-budget": 1, "held-workspace-claim": 1, "unqualified-cache": 1})

    def test_oversized_rust_cache_is_ranked_as_disjoint_crates(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            base = root / "cache/build/ws/cargo/debug/incremental"
            a, b = (base / n for n in ("test_one-0emnz97o1r8r8", "test_two-0ai6djjw7ajbj"))
            for crate in (a, b):
                crate.mkdir(parents=True)
                (crate / "payload").write_bytes(bytes(3 * self.g.MIB))
            (base / "redirect-jdw7ajbjaig4").symlink_to(a)
            ranked = self.g.inventory(root, budget=4*self.g.MIB)
            self.assertEqual({row[1] for row in ranked}, {a, b})
            self.assertTrue(all(row[2:] == ("rust-incremental", "ws") for row in ranked))
            self.assertEqual(self.g.inventory(root, budget=8*self.g.MIB)[0][1], base)
            # Inventory does not confer eligibility to remove that directory.
            with self.assertRaises(ValueError):
                self.g.prove_leaf(a, "rust-incremental")

    def test_durable_cycle_resume_charges_each_operation_once(self):
        pressure = runpy.run_path(str(PATH.with_name("ordivon-runtime-pressure-control")))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "cycle.json"
            ledger = {"schemaVersion": 1, "budgetBytes": 6, "pending": None, "outcomes": []}
            def save():
                pressure["write_json_atomic"](path, ledger)
            first = (4, root / "first-0123456789abc", "rust-incremental", "ws")
            second = (2, root / "second-0123456789abc", "rust-incremental", "ws")
            pending = self.g.begin_pending(ledger, save, first, 6, head="first", digest="digest")
            operation = pending["operationId"]
            # A lost operator result leaves the same durable UUID and budget.
            ledger = self.g.load_cycle(path, 6)
            self.assertEqual(ledger["pending"]["operationId"], operation)
            self.assertEqual(ledger["pending"]["budgetBytes"], 6)
            self.assertEqual(self.g.finish_pending(ledger, save, 4), 4)
            ledger = self.g.load_cycle(path, 6)
            self.assertIsNone(ledger["pending"])
            self.assertEqual(ledger["outcomes"][0]["operationId"], operation)
            calls = []
            def evict(row, apply, remaining):
                calls.append((row, remaining))
                self.g.begin_pending(ledger, save, row, remaining)
                return self.g.finish_pending(ledger, save, row[0])
            report = self.g.cycle(lambda: 33, lambda: [first, second], evict, 48, 60, 6, True, ledger)
            self.assertEqual(calls, [(second, 2)])
            self.assertEqual(report["eligibleBytes"], 6)
            self.assertEqual(report["evicted"], 2)
            self.assertEqual(sum(x["allocatedBytes"] for x in self.g.load_cycle(path, 6)["outcomes"]), 6)

    def test_unresolved_operation_is_not_forgotten_or_recharged(self):
        pressure = runpy.run_path(str(PATH.with_name("ordivon-runtime-pressure-control")))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "cycle.json"
            ledger = {"schemaVersion": 1, "budgetBytes": 6, "pending": None, "outcomes": []}
            def save():
                pressure["write_json_atomic"](path, ledger)
            row = (5, root / "first-0123456789abc", "rust-incremental", "ws")
            self.g.begin_pending(ledger, save, row, 6)
            ledger = self.g.load_cycle(path, 6)
            with self.assertRaises(RuntimeError):
                self.g.begin_pending(ledger, save, row, 6)
            with self.assertRaises(RuntimeError):
                self.g.finish_pending(ledger, save, 7)
            self.assertIsNotNone(self.g.load_cycle(path, 6)["pending"])
            # A proven no-effect outcome consumes no allocation.
            self.g.finish_pending(ledger, save, 0)
            self.assertEqual(self.g.load_cycle(path, 6)["outcomes"][0]["allocatedBytes"], 0)
            completed = self.g.load_cycle(path, 6)
            corrupted = self.g.load_cycle(path, 6)
            corrupted["outcomes"].append(corrupted["outcomes"][0])
            path.write_text(json.dumps(corrupted))
            with self.assertRaises(RuntimeError):
                self.g.load_cycle(path, 6)
            # A valid-looking pending UUID cannot revisit an accounted scope,
            # or enter recovery after the cycle's terminal cardinality bounds.
            import uuid
            def outcome(i, size):
                return {"operationId": str(uuid.uuid4()),
                        "scope": ["rust-incremental", "ws", f"crate{i}-0123456789abc"],
                        "allocatedBytes": size}

            for outcomes, scope in (
                (completed["outcomes"], completed["outcomes"][0]["scope"]),
                ([outcome(i, 0) for i in range(80)], ["python-bytecode", "ws", "python-bytecode"]),
                ([outcome(i, 1) for i in range(12)], ["python-bytecode", "ws", "python-bytecode"]),
            ):
                with self.subTest(outcomes=len(outcomes), scope=scope):
                    value = {"schemaVersion": 1, "budgetBytes": 100, "outcomes": outcomes,
                             "pending": {"operationId": str(uuid.uuid4()), "scope": scope,
                                         "budgetBytes": 100 - sum(x["allocatedBytes"] for x in outcomes)}}
                    path.write_text(json.dumps(value))
                    with self.assertRaisesRegex(RuntimeError, "invalid pending"):
                        self.g.load_cycle(path, 100)

    def test_rust_cache_detects_runtime_bind_mount_process(self):
        with patch.object(sys, "path", [str(PATH.parent), *sys.path]):
            native = runpy.run_path(str(PATH.with_name("ordivon-runtime-pg-buildcache-evict")))
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)
            target = p / "build" / "ws" / "cargo"
            leaf = target / "debug" / "incremental"
            leaf.mkdir(parents=True)
            proc = p / "proc" / "101"
            (proc / "fd").mkdir(parents=True)
            visible = proc / "root" / "run" / "ordivon"
            visible.mkdir(parents=True)
            (visible / "cargo-target").symlink_to(target)
            (proc / "maps").write_text("00-ff r--p 00000000 00:00 0 /run/ordivon/cargo-target/debug/deps/test\n")
            def inspect(scope):
                return native["external_processes_using"](scope, p / "proc")
            self.assertEqual(inspect(leaf), [])
            self.assertTrue(self.g.in_use(leaf, "rust-incremental", inspect))
            self.assertFalse(self.g.in_use(leaf, "python-bytecode", inspect))


if __name__ == "__main__":
    unittest.main()
