"""Ordivon core Formal source readset is admitted by native root CI.

This checks Git SourceCut and CLI wiring, NOT external theorem prover verdicts.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import shlex
import subprocess
import tempfile
import tomllib
import unittest
from functools import cache
from pathlib import Path
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[2]
FORMAL = ROOT / "tools/formal"
SPEC = importlib.util.spec_from_file_location(
    "ordivon_core_formal_source_contract", FORMAL / "verify.py"
)
assert SPEC is not None and SPEC.loader is not None
formal = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(formal)
DECLARED_FILES = json.loads((FORMAL / "source-files.json").read_text())


@cache
def _formal_verification_step(workflow: str) -> tuple[str, tuple[str, ...]]:
    steps = yaml.safe_load(workflow)["jobs"]["root-preflight"]["steps"]
    step, = (s for s in steps if s.get("name") == "Verify changed core Formal source")
    run = step["run"]
    if not isinstance(run, str):
        raise ValueError("Formal verification step must contain native shell")
    return run, tuple(sorted(step["env"]))


def _verify_formal_task_behavior(run: str) -> None:
    """Accept bounded shell setup, but require one real final verifier call.

    A source contract is the invoked verifier and absence of unexpected
    side-effects, not equality of the entire implementation's shell string.
    This is a source-level admission check, not proof of deployed semantics.
    """
    if not isinstance(run, str):
        raise ValueError("Formal task must be a shell string")
    commands = [
        line.strip() for line in run.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not commands or commands[-1] != "python3 -I verify.py":
        raise ValueError("Formal task requires isolated native verifier call")
    if commands.count("python3 -I verify.py") != 1:
        raise ValueError("Formal task must invoke the verifier exactly once")
    for line in commands[:-1]:
        # A shell status or appended action is not an equivalent environment
        # setup. Only explicit Kani-home initialization and strict shell flags
        # are admitted without a separate consumer requalification.
        if any(token in line for token in (";", "&", "|", "`", "$(", ">", "<", "\\")):
            raise ValueError("Formal task setup contains a shell control effect")
        try:
            tokens = shlex.split(line)
        except ValueError as exc:
            raise ValueError("Formal task setup shell syntax is invalid") from exc
        if tokens == ["set", "-euo", "pipefail"]:
            continue
        if (len(tokens) == 2 and tokens[0] == "export"
                and tokens[1].startswith("KANI_HOME=")
                and tokens[1] != "KANI_HOME="):
            continue
        raise ValueError("Unexpected executable or environment change before verifier")


class FormalSourceConsumerContractTests(unittest.TestCase):
    def test_native_formal_cli_is_reachable_from_root_mise(self) -> None:
        root = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))
        formal_tasks = tomllib.loads(
            (FORMAL / "mise.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(
            root["tasks"]["formal:verify"]["depends"],
            ["//tools/formal:verify"],
        )
        _verify_formal_task_behavior(formal_tasks["tasks"]["verify"]["run"])
        ci_script = root["tasks"]["repo:ci"]["run"]
        self.assertIn(
            "uv run --with pyyaml==6.0.3 python -m unittest tools/repo/test_formal_source_contract.py tools/repo/test_dependency_update_ownership.py",
            ci_script,
        )
        # Repo CI performs a bounded source admission, not the entire
        # opt-in toolchain: never fake Lean/Z3/Kani proof success.
        self.assertNotIn("mise run formal:verify", ci_script)

    def test_native_retirement_source_is_a_required_consumer_owned_proof(self) -> None:
        """Retirement permission must be a precise independent Lean challenge."""
        challenge = FORMAL / "RecursiveLegoRetirementChallenge.lean"
        self.assertTrue(challenge.is_file())
        text = challenge.read_text(encoding="utf-8")
        self.assertIn("remove_only_if_all_consumer_closure_premises_hold", text)
        self.assertIn("RetirementClosure.no_live_consumer_if_closed_and_current", text)
        self.assertIn("theorem newly_live_consumer_defeats_old_negative_witness", text)
        self.assertIn(
            "tools/formal/RecursiveLegoRetirementChallenge.lean",
            DECLARED_FILES,
        )
        runner = (FORMAL / "verify.py").read_text(encoding="utf-8")
        self.assertIn("str(retirement_challenge)", runner)
        self.assertIn("consumer-owned R2.1 retirement closure challenge", runner)
        self.assertIn("Leanchecker replays consumer-owned retirement challenge", runner)
        self.assertIn('RecursiveLegoRetirementChallenge.olean', runner)

    def test_official_leanchecker_qualifies_and_rejects_false_proof(self) -> None:
        """R2.1 must check the actual olean declarations, not axiom text only."""
        src = (FORMAL / "verify.py").read_text(encoding="utf-8")
        self.assertIn('result["leanchecker"]', src)
        self.assertIn("Leanchecker replays R2.1 core declarations", src)
        self.assertIn("Leanchecker replays R2.1 variation declarations", src)
        self.assertIn("Leanchecker rejects forged false declaration", src)
        self.assertIn("declaration type mismatch", src)
        self.assertIn("expected_rc=1", src)

    def test_checker_is_same_toolchain_and_sha_qualified(self) -> None:
        """Pure source-contract test: CI does not install the Lean provider.

        Synthetic executable bytes check path, hash and fail-closed behavior;
        only opt-in native Formal execution tests the real toolchain.
        """
        import hashlib

        with tempfile.TemporaryDirectory(prefix="ordivon-lean-identity-") as tmp:
            directory = Path(tmp)
            for name in (*formal.TOOL_NAMES, "leanchecker"):
                binary = directory / name
                binary.write_bytes(b"#!/bin/sh\nexit 0\n")
                binary.chmod(0o755)

            def qualified_mise_which(args, **_kwargs):
                self.assertEqual(args[:2], ["mise", "which"])
                if args[2] == "--version":
                    self.assertIn(args[3], formal.TOOL_NAMES)
                    return "fixture-provider-version\n"
                self.assertIn(args[2], formal.TOOL_NAMES)
                return str(directory / args[2]) + "\n"

            with patch.object(
                formal.subprocess, "check_output", side_effect=qualified_mise_which
            ):
                binaries = formal.qualified_tool_binaries()
                checker, lean = binaries["leanchecker"], binaries["lean"]
                self.assertEqual(len(binaries), len(formal.TOOL_NAMES) + 1)
                self.assertEqual(
                    Path(checker["path"]),
                    Path(lean["path"]).with_name("leanchecker"),
                )
                self.assertEqual(checker["version"], lean["version"])
                self.assertEqual(
                    checker["sha256"],
                    hashlib.sha256(Path(checker["path"]).read_bytes()).hexdigest(),
                )

                checker_file = directory / "leanchecker"
                checker_file.unlink()
                with self.assertRaisesRegex(ValueError, "no qualified leanchecker"):
                    formal.qualified_tool_binaries()

                checker_file.symlink_to(directory / "z3")
                with self.assertRaisesRegex(ValueError, "no qualified leanchecker"):
                    formal.qualified_tool_binaries()

    def test_ci_receipt_tracks_exact_native_formal_consumer_duties(self) -> None:
        """The CI receipt validator must not silently lag new Formal proofs."""
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        run, _ = _formal_verification_step(workflow)
        body = run.split('python3 - "$receipt" <<\'PY\'\n', 1)[1].split('\nPY\n', 1)[0]
        declared = {node.targets[0].id: ast.literal_eval(node.value)
                    for node in ast.parse(body).body if isinstance(node, ast.Assign)}
        probes, tools = declared["EXPECTED_PROBES"], declared["REQUIRED_TOOLS"]
        source = subprocess.check_output(
            ["git", "--no-replace-objects", "show", "HEAD:" + declared["SOURCE_SCOPE"]], cwd=ROOT,
        )
        self.assertEqual(set(json.loads(source)), set(formal.qualified_source_cut()["sourceBlobs"]))
        self.assertEqual(set(tools), set(formal.TOOL_NAMES) | {"leanchecker"})
        # Every literal native run must have a corresponding consumer duty.
        # Keep CI's independent expectations for negative and dynamic probes.
        producer = ast.parse((FORMAL / "verify.py").read_text(encoding="utf-8"))
        for call in ast.walk(producer):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                    and call.func.id == "run" and call.args
                    and isinstance(call.args[0], ast.Constant)):
                label = call.args[0].value
                rc = next((ast.literal_eval(k.value) for k in call.keywords
                           if k.arg == "expected_rc"), 0)
                self.assertEqual(probes.get(label), rc, label)
        for label, rc in {
            "Lean kernel Composition claim support and withdrawal": 0,
            "Leanchecker replays Composition claim support": 0,
            "Lean kernel Composition manifest goal navigation": 0,
            "Leanchecker replays Composition manifest goal navigation": 0,
            "Lean kernel consumer-owned R2.1 retirement closure challenge": 0,
            "Leanchecker replays R2.1 core declarations": 0,
            "Leanchecker replays R2.1 variation declarations": 0,
            "Leanchecker replays consumer-owned retirement challenge": 0,
            "Lean compiler accepts forged axiom-free proof when kernel skipped": 0,
            "Leanchecker rejects forged false declaration": 1,
        }.items():
            self.assertEqual(probes.get(label), rc, label)

    def test_formal_consumer_allows_real_kani_cache_prelude_without_skipping_proof(self) -> None:
        """A KANI_HOME setup is not a different proof interface."""
        peer_task = (
            "# Isolate Kani's potentially broken shared cache\n"
            'export KANI_HOME="${KANI_HOME:-${HOME}/.cache/ordivon/kani}"\n'
            "python3 -I verify.py\n"
        )
        _verify_formal_task_behavior("python3 -I verify.py")
        _verify_formal_task_behavior(peer_task)

    def test_loader_trace_can_fake_zero_exit_without_executing_proof(self) -> None:
        """An unchanged real ELF executable can report rc0 without running its code."""
        import os
        import sys

        with tempfile.TemporaryDirectory(prefix="ordivon-formal-elf-loader-") as tmp:
            receipt = Path(tmp) / "executed"
            command = [sys.executable, "-I", "-c",
                       "from pathlib import Path; Path(" + repr(str(receipt)) +
                       ").write_text('executed')"]
            # Direct positive oracle *would* misclassify a loader listing
            # as a successful process exit; its intended effect never ran.
            trace_env = {**os.environ, "LD_TRACE_LOADED_OBJECTS": "1"}
            observed = subprocess.run(
                command, env=trace_env, capture_output=True, text=True, timeout=8,
            )
            self.assertEqual(observed.returncode, 0)
            self.assertFalse(receipt.exists(), "code unexpectedly ran under loader trace")
            with patch.dict(os.environ, {"LD_TRACE_LOADED_OBJECTS": "1"}):
                with self.assertRaisesRegex(ValueError, "loader|LD_"):
                    formal.run("model positive probe", command, expected_rc=0)
            self.assertFalse(receipt.exists())

    def test_alloy_runtime_resources_bind_jvm_and_app_bytes(self) -> None:
        """Alloy's 48 KB ELF is not the JVM or the model-checking application."""
        import hashlib
        with tempfile.TemporaryDirectory(prefix="ordivon-alloy-code-readset-") as tmp:
            root = Path(tmp)
            exe = root / "bin/alloy"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"alloy launch fixture")
            jar = root / "lib/app/org.alloytools.alloy.dist.jar"
            jvm = root / "lib/runtime/lib/server/libjvm.so"
            for path, value in ((jar, b"alloy app"), (jvm, b"jvm runtime")):
                path.parent.mkdir(parents=True)
                path.write_bytes(value)
            initial = formal.qualified_alloy_runtime_resources(str(exe))
            self.assertEqual(set(initial), {"alloyAppJar", "alloyJvm"})
            self.assertEqual(initial["alloyAppJar"]["sha256"],
                             hashlib.sha256(b"alloy app").hexdigest())
            jar.write_bytes(b"changed alloy app")
            changed = formal.qualified_alloy_runtime_resources(str(exe))
            self.assertNotEqual(initial["alloyAppJar"], changed["alloyAppJar"])
            self.assertEqual(initial["alloyJvm"], changed["alloyJvm"])
            jvm.unlink()
            with self.assertRaisesRegex(ValueError, "alloyJvm"):
                formal.qualified_alloy_runtime_resources(str(exe))

    def test_alloy_sat_requires_a_real_instance_not_a_field_name(self) -> None:
        """A zero-instance UNSAT report must never be called a SAT witness.

        The old root Formal gate accepted any rc=0 text containing
        '"instances"', including an empty array or a quoted string.
        """
        import json

        positive = json.dumps({
            "instances": [{"state": 0, "values": {"Node$1": {}}}],
            "duration": 30,
        })
        self.assertEqual(formal.qualify_alloy_sat_witness(positive), 1)
        for output in (
            "",  # Native Alloy UNSAT output is empty with exit status 0.
            '{"instances":[]}',
            '{"instances":null}',
            '{"instances":{}}',
            '{"instances":[null]}',
            '{"instances":[{"state":0}]}',
            '{"instances":[{"state":"0","values":{}}]}',
            '{"message":"\\\"instances\\\""}',
            "not-json \"instances\"",
        ):
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, "Alloy"):
                formal.qualify_alloy_sat_witness(output)

    def test_independently_callable_qualifiers_reject_preloaded_parent(self) -> None:
        """A source or tool receipt cannot trust a Python process already preloaded.

        The script main() fence is necessary but not sufficient because tests,
        plugins and other consumers can invoke these public qualifiers directly.
        """
        with patch.dict(os.environ, {"LD_PRELOAD": "/tmp/untrusted-formal-inject.so"}):
            with patch.object(formal.subprocess, "check_output") as child:
                for qualifier in (formal.qualified_source_cut, formal.qualified_tool_binaries):
                    with self.subTest(qualifier=qualifier.__name__):
                        with self.assertRaisesRegex(ValueError, "LD_"):
                            qualifier()
                child.assert_not_called()

    def test_formal_run_rejects_loader_in_explicit_child_overlay(self) -> None:
        """Named child overlays must not bypass the parent LD_* admission."""
        import sys

        with tempfile.TemporaryDirectory(prefix="ordivon-formal-loader-overlay-") as tmp:
            marker = Path(tmp) / "executed"
            command = [sys.executable, "-I", "-c",
                       "from pathlib import Path; Path(" + repr(str(marker)) +
                       ").write_text('executed')"]
            with self.assertRaisesRegex(ValueError, "loader|LD_"):
                formal.run(
                    "positive child", command, expected_rc=0,
                    env_overlay={"LD_TRACE_LOADED_OBJECTS": "1"},
                )
            self.assertFalse(marker.exists())

    def test_formal_proof_rejects_loader_overrides_before_source_or_tools(self) -> None:
        """No formal proof receipt may issue under ambient LD_* overrides."""
        for variable in ("LD_PRELOAD", "LD_LIBRARY_PATH",
                         "LD_AUDIT", "LD_TRACE_LOADED_OBJECTS"):
            with self.subTest(variable=variable):
                with patch.dict(os.environ, {variable: "/tmp/untrusted-loader-input"}):
                    with patch.object(formal, "qualified_source_cut") as source:
                        with self.assertRaisesRegex(ValueError, "loader|LD_"):
                            formal.main()
                        source.assert_not_called()

    def test_formal_task_excludes_untracked_python_module_shadow(self) -> None:
        """Real root->mise child command must not load forged imports from CWD or PYTHONPATH."""
        import os

        run = tomllib.loads((FORMAL / "mise.toml").read_text(encoding="utf-8"))[
            "tasks"
        ]["verify"]["run"]
        with tempfile.TemporaryDirectory(prefix="ordivon-formal-py-import-") as temp:
            root = Path(temp)
            poison = root / "external-imports"
            poison.mkdir()
            (root / "json.py").write_text(
                "raise RuntimeError('UNTRACKED_CWD_IMPORT_EXECUTED')\n",
                encoding="utf-8",
            )
            (poison / "json.py").write_text(
                "raise RuntimeError('UNTRACKED_PYTHONPATH_IMPORT_EXECUTED')\n",
                encoding="utf-8",
            )
            receipt = root / "verified.json"
            (root / "verify.py").write_text(
                "import json, os, sys\n"
                "assert sys.flags.isolated == 1, 'native verifier is not Python isolated'\n"
                "with open(os.environ['FORMAL_IMPORT_RECEIPT'], 'w') as f:\n"
                "    f.write(json.dumps({'isolated': True}))\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                ["bash", "-euo", "pipefail", "-c", run],
                cwd=root,
                env={**os.environ, "PYTHONPATH": str(poison),
                     "FORMAL_IMPORT_RECEIPT": str(receipt)},
                capture_output=True, text=True, timeout=8,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(receipt.read_text(), '{"isolated": true}')

    def test_direct_nonisolated_verifier_fails_before_untrusted_import(self) -> None:
        """Direct invocation bypassing mise must fail before any PYTHONPATH import."""
        import os
        import sys

        with tempfile.TemporaryDirectory(prefix="ordivon-direct-import-gate-") as tmp:
            poison = Path(tmp)
            marker = poison / "imported-marker"
            (poison / "json.py").write_text(
                "import os\n"
                "open(os.environ['FORMAL_IMPORT_MARKER'], 'w').close()\n"
                "raise RuntimeError('FORGED_JSON_MODULE_EXECUTED')\n",
                encoding="utf-8",
            )
            attempt = subprocess.run(
                [sys.executable, str(FORMAL / "verify.py")],
                cwd=ROOT, capture_output=True, text=True, timeout=8,
                env={**os.environ, "PYTHONPATH": str(poison),
                     "FORMAL_IMPORT_MARKER": str(marker)},
            )
            self.assertNotEqual(attempt.returncode, 0)
            self.assertIn("requires Python -I", attempt.stderr + attempt.stdout)
            self.assertFalse(marker.exists(), "module was imported before fail-closed preflight")

    def test_formal_source_contract_rejects_nonisolated_runner(self) -> None:
        with self.assertRaisesRegex(ValueError, "isolated|native verifier"):
            _verify_formal_task_behavior("python3 verify.py")

    def test_formal_child_contract_has_nonvacuous_execution_receipts(self) -> None:
        """R2.1 bounded executable A/G seam; lexical admission is not execution."""
        import os

        commands = (
            tomllib.loads((FORMAL / "mise.toml").read_text(encoding="utf-8"))[
                "tasks"
            ]["verify"]["run"],
            '# Prepare only the native optional Kani cache\n'
            'export KANI_HOME="${KANI_HOME:-${HOME}/.cache/ordivon/kani}"\n'
            'python3 -I verify.py',
        )
        with tempfile.TemporaryDirectory(prefix="ordivon-formal-behavior-") as tmp:
            root = Path(tmp).resolve()
            (root / "verify.py").write_text(
                "import os, pathlib, sys\n"
                "with pathlib.Path(os.environ['FORMAL_RECEIPT']).open('a') as receipt:\n"
                "    receipt.write(os.environ['KANI_HOME'] + '\\n')\n"
                "raise SystemExit(int(os.environ['FORMAL_TEST_EXIT']))\n",
                encoding="utf-8",
            )
            receipt = root / "execution-receipt.txt"
            fixed_cache = root / "caller-selected-kani"
            environment = {
                **os.environ,
                "KANI_HOME": str(fixed_cache),
                "FORMAL_RECEIPT": str(receipt),
            }
            for command in commands:
                _verify_formal_task_behavior(command)
                for exit_code in (0, 37):
                    with self.subTest(command=command, exit_code=exit_code):
                        receipt.unlink(missing_ok=True)
                        result = subprocess.run(
                            ["bash", "-euo", "pipefail", "-c", command],
                            cwd=root,
                            env={**environment, "FORMAL_TEST_EXIT": str(exit_code)},
                            capture_output=True,
                            text=True,
                            timeout=8,
                        )
                        self.assertEqual(result.returncode, exit_code, result.stderr)
                        self.assertTrue(receipt.exists(), "zero executed verifiers")
                        self.assertEqual(
                            receipt.read_text(encoding="utf-8").splitlines(),
                            [str(fixed_cache)],
                            "zero/multiple executions or caller environment changed",
                        )

        for false_positive in (
            "exit 0\npython3 verify.py",
            "python3 verify.py\npython3 verify.py",
            "python3 verify.py || true",
        ):
            with self.subTest(false_positive=false_positive):
                with self.assertRaises(ValueError):
                    _verify_formal_task_behavior(false_positive)

    def test_formal_consumer_rejects_skip_duplicate_or_extra_effects(self) -> None:
        malformed = (
            "",
            "export KANI_HOME=/tmp/safe",
            "python3 -c 'print(1)'",
            "python3 verify.py\npython3 verify.py",
            "python3 verify.py\necho done",
            "echo launch\npython3 verify.py",
            "export FORMAL_SKIP_PROOFS=1\npython3 verify.py",
            "export KANI_HOME=/tmp/safe; true\npython3 verify.py",
            "export KANI_HOME=$(echo bad)\npython3 verify.py",
            "set -euo pipefail\npython3 verify.py | cat",
            "export KANI_HOME=/tmp/safe && false\npython3 verify.py",
        )
        for candidate in malformed:
            with self.subTest(candidate=candidate):
                with self.assertRaises(ValueError):
                    _verify_formal_task_behavior(candidate)

    def test_root_protected_ci_runs_formal_task_for_changed_proof_sources(self) -> None:
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn(
            "from affected_owners import requires_core_formal_verification",
            workflow,
        )
        self.assertIn("formal=%s", workflow)
        self.assertIn("\"$GITHUB_OUTPUT\"", workflow)
        self.assertIn("if: steps.affected.outputs.formal == 'true'", workflow)
        self.assertIn("mise run formal:verify", workflow)
        self.assertIn("KANI_HOME:", workflow)
        self.assertIn("mise install", workflow)

    def test_selected_formal_verus_rustup_toolchain_is_provisioned(self) -> None:
        """Cold Linux CI must establish Verus's pinned rustup toolchain."""
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        step, env = _formal_verification_step(workflow)
        query = 'verus_toolchain="$(python3 -I tools/formal/verify.py --verus-toolchain)"'
        admission = 'rustup toolchain install "$verus_toolchain" --profile minimal'
        self.assertEqual(step.count(query), 1)
        self.assertEqual(step.count(admission), 1)
        self.assertLess(step.index("mise install"), step.index(query))
        self.assertLess(step.index(query), step.index(admission))
        self.assertLess(step.index(admission), step.index("mise run formal:verify"))
        self.assertIn("KANI_HOME", env)

    def test_verus_selects_its_own_exact_compiler_before_any_install(self) -> None:
        ver = "0.2026.12.06.d8ac11a"
        channel = "1.100.1-x86_64-unknown-linux-gnu"
        metadata = dict(version=ver, profile="release", commit="d8ac11a" + "1" * 33,
                        platform={"os": "linux", "arch": "x86_64"}, toolchain=channel)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe, sidecar = root / "verus", root / "version.json"
            exe.touch()
            def select(**changes):
                sidecar.write_text(json.dumps({"verus": {**metadata, **changes}}))
                return formal.verus_toolchain(root, exe, ver)
            self.assertEqual(select(), channel)
            note = " (overridden by environment variable RUSTUP_TOOLCHAIN)"
            self.assertEqual(select(toolchain=channel + note), channel)
            for bad in ({"version": "0.2026.12.06.fffffff"}, {"commit": "1" * 40},
                        {"platform": {"os": "linux", "arch": "arm64"}},
                        {"toolchain": "stable"}, {"toolchain": channel + " --force"},
                        {"toolchain": channel + "\n"}, {"toolchain": "1.100.1"}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    select(**bad)
            select()
            with self.assertRaises(ValueError):
                formal.verus_toolchain(root, root.parent / "verus", ver)
            sidecar.unlink()
            sidecar.symlink_to(exe)
            with self.assertRaises(ValueError):
                formal.verus_toolchain(root, exe, ver)

    def test_formal_kani_proxy_prepared_before_time_bounded_proofs(self) -> None:
        """Kani 0.68.0 cold-start setup cannot consume a proof's 90s budget."""
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        step, env = _formal_verification_step(workflow)
        pinned_prewarm = "mise -C tools/formal exec -- kani --version"
        self.assertEqual(step.count(pinned_prewarm), 1)
        self.assertLess(step.index("mise install"), step.index(pinned_prewarm))
        self.assertLess(
            step.index('rustup toolchain install "$verus_toolchain" --profile minimal'),
            step.index(pinned_prewarm),
        )
        self.assertLess(step.index(pinned_prewarm), step.index("mise run formal:verify"))
        self.assertIn("KANI_HOME", env)
        # The pinned Kani mathematical proof and negative falsifier MUST remain.
        formal_source = (ROOT / "tools/formal/verify.py").read_text(encoding="utf-8")
        self.assertIn('must_contain="VERIFICATION:- SUCCESSFUL", timeout=90', formal_source)
        self.assertIn('str(bad_kani)', formal_source)

    def test_formal_step_projection_ignores_adjacent_step_representation(self) -> None:
        workflow = """jobs:
  root-preflight:
    steps:
      - name: Verify changed core Formal source
        env: {KANI_HOME: /kani, GITHUB_TOKEN: fixture}
        run: |
          mise -C tools/formal exec -- kani --version
"""
        changed = workflow.replace(
            "{KANI_HOME: /kani, GITHUB_TOKEN: fixture}",
            "{GITHUB_TOKEN: fixture, KANI_HOME: /kani}",
        ) + "      - run: mise -C tools/formal exec -- kani --version\n"
        self.assertEqual(_formal_verification_step(workflow), _formal_verification_step(changed))
        duplicate = workflow + (
            "      - name: Verify changed core Formal source\n"
            "        run: echo unrelated\n"
        )
        with self.assertRaises(ValueError):
            _formal_verification_step(duplicate)

    def test_timeout_source_anchor_reader_rejects_changed_explicit_syntax(self) -> None:
        """Anchor observation rejects changed syntax without proving code semantics."""
        qualified = formal.qualified_timeout_adapter_fragment()
        self.assertIs(qualified["sourceAstAnchorsObserved"], True)
        self.assertIs(qualified["codeFragmentRefined"], False)
        self.assertEqual(qualified["sourceRefinementStanding"], "UNKNOWN")
        self.assertIs(qualified["runtimeRustRefined"], False)
        target = ROOT / "services/harness/src/ordivon_harness/plugin_gateway_effect.py"
        source = target.read_text(encoding="utf-8")
        originals = {
            "default": (
                "self.gateway_grant.max_timeout_ms if timeout is None else timeout"
                if "self.gateway_grant.max_timeout_ms if timeout is None else timeout" in source
                else "return grant if requested is None else requested"
            ),
            "projection": 'gateway_args["timeoutMs"] = execution["timeoutMs"]',
            "guard": "timeout > self.gateway_grant.max_timeout_ms",
            "presence": 'if "timeoutMs" in call.arguments and (',
        }
        revisions = {
            "default": (
                "None if timeout is None else timeout"
                if originals["default"].startswith("self.gateway_grant")
                else "return None if requested is None else requested"
            ),
            "projection": 'gateway_args["timeoutMs"] = None',
            "guard": "timeout > 900_000",
            "presence": "if timeout is not None and (",
        }
        real_read = Path.read_text
        for name, original in originals.items():
            with self.subTest(semantic_mutation=name):
                self.assertIn(original, source)
                changed = source.replace(original, revisions[name], 1)

                def simulated_source_read(path, *args, **kwargs):
                    if path == target:
                        return changed
                    return real_read(path, *args, **kwargs)

                with patch.object(Path, "read_text", simulated_source_read):
                    with self.assertRaisesRegex(ValueError, "timeout|admission"):
                        formal.qualified_timeout_adapter_fragment()

    def test_partial_ast_source_anchors_must_not_promise_semantic_refinement(self) -> None:
        """A remaining pre-projection rebind keeps source refinement UNKNOWN."""
        baseline = formal.qualified_timeout_adapter_fragment()
        self.assertIs(baseline["sourceAstAnchorsObserved"], True)
        actual_gateway_source = (ROOT / "services/harness/src/ordivon_harness/plugin_gateway_effect.py").read_text(encoding="utf-8")
        expected_frame = (
            "exact_post_projection_native_claim_guard_then_gateway_dispatch"
            if "require_effect_ready(" in actual_gateway_source
            else "exact_post_projection_return_and_immediate_gateway_dispatch"
        )
        self.assertEqual(baseline["effectFrameObserved"], expected_frame)
        self.assertIs(baseline["codeFragmentRefined"], False)
        self.assertEqual(baseline["sourceRefinementStanding"], "UNKNOWN")

        target = ROOT / "services/harness/src/ordivon_harness/plugin_gateway_effect.py"
        source = target.read_text(encoding="utf-8")
        before = '        execution["timeoutMs"] = _forward_granted_timeout(\n'
        self.assertEqual(source.count(before), 1)
        mutant = source.replace(before, '        timeout = None\n' + before, 1)
        compile(mutant, str(target), "exec")

        actual_read = Path.read_text

        def read_with_mutant(path, *args, **kwargs):
            if path == target:
                return mutant
            return actual_read(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_with_mutant):
            outcome = formal.qualified_timeout_adapter_fragment()
        self.assertIs(outcome["sourceAstAnchorsObserved"], True)
        self.assertIs(outcome["codeFragmentRefined"], False)
        self.assertEqual(outcome["sourceRefinementStanding"], "UNKNOWN")

    def test_timeout_source_observation_rejects_post_projection_effect_mutations(self) -> None:
        """Exact observed frame rejects caller/Gateway mutations before handoff."""
        target = ROOT / "services/harness/src/ordivon_harness/plugin_gateway_effect.py"
        original = target.read_text(encoding="utf-8")
        variants = (
            (
                "caller-update",
                '        return (\n            "workspace.exec",',
                '        execution.update({"timeoutMs": self.gateway_grant.max_timeout_ms + 1})\n'
                '        return (\n            "workspace.exec",',
            ),
            (
                "caller-alias",
                '        return (\n            "workspace.exec",',
                '        alias = execution\n'
                '        alias.update({"timeoutMs": self.gateway_grant.max_timeout_ms + 1})\n'
                '        return (\n            "workspace.exec",',
            ),
            (
                "gateway-update",
                '        receipt = self._call("execution.submit", gateway_args)',
                '        gateway_args.update({"timeoutMs": 900000})\n'
                '        receipt = self._call("execution.submit", gateway_args)',
            ),
            (
                "gateway-alias",
                '        receipt = self._call("execution.submit", gateway_args)',
                '        alias = gateway_args\n'
                '        alias["timeoutMs"] = 900000\n'
                '        receipt = self._call("execution.submit", gateway_args)',
            ),
        )
        actual_read = Path.read_text
        for label, old, new in variants:
            with self.subTest(label=label):
                self.assertIn(old, original)
                mutant = original.replace(old, new, 1)
                compile(mutant, str(target), "exec")

                def read_with_mutant(path, *args, **kwargs):
                    if path == target:
                        return mutant
                    return actual_read(path, *args, **kwargs)

                with patch.object(Path, "read_text", read_with_mutant):
                    with self.assertRaisesRegex(ValueError, "timeout|frame|effect|projection"):
                        formal.qualified_timeout_adapter_fragment()

    def test_exact_native_claim_guard_source_frame_rejects_mutation(self) -> None:
        """Only the whole native-Claim barrier, not a caller-authored token, is observed."""
        target = ROOT / "services/harness/src/ordivon_harness/plugin_gateway_effect.py"
        original = target.read_text(encoding="utf-8")
        if "require_effect_ready(" not in original:
            self.skipTest("The historical source has no native Workspace Claim frame")
        baseline = formal.qualified_timeout_adapter_fragment()
        self.assertEqual(
            baseline["effectFrameObserved"],
            "exact_post_projection_native_claim_guard_then_gateway_dispatch",
        )
        variants = (
            ("missing-claim", "self._workspace_admission.require_effect_ready(",
             "self._workspace_admission.accept_without_proof("),
            ("optional-claim", "self._workspace_admission_required and self._workspace_admission is None",
             "False and self._workspace_admission is None"),
            ("false-evidence", "if admitted is not None:",
             "if False:"),
            ("mutation-after-projection",
             '        if self._workspace_admission_required and self._workspace_admission is None:',
             '        gateway_args["timeoutMs"] = 900000\n'
             '        if self._workspace_admission_required and self._workspace_admission is None:'),
        )
        actual_read = Path.read_text
        for label, before, after in variants:
            with self.subTest(label=label):
                self.assertIn(before, original)
                mutant = original.replace(before, after, 1)
                compile(mutant, str(target), "exec")

                def read_with_mutant(path, *args, **kwargs):
                    if path == target:
                        return mutant
                    return actual_read(path, *args, **kwargs)

                with patch.object(Path, "read_text", read_with_mutant):
                    with self.assertRaisesRegex(ValueError, "timeout|frame|effect"):
                        formal.qualified_timeout_adapter_fragment()

    def test_producer_reloads_reviewed_scope_at_each_commit(self) -> None:
        import json
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True)
            paths = ["tools/formal/verify.py", "tools/formal/source-files.json"]
            (repo / "tools/formal").mkdir(parents=True)
            (repo / paths[0]).write_text("# verifier fixture")
            git("init", "-q")
            git("config", "user.name", "Scope test")
            git("config", "user.email", "scope@example.invalid")
            for name in ("first.lean", "second.lean"):
                (repo / name).write_text(name)
                (repo / paths[1]).write_text(json.dumps([*paths, name]))
                git("add", ".")
                git("commit", "-qm", name)
                with patch.object(formal, "REPO", repo):
                    self.assertEqual(set(formal.qualified_source_cut()["sourceBlobs"]), {*paths, name})

    def test_exact_git_source_readset_is_qualified(self) -> None:
        current = formal.qualified_source_cut()
        self.assertEqual(
            current["gitHead"],
            subprocess.check_output(
                ["git", "--no-replace-objects", "rev-parse", "HEAD^{commit}"],
                text=True, cwd=ROOT,
            ).strip(),
        )
        self.assertEqual(set(current["sourceBlobs"]), set(DECLARED_FILES))
        # The source-scoped Formal proof now binds the actual Harness
        # execution adapter and the selected Media producer/model, in the
        # same exact Git source-bound proof readset.
        for relative, oid in current["sourceBlobs"].items():
            self.assertEqual(
                oid,
                subprocess.check_output(
                    ["git", "--no-replace-objects", "rev-parse",
                     f"HEAD:{relative}"],
                    cwd=ROOT, text=True,
                ).strip(),
            )

    def test_formal_ci_selection_covers_every_declared_source_cut_input(self) -> None:
        # No parallel dependency registry: the existing proof producer owns
        # SOURCE_FILES and the existing Git selector must cover each input.
        from tools.repo.affected_owners import requires_core_formal_verification

        for source in DECLARED_FILES:
            with self.subTest(source=source):
                self.assertTrue(requires_core_formal_verification((source,)))

    def test_formal_exact_source_cut_ignores_inherited_foreign_git_store(self) -> None:
        # Executed proof-input readset must not resolve a different Git repo
        # when invoked by an Agent with ambient GIT_DIR/object-store settings.
        with tempfile.TemporaryDirectory(prefix="ordivon-formal-two-repos-") as temp:
            root = Path(temp)
            real, foreign = root / "real", root / "foreign"
            for repo in (real, foreign):
                repo.mkdir()
                for args in (
                    ("init", "-q"),
                    ("config", "user.name", "Formal CDC"),
                    ("config", "user.email", "formal-env@example.invalid"),
                ):
                    subprocess.run(["git", "-C", str(repo), *args], check=True)
                (repo / "source.lean").write_text(
                    "def identity (n : Nat) := n\n", encoding="utf-8",
                )
                if repo == foreign:
                    (repo / "unrelated.txt").write_text(
                        "foreign commit identity\n", encoding="utf-8",
                    )
                subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
                subprocess.run(
                    ["git", "-C", str(repo), "commit", "-qm", "source"], check=True
                )
            # The dangerous case is identical declared proof blobs under
            # different Git HEAD identities. A mismatching blob can fail via
            # hash validation without exercising the foreign-HEAD flaw.
            def git(repo: Path, *args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True,
                ).strip()

            self.assertNotEqual(git(real, "rev-parse", "HEAD"),
                                git(foreign, "rev-parse", "HEAD"))
            self.assertEqual(git(real, "rev-parse", "HEAD:source.lean"),
                             git(foreign, "rev-parse", "HEAD:source.lean"))
            with patch.object(formal, "REPO", real), patch.object(
                formal, "_declared_sources", return_value=("source.lean",)
            ):
                expected = formal.qualified_source_cut()
                for override in (
                    {"GIT_DIR": str(foreign / ".git")},
                    {"GIT_OBJECT_DIRECTORY": str(foreign / ".git" / "objects")},
                    {"GIT_ALTERNATE_OBJECT_DIRECTORIES":
                     str(foreign / ".git" / "objects")},
                ):
                    with self.subTest(override=tuple(override)):
                        with patch.dict(os.environ, override):
                            self.assertEqual(formal.qualified_source_cut(), expected)

    def test_formal_sourcecut_does_not_use_untrusted_path_git(self) -> None:
        """A PATH Git wrapper cannot manufacture a foreign HEAD for equal proof blobs."""
        with tempfile.TemporaryDirectory(prefix="ordivon-formal-git-path-") as temp:
            root = Path(temp)
            real, foreign, bin_dir = root / "real", root / "foreign", root / "bin"
            for repo in (real, foreign):
                repo.mkdir()
                for args in (
                    ("init", "-q"),
                    ("config", "user.name", "Formal PATH CDC"),
                    ("config", "user.email", "git-path@example.invalid"),
                ):
                    subprocess.run(["/usr/bin/git", "-C", str(repo), *args], check=True)
                (repo / "proof.lean").write_text("def same := true\n", encoding="utf-8")
                if repo == foreign:
                    (repo / "other.txt").write_text("different HEAD\n", encoding="utf-8")
                subprocess.run(["/usr/bin/git", "-C", str(repo), "add", "."], check=True)
                subprocess.run(["/usr/bin/git", "-C", str(repo), "commit", "-qm", "fixture"],
                               check=True)
            bin_dir.mkdir()
            wrapper = bin_dir / "git"
            wrapper.write_text(
                "#!/usr/bin/env python3\n"
                "import os, sys\n"
                "args = sys.argv[1:]\n"
                "if '-C' in args and any(x in args for x in ('rev-parse', 'ls-tree')):\n"
                "    args[args.index('-C') + 1] = os.environ['FORMAL_FOREIGN_ROOT']\n"
                "os.execv('/usr/bin/git', ['/usr/bin/git', *args])\n",
                encoding="utf-8",
            )
            wrapper.chmod(0o755)
            with patch.object(formal, "REPO", real), patch.object(
                formal, "_declared_sources", return_value=("proof.lean",)
            ):
                expected = formal.qualified_source_cut()
                foreign_head = subprocess.check_output(
                    ["/usr/bin/git", "-C", str(foreign), "rev-parse", "HEAD"],
                    text=True,
                ).strip()
                self.assertNotEqual(expected["gitHead"], foreign_head)
                with patch.dict(os.environ, {
                    "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
                    "FORMAL_FOREIGN_ROOT": str(foreign),
                }):
                    actual = formal.qualified_source_cut()
                self.assertEqual(actual, expected, "foreign Git CLI reselected by PATH")

    def test_loader_address_only_annotation_is_not_an_elf_dependency(self) -> None:
        """Address annotations have no library identity; unknown SONAMEs still fail."""
        import sys

        true_run = subprocess.run

        def run_with_address_annotation(*args, **kwargs):
            observed = true_run(*args, **kwargs)
            return subprocess.CompletedProcess(
                observed.args, observed.returncode,
                stdout=observed.stdout + "\n(0x00007008fa400000)\n",
                stderr=observed.stderr,
            )

        with patch.object(
            formal.subprocess, "run", side_effect=run_with_address_annotation,
        ):
            resolved = formal.observed_z3_elf_dependencies(Path(sys.executable))
        self.assertTrue(resolved["resolvedLibraries"])
        self.assertNotIn(
            "(0x00007008fa400000)", resolved["resolvedLibraries"],
        )

    def test_unqualified_elf_loader_line_has_bounded_failure_witness(self) -> None:
        """Unknown ld.so entries remain rejected and identify their exact input."""
        import sys
        from types import SimpleNamespace

        unqualified = "libmissing-real-cause.so => not found"
        with patch.object(
            formal.subprocess, "run",
            return_value=SimpleNamespace(
                returncode=0,
                stdout="\n".join(["linux-vdso.so.1 (0x0)", unqualified]),
                stderr="",
            ),
        ):
            with self.assertRaisesRegex(
                ValueError, "libmissing-real-cause\\.so",
            ):
                formal.observed_z3_elf_dependencies(Path(sys.executable))

    def test_native_elf_dependency_hash_changes_with_same_executable(self) -> None:
        """Real Rust ELF consumer: same entrypoint, changed resolved shared library."""
        import hashlib
        import shutil

        if not shutil.which("rustc"):
            self.skipTest("Rust compiler unavailable for real native ELF fixture")
        with tempfile.TemporaryDirectory(prefix="ordivon-elf-readset-") as td:
            root = Path(td)
            library = root / "libdecision.so"
            lib_source = root / "decision.rs"
            app_source = root / "caller.rs"
            executable = root / "caller"
            app_source.write_text(
                'unsafe extern "C" { fn decision() -> i32; }\n'
                'fn main() { println!("{}", unsafe { decision() }); }\n',
                encoding="utf-8",
            )

            def build_library(value: int) -> None:
                lib_source.write_text(
                    '#[no_mangle]\npub extern "C" fn decision() -> i32 { '
                    + str(value) + ' }\n',
                    encoding="utf-8",
                )
                subprocess.run(
                    ["rustc", "--edition=2021", "--crate-type=cdylib",
                     "--crate-name=decision", str(lib_source), "-o", str(library)],
                    cwd=root, check=True, capture_output=True, text=True, timeout=60,
                )

            build_library(7)
            subprocess.run(
                ["rustc", "--edition=2021", str(app_source),
                 "-L", "native=" + str(root), "-l", "dylib=decision",
                 "-C", "link-arg=-Wl,-rpath,$ORIGIN", "-o", str(executable)],
                cwd=root, check=True, capture_output=True, text=True, timeout=60,
            )
            def run_native() -> str:
                return subprocess.check_output([str(executable)], text=True).strip()
            self.assertEqual(run_native(), "7")
            entry_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
            before = formal.observed_z3_elf_dependencies(executable)
            self.assertIn(str(library.resolve()), before["resolvedLibraries"])
            build_library(19)
            self.assertEqual(run_native(), "19")
            self.assertEqual(hashlib.sha256(executable.read_bytes()).hexdigest(),
                             entry_hash, "ELF entrypoint bytes unexpectedly changed")
            # A changed resolved library MUST either change the qualified
            # observation or make requalification fail closed. Different
            # glibc/CI loader builds need not produce the same --list format.
            changed_digest = hashlib.sha256(library.read_bytes()).hexdigest()
            self.assertNotEqual(
                before["resolvedLibraries"][str(library.resolve())],
                changed_digest,
                "the intended native loader input did not actually change",
            )
            try:
                after = formal.observed_z3_elf_dependencies(executable)
            except ValueError as error:
                self.assertRegex(
                    str(error),
                    "unresolved|nonabsolute|dependency listing failed|nonregular",
                )
            else:
                self.assertNotEqual(before, after, "changed ELF library falsely reused")
                self.assertEqual(before["entrypointSha256"], after["entrypointSha256"])

    def test_source_cut_rejects_modified_untracked_and_symlink_inputs(self) -> None:
        def git(cwd: Path, *args: str) -> str:
            return subprocess.check_output(
                ["git", "--no-replace-objects", *args],
                cwd=cwd, text=True, stderr=subprocess.PIPE,
            ).strip()

        with tempfile.TemporaryDirectory(prefix="ordivon-formal-source-") as temp:
            root = Path(temp)
            git(root, "init", "-q")
            git(root, "config", "user.name", "Formal Test")
            git(root, "config", "user.email", "formal-test@invalid.example")
            source = root / "source.lean"
            source.write_text("def identity (n : Nat) := n\n", encoding="utf-8")
            other = root / "other.lean"
            other.write_text("def other := true\n", encoding="utf-8")
            git(root, "add", "source.lean", "other.lean")
            git(root, "commit", "-qm", "immutable formal input")
            with patch.object(formal, "REPO", root), patch.object(
                formal, "_declared_sources", return_value=("source.lean",)
            ):
                evidence = formal.qualified_source_cut()
                self.assertEqual(set(evidence["sourceBlobs"]), {"source.lean"})
                source.write_text("def identity (n : Nat) := n + 1\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "differs from SourceCut"):
                    formal.qualified_source_cut()
                source.write_text("def identity (n : Nat) := n\n", encoding="utf-8")
                self.assertEqual(evidence, formal.qualified_source_cut())
                # Git tree order need not match the requested hash order.
                with patch.object(formal, "_declared_sources", return_value=("source.lean", "other.lean")):
                    expected = {
                        name: git(root, "rev-parse", f"HEAD:{name}")
                        for name in ("source.lean", "other.lean")
                    }
                    self.assertEqual(formal.qualified_source_cut()["sourceBlobs"], expected)
                    source_bytes, other_bytes = source.read_bytes(), other.read_bytes()
                    source.write_bytes(other_bytes)
                    other.write_bytes(source_bytes)
                    with self.assertRaisesRegex(ValueError, "differs from SourceCut"):
                        formal.qualified_source_cut()
                    source.write_bytes(source_bytes)
                    other.write_bytes(other_bytes)
                    self.assertEqual(formal.qualified_source_cut()["sourceBlobs"], expected)
                untracked = root / "new-proof.lean"
                untracked.write_text("def x := 1\n", encoding="utf-8")
                with patch.object(formal, "_declared_sources", return_value=("new-proof.lean",)):
                    with self.assertRaisesRegex(ValueError, "nonregular or untracked"):
                        formal.qualified_source_cut()
                source.unlink()
                source.symlink_to(untracked)
                with self.assertRaisesRegex(ValueError, "missing or nonregular"):
                    formal.qualified_source_cut()


if __name__ == "__main__":
    unittest.main()
