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


def real_private_pending_timer(binary, env_file, root, wid, head, digest, crate, expect_effect):
    """Invoked only by the opt-in native PG vertical test, never production.

    Stage real source artifacts and native executable, seed a durable
    pending intent, then start a real transient systemd timer. The only
    fixture substitutions are private store and EnvironmentFile selection;
    pressure sampling, PG/OS qualification, transaction and accounting are real.
    """
    import argparse
    import os
    import shutil
    import subprocess
    import time
    import uuid

    root, env_file, binary = map(Path, (root, env_file, binary))
    assert os.geteuid() == 0
    assert root.name == "store" and root.parent.parent == Path("/var/tmp")
    assert root.parent.name.startswith("runtime-pg-mcp-")
    assert env_file.parent == root.parent and env_file.name == "native-cache-fixture.env"
    assert root.resolve() == root and not env_file.is_symlink()
    prefix = "ordivon-cache-recovery-acceptance-" + uuid.uuid4().hex[:16]
    stage = root.parent / prefix
    stage.mkdir(mode=0o700)
    assert stage.resolve() == stage
    sys.path.insert(0, str(PATH.parent))
    try:
        deploy = runpy.run_path(str(PATH.with_name("ordivon-runtime-deploy")))
        args = argparse.Namespace(binaries=["ordivon-runtime-pg", "ordivon-runtime-runner"],
                                  include_pg_cache_pressure=True, candidate_dir=stage)
        deploy["stage_operator_artifacts"](args, PATH.parent.parent)
    finally:
        sys.path.remove(str(PATH.parent))
    shutil.copy2(binary, stage / "ordivon-runtime-pg")
    script = stage / "ordivon-runtime-pg-cache-pressure"
    g = runpy.run_path(str(script))
    observer = runpy.run_path(str(stage / "ordivon-runtime-pressure-control"))
    policy = stage / "policy.json"
    policy.write_text(json.dumps({"hostStoragePath": str(root), "softTriggerBytes": 48*1024**3}))
    report_path = stage / "report.json"
    journal = root / "lifecycle-receipts/cache-pressure-cycle.json"
    for directory in (root, root / "cache", journal.parent, root / "cache/.prune-detached"):
        directory.mkdir(exist_ok=True, mode=0o700)
        directory.chmod(0o700)
    assert not journal.exists()
    leaf = root / "cache/build" / wid / "cargo/debug/incremental" / crate
    assert leaf.is_dir()
    assert g["CRATE_DIR"].fullmatch(crate)
    budget = 2*1024**3
    ledger = {"schemaVersion": 1, "budgetBytes": budget, "pending": None, "outcomes": []}
    pending = g["begin_pending"](
        ledger, lambda: observer["write_json_atomic"](journal, ledger),
        (g["prove_leaf"](leaf, "rust-incremental"), leaf, "rust-incremental", wid),
        budget, head=head, digest=digest, fingerprint=list(g["fingerprint"](leaf)))
    operation = pending["operationId"]
    assert g["load_cycle"](journal, budget)["pending"]["operationId"] == operation
    # This is a recovery test even above threshold, without changing the
    # production policy or fabricating a pressure reading.
    free = os.statvfs(root)
    assert free.f_bavail * free.f_frsize >= 60*1024**3, "fixture requires real headroom above target"
    driver = stage / "fixture_driver.py"
    driver.write_text(
        "import argparse,json,runpy,sys\n"
        "from pathlib import Path\n"
        "p=Path(__file__).parent\n"
        "root,env_file=map(Path,sys.argv[1:])\n"
        "assert root.name=='store' and root.parent.parent==Path('/var/tmp')\n"
        "assert root.parent.name.startswith('runtime-pg-mcp-') and p.parent==root.parent\n"
        "g=runpy.run_path(str(p/'ordivon-runtime-pg-cache-pressure'))\n"
        "f=g['run']\n"
        "f.__globals__['STORE_ROOT']=root\n"
        "f.__globals__['effective_files']=lambda:[env_file]\n"
        "args=argparse.Namespace(policy_file=p/'policy.json',state_file=p/'observation.json',lock_file=p/'cycle.lock',apply=True)\n"
        "report=f(args)\n"
        "(p/'report.json').write_text(json.dumps(report))\n",
        encoding="utf-8")
    try:
        subprocess.run(["/usr/bin/systemd-run", "--quiet", "--unit", prefix, "--on-active=1s",
                        "--timer-property=AccuracySec=100ms", "--property=Type=oneshot",
                        "--property=RemainAfterExit=yes", "--property=UMask=0077",
                        sys.executable, "-B", str(driver), str(root), str(env_file)],
                       capture_output=True, text=True, check=True, timeout=15)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            status = subprocess.check_output(["/usr/bin/systemctl", "show", prefix+".service",
                                              "-p", "ActiveState", "-p", "Result", "-p", "ExecMainStatus"],
                                             text=True, timeout=5)
            if "ActiveState=failed" in status:
                log = subprocess.check_output(["/usr/bin/journalctl", "--no-pager", "-n", "25",
                                               "-u", prefix+".service"], text=True, timeout=5)
                raise AssertionError("isolated timer service failed: "+log)
            if report_path.is_file() and "ActiveState=active" in status and "Result=success" in status:
                break
            time.sleep(0.15)
        else:
            raise AssertionError("isolated timer did not settle")
        trigger = subprocess.check_output(["/usr/bin/systemctl", "show", prefix+".timer",
                                           "-p", "LastTriggerUSecMonotonic", "--value"], text=True, timeout=5)
        assert trigger.strip() not in ("", "0", "n/a", "0us")
        report = json.loads(report_path.read_text())
        assert report["freeBefore"] >= 60*1024**3 and report["freeAfter"] >= 60*1024**3
        assert not journal.exists()
        receipt = root / "lifecycle-receipts" / ("native-incremental-"+operation)
        if expect_effect:
            assert report["evicted"] == 1 and 0 < report["eligibleBytes"] <= budget, report
            assert not leaf.exists()
            assert (receipt / "plan.json").read_bytes() == (receipt / "result.json").read_bytes()
            assert json.loads((receipt / "result.json").read_text())["operation"] == operation
        else:
            assert report["evicted"] == 0 and report["eligibleBytes"] == 0, report
            assert leaf.exists() and not (receipt / "plan.json").exists()
        print("REAL_PRIVATE_TIMER_NATIVE_EFFECT="+str(expect_effect)+" "+json.dumps(report), flush=True)
    finally:
        subprocess.run(["/usr/bin/systemctl", "stop", prefix+".timer", prefix+".service"],
                       capture_output=True, timeout=15)
        subprocess.run(["/usr/bin/systemctl", "reset-failed", prefix+".service"],
                       capture_output=True, timeout=10)
        shutil.rmtree(stage)


class PressureCacheCycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = load()

    def test_completed_cycle_never_inventories_again(self):
        for count, size in ((12, 1), (80, 0)):
            with self.subTest(count=count):
                outcomes = [{"allocatedBytes": size, "scope": str(i)} for i in range(count)]
                ledger = {"outcomes": outcomes}
                def forbidden():
                    self.fail("terminal cycle must not scan the filesystem")
                report = self.g.cycle(lambda: 1, forbidden, forbidden, 2, 3, 100, True, ledger)
                self.assertEqual(report["eligibleBytes"], count * size)
                self.assertEqual(report["evicted"], count if size else 0)
                self.assertEqual(report["freeAfter"], 1)

    def test_recovered_cycle_at_target_never_inventories_again(self):
        ledger = {"outcomes": [{"allocatedBytes": 1, "scope": "recovered"}]}
        def forbidden():
            self.fail("already satisfied target must not scan the filesystem")
        report = self.g.cycle(lambda: 3, forbidden, forbidden, 2, 3, 100, True, ledger)
        self.assertEqual(report["eligibleBytes"], 1)
        self.assertEqual(report["evicted"], 1)
        self.assertEqual(report["freeAfter"], 3)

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

    def test_new_cycle_respects_native_cooldown_but_not_pending_or_hard_floor(self):
        policy = {"hardFloorBytes": 20, "softTriggerBytes": 48}
        observation = {"decision": {"action": False, "reason": "SOFT_PRESSURE_COOLDOWN"},
                       "policy": policy}
        self.assertFalse(self.g.admit_new_cycle(observation, 25, False))
        self.assertTrue(self.g.admit_new_cycle(observation, 20, False))
        self.assertTrue(self.g.admit_new_cycle(observation, 25, True))
        observation["decision"]["action"] = True
        self.assertTrue(self.g.admit_new_cycle(observation, 25, False))
        observation["decision"]["action"] = "false"
        with self.assertRaises(RuntimeError):
            self.g.admit_new_cycle(observation, 25, False)

    def test_native_observation_has_one_total_deadline(self):
        import subprocess
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "ordivon-runtime-pressure-control").write_text(
                "import time; time.sleep(5)")
            args = SimpleNamespace(policy_file=root / "policy", state_file=root / "state")
            with patch.object(self.g, "HERE", root):
                with self.assertRaises(subprocess.TimeoutExpired):
                    self.g.qualified_observation(args, [root / "env"], timeout=0.15)
            self.assertFalse(args.state_file.exists())

    def test_actual_cycle_consumer_persists_backoff_and_skips_new_inventory(self):
        import os
        from types import SimpleNamespace

        pressure = runpy.run_path(str(PATH.with_name("ordivon-runtime-pressure-control")))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for rel in ("cache/.prune-detached", "workspaces", "workspace-records",
                        "lifecycle-receipts"):
                (root / rel).mkdir(parents=True, mode=0o700)
            binary = root / "ordivon-runtime-pg"
            binary.touch()
            binary.chmod(0o755)
            policy = {**pressure["DEFAULT_POLICY"], "hostStoragePath": str(root),
                      "hardFloorBytes": 20, "softTriggerBytes": 48}
            policy_file = root / "policy.json"
            policy_file.write_text(json.dumps(policy))
            state_file = root / "state.json"
            args = SimpleNamespace(policy_file=policy_file, state_file=state_file,
                                   lock_file=root / "lock", apply=True)
            native = {"effective_environment": lambda *args: {
                "ORDIVON_PG_STORE_ROOT": str(root), "ORDIVON_PG_SCHEMA": "test",
                "ORDIVON_PG_BIND": "127.0.0.1:1", "ORDIVON_PG_TOKEN": "fixture",
                "ORDIVON_WORKSPACE_HEADROOM_PATH": str(root / "physical-host"),
                "ORDIVON_WORKSPACE_MIN_FREE_BYTES": "20",
            }}
            available = [25]
            def observe(_args):
                state = pressure["load_state"](state_file)
                action = not state.get("lastExpensiveProbeAtMs")
                return {"policy": policy, "state": state, "observedAtMs": 1000,
                        "decision": {"action": action, "reason": "fixture-decision"}}
            # This fixture substitutes only the native observation and PG
            # connection, not the cache-cycle consumer or atomic state writes.
            actual_pressure = {**pressure, "observe": observe}
            def load_script(path):
                return native if str(path).endswith("buildcache-evict") else actual_pressure
            fixture_sql = SimpleNamespace(SQL=str, Identifier=str)
            with patch.dict(sys.modules, {"psycopg": SimpleNamespace(sql=fixture_sql)}), \
                 patch.dict(os.environ), \
                 patch.object(self.g, "HERE", root), \
                 patch.object(self.g, "STORE_ROOT", root), \
                 patch.object(self.g, "effective_files", return_value=[root / "fixture.env"]), \
                 patch.object(self.g, "runpy", SimpleNamespace(run_path=load_script)), \
                 patch.object(self.g.os, "statvfs", side_effect=lambda path: SimpleNamespace(
                     f_bavail=19 if Path(path) == root / "physical-host" else available[0], f_frsize=1)), \
                 patch.object(self.g.subprocess, "run", side_effect=lambda *a, **k: SimpleNamespace(
                     returncode=0, stdout=json.dumps(observe(args)))), \
                 patch.object(self.g, "inventory", return_value=[]) as inventory:
                self.assertEqual(self.g.run(args)["status"], "no-qualified-cache")
                self.assertEqual(pressure["load_state"](state_file)["zeroYieldStreak"], 1)
                self.assertEqual(self.g.run(args)["status"], "pressure-deferred")
                self.assertEqual(inventory.call_count, 1)
                # Hard floor takes precedence over a stale cooldown decision.
                available[0] = 20
                self.assertEqual(self.g.run(args)["status"], "no-qualified-cache")
                self.assertEqual(inventory.call_count, 2)
                self.assertEqual(pressure["load_state"](state_file)["zeroYieldStreak"], 2)
                # An unresolved detached generation cannot be hidden by cooldown.
                available[0] = 25
                detached = root / "cache/.prune-detached/pg-pressure-fixture"
                detached.mkdir()
                self.assertEqual(self.g.run(args)["status"], "detached-reconciliation-required")
                self.assertEqual(inventory.call_count, 2)
                detached.rmdir()
                journal = root / "lifecycle-receipts/cache-pressure-cycle.json"
                pressure["write_json_atomic"](journal, {"schemaVersion": 1,
                    "budgetBytes": 2*self.g.GIB, "pending": None, "outcomes": []})
                self.assertEqual(self.g.run(args)["status"], "no-qualified-cache")
                self.assertEqual(inventory.call_count, 3)
                self.assertFalse(journal.exists())
                before = state_file.read_bytes()
                args.apply = False
                self.assertEqual(self.g.run(args)["mode"], "plan")
                self.assertEqual(inventory.call_count, 4)
                self.assertEqual(state_file.read_bytes(), before)
                available[0] = 100
                args.apply = True
                # Guest space is sufficient: host pressure must remain visible
                # without launching ineffective guest inventory or eviction.
                prior = inventory.call_count
                report = self.g.run(args)
                self.assertEqual(report["status"], "above-trigger")
                self.assertEqual(report["statusScope"], "runtime-store-filesystem")
                self.assertEqual(report["hostHeadroom"]["standing"], "below-floor")
                self.assertEqual(inventory.call_count, prior)

    def test_host_headroom_is_independent_of_guest_cycle_standing(self):
        from types import SimpleNamespace
        env = {"ORDIVON_WORKSPACE_HEADROOM_PATH": "/host",
               "ORDIVON_WORKSPACE_MIN_FREE_BYTES": "20"}
        guest = {"status": "above-trigger", "freeAfter": 100, "evicted": 0}
        def sample(path):
            self.assertEqual(str(path), "/host")
            return SimpleNamespace(f_bavail=19, f_frsize=1)
        result = self.g.with_host_headroom(guest, env, sample)
        self.assertEqual(result["status"], "above-trigger")
        self.assertEqual(result["statusScope"], "runtime-store-filesystem")
        self.assertEqual(result["hostHeadroom"], {
            "standing": "below-floor", "freeBytes": 19, "floorBytes": 20,
            "headroomBytes": -1})
        self.assertNotIn("hostHeadroom", guest)
        for n, standing in ((20, "at-floor"), (21, "above-floor")):
            projected = self.g.with_host_headroom(guest, env, lambda _: SimpleNamespace(
                f_bavail=n, f_frsize=1))
            self.assertEqual(projected["hostHeadroom"]["standing"], standing)
        self.assertEqual(self.g.with_host_headroom(guest, {})["hostHeadroom"],
                         {"standing": "not-configured"})
        for invalid in ({**env, "ORDIVON_WORKSPACE_MIN_FREE_BYTES": "bad"},
                        {"ORDIVON_WORKSPACE_HEADROOM_PATH": "/host"},
                        {**env, "ORDIVON_WORKSPACE_HEADROOM_PATH": "relative"}):
            self.assertEqual(self.g.with_host_headroom(guest, invalid)["hostHeadroom"],
                             {"standing": "invalid-configuration"})
        def unavailable(_):
            raise OSError("fixture")
        self.assertEqual(self.g.with_host_headroom(guest, env, unavailable)["hostHeadroom"],
                         {"standing": "unobserved"})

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

    def test_crate_only_inventory_measures_each_candidate_once(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            base = root / "cache/build/ws/cargo/debug/incremental"
            a = base / "test_one-0emnz97o1r8r8"
            b = base / "test_two-0ai6djjw7ajbj"
            bytecode = root / "cache/workspaces/other/python-bytecode"
            for candidate in (a, b, bytecode):
                candidate.mkdir(parents=True)
                (candidate / "payload").write_bytes(bytes(3 * self.g.MIB))
            with patch.object(self.g, "measured", wraps=self.g.measured) as observe:
                ranked = self.g.inventory(root, crate_only=True)
            self.assertEqual({row[1] for row in ranked}, {a, b, bytecode})
            paths = [Path(path) for call in observe.call_args_list for path in call.args[0]]
            self.assertNotIn(base, paths)
            self.assertCountEqual(paths, [a, b, bytecode])

    def test_crate_inventory_charge_matches_per_path_blocks_with_links(self):
        import os

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            base = root / "cache/build/ws/cargo/debug/incremental"
            a = base / "test_one-0emnz97o1r8r8"
            b = base / "test_two-0ai6djjw7ajbj"
            bytecode = root / "cache/workspaces/other/python-bytecode"
            for candidate in (a, b, bytecode):
                candidate.mkdir(parents=True)
            payload = a / "payload"
            payload.write_bytes(bytes(3 * self.g.MIB))
            os.link(payload, b / "payload")
            os.link(payload, bytecode / "one.pyc")
            os.link(payload, bytecode / "two.pyc")
            ignored = base / "not-a-crate"
            ignored.mkdir()
            (ignored / "payload").write_bytes(bytes(5 * self.g.MIB))
            ranked = self.g.inventory(root, budget=4*self.g.MIB, crate_only=True)
            expected = {
                p: sum(x.stat().st_blocks * 512 for x in (p, *p.iterdir()))
                for p in (a, b, bytecode)
            }
            self.assertEqual({row[1]: row[0] for row in ranked}, expected)
            # Inventory is an estimate only: an oversized candidate cannot
            # spend the cycle budget, and ignored siblings are never ranked.
            self.assertGreater(expected[bytecode], 4*self.g.MIB)
            self.assertLess(expected[a], 4*self.g.MIB)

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
