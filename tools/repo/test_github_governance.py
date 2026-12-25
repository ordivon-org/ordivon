#!/usr/bin/env python3
"""Repository GitHub governance acceptance must not disappear under Python -O."""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_FORMAL_SOURCE_FILES = json.loads((ROOT / "tools/formal/source-files.json").read_text())
SCRIPT = ROOT / "tools/repo/check_github_governance.py"
DEPENDABOT = ROOT / ".github/dependabot.yml"


def effective_ci_steps(job: dict) -> list[dict]:
    """Observe the setup action actually invoked by a native workflow lane."""
    import yaml

    expanded = []
    for step in job["steps"]:
        if step.get("uses") == "./.github/actions/setup-root-verification":
            action = yaml.safe_load(
                (ROOT / step["uses"] / "action.yml").read_text(encoding="utf-8")
            )
            if action["runs"]["using"] != "composite":
                raise ValueError("root setup is not a native composite")
            expanded.extend(action["runs"]["steps"])
        else:
            expanded.append(step)
    return expanded


def required_ci_steps(workflow: dict) -> list[dict]:
    """Current source-qualified preflight plus actual isolated Owner executor.

    The protected root-verification check is the fail-closed aggregate job;
    task execution lives in the dependent jobs, not in that check itself.
    """
    jobs = workflow["jobs"]
    return [
        *effective_ci_steps(jobs["root-preflight"]),
        *effective_ci_steps(jobs["repo-mechanics"]),
        *effective_ci_steps(jobs["owner-verification"]),
    ]


VERIFY = """
import importlib.util
import sys
from pathlib import Path
script, manifest, *overrides = sys.argv[1:]
sys.path.insert(0, str(Path(script).parent))
spec = importlib.util.spec_from_file_location("github_governance_under_test", script)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.DEPENDABOT = Path(manifest)
if overrides:
    from unittest.mock import patch
    original_read_text = Path.read_text
    def source_read_text(path, *args, **kwargs):
        if path == module.ROOT / "renovate.json":
            return original_read_text(Path(overrides[0]), *args, **kwargs)
        return original_read_text(path, *args, **kwargs)
    with patch.object(Path, "read_text", source_read_text):
        raise SystemExit(module.main())
raise SystemExit(module.main())
"""


# Exact finite Formal receipt acceptance fixture for the existing GitHub consumer.
# This models the expected checker output, not a real mathematical proof.
# The fixture uses the Formal producer's single qualified source universe.
# Independent expected probes still falsify a missing or forged theorem.

_FORMAL_PROBE_ORACLES = (
    ("Lean kernel R2.1 relational composition", 0),
    ("Leanchecker replays R2.1 core declarations", 0),
    ("Lean kernel qualified variation frame and countermodels", 0),
    ("Lean kernel consumer-owned R2.1 retirement closure challenge", 0),
    ("Leanchecker replays consumer-owned retirement challenge", 0),
    ("Leanchecker replays R2.1 variation declarations", 0),
    ("Lean kernel Composition claim support and withdrawal", 0),
    ("Leanchecker replays Composition claim support", 0),
    ("Lean compiler accepts forged axiom-free proof when kernel skipped", 0),
    ("Leanchecker rejects forged false declaration", 1),
    ("Lean kernel Media processing admission model", 0),
    ("Lean kernel Media Creative Library Catalog acceptance", 0),
    ("Lean kernel Media TimedText delivery precision", 0),
    ("Lean kernel Media Output byte identity", 0),
    ("Lean kernel Media dependency impact model", 0),
    ("Lean kernel Media archive visual relation conservation", 0),
    ("Z3 IEEE-754 Media loudness profile model", 0),
    ("Lean rejects false theorem", 1),
    ("Z3: sat", 0), ("Z3: unsat", 0),
    ("cvc5: sat", 0), ("cvc5: unsat", 0),
    ("Verus Rust proof", 0), ("Verus rejects false postcondition", 1),
    ("Dafny method proof", 0), ("Dafny rejects false postcondition", 4),
    ("Kani native Rust bounded proof", 0),
    ("Kani rejects reachable assertion failure", 1),
    ("Quint typed state machine", 0),
    ("Quint rejects type error", 1),
    ("Alloy finite SAT model", 0),
)
_FORMAL_TOOLS = ("lean", "leanchecker", "z3", "cvc5", "verus", "dafny", "kani", "quint", "alloy")

def _qualified_formal_test_receipt(
    checkout: Path, source_cut: str, fake_bin_dir: Path
) -> dict:
    """Positive fake-checker protocol fixture; never a proof or trusted result."""
    import hashlib
    fake_bin_dir.mkdir(parents=True, exist_ok=True)
    fixture_binaries = {}
    for name in _FORMAL_TOOLS:
        executable = fake_bin_dir / name
        executable.write_bytes(("fixture executable: " + name).encode("utf-8"))
        executable.chmod(0o700)
        fixture_binaries[name] = {
            "path": str(executable.resolve(strict=True)), "version": "fixture",
            "sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
        }
    sources = {
        rel: subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(checkout), "rev-parse",
             "HEAD:" + rel], text=True,
        ).strip()
        for rel in _FORMAL_SOURCE_FILES
    }
    # Real Alloy's launcher uses an application JAR and a bundled JVM.
    # These are separate executable inputs, not contained in the ELF SHA.
    resource_paths = {
        "alloyAppJar": fake_bin_dir.parent / "lib/app/org.alloytools.alloy.dist.jar",
        "alloyJvm": fake_bin_dir.parent / "lib/runtime/lib/server/libjvm.so",
    }
    resource_records = {}
    for name, resource in resource_paths.items():
        resource.parent.mkdir(parents=True, exist_ok=True)
        resource.write_bytes(("fixture Alloy dependency: " + name).encode("utf-8"))
        resource_records[name] = {
            "path": str(resource.resolve(strict=True)),
            "sha256": hashlib.sha256(resource.read_bytes()).hexdigest(),
        }
    return {
        "kind": "source-scoped-native-formal-toolchain-check",
        "status": "PASS", "sourceCut": source_cut,
        "gitObjectFormat": "sha1",
        "sourceQualification": "EXACT_GIT_BLOBS_CHECKED_PRE_AND_POST",
        "toolQualification": "MISE_RESOLVED_EXECUTABLE_SHA256_PRE_AND_POST",
        "toolResources": resource_records,
        "proofReuseAdmissible": False,
        "sourceFragmentRefinement": {
            "scope": "source_ast_python_option_timeout_and_gateway_projection_only",
            "producerPath": "services/harness/src/ordivon_harness/plugin_gateway_effect.py",
            "model": "OrdivonR21.TimeoutConnection.modeledBehavior",
            "sourceAstAnchorsObserved": True,
            "effectFrameObserved": "exact_post_projection_return_and_immediate_gateway_dispatch",
            "codeFragmentRefined": False,
            "sourceRefinementStanding": "UNKNOWN",
            "runtimeRustRefined": False,
            "installedCurrentness": "UNKNOWN",
        },
        "implementationRefinement": "UNKNOWN",
        "installedCurrentness": "UNKNOWN",
        "sourceBlobs": sources,
        "toolBinaries": fixture_binaries,
        "count": len(_FORMAL_PROBE_ORACLES),
        "probes": [
            {"probe": label, "result": "PASS", "rc": rc}
            for label, rc in _FORMAL_PROBE_ORACLES
        ],
    }


class MonorepoCodeQLTests(unittest.TestCase):
    def test_active_root_matrix_and_negative_falsifiers(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("github_governance_codeql", SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(SCRIPT.parent))
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.pop(0)
        source = (ROOT / ".github/workflows/codeql.yml").read_text(encoding="utf-8")
        module.validate_monorepo_codeql(source)
        corruptions = (
            source.replace("python, javascript-typescript, rust", "python, javascript-typescript", 1),
            source.replace("  merge_group:\n", "  skipped_merge_group:\n", 1),
            source.replace("  pull_request:\n    branches: [main]", "  pull_request: false", 1),
            source.replace(
                '  schedule:\n    - cron: "17 19 * * 0"',
                "  schedule: []",
                1,
            ),
            source.replace("security-events: write", "security-events: read", 1),
            re.sub(r"github/codeql-action/analyze@[0-9a-f]{40}",
                   "github/codeql-action/analyze@v4", source, count=1),
        )
        for corrupt in corruptions:
            self.assertNotEqual(corrupt, source)
            with self.subTest(mutant=corrupt[:120]):
                with self.assertRaises(AssertionError):
                    module.validate_monorepo_codeql(corrupt)


    def test_codeql_release_family_is_coherent_not_frozen(self) -> None:
        from tools.repo.github_governance.codeql import validate_monorepo_codeql

        source = (ROOT / ".github/workflows/codeql.yml").read_text(encoding="utf-8")
        pins = re.findall(r"github/codeql-action/(?:init|analyze)@([0-9a-f]{40})", source)
        self.assertEqual(len(pins), 2)
        self.assertEqual(len(set(pins)), 1)
        alternative = "a" * 40 if pins[0] != "a" * 40 else "b" * 40
        updated = source.replace(pins[0], alternative)
        validate_monorepo_codeql(updated)
        for mutant in (
            source.replace(pins[0], alternative, 1),
            updated.replace(alternative, "v4", 1),
            updated.replace(alternative, alternative[:-1], 1),
            source.replace(
                "      - name: Analyze code",
                "      - name: Duplicate init\n        uses: github/codeql-action/init@"
                + pins[0] + "\n      - name: Analyze code",
                1,
            ),
        ):
            with self.subTest(mutant=mutant):
                with self.assertRaisesRegex(AssertionError, "CodeQL init/analyze SHA"):
                    validate_monorepo_codeql(mutant)


class GovernanceAcceptanceTests(unittest.TestCase):
    def assert_exact_python_lock(self, path: str, pin: str) -> None:
        """An owner-local interpreter, exact Python requirement and lock must agree."""
        import tomllib

        self.assertRegex(pin, r"^\d+\.\d+\.\d+$")
        owner = ROOT / path
        project = tomllib.loads((owner / "pyproject.toml").read_text(encoding="utf-8"))
        lock = tomllib.loads((owner / "uv.lock").read_text(encoding="utf-8"))
        self.assertEqual(project["project"]["requires-python"], f"=={pin}")
        self.assertEqual((owner / ".python-version").read_text(encoding="utf-8").strip(), pin)
        self.assertEqual(lock["requires-python"], project["project"]["requires-python"])

    def assert_native_project(self, path: str, verify: str, queue: str) -> None:
        from tools.repo.affected_owners import verification_projects

        project, = (p for p in verification_projects(ROOT) if p.root == path + "/")
        self.assertEqual(project.name, "//" + path)
        self.assertEqual(project.task, f"//{path}:{verify}")
        self.assertEqual(project.queue_task, f"//{path}:{queue}")

    def run_contract(
        self,
        *,
        invalid: bool,
        optimized: bool,
        duplicate_uv: bool = False,
        renovate_override: dict | None = None,
    ) -> subprocess.CompletedProcess[str]:
        source = DEPENDABOT.read_text(encoding="utf-8")
        if invalid:
            self.assertEqual(source.count("version: 2"), 1)
            source = source.replace("version: 2", "version: 9", 1)
        if duplicate_uv:
            source += (
                "\n  - package-ecosystem: uv\n"
                '    directory: "/"\n'
                "    schedule:\n      interval: weekly\n"
            )
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "dependabot.yml"
            manifest.write_text(source, encoding="utf-8")
            override_file = Path(directory) / "renovate.json"
            if renovate_override is not None:
                override_file.write_text(json.dumps(renovate_override), encoding="utf-8")
            return subprocess.run(
                [
                    sys.executable,
                    *(["-O"] if optimized else []),
                    "-c",
                    VERIFY,
                    str(SCRIPT),
                    str(manifest),
                    *([str(override_file)] if renovate_override is not None else []),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=35,
                check=False,
            )

    def test_root_ci_does_not_install_unselected_owners(self) -> None:
        """Root mechanics must not fetch Nextest/Godot for Repo-only PRs."""
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = required_ci_steps(workflow)
        by_name = {step["name"]: step for step in steps}
        setup = by_name["Install monorepo toolchain"]
        self.assertIs(setup["with"]["install"], False)
        root_install = by_name["Install root verification tools"]["run"]
        # Assert semantic constraints rather than freezing an exact Bash
        # rendering; native mise may retry a transient upstream download.
        self.assertIn("set -euo pipefail", root_install)
        self.assertEqual(root_install.count("mise install"), 1)
        self.assertIn("MISE_JOBS=2 MISE_HTTP_TIMEOUT=30 mise install", root_install)
        self.assertIn("for attempt in 1 2 3; do", root_install)
        self.assertIn('if [ "$attempt" -eq 3 ]; then', root_install)
        self.assertIn("exit 1", root_install)
        self.assertNotIn("--monorepo", root_install)
        jobs = workflow["jobs"]
        self.assertNotIn("needs", jobs["root-preflight"])
        self.assertNotIn("needs", jobs["repo-mechanics"])
        preflight = [step["name"] for step in effective_ci_steps(jobs["root-preflight"])]
        mechanics = [step["name"] for step in effective_ci_steps(jobs["repo-mechanics"])]
        owner = [step["name"] for step in effective_ci_steps(jobs["owner-verification"])]
        self.assertLess(preflight.index("Install root verification tools"),
                        preflight.index("Select affected owners"))
        self.assertNotIn("Repository mechanics", preflight)
        self.assertLess(mechanics.index("Install root verification tools"),
                        mechanics.index("Repository mechanics"))
        self.assertIn("Verify affected owners", owner)

    def test_shared_ci_inputs_keep_cross_cutting_verification(self) -> None:
        """Extracting a CI capability must not narrow its original consumer scope."""
        from tools.repo import affected_owners

        projects = affected_owners.verification_projects()
        for relative in (
            ".github/actions/setup-root-verification/action.yml",
            "tools/repo/verify_authority_history.sh",
            "tools/repo/pg_issuer_consumer.py",
            "docs/architecture/structure-r2-transition-r1.json",
        ):
            with self.subTest(source=relative):
                self.assertEqual(
                    affected_owners.owners_for_paths([relative]),
                    projects,
                )

    def test_history_guard_preserves_event_contract_and_exit_status(self) -> None:
        """Run the extracted script with a controlled native checker substitute."""
        import os
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        jobs = workflow["jobs"]
        history_calls = [
            (lane, step)
            for lane, job in jobs.items()
            for step in job.get("steps", [])
            if "bash tools/repo/verify_authority_history.sh" in step.get("run", "")
        ]
        self.assertEqual([lane for lane, _ in history_calls], ["root-preflight"])
        self.assertIn("root-preflight", jobs["owner-verification"]["needs"])
        self.assertIn("root-preflight", jobs["root-verification"]["needs"])
        self.assertEqual(history_calls[0][1]["run"].strip(), "bash tools/repo/verify_authority_history.sh")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            checker = folder / "python3"
            checker.write_text(
                '#!/bin/bash\n'
                'printf "%s\\n" "$@" > "$RECORD"\n'
                'exit "$CHECK_RC"\n',
                encoding="utf-8",
            )
            checker.chmod(0o755)
            record = folder / "calls"
            common = {**os.environ, "PATH": str(folder) + os.pathsep + os.environ.get("PATH", ""),
                      "RECORD": str(record), "PR_BASE": "a", "PR_HEAD": "b",
                      "GROUP_BASE": "c", "GROUP_HEAD": "d", "PUSH_BEFORE": "e",
                      "PUSH_HEAD": "f", "CHECK_RC": "0"}
            for event, base, head in (("pull_request", "a", "b"),
                                      ("merge_group", "c", "d"), ("push", "e", "f")):
                with self.subTest(event=event):
                    for code in ("0", "9"):
                        result = subprocess.run(
                            ["bash", "tools/repo/verify_authority_history.sh"],
                            cwd=ROOT, env={**common, "EVENT_NAME": event, "CHECK_RC": code},
                            capture_output=True, text=True, timeout=10, check=False,
                        )
                        self.assertEqual(result.returncode, int(code), result.stderr)
                        self.assertEqual(record.read_text().splitlines(), [
                            "catalogs/authorities/scripts/check_historical_registration.py",
                            "--base", base, "--head", head,
                        ])
            for empty in ("", "0" * 40):
                record.unlink(missing_ok=True)
                result = subprocess.run(
                    ["bash", "tools/repo/verify_authority_history.sh"],
                    cwd=ROOT, env={**common, "EVENT_NAME": "push", "PUSH_BEFORE": empty},
                    capture_output=True, text=True, timeout=10, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(record.exists())

    def test_repo_mechanics_runs_the_existing_retirement_guard(self) -> None:
        """Archived-source protection is part of the actual protected root CI."""
        import tomllib
        import yaml

        tasks = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))["tasks"]
        script = tasks["repo:ci"]["run"]
        commands = [line.strip() for line in script.splitlines()]
        self.assertEqual(commands.count("mise run repo:retirement:verify"), 1)
        retirement = tasks["repo:retirement:verify"]["run"]
        self.assertIn("tools/repo/check_archived_source_boundary.py", retirement)
        self.assertIn("tools/repo/test-check-archived-source-boundary.sh", retirement)
        native_smoke = (ROOT / "tools/repo/test-check-archived-source-boundary.sh").read_text(encoding="utf-8")
        self.assertIn('TMP="$(mktemp -d)"', native_smoke)
        self.assertNotIn("/root/ordivon-migration-tmp", native_smoke)
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        mechanics = next(
            step["run"]
            for step in workflow["jobs"]["repo-mechanics"]["steps"]
            if step.get("name") == "Repository mechanics"
        )
        self.assertIn("mise run repo:ci", mechanics)

    def test_root_mise_retry_runs_only_native_install_and_preserves_failures(self) -> None:
        """A finite upstream outage retries missing tools and never masks exhaustion."""
        import os
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        scripts = []
        for job in ("root-preflight", "repo-mechanics", "owner-verification"):
            matches = [
                step["run"] for step in effective_ci_steps(workflow["jobs"][job])
                if step["name"] == "Install root verification tools"
            ]
            self.assertEqual(len(matches), 1, job)
            scripts.extend(matches)
        self.assertEqual(len(set(scripts)), 1, "all three lanes must share the retry contract")
        script = scripts[0]
        for fail_until, expected_rc, expected_calls in (
            (0, 0, 1), (1, 0, 2), (2, 0, 3), (9, 1, 3)
        ):
            with self.subTest(fail_until=fail_until), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                tool = folder / "mise"
                record = folder / "calls"
                delays = folder / "delays"
                fake_sleep = folder / "sleep"
                fake_sleep.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$DELAYS"\n')
                fake_sleep.chmod(0o755)
                tool.write_text(r"""#!/usr/bin/env bash
if [[ "$#" != 1 || "$1" != install ]]; then exit 91; fi
printf "%s,%s,%s\n" "$MISE_JOBS" "$MISE_HTTP_TIMEOUT" "$*" >> "$RECORD"
n=$(wc -l < "$RECORD")
if ((n <= FAIL_UNTIL)); then exit 7; fi
exit 0
""")
                tool.chmod(0o755)
                env = os.environ.copy()
                env.update({
                    "PATH": str(folder) + os.pathsep + env.get("PATH", ""),
                    "RECORD": str(record),
                    "DELAYS": str(delays),
                    "FAIL_UNTIL": str(fail_until),
                })
                observed = subprocess.run(
                    ["/usr/bin/bash", "-c", script], cwd=ROOT, env=env,
                    capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(observed.returncode, expected_rc, observed.stderr)
                self.assertEqual(
                    record.read_text().splitlines(),
                    ["2,30,install"] * expected_calls,
                )
                self.assertEqual(
                    delays.read_text().splitlines() if delays.exists() else [],
                    ["3", "6"][:expected_calls - 1],
                )
                self.assertEqual(
                    "NETWORK_UPSTREAM_TOOL_DOWNLOAD_UNAVAILABLE" in observed.stderr,
                    expected_rc != 0,
                )

    def test_selected_owner_preinstall_is_native_scoped_and_bounded(self) -> None:
        """Actual CI preflight installs only selected native Owner toolchains."""
        import os
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = {row["name"]: row for row in workflow["jobs"]["owner-verification"]["steps"]}
        script = steps["Preinstall selected Owner tools with native mise"]["run"]
        self.assertEqual(
            steps["Preinstall selected Owner tools with native mise"]["env"]["GITHUB_TOKEN"],
            "$" + "{{ github.token }}",
        )
        self.assertNotIn("GITHUB_TOKEN", steps["Verify affected owners"].get("env", {}))
        self.assertIn('mise --cd "$root" install', script)
        self.assertIn('for attempt in 1 2 3; do', script)
        self.assertNotIn("--monorepo", script)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = root / "mise"
            record = root / "calls"
            delays = root / "delays"
            fake_sleep = root / "sleep"
            fake_sleep.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$DELAYS"\n')
            fake_sleep.chmod(0o755)
            fake.write_text(
                '#!/usr/bin/env bash\n'
                'if [[ "$1" != --cd || "$3" != install ]]; then exit 91; fi\n'
                'printf "%s,%s,%s,%s\\n" "$MISE_JOBS" "$MISE_HTTP_TIMEOUT" '
                '"${GITHUB_TOKEN:+token}" "$2" >> "$RECORD"\n'
                'if [[ "${ALWAYS_FAIL:-0}" == 1 ]]; then exit 41; fi\n'
                'if [[ "$2" == services/runtime && $(grep -c "services/runtime" "$RECORD") == 1 ]]; then exit 42; fi\n',
                encoding="utf-8",
            )
            fake.chmod(0o755)
            env = os.environ.copy()
            env.update({
                "PATH": str(root) + os.pathsep + env.get("PATH", ""),
                "RUNNER_TEMP": str(root),
                "RECORD": str(record),
                "DELAYS": str(delays),
                "GITHUB_TOKEN": "bounded-test-read-only-token",
                "OWNER_TASKS_JSON": json.dumps(["//services/runtime:verify", "//domains/game:verify"]),
            })
            success = subprocess.run(
                ["/usr/bin/bash", "-c", script], cwd=ROOT, env=env,
                capture_output=True, text=True, timeout=18,
            )
            self.assertEqual(success.returncode, 0, success.stderr)
            self.assertEqual(
                record.read_text().splitlines(),
                [
                    "2,45,token,services/runtime",
                    "2,45,token,services/runtime",
                    "2,45,token,tools/formal",
                    "2,45,token,domains/game",
                ],
            )
            self.assertEqual(delays.read_text().splitlines(), ["1"])
            delays.write_text("")
            record.write_text("")
            env["ALWAYS_FAIL"] = "1"
            env["OWNER_TASKS_JSON"] = json.dumps(["//services/runtime:verify"])
            failure = subprocess.run(
                ["/usr/bin/bash", "-c", script], cwd=ROOT, env=env,
                capture_output=True, text=True, timeout=18,
            )
            self.assertNotEqual(failure.returncode, 0)
            self.assertEqual(
                record.read_text().splitlines(),
                ["2,45,token,services/runtime"] * 3,
            )
            self.assertEqual(delays.read_text().splitlines(), ["1", "2"])
            delays.write_text("")
            record.write_text("")
            env["ALWAYS_FAIL"] = "0"
            env["OWNER_TASKS_JSON"] = json.dumps(["//domains/finance:verify"])
            nested = subprocess.run(
                ["/usr/bin/bash", "-c", script], cwd=ROOT, env=env,
                capture_output=True, text=True, timeout=18,
            )
            self.assertEqual(nested.returncode, 0, nested.stderr)
            # Native Finance task source invokes ../../tools/formal: missing
            # Github-backed Lean/Z3/Quint/Alloy tools must be preinstalled by
            # the exact selected consumer, not installed by mise exec with a
            # 3-second release-metadata timeout during proof execution.
            self.assertEqual(
                record.read_text().splitlines()[-2:],
                ["2,45,token,domains/finance", "2,45,token,tools/formal"],
            )
            record.write_text("")
            env["OWNER_TASKS_JSON"] = json.dumps(["//platform/network:ci"])
            only_network = subprocess.run(
                ["/usr/bin/bash", "-c", script], cwd=ROOT, env=env,
                capture_output=True, text=True, timeout=18,
            )
            self.assertEqual(only_network.returncode, 0, only_network.stderr)
            self.assertEqual(
                record.read_text().splitlines(), ["2,45,token,platform/network"],
            )
            record.write_text("")
            env["OWNER_TASKS_JSON"] = "[]"
            empty = subprocess.run(
                ["/usr/bin/bash", "-c", script], cwd=ROOT, env=env,
                capture_output=True, text=True, timeout=18,
            )
            self.assertEqual(empty.returncode, 0, empty.stderr)
            self.assertEqual(record.read_text(), "")
            self.assertEqual(delays.read_text(), "", "successful installs must not back off")

    def test_sql_verifier_official_fallback_preserves_hash_and_fail_closed(self) -> None:
        """Execute the real native downloader with failed primary official endpoints."""
        import hashlib
        import os

        source = (ROOT / "tools/repo/install_sql_verifiers.sh").read_text()
        function = "download() {" + source.split("download() {", 1)[1].split(
            "\ndownload \\", 1
        )[0]
        self.assertIn("sha256sum", function)
        self.assertIn("--max-time 55", function)
        cases = (
            ("apt.postgresql.org", "apt-archive.postgresql.org"),
            ("github.com/osquery", "pkg.osquery.io"),
        )
        for primary, alternate in cases:
            self.assertIn("https://" + alternate + "/", source)
            with self.subTest(primary=primary), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                curl = folder / "curl"
                record = folder / "calls"
                destination = folder / "package.deb"
                payload = "pinned-test-binary"
                curl.write_text(
                    '#!/usr/bin/env bash\n'
                    'endpoint=""\ndst=""\n'
                    'for arg in "$@"; do\n'
                    '  dst="$arg"\n'
                    '  case "$arg" in https://*) endpoint="$arg";; esac\n'
                    'done\n'
                    'printf "%s\\n" "$endpoint" >> "$RECORD"\n'
                    'if [[ "$FAIL_BOTH" == 1 || "$endpoint" == *"$PRIMARY"* ]]; then exit 28; fi\n'
                    'if [[ "$endpoint" != *"$ALTERNATE"* ]]; then exit 91; fi\n'
                    'printf "%s" "$PAYLOAD" > "$dst"\n',
                    encoding="utf-8",
                )
                curl.chmod(0o755)
                script = (
                    "set -euo pipefail\n" + function + "\n"
                    'download "$PRIMARY_URL" "$DEST" "$EXPECTED" "$ALTERNATE_URL"\n'
                )
                env = os.environ.copy()
                env.pop("ORDIVON_SQL_DIST_DIR", None)
                env.pop("ORDIVON_SQL_DIST_CACHE_DIR", None)
                env.update({
                    "PATH": str(folder) + os.pathsep + env.get("PATH", ""),
                    "RECORD": str(record),
                    "DEST": str(destination),
                    "PAYLOAD": payload,
                    "EXPECTED": hashlib.sha256(payload.encode()).hexdigest(),
                    "PRIMARY": primary,
                    "ALTERNATE": alternate,
                    "PRIMARY_URL": "https://" + primary + "/pinned.deb",
                    "ALTERNATE_URL": "https://" + alternate + "/pinned.deb",
                    "FAIL_BOTH": "0",
                })
                def invoke():
                    return subprocess.run(
                        ["/usr/bin/bash", "-c", script], cwd=ROOT, env=env,
                        capture_output=True, text=True, timeout=15,
                    )
                accepted = invoke()
                self.assertEqual(accepted.returncode, 0, accepted.stderr)
                self.assertEqual(destination.read_text(), payload)
                self.assertEqual(len(record.read_text().splitlines()), 2)
                record.write_text("")
                env["EXPECTED"] = "0" * 64
                bad_digest = invoke()
                self.assertEqual(bad_digest.returncode, 7, bad_digest.stderr)
                self.assertIn("SHA-256 mismatch", bad_digest.stderr)
                record.write_text("")
                env["FAIL_BOTH"] = "1"
                unavailable = invoke()
                self.assertNotEqual(unavailable.returncode, 0)
                self.assertEqual(len(record.read_text().splitlines()), 2)
    def test_sql_distribution_cache_is_acceleration_not_authority(self) -> None:
        import hashlib
        import os

        source = (ROOT / "tools/repo/install_sql_verifiers.sh").read_text()
        function = "download() {" + source.split("download() {", 1)[1].split(
            "\ndownload \\", 1
        )[0]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cache = folder / "cache"
            cache.mkdir()
            record = folder / "calls"
            destination = folder / "package.deb"
            cached = cache / destination.name
            payload = b"exact upstream test bytes"
            curl = folder / "curl"
            curl.write_text(
                '#!/usr/bin/env bash\n'
                'printf "network\\n" >> "$RECORD"\n'
                'while [[ $# -gt 0 ]]; do if [[ "$1" == -o ]]; then shift; dst="$1"; fi; shift; done\n'
                '[[ "$NETWORK_AVAILABLE" == 1 ]] || exit 28\n'
                'printf "%s" "$PAYLOAD" > "$dst"\n',
                encoding="utf-8",
            )
            curl.chmod(0o755)
            script = "set -euo pipefail\n" + function + "\n" + (
                'download https://publisher.invalid/p.deb "$DEST" "$EXPECTED"'
            )
            env = os.environ.copy()
            env.pop("ORDIVON_SQL_DIST_DIR", None)
            env.update({
                "PATH": str(folder) + os.pathsep + env["PATH"],
                "ORDIVON_SQL_DIST_CACHE_DIR": str(cache),
                "RECORD": str(record), "DEST": str(destination),
                "PAYLOAD": payload.decode(), "EXPECTED": hashlib.sha256(payload).hexdigest(),
                "NETWORK_AVAILABLE": "1",
            })
            def invoke():
                return subprocess.run(["/usr/bin/bash", "-c", script], env=env,
                                      capture_output=True, text=True, timeout=15)

            cold = invoke()
            self.assertEqual(cold.returncode, 0, cold.stderr)
            self.assertEqual(cached.read_bytes(), payload)
            self.assertEqual(destination.read_bytes(), payload)
            self.assertEqual(record.read_text().splitlines(), ["network"])
            destination.unlink()
            env["NETWORK_AVAILABLE"] = "0"
            warm = invoke()
            self.assertEqual(warm.returncode, 0, warm.stderr)
            self.assertEqual(destination.read_bytes(), payload)
            self.assertEqual(record.read_text().splitlines(), ["network"])

            cached.write_bytes(b"corrupt")
            destination.unlink()
            bad = invoke()
            self.assertNotEqual(bad.returncode, 0)
            self.assertFalse(destination.exists() and destination.read_bytes() == payload)
            self.assertEqual(cached.read_bytes(), b"corrupt")
            env["NETWORK_AVAILABLE"] = "1"
            repaired = invoke()
            self.assertEqual(repaired.returncode, 0, repaired.stderr)
            self.assertEqual(cached.read_bytes(), payload)

            # Explicit offline input is a strict source, not a cache hint.
            offline = folder / "offline"
            offline.mkdir()
            (offline / destination.name).write_bytes(b"wrong")
            env["ORDIVON_SQL_DIST_DIR"] = str(offline)
            calls = record.read_text()
            rejected = invoke()
            self.assertEqual(rejected.returncode, 7, rejected.stderr)
            self.assertEqual(record.read_text(), calls)

    def test_sql_cache_action_uses_exact_inputs_without_execution_bypass(self) -> None:
        import yaml

        action = yaml.safe_load((ROOT / ".github/actions/setup-root-verification/action.yml").read_text())
        steps = action["runs"]["steps"]
        restore = next(step for step in steps if step.get("name") == "Cache verified SQL distribution bytes")
        install = next(step for step in steps if step.get("name") == "Install pinned SQL validation CLIs")
        self.assertLess(steps.index(restore), steps.index(install))
        self.assertRegex(restore["uses"], r"^actions/cache@[a-f0-9]{40}$")
        self.assertIn("hashFiles('tools/repo/install_sql_verifiers.sh')", restore["with"]["key"])
        self.assertNotIn("restore-keys", restore["with"])
        self.assertEqual(restore["with"]["path"], install["env"]["ORDIVON_SQL_DIST_CACHE_DIR"])
        # Qualification is consumer-scoped, never cache-hit-scoped. The
        # default and exact callers are independently checked below.
        self.assertEqual(action["inputs"]["sql-verifiers"]["default"], "true")
        expected_scope = "inputs.sql-verifiers == 'true'"
        for step in (restore, install):
            self.assertEqual(step.get("if"), expected_scope)
            self.assertNotIn("continue-on-error", step)
        self.assertIn("install_sql_verifiers.sh", install["run"])

    def test_root_mise_installs_get_scoped_native_github_token(self) -> None:
        """Keep bootstrap authenticated without exporting token to Owner code."""
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        token = "$" + "{{ github.token }}"
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        for job_name in ("root-preflight", "repo-mechanics", "owner-verification"):
            job = workflow["jobs"][job_name]
            self.assertNotIn("env", job)
            matches = [
                step for step in effective_ci_steps(job)
                if step.get("name") == "Install root verification tools"
            ]
            self.assertEqual(len(matches), 1, job_name)
            self.assertEqual(matches[0].get("env"), {"MISE_GITHUB_TOKEN": token})
            self.assertIn("set -euo pipefail", matches[0]["run"])
            self.assertIn("for attempt in 1 2 3; do", matches[0]["run"])
            self.assertEqual(matches[0]["run"].count("mise install"), 1)
            self.assertIn("MISE_JOBS=2 MISE_HTTP_TIMEOUT=30 mise install", matches[0]["run"])
        for job_name, source_step in (
            ("repo-mechanics", "Repository mechanics"),
            ("owner-verification", "Verify affected owners"),
        ):
            step = next(
                entry for entry in workflow["jobs"][job_name]["steps"]
                if entry.get("name") == source_step
            )
            self.assertNotIn("MISE_GITHUB_TOKEN", step.get("env", {}))

    def test_formal_cold_install_reuses_scoped_github_job_token(self) -> None:
        """Native GitHub release backend must not use anonymous 60/hour API quota."""
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        steps = {step["name"]: step for step in
                 required_ci_steps(workflow)}
        # Unlike the three scoped bootstrap installers, the Formal task's
        # additional token is only exposed inside its selected proof step.
        self.assertNotIn("env", workflow["jobs"]["root-preflight"])
        formal = steps["Verify changed core Formal source"]
        self.assertEqual(formal["env"]["GITHUB_TOKEN"], "$" + "{{ github.token }}")
        self.assertIn("mise install", formal["run"])
        self.assertIn("mise run formal:verify", formal["run"])
        self.assertNotIn("GITHUB_TOKEN", steps["Verify affected owners"].get("env", {}))

    def test_selected_formal_has_one_isolated_real_invocation_and_owner_failures_propagate(self) -> None:
        """Execute the real GitHub queue shell and dedicated Formal step."""
        import os
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = {step["name"]: step for step in required_ci_steps(workflow)}
        selected = steps["Verify affected owners"]["run"].replace(
            "$" + "{{ github.run_id }}", "123456789"
        )
        formal_step = steps["Verify changed core Formal source"]
        self.assertEqual(formal_step["if"], "steps.affected.outputs.formal == 'true'")
        self.assertIn("KANI_HOME", formal_step["env"])
        self.assertIn("mise run formal:verify", formal_step["run"])
        interpolation = "$" + "{{ needs.root-preflight.outputs.formal }}"
        self.assertIn(interpolation, selected)

        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "bin").mkdir()
            fake = folder / "bin/mise"
            fake.write_text(
                '#!/usr/bin/env bash\n'
                'if [[ "$1" == --cd && "$3" == config && "$4" == ls ]]; then '
                'exec "$MISE_NATIVE_FOR_CONFIG" "$@"; fi\n'
                'if [[ "$1" == where && "$2" == github:verus-lang/verus ]]; then\n'
                '  echo "$FORMAL_FAKE_BINARY_DIR"; exit 0; fi\n'
                'if [[ "$1" == which ]]; then\n'
                '  if [[ "$2" == --version && -f "$FORMAL_FAKE_BINARY_DIR/$3" ]]; then\n'
                '    printf "fixture\\n"; exit 0; fi\n'
                '  if [[ -f "$FORMAL_FAKE_BINARY_DIR/$2" ]]; then\n'
                '    printf "%s\\n" "$FORMAL_FAKE_BINARY_DIR/$2"; exit 0; fi\n'
                '  exit 44; fi\n'
                'printf "%s\\n" "$*" >> "$MISE_RECORD"\n'
                'if [[ "$1" == -C && "$2" == tools/formal && "$3" == exec '
                '&& "$4" == -- && "$5" == kani && "$6" == --version '
                '&& "${MOCK_FAIL_KANI_BOOTSTRAP:-0}" == 1 ]]; then exit 53; fi\n'
                'if [[ "$1" == run && "$2" == //services/runtime:verify && '
                '"$' + '{MOCK_FAIL_RUNTIME:-0}" == 1 ]]; then exit 37; fi\n'
                'if [[ "$1" == run && "$2" == formal:verify && '
                '"$' + '{MOCK_FAIL_FORMAL:-0}" == 1 ]]; then exit 41; fi\n',
                encoding="utf-8",
            )
            fake.chmod(0o755)
            # The real CI installs pinned Verus rustup tooling. Tests must
            # not mutate the host toolchain or download from the network.
            fake_rustup = folder / "bin/rustup"
            fake_rustup.write_text(
                '#!/usr/bin/env bash\nprintf "%s\\n" "$@" >> "$RUNNER_TEMP/rustup.args"\n',
                encoding="utf-8",
            )
            fake_rustup.chmod(0o755)
            with fake.open("a", encoding="utf-8") as script:
                script.write(
                    'if [[ "$1" == run && "$2" == formal:verify ]]; then '
                    'cat "$FORMAL_MOCK_RECEIPT"; fi\n'
                )
            report_path = folder / "formal-fixture.json"
            report_path.write_text(json.dumps(_qualified_formal_test_receipt(
                ROOT, subprocess.check_output(
                    ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
                ).strip(), folder / "fake-formal-tool-binaries",
            )), encoding="utf-8")
            import tomllib
            manifest = tomllib.loads((ROOT / "tools/formal/mise.toml").read_text())
            version = manifest["tools"]["github:verus-lang/verus"]["version"]
            target = "1.88.9-x86_64-unknown-linux-gnu"  # deliberately not Runtime
            sidecar = folder / "fake-formal-tool-binaries/version.json"
            sidecar.write_text(json.dumps({"verus": {
                "version": version, "profile": "release", "toolchain": target,
                "platform": {"os": "linux", "arch": "x86_64"},
                "commit": version.rsplit(".", 1)[-1].ljust(40, "0"),
            }}), encoding="utf-8")
            tasks = folder / "ordivon-affected-tasks.txt"
            log = folder / "mise.log"
            env = os.environ.copy()
            import shutil
            env["MISE_NATIVE_FOR_CONFIG"] = shutil.which("mise") or "/usr/bin/mise"
            env["MISE_TRUSTED_CONFIG_PATHS"] = str(ROOT)
            source_cut = subprocess.check_output(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
            ).strip()
            event_path = folder / "original-event.json"
            event_path.write_text("{}", encoding="utf-8")
            import socket
            with socket.socket(socket.AF_UNIX) as fixture_socket:
                fixture_socket.bind(str(folder / ".s.PGSQL.5432"))
            env["RUNTIME_PG_SOCKET"] = str(folder)
            env.update({
                "GITHUB_SHA": source_cut, "GITHUB_WORKFLOW_SHA": source_cut,
                "GITHUB_REPOSITORY": "ordivon-org/ordivon",
                "GITHUB_WORKFLOW_REF": "ordivon-org/ordivon/.github/workflows/ci.yml@refs/heads/main",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_EVENT_PATH": str(event_path),
                "GITHUB_RUN_ID": "731", "GITHUB_RUN_ATTEMPT": "2",
                "GITHUB_JOB": "root-preflight", "GITHUB_REF": "refs/heads/main",
                "RUNNER_TEMP": str(folder),
                "PAPER_PG_PORT": "15432",  # fixture metadata; fake mise performs no DB I/O
                "MISE_RECORD": str(log),
                "FORMAL_MOCK_RECEIPT": str(report_path),
                "FORMAL_FAKE_BINARY_DIR": str(folder / "fake-formal-tool-binaries"),
                "PATH": str(folder / "bin") + os.pathsep + env.get("PATH", ""),
            })

            def actual_queue(
                items: list[str], *, formal: str, failed_owner: bool = False
            ) -> subprocess.CompletedProcess[str]:
                tasks.write_text("\n".join(items) + "\n", encoding="utf-8")
                log.write_text("", encoding="utf-8")
                run_env = dict(env)
                run_env["MOCK_FAIL_RUNTIME"] = "1" if failed_owner else "0"
                run_env["OWNER_TASKS_JSON"] = json.dumps(items)
                return subprocess.run(
                    ["/usr/bin/bash", "-c", selected.replace(interpolation, formal)],
                    cwd=ROOT, env=run_env, capture_output=True, text=True,
                    timeout=60, check=False,
                )

            ok = actual_queue(
                ["//services/runtime:verify", "//services/host:queue"], formal="true",
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(
                log.read_text().splitlines(), ["run //services/runtime:verify",
                 "--cd services/runtime run test:postgres-registry:hosted",
                 "--cd services/runtime run test:postgres-registry:quint-physical",
                  "--cd services/runtime run test:postgres-registry:operator-physical",
                 "run //services/host:queue"]
            )
            dedicated = subprocess.run(
                ["/usr/bin/bash", "-c", formal_step["run"]],
                cwd=ROOT, env=env, capture_output=True, text=True,
                timeout=60, check=False,
            )
            self.assertEqual(dedicated.returncode, 0, dedicated.stderr)
            self.assertEqual(
                (folder / "rustup.args").read_text().splitlines(),
                ["toolchain", "install", target, "--profile", "minimal"],
            )
            published = json.loads((folder / "ordivon-core-formal-report.json").read_text())
            origin = published["githubExecutionOrigin"]
            self.assertEqual(origin["sourceCut"], source_cut)
            self.assertEqual(origin["runAttempt"], 2)
            self.assertEqual(origin["event"], "workflow_dispatch")
            self.assertEqual(origin["runId"], 731)
            self.assertIs(published["proofReuseAdmissible"], False)
            self.assertEqual(
                log.read_text().splitlines(),
                ["run //services/runtime:verify",
                 "--cd services/runtime run test:postgres-registry:hosted",
                 "--cd services/runtime run test:postgres-registry:quint-physical",
                  "--cd services/runtime run test:postgres-registry:operator-physical",
                 "run //services/host:queue",
                 "install", "-C tools/formal exec -- kani --version", "run formal:verify"],
            )

            # Invalid metadata must stop before any rustup or proof invocation.
            valid_metadata = sidecar.read_text()
            sidecar.write_text(valid_metadata.replace(target, "stable"))
            (folder / "rustup.args").unlink()
            log.write_text("")
            rejected = subprocess.run(
                ["/usr/bin/bash", "-c", formal_step["run"]],
                cwd=ROOT, env=env, capture_output=True, text=True,
                timeout=60, check=False,
            )
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("Expected one exact stable Linux Verus toolchain", rejected.stderr)
            self.assertFalse((folder / "rustup.args").exists())
            self.assertEqual(log.read_text().splitlines(), ["install"])
            sidecar.write_text(valid_metadata)

            # An unsuccessful Kani cold bootstrap cannot execute a real
            # proof or produce any apparently valid Formal receipt.
            log.write_text("", encoding="utf-8")
            failed_kani_prepare = subprocess.run(
                ["/usr/bin/bash", "-c", formal_step["run"]],
                cwd=ROOT, env={**env, "MOCK_FAIL_KANI_BOOTSTRAP": "1"},
                capture_output=True, text=True, timeout=60, check=False,
            )
            self.assertEqual(failed_kani_prepare.returncode, 53, failed_kani_prepare.stderr)
            self.assertEqual(
                log.read_text().splitlines(),
                ["install", "-C tools/formal exec -- kani --version"],
            )

            # A plausible subset, duplicate probe, or fabricated membership
            # is NOT a successful complete Formal verification receipt.
            full_report = json.loads(report_path.read_text(encoding="utf-8"))
            import copy
            invalid_receipts = {}
            partial = copy.deepcopy(full_report)
            partial["probes"] = partial["probes"][:1]
            partial["count"] = 1
            invalid_receipts["one-pass-subset"] = json.dumps(partial)
            duplicate = copy.deepcopy(full_report)
            duplicate["probes"][1] = copy.deepcopy(duplicate["probes"][0])
            invalid_receipts["duplicate-probe-identity"] = json.dumps(duplicate)
            missing_negative = copy.deepcopy(full_report)
            missing_negative["probes"] = [
                x for x in missing_negative["probes"]
                if "rejects" not in x["probe"]
            ]
            missing_negative["count"] = len(missing_negative["probes"])
            invalid_receipts["no-negative-oracles"] = json.dumps(missing_negative)
            wrong_rc = copy.deepcopy(full_report)
            next(x for x in wrong_rc["probes"]
                 if x["probe"] == "Lean rejects false theorem")["rc"] = 0
            invalid_receipts["falsifier-incorrect-return"] = json.dumps(wrong_rc)
            no_sources = copy.deepcopy(full_report)
            no_sources.pop("sourceBlobs")
            invalid_receipts["no-source-blob-membership"] = json.dumps(no_sources)
            no_fragment = copy.deepcopy(full_report)
            no_fragment.pop("sourceFragmentRefinement")
            invalid_receipts["missing-executable-fragment-evidence"] = json.dumps(no_fragment)
            forged_fragment = copy.deepcopy(full_report)
            forged_fragment["sourceFragmentRefinement"]["runtimeRustRefined"] = True
            invalid_receipts["forged-rust-refinement-claim"] = json.dumps(forged_fragment)
            forged_code_grade = copy.deepcopy(full_report)
            forged_code_grade["sourceFragmentRefinement"]["codeFragmentRefined"] = True
            invalid_receipts["unearned-python-code-refinement"] = json.dumps(forged_code_grade)
            no_effect_frame = copy.deepcopy(full_report)
            del no_effect_frame["sourceFragmentRefinement"]["effectFrameObserved"]
            invalid_receipts["missing-effect-frame-evidence"] = json.dumps(no_effect_frame)
            forged_effect_frame = copy.deepcopy(full_report)
            forged_effect_frame["sourceFragmentRefinement"]["effectFrameObserved"] = "implementation_proven"
            invalid_receipts["forged-effect-frame-evidence"] = json.dumps(forged_effect_frame)
            unqualified_guard = copy.deepcopy(full_report)
            unqualified_guard["sourceFragmentRefinement"]["effectFrameObserved"] = (
                "exact_post_projection_native_claim_guard_then_unqualified_dispatch"
            )
            invalid_receipts["unqualified-native-guard-frame"] = json.dumps(unqualified_guard)
            no_tools = copy.deepcopy(full_report)
            no_tools.pop("toolBinaries")
            invalid_receipts["no-eight-tool-witnesses"] = json.dumps(no_tools)
            absent_resources = copy.deepcopy(full_report)
            absent_resources.pop("toolResources")
            invalid_receipts["no-alloy-runtime-resources"] = json.dumps(absent_resources)
            missing_jar = copy.deepcopy(full_report)
            missing_jar["toolResources"].pop("alloyAppJar")
            invalid_receipts["alloy-app-jar-omitted"] = json.dumps(missing_jar)
            wrong_jar = copy.deepcopy(full_report)
            wrong_jar["toolResources"]["alloyAppJar"]["sha256"] = "0" * 64
            invalid_receipts["alloy-app-jar-wrong-digest"] = json.dumps(wrong_jar)
            wrong_jvm = copy.deepcopy(full_report)
            wrong_jvm["toolResources"]["alloyJvm"]["sha256"] = "0" * 64
            invalid_receipts["alloy-jvm-wrong-digest"] = json.dumps(wrong_jvm)
            foreign_jar = copy.deepcopy(full_report)
            foreign_jar["toolResources"]["alloyAppJar"] = copy.deepcopy(
                foreign_jar["toolResources"]["alloyJvm"]
            )
            invalid_receipts["alloy-jar-valid-hash-foreign-path"] = json.dumps(foreign_jar)
            # The Formal mathematical model cannot grant implementation
            # refinement or actual installed effect acceptance. A checker that
            # claims PASS for either must fail this consumer's admission, even
            # if all 17 required formal probes pass.
            for field in ("implementationRefinement", "installedCurrentness"):
                unearned = copy.deepcopy(full_report)
                unearned[field] = "PASS"
                invalid_receipts[f"unearned-{field}-PASS"] = json.dumps(unearned)
                missing_grade = copy.deepcopy(full_report)
                del missing_grade[field]
                invalid_receipts[f"missing-{field}"] = json.dumps(missing_grade)
            both_promoted = copy.deepcopy(full_report)
            both_promoted["implementationRefinement"] = "PASS"
            both_promoted["installedCurrentness"] = "PASS"
            invalid_receipts["both-grades-unearned"] = json.dumps(both_promoted)
            forged_blob = copy.deepcopy(full_report)
            forged_blob["sourceBlobs"]["tools/formal/Proof.qnt"] = "0" * 40
            invalid_receipts["fake-proof-source-blob"] = json.dumps(forged_blob)
            unexpected_source = copy.deepcopy(full_report)
            extra = ".github/workflows/ci.yml"
            self.assertNotIn(extra, unexpected_source["sourceBlobs"])
            unexpected_source["sourceBlobs"][extra] = subprocess.check_output(
                ["git", "--no-replace-objects", "rev-parse", "HEAD:" + extra], cwd=ROOT, text=True,
            ).strip()
            invalid_receipts["exact-but-out-of-scope-blob"] = json.dumps(unexpected_source)
            invalid_receipts["duplicate-JSON-kind"] = (
                '{"kind":"incorrect",' + json.dumps(full_report)[1:]
            )
            for index in range(len(full_report["probes"])):
                missing = copy.deepcopy(full_report)
                del missing["probes"][index]
                missing["count"] = len(missing["probes"])
                invalid_receipts[f"required-probe-omitted-{index}"] = json.dumps(missing)
            for relative in full_report["sourceBlobs"]:
                incomplete = copy.deepcopy(full_report)
                del incomplete["sourceBlobs"][relative]
                invalid_receipts[f"source-blob-omitted-{relative}"] = json.dumps(incomplete)
            for name in full_report["toolBinaries"]:
                incomplete = copy.deepcopy(full_report)
                del incomplete["toolBinaries"][name]
                invalid_receipts[f"tool-binary-omitted-{name}"] = json.dumps(incomplete)
            for item in full_report["probes"]:
                if "rejects" in item["probe"]:
                    invalid = copy.deepcopy(full_report)
                    target = next(
                        x for x in invalid["probes"]
                        if x["probe"] == item["probe"]
                    )
                    target["rc"] = 0
                    invalid_receipts[f"negative-oracle-accepted-{item['probe']}"] = json.dumps(invalid)
            unexpected = copy.deepcopy(full_report)
            unexpected["probes"][0]["probe"] = "unrecognized proof obligation"
            invalid_receipts["unknown-probe-identity"] = json.dumps(unexpected)
            boolean_rc = copy.deepcopy(full_report)
            boolean_rc["probes"][0]["rc"] = True
            invalid_receipts["bool-accepted-as-integer-return-code"] = json.dumps(boolean_rc)
            wrong_tool_hash = copy.deepcopy(full_report)
            wrong_tool_hash["toolBinaries"]["lean"]["sha256"] = "Z" * 64
            invalid_receipts["tool-digest-not-hex"] = json.dumps(wrong_tool_hash)
            valid_hex_wrong_digest = copy.deepcopy(full_report)
            valid_hex_wrong_digest["toolBinaries"]["lean"]["sha256"] = "0" * 64
            invalid_receipts["tool-digest-valid-hex-but-wrong-bytes"] = json.dumps(
                valid_hex_wrong_digest
            )
            no_version = copy.deepcopy(full_report)
            no_version["toolBinaries"]["lean"]["version"] = ""
            invalid_receipts["tool-version-missing"] = json.dumps(no_version)
            wrong_version = copy.deepcopy(full_report)
            wrong_version["toolBinaries"]["lean"]["version"] = "unselected-version"
            invalid_receipts["tool-version-mismatch"] = json.dumps(wrong_version)
            # A valid SHA of another executable does not bind the declared
            # verifier to the Mise-selected tool that ran the proof.
            wrong_tool_identity = copy.deepcopy(full_report)
            wrong_tool_identity["toolBinaries"]["lean"] = copy.deepcopy(
                wrong_tool_identity["toolBinaries"]["z3"]
            )
            invalid_receipts["valid-digest-foreign-tool-identity"] = json.dumps(
                wrong_tool_identity
            )
            wrong_checker = copy.deepcopy(full_report)
            wrong_checker["toolBinaries"]["leanchecker"] = copy.deepcopy(
                wrong_checker["toolBinaries"]["z3"]
            )
            invalid_receipts["valid-digest-foreign-leanchecker"] = json.dumps(wrong_checker)
            stale_cut = copy.deepcopy(full_report)
            stale_cut["sourceCut"] = "0" * len(stale_cut["sourceCut"])
            invalid_receipts["stale-source-cut"] = json.dumps(stale_cut)
            failed_receipt = copy.deepcopy(full_report)
            failed_receipt["status"] = "FAIL"
            invalid_receipts["explicit-failure"] = json.dumps(failed_receipt)
            wrong_count = copy.deepcopy(full_report)
            wrong_count["count"] += 1
            invalid_receipts["forged-count"] = json.dumps(wrong_count)
            # Every declared Formal source/probe yields its own missing-input
            # falsifier below. The checks must grow with the live proof readset,
            # not fail at an obsolete hard-coded specimen count.

            # Exercise the exact production receipt gate directly for each
            # mutation. Keep the full shell for a representative rejection,
            # the successful path and actual bootstrap/proof failures.
            opening = "python3 - \"$receipt\" <<'PY'\n"
            _, marker, rest = formal_step["run"].partition(opening)
            validator, ending, _ = rest.partition("\nPY\n")
            self.assertTrue(marker and ending and validator.strip())
            positive = subprocess.run(
                [sys.executable, "-", str(report_path)], input=validator,
                cwd=ROOT, env=env, text=True, capture_output=True,
                timeout=60, check=False,
            )
            self.assertEqual(positive.returncode, 0, positive.stderr)
            try:
                for label, payload in invalid_receipts.items():
                    with self.subTest(receipt=label):
                        report_path.write_text(payload, encoding="utf-8")
                        if label == "one-pass-subset":
                            failed = subprocess.run(
                                ["/usr/bin/bash", "-c", formal_step["run"]],
                                cwd=ROOT, env=env, text=True, capture_output=True,
                                timeout=60, check=False,
                            )
                        else:
                            failed = subprocess.run(
                                [sys.executable, "-", str(report_path)], input=validator,
                                cwd=ROOT, env=env, text=True, capture_output=True,
                                timeout=60, check=False,
                            )
                        self.assertNotEqual(failed.returncode, 0, label)
                        self.assertIn(
                            "Formal execution lacks a valid scoped PASS receipt",
                            failed.stderr, label,
                        )
            finally:
                report_path.write_text(
                    json.dumps(full_report), encoding="utf-8",
                )

            # A true mathematical verifier failure must remain a failing
            # GitHub required step, not an accepted projected task name.
            log.write_text("", encoding="utf-8")
            proof_failure_env = dict(env)
            proof_failure_env["MOCK_FAIL_FORMAL"] = "1"
            failed_proof = subprocess.run(
                ["/usr/bin/bash", "-c", formal_step["run"]],
                cwd=ROOT, env=proof_failure_env, capture_output=True,
                text=True, timeout=60, check=False,
            )
            self.assertEqual(failed_proof.returncode, 41)
            self.assertEqual(
                log.read_text().splitlines(),
                ["install", "-C tools/formal exec -- kani --version", "run formal:verify"],
            )

            mismatch = actual_queue(["formal:verify"], formal="false")
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertNotIn("run formal:verify", log.read_text())
            failure = actual_queue(
                ["//services/runtime:verify", "//services/host:queue"],
                formal="true", failed_owner=True,
            )
            self.assertEqual(failure.returncode, 37)
            self.assertEqual(log.read_text().splitlines(), ["run //services/runtime:verify"])
            # The socket belongs to the disposable CI service, not an implicit
            # production/default libpq connection.
            env.pop("RUNTIME_PG_SOCKET")
            missing_port = actual_queue(["//services/runtime:verify"], formal="false")
            self.assertEqual(missing_port.returncode, 44, missing_port.stderr)
            self.assertEqual(log.read_text(), "")
            no_formal = actual_queue(["//services/host:queue"], formal="false")
            self.assertEqual(no_formal.returncode, 0)
            self.assertEqual(log.read_text().splitlines(), ["run //services/host:queue"])

    def test_real_queue_rejects_modified_root_task_script_before_exec(self) -> None:
        """Native GH bash consumers must not run task code outside Git HEAD."""
        import os
        import yaml

        root = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = {
            step["name"]: step
            for step in required_ci_steps(root)
        }
        queue_script = steps["Verify affected owners"]["run"].replace(
            "$" + "{{ steps.affected.outputs.formal }}", "true"
        ).replace("$" + "{{ github.run_id }}", "123456789")
        formal_script = steps["Verify changed core Formal source"]["run"]
        mechanics = steps["Repository mechanics"]["run"]
        for script in (queue_script, mechanics):
            self.assertIn("root task source differs from exact Git HEAD", script)
            self.assertIn("git --no-replace-objects show HEAD:mise.toml", script)
        self.assertIn("Formal executable source differs from exact Git HEAD", formal_script)
        self.assertIn("Formal execution lacks a valid scoped PASS receipt", formal_script)

        with tempfile.TemporaryDirectory(prefix="ordivon-root-mise-runner-") as temp:
            work = Path(temp)
            repo = work / "git"
            repo.mkdir()
            (repo / "tools/formal").mkdir(parents=True)
            manifest = repo / "mise.toml"
            exact = (b'monorepo_root = true\n[monorepo]\nconfig_roots = ["services/*"]\n'
                     b'[tasks."formal:verify"]\nrun = "echo harmless"\n')
            manifest.write_bytes(exact)
            (repo / "services/runtime").mkdir(parents=True)
            (repo / "services/runtime/mise.toml").write_text('[tasks.verify]\nrun = "true"\n')
            (repo / "tools/formal/mise.toml").write_text(
                '[tasks.verify]\nrun = "python3 verify.py"\n', encoding="utf-8"
            )
            (repo / "tools/formal/verify.py").write_text(
                'print("mock")\n', encoding="utf-8"
            )
            # One actual nested Mise source is sufficient to falsify the
            # Owner runner if it only checks the root task manifest.
            (repo / "domains/game").mkdir(parents=True)
            nested_game = repo / "domains/game/mise.toml"
            nested_game.write_text(
                '[tasks.verify]\nrun = "echo harmless nested task"\n',
                encoding="utf-8",
            )
            # The matrix Owner runner qualifies task identities against
            # the same native Owner manifest consumed by preflight.
            import shutil
            fixture_registry = repo / "tools/repo"
            fixture_registry.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "tools/repo/affected_owners.py",
                         fixture_registry / "affected_owners.py")
            shutil.copy2(ROOT / "tools/repo/owners.toml",
                         fixture_registry / "owners.toml")
            shutil.copy2(ROOT / "tools/repo/formal_github_origin.py",
                         fixture_registry / "formal_github_origin.py")
            (repo / ".github/workflows").mkdir(parents=True)
            shutil.copy2(ROOT / ".github/workflows/ci.yml",
                         repo / ".github/workflows/ci.yml")
            shutil.copy2(ROOT / "tools/repo/ci_mise_source_witness.py",
                         fixture_registry / "ci_mise_source_witness.py")
            shutil.copyfile(ROOT / "tools/formal/source-files.json",
                            repo / "tools/formal/source-files.json")
            # The real verifier consumes a declared source readset; the disposable
            # Git fixture must contain the same declared source universe.
            for rel in _FORMAL_SOURCE_FILES:
                file = repo / rel
                if not file.exists():
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text("source fixture\\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Fixture"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "fixture@local"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "source-cut"],
                check=True,
            )
            binary = work / "bin"
            binary.mkdir()
            mock = binary / "mise"
            mock.write_text(
                '#!/usr/bin/env bash\n'
                'if [[ "$1" == --cd && "$3" == config && "$4" == ls ]]; then exec "$MISE_NATIVE_FOR_CONFIG" "$@"; fi\n'
                'if [[ "$1" == which ]]; then\n'
                '  if [[ "$2" == --version && -f "$FORMAL_FAKE_BINARY_DIR/$3" ]]; then\n'
                '    printf "fixture\\n"; exit 0; fi\n'
                '  if [[ -f "$FORMAL_FAKE_BINARY_DIR/$2" ]]; then\n'
                '    printf "%s\\n" "$FORMAL_FAKE_BINARY_DIR/$2"; exit 0; fi\n'
                '  exit 44; fi\n'
                'printf "%s\\n" "$*" >> "$MISE_RECORD"\n'
                'if [[ "$1" == -C && "$2" == tools/formal && "$3" == exec '
                '&& "$4" == -- && "$5" == kani && "$6" == --version '
                '&& "${MOCK_FAIL_KANI_BOOTSTRAP:-0}" == 1 ]]; then exit 53; fi\n',
                encoding="utf-8",
            )
            mock.chmod(0o755)
            fake_rustup = binary / "rustup"
            fake_rustup.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            fake_rustup.chmod(0o755)
            with mock.open("a", encoding="utf-8") as script:
                script.write(
                    'if [[ "$1" == run && "$2" == formal:verify ]]; then '
                    'cat "$FORMAL_MOCK_RECEIPT"; fi\n'
                )
            source_cut = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            report = work / "formal-fixture.json"
            example_receipt = _qualified_formal_test_receipt(
                repo, source_cut, work / "fake-formal-tool-binaries",
            )
            # A structurally valid positive fake receipt must NEVER
            # promote source AST anchors to real Python code refinement.
            self.assertIs(
                example_receipt["sourceFragmentRefinement"]["codeFragmentRefined"],
                False,
            )
            report.write_text(json.dumps(example_receipt), encoding="utf-8")
            tasks = work / "ordivon-affected-tasks.txt"
            tasks.write_text("//services/runtime:verify\n", encoding="utf-8")
            record = work / "mise-record.txt"
            env = os.environ.copy()
            env["RUNNER_TEMP"] = str(work)
            env["PAPER_PG_PORT"] = "15432"  # fixture metadata; no actual connection
            import socket
            with socket.socket(socket.AF_UNIX) as fixture_socket:
                fixture_socket.bind(str(work / ".s.PGSQL.5432"))
            env["RUNTIME_PG_SOCKET"] = str(work)
            env["OWNER_TASKS_JSON"] = json.dumps(["//services/runtime:verify"])
            env["MISE_RECORD"] = str(record)
            env["FORMAL_MOCK_RECEIPT"] = str(report)
            env["FORMAL_FAKE_BINARY_DIR"] = str(work / "fake-formal-tool-binaries")
            import shutil
            env["MISE_NATIVE_FOR_CONFIG"] = shutil.which("mise") or "/usr/bin/mise"
            env["MISE_TRUSTED_CONFIG_PATHS"] = str(repo)
            event_path = work / "original-event.json"
            event_path.write_text("{}", encoding="utf-8")
            env.update({
                "GITHUB_SHA": source_cut, "GITHUB_WORKFLOW_SHA": source_cut,
                "GITHUB_REPOSITORY": "ordivon-org/ordivon",
                "GITHUB_WORKFLOW_REF": "ordivon-org/ordivon/.github/workflows/ci.yml@refs/heads/main",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_EVENT_PATH": str(event_path),
                "GITHUB_RUN_ID": "731", "GITHUB_RUN_ATTEMPT": "2",
                "GITHUB_JOB": "root-preflight", "GITHUB_REF": "refs/heads/main",
            })
            env["PATH"] = str(binary) + os.pathsep + env.get("PATH", "")

            def invoke(script: str) -> subprocess.CompletedProcess[str]:
                record.write_text("", encoding="utf-8")
                return subprocess.run(
                    ["/usr/bin/bash", "-c", script],
                    cwd=repo, env=env, capture_output=True, text=True,
                    timeout=15, check=False,
                )

            for script, calls in (
                (queue_script, ["run //services/runtime:verify",
                                "--cd services/runtime run test:postgres-registry:hosted",
                                "--cd services/runtime run test:postgres-registry:quint-physical",
                                "--cd services/runtime run test:postgres-registry:operator-physical"]),
                (formal_script, ["install", "-C tools/formal exec -- kani --version", "run formal:verify"]),
            ):
                accepted = invoke(script)
                self.assertEqual(accepted.returncode, 0, accepted.stderr)
                self.assertEqual(record.read_text().splitlines(), calls)

            for mutation in ("different_bytes", "symlink_same_bytes"):
                with self.subTest(mutation=mutation):
                    if mutation == "different_bytes":
                        manifest.write_bytes(exact + b"# changed after selection\n")
                    else:
                        alternative = repo / "same-bytes.toml"
                        alternative.write_bytes(exact)
                        manifest.unlink()
                        manifest.symlink_to(alternative)
                    for script in (queue_script, formal_script):
                        rejected = invoke(script)
                        self.assertEqual(rejected.returncode, 43, rejected.stderr)
                        self.assertIn(
                            ("Formal executable source differs from exact Git HEAD"
                             if script == formal_script else
                             "root task source differs from exact Git HEAD"),
                            rejected.stderr,
                        )
                        self.assertNotIn(
                            "run ", record.read_text(),
                            "mutable task source reached the executor",
                        )
                    if manifest.is_symlink():
                        manifest.unlink()
                    manifest.write_bytes(exact)
            self.assertEqual(manifest.read_bytes(), exact)

            env["GITHUB_SHA"] = "0" * len(source_cut)
            refused = invoke(queue_script)
            self.assertEqual(refused.returncode, 43)
            self.assertIn("root task checkout differs from provider GITHUB_SHA", refused.stderr)
            self.assertEqual(record.read_text(), "")
            env["GITHUB_SHA"] = source_cut

            # The extracted verifier itself is an executable input.
            witness = fixture_registry / "ci_mise_source_witness.py"
            exact_witness = witness.read_bytes()
            try:
                witness.write_bytes(exact_witness + b"\n# changed witness\n")
                denied_witness = invoke(queue_script)
                self.assertEqual(denied_witness.returncode, 43, denied_witness.stderr)
                self.assertIn("exact Git HEAD: witness", denied_witness.stderr)
                self.assertEqual(record.read_text(), "")
            finally:
                witness.write_bytes(exact_witness)

            # Source-qualify nested Owner task manifests as well as root.
            nested_bytes = nested_game.read_bytes()
            try:
                nested_game.write_bytes(nested_bytes + b"\n# changed nested source\n")
                denied_nested = invoke(queue_script)
                self.assertEqual(denied_nested.returncode, 43, denied_nested.stderr)
                self.assertIn(
                    "nested Mise task source differs from exact Git HEAD",
                    denied_nested.stderr,
                )
                self.assertEqual(record.read_text(), "")
            finally:
                nested_game.write_bytes(nested_bytes)

            # Git blob byte-equivalence is not sufficient if the actual
            # executed nested task path becomes a symbolic link or vanishes.
            identical_bytes = work / "same-nested-task.toml"
            identical_bytes.write_bytes(nested_bytes)
            for mutation in ("symlink", "missing"):
                with self.subTest(nested_task_mutation=mutation):
                    nested_game.unlink()
                    if mutation == "symlink":
                        nested_game.symlink_to(identical_bytes)
                    try:
                        rejected = invoke(queue_script)
                        self.assertEqual(rejected.returncode, 43, rejected.stderr)
                        self.assertEqual(record.read_text(), "")
                    finally:
                        if nested_game.is_symlink():
                            nested_game.unlink()
                        nested_game.write_bytes(nested_bytes)

            # Native Mise discovers higher-precedence local task overrides:
            # an UNTRACKED config must never count as Git-qualified execution.
            untracked = nested_game.with_name("mise.local.toml")
            self.assertFalse(untracked.exists())
            try:
                untracked.write_text(
                    '[tasks.verify]\nrun = "echo untracked override"\n',
                    encoding="utf-8",
                )
                denied_override = invoke(queue_script)
                self.assertEqual(denied_override.returncode, 43, denied_override.stderr)
                self.assertIn("nested Mise task source differs from exact Git HEAD",
                              denied_override.stderr)
                self.assertEqual(record.read_text(), "")
            finally:
                untracked.unlink(missing_ok=True)

            for relative in ("tools/formal/mise.toml", "tools/formal/verify.py",
                             "tools/repo/ci_mise_source_witness.py"):
                target = repo / relative
                exact_target = target.read_bytes()
                try:
                    target.write_bytes(exact_target + b"# uncommitted checker drift\n")
                    denied = invoke(formal_script)
                    self.assertEqual(denied.returncode, 43, denied.stderr)
                    self.assertEqual(record.read_text(), "")
                finally:
                    target.write_bytes(exact_target)

            # The dedicated Formal runner also consumes native effective Mise
            # inputs, not only the Git-tracked child manifest and verify.py.
            formal_override = repo / "tools/formal/mise.local.toml"
            self.assertFalse(formal_override.exists())
            try:
                formal_override.write_text(
                    '[tasks.verify]\nrun = "echo fake proof"\n',
                    encoding="utf-8",
                )
                denied_local_formal = invoke(formal_script)
                self.assertEqual(denied_local_formal.returncode, 43,
                                 denied_local_formal.stderr)
                self.assertIn(
                    "effective Formal Mise config differs from Git HEAD",
                    denied_local_formal.stderr,
                )
                self.assertEqual(record.read_text(), "")
            finally:
                formal_override.unlink(missing_ok=True)

            before = report.read_bytes()
            try:
                for invalid in (
                    b"not-json",
                    json.dumps({
                        "kind": "source-scoped-native-formal-toolchain-check",
                        "status": "PASS",
                        "sourceCut": source_cut,
                        "sourceQualification": "EXACT_GIT_BLOBS_CHECKED_PRE_AND_POST",
                        "toolQualification": "MISE_RESOLVED_EXECUTABLE_SHA256_PRE_AND_POST",
                        "proofReuseAdmissible": True,
                        "count": 0,
                        "probes": [],
                    }).encode(),
                ):
                    report.write_bytes(invalid)
                    denied = invoke(formal_script)
                    self.assertNotEqual(denied.returncode, 0, denied.stderr)
                    self.assertIn(
                        "Formal execution lacks a valid scoped PASS receipt",
                        denied.stderr,
                    )
            finally:
                report.write_bytes(before)

    def test_moon_gateway_owner_route_drift_stops_before_either_executor(self):
        import os
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        scripts = {step["name"]: step["run"] for step in required_ci_steps(workflow)
                   if "run" in step and "name" in step}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            repo = root / "checkout"
            subprocess.run(["git", "clone", "-q", "--shared", str(ROOT), str(repo)],
                           capture_output=True, check=True, timeout=35)

            def commit():
                subprocess.run(["git", "add", "-f", "mise.toml", "services/runtime/scripts/tla-formal", "services/unrelated/probe"],
                               cwd=repo, check=True)
                subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@local.invalid",
                                "commit", "-qm", "fixture"], cwd=repo, check=True)
                return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            config = repo / "mise.toml"
            config.write_text(config.read_text().replace('[tasks."gateway:verify"]', '[tasks."edge:verify"]\nalias = "edge-legacy:verify"')
                              + '\n[tasks."gateway:verify"]\ndir = "services/unrelated"\nrun = "exit 91"\n')
            (repo / "services/unrelated").mkdir()
            (repo / "services/unrelated/probe").touch()
            base = commit()
            (repo / "services/runtime/scripts/tla-formal").write_text('#!/bin/sh\necho "$1" >> "$TRACE"\n')
            head = commit()
            output, trace = root / "output", root / "trace"
            env = dict(os.environ, RUNNER_TEMP=folder, GITHUB_SHA=head, EVENT_HEAD=head,
                       EVENT_NAME="merge_group", MERGE_GROUP_BASE=base, MERGE_GROUP_HEAD=head,
                       GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(root / "summary"),
                       MISE_TRUSTED_CONFIG_PATHS=str(repo), MISE_OFFLINE="1", MISE_AUTO_INSTALL="0",
                       MISE_NOT_FOUND_AUTO_INSTALL="0", TRACE=str(trace))
            env.pop("GITHUB_TOKEN", None)

            def run(step, **extra):
                script = scripts[step].replace("$" + "{{ needs.root-preflight.outputs.formal }}",
                                               "false").replace("$" + "{{ github.run_id }}", "12345")
                stub = ('mise() { case "$1" in run|--cd) echo "$2" >> "$TRACE";; '
                        '*) command mise "$@";; esac; }\n')
                trace.write_text("")
                result = subprocess.run(["bash", "-c", stub + script], cwd=repo,
                                        env=dict(env, **extra), capture_output=True, text=True, timeout=45)
                return result

            result = run("Select affected owners")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Moon Owner execution identity drift", result.stderr)
            self.assertEqual(trace.read_text(), "")
            self.assertFalse(output.exists())

    def test_unregistered_mise_projects_reach_the_native_queue_once(self) -> None:
        import os
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        scripts = {step["name"]: step["run"] for step in required_ci_steps(workflow)
                   if "run" in step and "name" in step}
        select = scripts["Select affected owners"]
        verify = scripts["Verify affected owners"].replace(
            "$" + "{{ needs.root-preflight.outputs.formal }}", "false"
        ).replace("$" + "{{ github.run_id }}", "12345")
        # Observe install destinations without downloading any toolchain.
        install = ('mise() { [[ "$1" == --cd && "$3" == install ]] || return 91; '
                   'echo "$2" >> "$INSTALLS"; }\n'
                   + scripts["Preinstall selected Owner tools with native mise"])
        with tempfile.TemporaryDirectory(prefix="ordivon-mise-queue-") as temp:
            root = Path(temp)
            repo = root / "checkout"
            subprocess.run(["git", "clone", "-q", "--shared", str(ROOT), str(repo)],
                           capture_output=True, check=True, timeout=35)

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

            base = git("rev-parse", "HEAD")
            previous = subprocess.check_output(
                [sys.executable, "tools/repo/affected_owners.py", "--all", "--format", "queue-tasks"],
                cwd=repo, text=True, timeout=15,
            ).splitlines()
            for path in ("domains/game", "capabilities/media", "domains/finance", "services/runtime"):
                self.assertEqual(previous.count("//" + path + ":verify"), 1)
                self.assertNotIn(path.split("/")[1] + ":verify", previous)
            name = root.name
            roots = ["packages/" + name, "services/" + name]
            native = ["//" + path + ":verify" for path in roots]
            for path in roots:
                (repo / path).mkdir()
                (repo / path / "mise.toml").write_text(
                    f"""[tasks.verify]\nrun = 'echo {path} >> "$ORDIVON_PROBE_TRACE"'\n"""
                )
            git("add", "--", *roots)
            git("-c", "user.name=Test", "-c", "user.email=test@local.invalid",
                "commit", "-qm", "two local verify tasks without owner rows or root aliases")
            head = git("rev-parse", "HEAD")
            trace, installs = root / "trace", root / "installs"
            env = dict(os.environ, RUNNER_TEMP=temp, GITHUB_SHA=head, EVENT_HEAD=head,
                       MERGE_GROUP_BASE=base, MERGE_GROUP_HEAD=head, MISE_OFFLINE="1",
                       MISE_AUTO_INSTALL="0", MISE_NOT_FOUND_AUTO_INSTALL="0",
                       MISE_TRUSTED_CONFIG_PATHS=str(repo), GITHUB_OUTPUT=str(root / "output"),
                       GITHUB_STEP_SUMMARY=str(root / "summary"), INSTALLS=str(installs),
                       ORDIVON_PROBE_TRACE=str(trace))
            env.pop("GITHUB_TOKEN", None)

            def invoke(script, **extra):
                return subprocess.run(["/usr/bin/bash", "-c", script], cwd=repo,
                                      env=dict(env, **extra), capture_output=True, text=True,
                                      timeout=40)

            # A mutually consistent subset of project names and task names
            # is still incomplete for a full-scope event.
            omit = (
                'python3() { if [[ "$1" == tools/repo/affected_owners.py && "$2" == --all ]]; '
                f'then command python3 "$@" | grep -v "^//{roots[1]}"; '
                'else command python3 "$@"; fi; }\n'
            )
            missing = invoke(omit + select, EVENT_NAME="schedule")
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("incomplete full-scope", missing.stderr)
            for event in ("schedule", "workflow_dispatch", "push", "merge_group"):
                output = root / "output"
                output.write_text("")
                selected = invoke(select, EVENT_NAME=event, PUSH_BEFORE="0" * len(head))
                self.assertEqual(selected.returncode, 0, selected.stderr)
                outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
                self.assertEqual(outputs["has_owner_tasks"], "true")
                self.assertEqual(outputs["formal"], "false" if event == "merge_group" else "true")
                self.assertEqual(outputs["runtime"], "false" if event == "merge_group" else "true")
                matrix = json.loads(outputs["shards"])
                tasks = [task for lane in matrix["include"] for task in lane["tasks"]]
                migrated = {"gateway:verify", "//platform/network:ci"}
                self.assertTrue(migrated.isdisjoint(tasks), event)
                expected = native if event == "merge_group" else previous + native
                self.assertCountEqual(tasks, [task for task in expected if task not in migrated], event)
                self.assertEqual(outputs["gateway_leaf_required"], "false" if event == "merge_group" else "true")
                self.assertEqual(outputs["network_leaf_required"], "false" if event == "merge_group" else "true")
            self.assertFalse(trace.exists())
            for lane in matrix["include"]:
                self.assertTrue(set(lane["tasks"]).issubset(native))
                for script in (install, verify):
                    result = invoke(script, OWNER_TASKS_JSON=json.dumps(lane["tasks"]))
                    self.assertEqual(result.returncode, 0, result.stderr)
            for rejected in ([native[0], native[0]], [f"//packages/{name}-missing:verify"],
                             ["//services/host:verify"], ["//capabilities/artifact:verify"],
                             ["//platform/workstation:verify"], ["host:queue"], ["network:ci"],
                             ["chaoxing:verify"], ["chaoxing:verify", "chaoxing-autosign:verify"],
                             ["game:verify"], ["runtime:verify"],
                             ["finance:verify"], ["finance:verify", "//domains/finance:verify"]):
                for script in (install, verify):
                    result = invoke(script, OWNER_TASKS_JSON=json.dumps(rejected))
                    self.assertNotEqual(result.returncode, 0, rejected)
            (repo / roots[0] / "mise.toml").write_text("[tasks.verify]\nrun = 'true'\n")
            for script in (install, verify):
                result = invoke(script, OWNER_TASKS_JSON=json.dumps([native[0]]))
                self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertCountEqual(installs.read_text().splitlines(), roots)
            self.assertCountEqual(trace.read_text().splitlines(), roots)

            # Exercise the real migrated project and its test-only consumer
            # through the same Git range, selector and matrix as the probes.
            git("restore", "--", roots[0] + "/mise.toml")
            with (repo / "domains/game/mise.toml").open("a") as manifest:
                manifest.write("\n# Game-only source change\n")
            git("-c", "user.name=Test", "-c", "user.email=test@local.invalid",
                "commit", "-qm", "exercise Game consumer", "--", "domains/game/mise.toml")
            changed = git("rev-parse", "HEAD")
            output.write_text("")
            selection = invoke(select, EVENT_NAME="merge_group", MERGE_GROUP_BASE=head,
                               MERGE_GROUP_HEAD=changed, GITHUB_SHA=changed, EVENT_HEAD=changed)
            self.assertEqual(selection.returncode, 0, selection.stderr)
            outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
            lanes = json.loads(outputs["shards"])["include"]
            self.assertCountEqual([task for lane in lanes for task in lane["tasks"]],
                                  ["//domains/game:verify", "//platform/workstation:ci"])

    def test_actual_github_selector_qualifies_all_known_local_source_inputs(self) -> None:
        """Real GitHub selection script rejects any dirty direct producer or policy."""
        import os
        import yaml

        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        script = next(
            step["run"] for step in required_ci_steps(workflow)
            if step["name"] == "Select affected owners"
        )
        selected_readset = (
            ".github/workflows/ci.yml",
            "tools/repo/ci_owner_shards.py",
            ".github/actions/setup-moon-owner-verification/action.yml",
            ".github/actions/setup-root-verification/action.yml",
            ".moon/workspace.yml",
            "services/gateway/moon.yml",
            "platform/network/moon.yml",
            "tools/repo/ci_mise_source_witness.py",
            "tools/repo/selector_source_contract.py",
            "tools/repo/ci_pr_execution_range.py",
            "services/gateway/tests/test_pg_real_runtime_owner.py",
            "tools/repo/convergence_plan.py",
            "tools/repo/affected_owners.py",
            "tools/repo/pg_issuer_consumer.py",
            "tools/formal/verify.py", "tools/formal/source-files.json",
            "docs/architecture/structure-r2-transition-r1.json",
            "tools/repo/owners.toml",
            "tools/repo/dependency_contracts.toml",
            "mise.toml",
        )

        with tempfile.TemporaryDirectory(prefix="ordivon-selector-consumer-") as temp:
            root = Path(temp)
            clone = root / "checkout"
            subprocess.run(
                ["git", "clone", "-q", "--shared", str(ROOT), str(clone)],
                check=True, capture_output=True, text=True, timeout=35,
            )
            cut = subprocess.check_output(
                ["git", "-C", str(clone), "rev-parse", "HEAD"], text=True
            ).strip()
            env = os.environ.copy()
            env.update({
                "EVENT_NAME": "workflow_dispatch",
                "GITHUB_SHA": cut,
                "RUNNER_TEMP": str(root),
                "GITHUB_OUTPUT": str(root / "outputs"),
                "GITHUB_STEP_SUMMARY": str(root / "summary"),
                # The clone is a disposable test-only Git checkout, not a
                # globally approved config. Trust only this one native source.
                "MISE_TRUSTED_CONFIG_PATHS": str(clone),
            })

            def invoke() -> subprocess.CompletedProcess[str]:
                (root / "outputs").write_text("", encoding="utf-8")
                (root / "summary").write_text("", encoding="utf-8")
                return subprocess.run(
                    ["/usr/bin/bash", "-c", script],
                    cwd=clone, env=env, text=True, capture_output=True,
                    timeout=35, check=False,
                )

            clean = invoke()
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertIn("formal=true", (root / "outputs").read_text())

            for relative in selected_readset:
                with self.subTest(source=relative):
                    source = clone / relative
                    original = source.read_bytes()
                    try:
                        source.write_bytes(original + b"\n# changed by other caller\n")
                        altered = invoke()
                        self.assertEqual(altered.returncode, 43, altered.stderr)
                        self.assertIn(
                            "source selection producer differs from exact Git checkout",
                            altered.stderr,
                        )
                    finally:
                        source.write_bytes(original)

            if __package__:
                from .pg_issuer_consumer import RUNTIME_PG_CORE_ROOT
            else:
                from pg_issuer_consumer import RUNTIME_PG_CORE_ROOT

            extra = clone / RUNTIME_PG_CORE_ROOT / "r4_untracked_fixture.rs"
            self.assertFalse(extra.exists())
            try:
                extra.write_text("// untracked selector input\n")
                rejected = invoke()
                self.assertEqual(rejected.returncode, 43, rejected.stderr)
                self.assertIn("Rust membership differs", rejected.stderr)
            finally:
                extra.unlink()

            base = subprocess.check_output(
                ["git", "-C", str(clone), "rev-parse", "HEAD^1"], text=True
            ).strip()
            env.update({"EVENT_NAME": "merge_group", "MERGE_GROUP_BASE": base,
                        "MERGE_GROUP_HEAD": cut})
            self.assertEqual(invoke().returncode, 0)
            for relative in (
                "tools/repo/pg_issuer_consumer.py",
                "tools/formal/verify.py", "tools/formal/source-files.json",
                "docs/architecture/structure-r2-transition-r1.json",
            ):
                with self.subTest(event="merge_group", source=relative):
                    source = clone / relative
                    original = source.read_bytes()
                    try:
                        source.write_bytes(original + b"\n")
                        altered = invoke()
                        self.assertEqual(altered.returncode, 43, altered.stderr)
                        self.assertIn("source selection producer differs", altered.stderr)
                    finally:
                        source.write_bytes(original)

            env["GITHUB_SHA"] = "0" * len(cut)
            mismatched_provider = invoke()
            self.assertEqual(mismatched_provider.returncode, 43)
            env["GITHUB_SHA"] = cut
            self.assertEqual(invoke().returncode, 0)

    def test_capital_current_native_verify_replaces_unreachable_nested_ci(self) -> None:
        """A nested historic workflow is not GitHub Actions for this monorepo.

        Root queue selection and Finance's actual mise task are the only
        claimed source-level route; this is not a provider/live admission.
        """
        import tomllib
        import yaml

        nested = ROOT / "domains/finance/.github/workflows/ci.yml"
        self.assertFalse(nested.exists(), "obsolete nested Finance workflow persists")
        from tools.repo.affected_owners import verification_projects

        finance, = (p for p in verification_projects(ROOT) if p.root == "domains/finance/")
        self.assertEqual(finance.name, "//domains/finance")
        self.assertEqual(finance.task, "//domains/finance:verify")
        self.assertEqual(finance.queue_task, finance.task)

        root_tasks = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]
        self.assertEqual(root_tasks["finance:verify"], {"depends": ["//domains/finance:verify"]})
        capital_mise = tomllib.loads((ROOT / "domains/finance/mise.toml").read_text())
        self.assert_exact_python_lock("domains/finance", capital_mise["tools"]["python"])
        verify = capital_mise["tasks"]["verify"]["run"]
        for check in ("uv lock --check", "uv sync --locked --group test",
                      "uv run --group test ruff check .", "pytest -m"):
            self.assertIn(check, verify)
        self.assertIn("not provider_qualification", verify)
        self.assertIn("provider_qualification",
                      capital_mise["tasks"]["verify:provider"]["run"])

        root_ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = required_ci_steps(root_ci)
        selected = next(x["run"] for x in steps if x.get("name") == "Select affected owners")
        verified = next(x["run"] for x in steps if x.get("name") == "Verify affected owners")
        self.assertIn("tools/repo/convergence_plan.py", selected)
        self.assertIn("queueVerifyTasks", selected)
        self.assertIn("mise run", verified)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/repo/affected_owners.py"),
             "--changed-file", "domains/finance/.github/workflows/ci.yml",
             "--format", "queue-tasks"],
            cwd=ROOT, capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "//domains/finance:verify")

    def test_host_queue_replaces_non_discovered_nested_host_ci(self) -> None:
        """Root GitHub Actions must consume the Host's native current queue.

        This is a source-to-CI contract, not an installed Host/service proof.
        """
        import tomllib
        import yaml

        self.assertFalse(
            (ROOT / "services/host/.github/workflows/ci.yml").exists(),
            "obsolete owner-local YAML is not discovered as a root Actions workflow"
        )
        self.assert_native_project("services/host", "verify", "queue")
        root = tomllib.loads((ROOT / "mise.toml").read_text())
        self.assertEqual(root["tasks"]["host:queue"]["depends"], ["//services/host:queue"])
        host_mise = tomllib.loads((ROOT / "services/host/mise.toml").read_text())
        self.assertIn("tools/host_queue_verify.sh", host_mise["tasks"]["queue"]["run"])
        actual = (ROOT / "services/host/tools/host_queue_verify.sh").read_text()
        for necessary in (
            "uv lock --check", "uv sync --locked", "uv run ruff check .",
            "uv run python -m pytest", "alembic upgrade head",
            "SHOW server_version_num",
        ):
            self.assertIn(necessary, actual)
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = required_ci_steps(workflow)
        selection = next(step["run"] for step in steps if
                         step.get("name") == "Select affected owners")
        verification = next(step["run"] for step in steps if
                            step.get("name") == "Verify affected owners")
        self.assertIn("tools/repo/convergence_plan.py", selection)
        self.assertIn("queueVerifyTasks", selection)
        self.assertIn("mise run", verification)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/repo/affected_owners.py"),
             "--changed-file", "services/host/.github/workflows/ci.yml",
             "--format", "queue-tasks"],
            cwd=ROOT, capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "//services/host:queue")

    def test_harness_native_queue_consumes_the_postgres_service(self) -> None:
        import tomllib

        self.assert_native_project("services/harness", "verify", "queue")
        harness = ROOT / "services/harness"
        native = tomllib.loads((harness / "mise.toml").read_text())
        self.assertEqual(native["tasks"]["queue"]["run"], "bash scripts/verify-harness queue")
        queue = (harness / "scripts/verify-harness").read_text()
        self.assertIn("HARNESS_PG_TEST_DSN", queue)
        self.assertIn("bash crates/harness-pg/tests/run_isolated_pg18.sh --pg-consumers",
                      [line.strip() for line in queue.splitlines()])
        self.assertTrue((harness / "crates/harness-pg/tests/run_isolated_pg18.sh").is_file())

    def test_reference_step_runs_only_planned_native_checks(self):
        import os
        import yaml
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        step, = (r for r in workflow["jobs"]["root-preflight"]["steps"]
                 if r.get("name") == "Validate edited reference collections")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            runner = path / "mise"
            runner.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
            runner.chmod(0o755)
            env = {**os.environ, "RUNNER_TEMP": tmp, "PATH": tmp + os.pathsep + os.environ["PATH"]}
            checks = ["authority-catalog:verify", "capability-catalog:verify"]
            for planned in (None, [], checks[:1], checks[1:], checks):
                if planned is not None:
                    (path / "ordivon-convergence-plan.json").write_text(json.dumps(
                        {"referenceChecks": planned}), encoding="utf-8")
                observed = subprocess.check_output(["bash", "-c", step["run"]], env=env, text=True)
                expected = checks if planned is None else planned
                self.assertEqual(observed.splitlines(), ["run " + task for task in expected])

    def test_catalog_checks_do_not_register_projects(self) -> None:
        """Current Owner routing has no standalone Meta/Next source or task."""

        import tomllib
        import yaml

        self.assertFalse((ROOT / "meta").exists())
        from tools.repo.affected_owners import verification_projects

        projects = {p.name: p for p in verification_projects(ROOT)}
        self.assertNotIn("next", projects)
        self.assertNotIn("//catalogs/authorities", projects)
        self.assertNotIn("//catalogs/capabilities", projects)
        self.assert_native_project("studies/experimental-episodes/episode-store", "verify", "verify")
        top = tomllib.loads((ROOT / "mise.toml").read_text())
        self.assertNotIn("next:verify", top["tasks"])
        self.assertEqual(
            top["tasks"]["authority-catalog:verify"]["depends"],
            ["//catalogs/authorities:verify"],
        )
        authority_native = tomllib.loads(
            (ROOT / "catalogs/authorities/mise.toml").read_text()
        )
        checks = authority_native["tasks"]["verify"]["run"]
        for requirement in (
            "uv lock --check",
            "python -m pytest -q tests",
            "python scripts/check_authority_catalog_r1.py",
            "bandit -r scripts",
        ):
            self.assertIn(requirement, checks)
        self.assertIn("verify_reasoning_providers.py",
                      top["tasks"]["capability-catalog:verify"]["run"])
        self.assertEqual(top["tasks"]["experimental-episodes:verify"]["depends"],
                         ["//studies/experimental-episodes/episode-store:verify"])
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = required_ci_steps(workflow)
        scripts = {step.get("name"): step.get("run", "") for step in steps}
        self.assertIn("tools/repo/convergence_plan.py", scripts["Select affected owners"])
        self.assertIn("queueVerifyTasks", scripts["Select affected owners"])
        self.assertIn('mise run "$task"', scripts["Verify affected owners"])
        self.assertIn("tools/repo/check_tracked_secrets.sh",
                      scripts["Current committed-source secret scan"])

        selected = subprocess.run(
            [sys.executable, str(ROOT / "tools/repo/affected_owners.py"),
             "--changed-file", "catalogs/authorities/README.md",
             "--format", "queue-tasks"],
            cwd=ROOT, capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(selected.returncode, 0, selected.stderr)
        self.assertEqual(selected.stdout.strip(), "")
        # The Artifact test reads this venue profile, not every reference.
        for path, readers in (
            ("catalogs/authorities/README.md", []),
            ("catalogs/authorities/venues/fse-2027-research-r1.json", ["//capabilities/artifact:queue"]),
        ):
            with self.subTest(path=path):
                queue = subprocess.check_output(
                    [sys.executable, str(ROOT / "tools/repo/convergence_plan.py"),
                     "--changed-file", path, "--format", "queue-tasks"],
                    cwd=ROOT, text=True, timeout=20,
                )
                self.assertEqual(queue.splitlines(), readers)

    def assert_media_processing_qualification(self, script: str) -> None:
        # The current owner task uses simple standalone command lines. Compare
        # argv, not spelling; a comment or an echo is not an invoked check.
        required = [
            ".venv/bin/python", "scripts/run-unittest.py", "processing/tests",
            "--pattern", "test_processing_tool_resolution.py", "--strict",
        ]
        commands = [shlex.split(line, comments=True) for line in script.splitlines()]
        self.assertEqual(commands.count(required), 1, "missing unique strict Media processing check")

    def test_media_processing_qualification_command_semantics(self) -> None:
        command = (
            ".venv/bin/python scripts/run-unittest.py processing/tests "
            "--pattern 'test_processing_tool_resolution.py' --strict"
        )
        for equivalent in (command, "  " + command.replace(" ", "  "), command.replace("'", '"')):
            with self.subTest(equivalent=equivalent):
                self.assert_media_processing_qualification(equivalent)
        for invalid in (
            "", "# " + command, "echo " + command,
            command.replace(" --strict", ""),
            command.replace("test_processing_tool_resolution.py", "test_other.py"),
            command.replace(".venv/bin/python", "python"),
            command + "\n" + command,
        ):
            with self.subTest(invalid=invalid), self.assertRaises(AssertionError):
                self.assert_media_processing_qualification(invalid)

    def test_media_root_queue_replaces_non_discovered_nested_ci(self) -> None:
        """Media's live root-queue contract supersedes its old nested CI YAML.

        This checks source/CI consumer parity, not deployed Media effect parity.
        """
        import tomllib
        import yaml

        nested = ROOT / "capabilities/media/.github/workflows/ci.yml"
        self.assertFalse(nested.exists(), "nested Media CI is not a root GitHub Action")
        self.assertFalse(
            (ROOT / "capabilities/media/.github/workflows/codeql.yml").exists(),
            "inactive Media CodeQL workflow must be retired after root CodeQL activation",
        )
        root_codeql = ROOT / ".github/workflows/codeql.yml"
        self.assertTrue(root_codeql.is_file(), "live root-loaded CodeQL is missing")
        from tools.repo.github_governance.codeql import validate_monorepo_codeql
        validate_monorepo_codeql(root_codeql.read_text(encoding="utf-8"))
        from tools.repo.affected_owners import verification_projects

        media, = (p for p in verification_projects(ROOT) if p.root == "capabilities/media/")
        self.assertEqual(media.name, "//capabilities/media")
        self.assertEqual(media.task, "//capabilities/media:verify")
        self.assertEqual(media.queue_task, "//capabilities/media:verify")
        top = tomllib.loads((ROOT / "mise.toml").read_text())
        self.assertEqual(top["tasks"]["media:verify"]["depends"], ["//capabilities/media:verify"])
        native = tomllib.loads((ROOT / "capabilities/media/mise.toml").read_text())
        checks = native["tasks"]["verify"]["run"]
        for requirement in (
            "pnpm install --frozen-lockfile",
            "pnpm bootstrap:python",
            ".venv/bin/ruff check .",
            "pnpm check",
            "git ls-files -z -- '*.sh' | xargs -0 -r shellcheck",
        ):
            self.assertIn(requirement, checks)
        self.assert_media_processing_qualification(checks)
        root_ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = required_ci_steps(root_ci)
        select = next(x["run"] for x in steps if x.get("name") == "Select affected owners")
        run = next(x["run"] for x in steps if x.get("name") == "Verify affected owners")
        self.assertIn("tools/repo/convergence_plan.py", select)
        self.assertIn("queueVerifyTasks", select)
        self.assertIn('mise run "$task"', run)
        selected = subprocess.run(
            [
                sys.executable, str(ROOT / "tools/repo/affected_owners.py"),
                "--changed-file", "capabilities/media/.github/workflows/ci.yml",
                "--format", "queue-tasks",
            ],
            cwd=ROOT, capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(selected.returncode, 0, selected.stderr)
        self.assertEqual(selected.stdout.splitlines(), ["//capabilities/media:verify"])
        # The retired workflow still affects Media and its product consumer.
        # Workstation reads the package manager manifests only.
        queue = subprocess.check_output(
            [
                sys.executable, str(ROOT / "tools/repo/convergence_plan.py"),
                "--changed-file", "capabilities/media/.github/workflows/ci.yml",
                "--format", "queue-tasks",
            ],
            cwd=ROOT, text=True, timeout=20,
        )
        self.assertEqual(queue.splitlines(), [
            "//capabilities/artifact:queue", "//capabilities/media:verify",
        ])

    def test_network_shellcheck_uses_mature_root_queue_not_nested_action(self) -> None:
        """A named YAML under a component is not active root GitHub CI."""
        import tomllib
        import yaml

        nested = ROOT / "platform/network/.github/workflows/shellcheck.yml"
        self.assertFalse(nested.exists(), "redundant undiscovered ShellCheck YAML")
        self.assert_native_project("platform/network", "ci", "ci")
        root_mise = tomllib.loads((ROOT / "mise.toml").read_text())
        self.assertEqual(root_mise["tasks"]["network:ci"]["depends"], ["//platform/network:ci"])
        native = tomllib.loads((ROOT / "platform/network/mise.toml").read_text())
        self.assertEqual(native["tools"]["shellcheck"], root_mise["tools"]["shellcheck"])
        checks = native["tasks"]["ci"]["run"]
        self.assertIn("git ls-files -z -- '*.sh' | xargs -0 shellcheck", checks)
        self.assertIn("python -m pytest", checks)
        root_ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = required_ci_steps(root_ci)
        selected = next(x["run"] for x in steps if x.get("name") == "Select affected owners")
        verified = next(x["run"] for x in steps if x.get("name") == "Verify affected owners")
        self.assertIn("tools/repo/convergence_plan.py", selected)
        self.assertIn("queueVerifyTasks", selected)
        self.assertIn('mise run "$task"', verified)
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/repo/affected_owners.py"),
             "--changed-file", "platform/network/.github/workflows/shellcheck.yml",
             "--format", "queue-tasks"],
            cwd=ROOT, capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "//platform/network:ci")
    def test_distribution_fixture_is_verified_in_workstation_ci(self) -> None:
        import tomllib
        import yaml

        legacy = "platform/workstation/n8n/distribution/scripts/test-structure.sh"
        native = tomllib.loads(
            (ROOT / "platform/workstation/mise.toml").read_text()
        )["tasks"]["ci"]["run"]
        self.assertIn("cd n8n/distribution && bash scripts/test-structure.sh", native)
        self.assertIn("shellcheck", native)
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        self.assertIn("merge_group", workflow.get("on", workflow.get(True, {})))
        steps = required_ci_steps(workflow)
        select = next(x["run"] for x in steps if
                      x.get("name") == "Select affected owners")
        verify = next(x["run"] for x in steps if
                      x.get("name") == "Verify affected owners")
        self.assertIn("convergence_plan.py", select)
        self.assertIn("queueVerifyTasks", select)
        self.assertIn("mise run", verify)
        route = subprocess.run(
            [sys.executable, str(ROOT / "tools/repo/affected_owners.py"),
             "--changed-file", legacy, "--format", "queue-tasks"],
            cwd=ROOT, capture_output=True, text=True, timeout=20, check=False,
        )
        self.assertEqual(route.returncode, 0, route.stderr)
        self.assertEqual(route.stdout.strip(), "//platform/workstation:ci")

    def test_release_policy_uses_pinned_native_cargo_deny_and_exact_rust(self) -> None:
        """A cached archive is untrusted; source identity and exact digest are required."""

        import runpy
        import tomllib
        import yaml

        toolchain = tomllib.loads(
            (ROOT / "services/runtime/rust-toolchain.toml").read_text()
        )["toolchain"]["channel"]
        runtime_mise = tomllib.loads(
            (ROOT / "services/runtime/mise.toml").read_text()
        )
        self.assertEqual(runtime_mise["tools"]["rust"]["version"], toolchain)
        asset = runpy.run_path(str(ROOT / "tools/repo/install_verified_cargo_deny.py"))
        self.assertEqual(asset["VERSION"], "0.20.2")
        self.assertEqual(asset["ASSET_ID"], 471598214)
        self.assertEqual(len(asset["ASSET_SHA256"]), 64)
        root = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        release = yaml.safe_load(
            (ROOT / ".github/workflows/runtime-release.yml").read_text()
        )
        for workflow, job in ((root, "root-preflight"),
                              (release, "runtime-release")):
            steps = workflow["jobs"][job]["steps"]
            installers = [
                step for step in steps
                if step.get("name") == "Install verified cargo-deny"
            ]
            self.assertEqual(len(installers), 1)
            installer = installers[0]
            self.assertIn("set -euo pipefail", installer["run"])
            self.assertIn(
                "python3 tools/repo/install_verified_cargo_deny.py", installer["run"]
            )
            self.assertEqual(installer["env"]["GH_TOKEN"], "$" + "{{ github.token }}")
            self.assertIn("--bin-dir", installer["run"])
            self.assertIn("GITHUB_PATH", installer["run"])
            self.assertNotIn("continue-on-error", installer)
            self.assertFalse(
                any(
                    "EmbarkStudios/cargo-deny-action@" in str(step.get("uses", ""))
                    for step in steps
                )
            )
            if job == "root-preflight":
                self.assertEqual(
                    installer["if"], "steps.affected.outputs.runtime == 'true'"
                )
            policies = [
                step for step in steps
                if step["name"] in (
                    "Runtime supply-chain policy",
                    "Runtime dependency and license policy",
                )
            ]
            self.assertEqual(len(policies), 1)
            policy = policies[0]
            self.assertLess(steps.index(installer), steps.index(policy))
            self.assertIn("set -euo pipefail", policy["run"])
            self.assertIn(
                f"mise -C services/runtime exec rust@{toolchain} -- cargo deny",
                policy["run"],
            )
            self.assertNotIn(
                "mise -C services/runtime exec -- cargo deny",
                policy["run"],
            )
            self.assertIn("--config deny.toml check", policy["run"])
            self.assertIn("--manifest-path Cargo.toml", policy["run"])
            self.assertIn("--config deny.toml", policy["run"])
            self.assertNotIn("|| true", policy["run"])
            self.assertNotIn("continue-on-error", policy)

        # Native GitHub Actions cache is limited to PR gate, and only the
        # pinned archive is cached. The helper verifies its digest before use.
        preflight = root["jobs"]["root-preflight"]["steps"]
        caches = [s for s in preflight if s["name"] == "Cache pinned cargo-deny archive"]
        self.assertEqual(len(caches), 1)
        cache = caches[0]
        self.assertEqual(
            cache["uses"],
            "actions/cache@55cc8345863c7cc4c66a329aec7e433d2d1c52a9",
        )
        self.assertEqual(cache["if"], "steps.affected.outputs.runtime == 'true'")
        self.assertEqual(
            cache["with"]["path"],
            "~/.cache/ordivon/ci-cargo-deny/0.20.2/cargo-deny.tar.gz",
        )
        self.assertIn(asset["ASSET_SHA256"], cache["with"]["key"])
        self.assertLess(
            preflight.index(cache),
            next(i for i, step in enumerate(preflight)
                 if step["name"] == "Install verified cargo-deny"),
        )
        self.assertNotIn(
            "Cache pinned cargo-deny archive",
            [s.get("name") for s in release["jobs"]["runtime-release"]["steps"]],
        )
        self.assertIn(
            '"$RUNNER_TEMP/ordivon-cargo-deny/archive"',
            [s["run"] for s in release["jobs"]["runtime-release"]["steps"]
             if s.get("name") == "Install verified cargo-deny"][0],
        )
        release_mise = [
            step for step in release["jobs"]["runtime-release"]["steps"]
            if step["name"] == "Install monorepo toolchain"
        ]
        self.assertEqual(len(release_mise), 1)
        self.assertIs(release_mise[0]["with"]["cache"], False)

    def test_runtime_tag_requires_reachable_protected_main_source(self) -> None:
        """Execute the real tagged-release source gate against distinct Git DAGs.

        A matching version/tag and a signed artifact do not establish that the
        released commit passed protected-main integration.
        """
        import os
        import yaml

        release = yaml.safe_load(
            (ROOT / ".github/workflows/runtime-release.yml").read_text()
        )
        steps = release["jobs"]["release-source"]["steps"]
        # A failure in one producer must not suppress a sibling. In particular,
        # a Linux transparency-log outage used to prevent any Windows build.
        for producer in ("runtime-release", "arch-lifecycle-source",
                         "windows-postgresql-runtime-release"):
            job = release["jobs"][producer]
            self.assertEqual(job["needs"], "release-source", producer)
            self.assertNotIn("if", job, producer)  # source success is mandatory
        name = "Require Runtime tag source to be reachable from protected main"
        matches = [step for step in steps if step.get("name") == name]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["shell"], "bash")
        script = matches[0]["run"]
        self.assertIn("set -euo pipefail", script)
        self.assertIn("--no-replace-objects", script)

        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith("GIT_")}
            env["GIT_GRAFT_FILE"] = os.devnull

            def git(*args: str) -> str:
                completed = subprocess.run(
                    ["git", *args], cwd=cwd, env=env, text=True,
                    capture_output=True, timeout=15, check=True,
                )
                return completed.stdout.strip()

            git("init", "-q")
            git("config", "user.name", "CI Source Fixture")
            git("config", "user.email", "ci-source@example.invalid")
            (cwd / "sample").write_text("base\n")
            git("add", "sample")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            git("branch", "-M", "main")
            (cwd / "sample").write_text("main accepted\n")
            git("commit", "-qam", "accepted main")
            accepted = git("rev-parse", "HEAD")
            git("update-ref", "refs/remotes/origin/main", accepted)

            git("switch", "-q", "--detach", base)
            (cwd / "sample").write_text("unreviewed side branch\n")
            git("commit", "-qam", "off main")
            off_main = git("rev-parse", "HEAD")

            def verify(source_cut: str) -> subprocess.CompletedProcess[str]:
                git("switch", "-q", "--detach", source_cut)
                return subprocess.run(
                    ["bash", "-c", script], cwd=cwd, env={**env, "GITHUB_SHA": source_cut},
                    text=True, capture_output=True, timeout=15, check=False,
                )

            admitted = verify(accepted)
            self.assertEqual(admitted.returncode, 0, admitted.stdout + admitted.stderr)
            self.assertEqual(verify(base).returncode, 0)
            rejected = verify(off_main)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("RUNTIME_TAG_SOURCE_NOT_ON_PROTECTED_MAIN", rejected.stderr)
            mismatch = subprocess.run(
                ["bash", "-c", script], cwd=cwd,
                env={**env, "GITHUB_SHA": accepted},
                text=True, capture_output=True, timeout=15, check=False,
            )
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn("RUNTIME_TAG_SOURCE_NOT_CHECKED_OUT", mismatch.stderr)
            git("update-ref", "-d", "refs/remotes/origin/main")
            self.assertNotEqual(verify(accepted).returncode, 0)

    def test_runtime_release_subject_count_matches_native_deployer(self) -> None:
        """Tagged release must attest exactly the canonical native set.

        This is a real workflow execution test, not an assertion that a magic
        numeric literal appears in its YAML text.
        """
        import hashlib
        import os
        import re
        import runpy
        import yaml

        names = ["ordivon-runtime-pg", "ordivon-runtime-runner"]
        import sys
        from unittest.mock import patch

        with patch.object(sys, "path", [str(ROOT / "services/runtime/scripts"), *sys.path]):
            native = runpy.run_path(str(ROOT / "services/runtime/scripts/ordivon-runtime-deploy"))
        from argparse import Namespace
        self.assertEqual(
            [item["name"] for item in native["release_artifact_specs"](Namespace(binaries=names))],
            names,
        )

        release = yaml.safe_load(
            (ROOT / ".github/workflows/runtime-release.yml").read_text()
        )
        steps = {step["name"]: step for step in release["jobs"]["runtime-release"]["steps"]}
        build = steps["Build exact canonical Runtime release artifact set"]["run"]
        self.assertEqual(re.findall(r"--binary ([^\s]+)", build), names)
        stage = steps["Materialize exact attestation subjects and checksums"]["run"]
        verify = steps["Verify signed canonical Runtime release attestations"]["run"]
        self.assertNotIn("len(artifacts) != 13", stage)
        self.assertNotIn('test "' + chr(36) + '{#subjects[@]}" -eq 13', verify)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "ordivon-runtime-tagged-release"
            package.mkdir()
            payloads = root / "payloads"
            payloads.mkdir()
            artifacts = []
            for index, name in enumerate(names):
                path = payloads / name
                path.write_bytes(f"native-{name}-{index}".encode())
                mode = 0o755
                path.chmod(mode)
                artifacts.append({
                    "name": name, "kind": "binary",
                    "mode": mode, "path": str(path), "bytes": path.stat().st_size,
                    "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
                })
            manifest = {"sourceOwnerPrefix": "services/runtime", "artifacts": artifacts}
            manifest_path = package / "candidate-manifest.json"
            env = dict(os.environ, RUNNER_TEMP=str(root))

            def run_stage(data):
                import shutil
                shutil.rmtree(package / "attest-subjects", ignore_errors=True)
                manifest_path.write_text(json.dumps(data), encoding="utf-8")
                return subprocess.run(
                    ["bash", "-c", stage], cwd=ROOT, env=env, capture_output=True,
                    text=True, timeout=25, check=False,
                )

            result = run_stage(manifest)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            actual = {p.name for p in (package / "attest-subjects").iterdir()}
            self.assertEqual(actual, set(names))
            self.assertNotEqual(run_stage({**manifest, "artifacts": artifacts[:-1]}).returncode, 0)
            self.assertNotEqual(run_stage({**manifest, "runtimePolicy": {}}).returncode, 0)
            legacy = [{**artifacts[0], "name": "ordivon-runtime"}, artifacts[1]]
            self.assertNotEqual(run_stage({**manifest, "artifacts": legacy}).returncode, 0)
            self.assertNotEqual(run_stage({**manifest, "artifacts": artifacts + [artifacts[0]]}).returncode, 0)
            malicious = {**artifacts[0], "name": "unapproved-extra"}
            self.assertNotEqual(run_stage({**manifest, "artifacts": artifacts + [malicious]}).returncode, 0)
            corrupt = [{**artifacts[0], "digest": "sha256:" + "0"*64}, *artifacts[1:]]
            self.assertNotEqual(run_stage({**manifest, "artifacts": corrupt}).returncode, 0)

    def test_runtime_lifecycle_source_is_independent_and_configuration_bound(self) -> None:
        import hashlib
        import io
        import os
        import tarfile
        import yaml

        jobs = yaml.safe_load((ROOT / ".github/workflows/runtime-release.yml").read_text())["jobs"]
        job = jobs["arch-lifecycle-source"]
        self.assertEqual(job["needs"], "release-source")
        steps = {step["name"]: step for step in job["steps"]}
        title = "Materialize independent native lifecycle package sources"
        self.assertLess(list(steps).index("Verify independent native lifecycle source provenance"),
                        list(steps).index("Retain independent native lifecycle source evidence"))
        def git(*args):
            return subprocess.check_output(["git", "-C", str(ROOT), *args])
        commit = git("rev-parse", "HEAD").decode().strip()
        tree = git("rev-parse", commit + ":services/runtime").decode().strip()
        sha = lambda data: hashlib.sha256(data).hexdigest()
        entries = {
            "reclaimer": {
                "scripts/ordivon-runtime-pg-reclaim": 0o750,
                "LICENSE": 0o644,
            },
            "lifecycle": {
                "packaging/systemd/ordivon-runtime-lifecycle.service": 0o644,
                "packaging/systemd/ordivon-runtime-lifecycle.timer": 0o644,
                "packaging/systemd/ordivon-workspace-retention.json": 0o644,
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            def produce(owner_tree=tree, version="0.2.0"):
                return subprocess.run(
                    ["bash", "-c", steps[title]["run"]], cwd=ROOT,
                    env=dict(os.environ, RUNNER_TEMP=temporary, RELEASE_COMMIT=commit,
                             OWNER_COMMIT=commit, OWNER_TREE=owner_tree,
                             RELEASE_VERSION=version, GITHUB_REF_NAME="runtime-v"+version),
                    capture_output=True, text=True, timeout=15)
            result = produce()
            self.assertEqual(result.returncode, 0, result.stderr)
            root = Path(temporary) / "ordivon-runtime-lifecycle-source"
            path = root / "arch-lifecycle-source.tar.gz"
            first = path.read_bytes()
            self.assertFalse((root / "candidate-manifest.json").exists())
            self.assertFalse((root / "attest-subjects").exists())
            self.assertEqual(produce().returncode, 0)
            self.assertEqual(first, path.read_bytes())
            with tarfile.open(fileobj=io.BytesIO(first)) as bundle:
                self.assertEqual(set(bundle.getnames()), {"release-identity.json",
                    *(p for name in entries for p in (name, name+"/PKGBUILD", name+"/source.tar.gz"))})
                identity = json.loads(bundle.extractfile("release-identity.json").read())
                self.assertEqual(identity["ownerTree"], tree)
                self.assertEqual(identity["ownerCommit"], commit)
                self.assertEqual(identity["repositoryCommit"], commit)
                for name, files in entries.items():
                    recipe = bundle.extractfile(name+"/PKGBUILD").read()
                    source = bundle.extractfile(name+"/source.tar.gz").read()
                    self.assertIn(b"pkgver=0.2.0\n", recipe)
                    self.assertNotIn(b"epoch=", recipe)
                    self.assertIn(("sha256sums=('"+sha(source)+"')").encode(), recipe)
                    if name == "lifecycle":
                        self.assertIn(b"backup=('etc/ordivon/workspace-retention.json')", recipe)
                        self.assertIn(b"$pkgdir/etc/ordivon/workspace-retention.json", recipe)
                    with tarfile.open(fileobj=io.BytesIO(source)) as archive:
                        self.assertEqual({x.name for x in archive if x.isfile()},
                                         {"source/services/runtime/"+f for f in files})
                        for relative, mode in files.items():
                            entry = archive.getmember("source/services/runtime/"+relative)
                            self.assertEqual(entry.mode, mode)
                            self.assertEqual(archive.extractfile(entry).read(),
                                             git("show", commit+":services/runtime/"+relative))
                    if name == "lifecycle":
                        # The package install function is the consumer, not
                        # the source archive's mode or a text spelling.
                        install_root = Path(temporary) / "install-contract"
                        source_root = install_root / "src"
                        package_root = install_root / "pkg"
                        source_root.mkdir(parents=True)
                        package_root.mkdir()
                        recipe_file = install_root / "PKGBUILD"
                        recipe_file.write_bytes(recipe)
                        with tarfile.open(fileobj=io.BytesIO(source)) as archive:
                            archive.extractall(source_root, filter="data")
                        installed = subprocess.run(
                            ["bash", "-c", 'source "$1"; package', "bash", str(recipe_file)],
                            env=dict(os.environ, srcdir=str(source_root), pkgdir=str(package_root)),
                            capture_output=True, text=True, timeout=15)
                        self.assertEqual(installed.returncode, 0, installed.stderr)
                        private = package_root / "etc/ordivon"
                        policy = private / "workspace-retention.json"
                        self.assertEqual(private.stat().st_mode & 0o777, 0o700)
                        self.assertEqual(policy.stat().st_mode & 0o777, 0o600)
                        self.assertEqual(policy.read_bytes(), git("show", commit+
                            ":services/runtime/packaging/systemd/ordivon-workspace-retention.json"))
            self.assertNotEqual(produce(owner_tree="0"*40).returncode, 0)
            self.assertNotEqual(produce(version="0.2.0-rc.1").returncode, 0)

    def test_runtime_arch_source_consumes_verified_pair_and_exact_owner_tree(self) -> None:
        import hashlib
        import io
        import os
        import tarfile
        import yaml

        doc = yaml.safe_load((ROOT / ".github/workflows/runtime-release.yml").read_text())
        jobs = doc["jobs"]
        steps = {step["name"]: step for step in jobs["runtime-release"]["steps"]}
        title = "Materialize native Arch package source from verified Runtime artifacts"
        self.assertLess(list(steps).index("Verify signed canonical Runtime release attestations"),
                        list(steps).index(title))
        self.assertLess(list(steps).index("Verify native Arch source bundle provenance"),
                        list(steps).index("Retain canonical Runtime release evidence"))
        source_job = jobs["arch-operator-source"]
        self.assertEqual(source_job["needs"], "release-source")
        source_steps = {step["name"]: step for step in source_job["steps"]}
        source_title = "Materialize independent native operator package sources"
        self.assertLess(list(source_steps).index("Verify independent native operator source provenance"),
                        list(source_steps).index("Retain independent native operator source evidence"))
        def git(*args):
            return subprocess.check_output(["git", "-C", str(ROOT), *args])
        commit = git("rev-parse", "HEAD").decode().strip()
        tree = git("rev-parse", commit + ":services/runtime").decode().strip()
        sha = lambda data: hashlib.sha256(data).hexdigest()
        partitions = {
            "operator": {
                "scripts/ordivon-runtime-deploy": 0o755,
                "scripts/ordivon-runtime-pg-operator": 0o755,
                "scripts/ordivon-runtime-pg-release-dispatch": 0o755,
                "scripts/ordivon_runtime_pg_operator.py": 0o644,
                "scripts/mcp_probe.py": 0o644,
                "packaging/systemd/ordivon-runtime-pg-release-dispatch.service": 0o644,
                "packaging/systemd/ordivon-runtime-pg-release-dispatch.timer": 0o644,
                "LICENSE": 0o644,
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "ordivon-runtime-tagged-release"
            root.mkdir()
            operator_root = Path(temporary) / "ordivon-runtime-operator-source"
            identity = {"ownerCommit": commit, "ownerTree": tree, "version": "0.1.2"}
            identity_path = root / "release-identity.json"
            identity_path.write_text(json.dumps(identity))
            env = dict(os.environ, RUNNER_TEMP=temporary)
            def produce():
                return subprocess.run(["bash", "-c", steps[title]["run"]], cwd=ROOT,
                                      env=env, capture_output=True, text=True, timeout=15)
            def produce_sources(version="0.1.2", owner_tree=tree):
                return subprocess.run(["bash", "-c", source_steps[source_title]["run"]], cwd=ROOT,
                                      env=dict(env, RELEASE_COMMIT=commit, OWNER_COMMIT=commit,
                                               OWNER_TREE=owner_tree, RELEASE_VERSION=version,
                                               GITHUB_REF_NAME="runtime-v"+version),
                                      capture_output=True, text=True, timeout=15)

            # Execute the actual independent job step with no binary or manifest.
            self.assertFalse((root / "candidate-manifest.json").exists())
            self.assertFalse((root / "attest-subjects").exists())
            result = produce_sources()
            self.assertEqual(result.returncode, 0, result.stderr)
            sources_path = operator_root / "arch-operator-source.tar.gz"
            source_bundle = sources_path.read_bytes()
            self.assertEqual(produce_sources().returncode, 0)
            self.assertEqual(sources_path.read_bytes(), source_bundle)
            self.assertNotEqual(produce().returncode, 0)
            self.assertFalse((root / "arch-pg-payload-source.tar.gz").exists())
            with tarfile.open(fileobj=io.BytesIO(source_bundle)) as archive:
                self.assertEqual(set(archive.getnames()), {
                    "release-identity.json",
                    *(path for name in partitions for path in
                      (name, name + "/PKGBUILD", name + "/source.tar.gz")),
                })
                record = json.loads(archive.extractfile("release-identity.json").read())
                self.assertEqual(record["ownerCommit"], commit)
                self.assertEqual(record["ownerTree"], tree)
                self.assertEqual(record["repositoryCommit"], commit)
                for name, entries in partitions.items():
                    payload = archive.extractfile(name + "/source.tar.gz").read()
                    recipe = archive.extractfile(name + "/PKGBUILD").read()
                    self.assertIn(("sha256sums=('"+sha(payload)+"')").encode(), recipe)
                    self.assertIn(b"pkgver=0.1.2\n", recipe)
                    self.assertIn(b"pkgrel=1\n", recipe)
                    with tarfile.open(fileobj=io.BytesIO(payload)) as source_archive:
                        files = {entry.name for entry in source_archive if entry.isfile()}
                        self.assertEqual(files, {"source/services/runtime/" + p for p in entries})
                        for relative, mode in entries.items():
                            entry = source_archive.getmember("source/services/runtime/" + relative)
                            self.assertEqual(entry.mode, mode)
                            self.assertEqual(source_archive.extractfile(entry).read(),
                                             git("show", commit + ":services/runtime/" + relative))
            stage = root / "attest-subjects"
            stage.mkdir()
            artifacts = []
            for name in ("ordivon-runtime-pg", "ordivon-runtime-runner"):
                data = name.encode()
                path = stage / name
                path.write_bytes(data)
                path.chmod(0o755)
                artifacts.append({"name": name, "kind": "binary", "mode": 0o755,
                                  "digest": "sha256:" + sha(data)})
            manifest = {"commit": commit, "sourceOwnerPrefix": "services/runtime",
                        "artifacts": artifacts}
            (root / "candidate-manifest.json").write_text(json.dumps(manifest))
            result = produce()
            self.assertEqual(result.returncode, 0, result.stderr)
            payload_path = root / "arch-pg-payload-source.tar.gz"
            bundle = payload_path.read_bytes()
            self.assertEqual(produce().returncode, 0)
            self.assertEqual(payload_path.read_bytes(), bundle)
            with tarfile.open(fileobj=io.BytesIO(bundle)) as archive:
                self.assertEqual(set(archive.getnames()), {"PKGBUILD", "source.tar.gz"})
                source = archive.extractfile("source.tar.gz").read()
                payload_recipe = archive.extractfile("PKGBUILD").read()
                self.assertIn(("sha256sums=('"+sha(source)+"')").encode(), payload_recipe)
                self.assertIn(b"pkgver=0.1.2\n", payload_recipe)
                self.assertIn(b"pkgrel=1\n", payload_recipe)
                self.assertNotIn(b"pkgver=0.1.2.r", payload_recipe)
            with tarfile.open(fileobj=io.BytesIO(source)) as archive:
                for item in artifacts:
                    entry = archive.getmember("source/" + item["name"])
                    self.assertEqual(entry.mode, 0o755)
                    self.assertEqual("sha256:" + sha(archive.extractfile(entry).read()),
                                     item["digest"])
                self.assertEqual(archive.extractfile("source/mcp_probe.py").read(),
                                 git("show", commit + ":services/runtime/scripts/mcp_probe.py"))
                self.assertEqual(archive.extractfile("source/LICENSE").read(),
                                 git("show", commit + ":services/runtime/LICENSE"))
                record = json.loads(archive.extractfile("source/input-identity.json").read())
                self.assertEqual(record["releaseIdentity"], identity)
            for version in ("0.1.3", "0.1.10", "1.0.0"):
                identity_path.write_text(json.dumps({**identity, "version": version}))
                self.assertEqual(produce().returncode, 0)
                self.assertEqual(produce_sources(version).returncode, 0)
                with tarfile.open(payload_path) as archive:
                    self.assertIn(f"pkgver={version}\n".encode(), archive.extractfile("PKGBUILD").read())
                with tarfile.open(sources_path) as archive:
                    for name in partitions:
                        self.assertIn(f"pkgver={version}\n".encode(), archive.extractfile(name + "/PKGBUILD").read())
            for version in ("0.1.3-rc.1", "0.1.3+build", "00.1.3"):
                identity_path.write_text(json.dumps({**identity, "version": version}))
                self.assertNotEqual(produce().returncode, 0)
                self.assertNotEqual(produce_sources(version).returncode, 0)
            identity_path.write_text(json.dumps(identity))
            (stage / artifacts[0]["name"]).write_bytes(b"changed")
            self.assertNotEqual(produce().returncode, 0)
            self.assertEqual(produce_sources().returncode, 0)
            self.assertEqual(sources_path.read_bytes(), source_bundle)
            (stage / artifacts[0]["name"]).write_bytes(artifacts[0]["name"].encode())
            identity_path.write_text(json.dumps({**identity, "ownerTree": "0" * 40}))
            self.assertNotEqual(produce().returncode, 0)
            self.assertNotEqual(produce_sources(owner_tree="0"*40).returncode, 0)

    def test_runtime_failed_attestation_retains_only_unqualified_build_evidence(self) -> None:
        import yaml

        jobs = yaml.safe_load((ROOT / ".github/workflows/runtime-release.yml").read_text())["jobs"]
        steps = {step["name"]: step for step in jobs["runtime-release"]["steps"]}
        subjects = steps["Materialize exact attestation subjects and checksums"]
        sbom = steps["Generate SPDX SBOM for canonical Runtime release set"]
        verified = "Verify signed canonical Runtime release attestations"
        qualified = "Retain canonical Runtime release evidence"
        unqualified = "Retain unqualified Runtime build evidence after failure"
        self.assertEqual(subjects["id"], "canonical-subjects")
        self.assertEqual(sbom["id"], "canonical-sbom")
        self.assertLess(list(steps).index(verified), list(steps).index(qualified))
        self.assertLess(list(steps).index(qualified), list(steps).index(unqualified))
        failed = steps[unqualified]
        self.assertEqual(failed["if"], "$" + "{{ failure() && steps.canonical-subjects.outcome == 'success' }}")
        self.assertNotIn("continue-on-error", failed)
        self.assertNotIn("if", steps[qualified])
        self.assertEqual(failed["uses"], steps[qualified]["uses"])
        self.assertNotEqual(failed["with"]["name"], steps[qualified]["with"]["name"])
        self.assertTrue(failed["with"]["name"].startswith("ordivon-runtime-unqualified-build-"))
        expected = set(steps[qualified]["with"]["path"].splitlines())
        expected = {line for line in expected if not line.endswith("/arch-pg-payload-source.tar.gz")}
        self.assertEqual(set(failed["with"]["path"].splitlines()), expected)
        self.assertEqual(failed["with"]["if-no-files-found"], "error")
        # The failure artifact is evidence only, not an input to any release job.
        self.assertEqual(jobs["windows-postgresql-runtime-release"]["needs"], "release-source")
        windows = {step["name"]: step for step in jobs["windows-postgresql-runtime-release"]["steps"]}
        built = "Build exact Windows PostgreSQL Runtime package"
        verified_windows = "Verify signed Windows PostgreSQL provenance"
        qualified_windows = "Retain the Windows PostgreSQL release and checksum"
        unqualified_windows = "Retain unqualified Windows build evidence after failure"
        self.assertEqual(windows[built]["id"], "windows-package")
        self.assertLess(list(windows).index(built), list(windows).index(verified_windows))
        self.assertLess(list(windows).index(verified_windows), list(windows).index(qualified_windows))
        self.assertLess(list(windows).index(qualified_windows), list(windows).index(unqualified_windows))
        failed_windows = windows[unqualified_windows]
        self.assertEqual(failed_windows["if"], "$" + "{{ failure() && steps.windows-package.outcome == 'success' }}")
        self.assertNotIn("continue-on-error", failed_windows)
        self.assertNotIn("if", windows[qualified_windows])
        self.assertEqual(failed_windows["uses"], windows[qualified_windows]["uses"])
        self.assertNotEqual(failed_windows["with"]["name"], windows[qualified_windows]["with"]["name"])
        self.assertTrue(failed_windows["with"]["name"].startswith("ordivon-runtime-windows-unqualified-build-"))
        self.assertEqual(failed_windows["with"]["path"], windows[qualified_windows]["with"]["path"])
        self.assertEqual(failed_windows["with"]["if-no-files-found"], "error")
        for job in jobs.values():
            for step in job.get("steps", []):
                self.assertNotIn("ordivon-runtime-unqualified-build-", str(step.get("run", "")))
                self.assertNotIn("ordivon-runtime-windows-unqualified-build-", str(step.get("run", "")))
                if "download-artifact" in step.get("uses", ""):
                    self.assertNotIn("unqualified", str(step.get("with", {})))

    def test_runtime_release_attestations_verify_every_subject_and_fail_closed(self) -> None:
        """Exercise official verifier CLI orchestration, not cryptographic trust."""
        import os
        import yaml

        doc = yaml.safe_load((ROOT / ".github/workflows/runtime-release.yml").read_text())
        steps = doc["jobs"]["runtime-release"]["steps"]
        names = [step["name"] for step in steps]
        title = "Verify signed canonical Runtime release attestations"
        self.assertIn(title, names)
        self.assertLess(names.index("Attest canonical Runtime release SPDX SBOM"), names.index(title))
        self.assertLess(names.index(title), names.index("Retain canonical Runtime release evidence"))
        step = steps[names.index(title)]
        self.assertEqual(step["env"]["GH_TOKEN"], "$" + "{{ github.token }}")
        source_sha = "a" * 40
        run = step["run"].replace("$" + "{{ needs.release-source.outputs.repository_commit }}", source_sha)
        self.assertIn("set -euo pipefail", run)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / "ordivon-runtime-tagged-release" / "attest-subjects"
            stage.mkdir(parents=True)
            for i in range(14):
                (stage / f"component-{i:02d}").write_bytes(bytes([i]))
            (stage.parent / "candidate-manifest.json").write_text(
                json.dumps({"artifacts": [
                    {"name": p.name} for p in sorted(stage.iterdir())
                ]}), encoding="utf-8"
            )
            bindir = root / "bin"
            bindir.mkdir()
            verifier = bindir / "gh"
            verifier.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "args = sys.argv[1:]\n"
                "with open(os.environ['GH_VERIFY_LOG'],'a',encoding='utf8') as f:\n"
                " f.write(json.dumps(args)+'\\n')\n"
                "if args[:2] != ['attestation','verify']: sys.exit(90)\n"
                "if '--predicate-type' in args and os.getenv('REJECT_SBOM')=='yes' "
                "and 'https://spdx.dev/Document/v2.3' in args: sys.exit(91)\n",
                encoding="utf-8",
            )
            verifier.chmod(0o755)
            env = dict(os.environ)
            env.update(
                RUNNER_TEMP=str(root), GITHUB_REPOSITORY="ordivon-org/ordivon",
                GITHUB_REF="refs/tags/runtime-v0.1.0", GITHUB_REF_NAME="runtime-v0.1.0",
                GH_VERIFY_LOG=str(root / "verified.jsonl"),
                PATH=str(bindir) + os.pathsep + env["PATH"],
            )
            command = ["bash", "-c", run]
            result = subprocess.run(command, cwd=ROOT, env=env, text=True,
                                    capture_output=True, timeout=25, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            calls = [
                json.loads(line) for line in Path(env["GH_VERIFY_LOG"])
                .read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(len(calls), 28)
            targets = {str(path) for path in stage.iterdir()}
            for predicate in ("https://slsa.dev/provenance/v1", "https://spdx.dev/Document/v2.3"):
                matches = [x for x in calls if x[x.index("--predicate-type")+1] == predicate]
                self.assertEqual({x[2] for x in matches}, targets)
                for argv in matches:
                    self.assertEqual(argv[argv.index("--source-digest")+1], source_sha)
                    self.assertEqual(argv[argv.index("--source-ref")+1], env["GITHUB_REF"])
                    self.assertEqual(
                        argv[argv.index("--signer-workflow")+1],
                        "ordivon-org/ordivon/.github/workflows/runtime-release.yml",
                    )
            env["REJECT_SBOM"] = "yes"
            failed = subprocess.run(command, cwd=ROOT, env=env, text=True,
                                    capture_output=True, timeout=25, check=False)
            self.assertNotEqual(failed.returncode, 0, "bad SBOM admitted as releasable")

    def test_valid_manifest_is_accepted_in_normal_mode(self) -> None:
        result = self.run_contract(invalid=False, optimized=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_invalid_manifest_is_rejected_in_both_modes(self) -> None:
        for optimized in (False, True):
            with self.subTest(optimized=optimized):
                result = self.run_contract(invalid=True, optimized=optimized)
                self.assertNotEqual(
                    result.returncode,
                    0,
                    f"invalid Dependabot schema was accepted (optimized={optimized}): "
                    + result.stdout + result.stderr,
                )

    def test_historical_uv_lock_update_authority_failures_remain_rejected(self) -> None:
        """Exercise missing, overlapping and duplicate update routes through the real checker."""
        import yaml

        updates = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))["updates"]
        native = next(item for item in updates if item["package-ecosystem"] == "uv")
        native_manifest = native["directories"][0].lstrip("/") + "/pyproject.toml"
        baseline = json.loads((ROOT / "renovate.json").read_text(encoding="utf-8"))
        valid = self.run_contract(invalid=False, optimized=False)
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)

        def mutated(field: str, value: object) -> dict:
            copy = json.loads(json.dumps(baseline))
            copy[field] = value
            return copy

        fault_cases = (
            ("missing_pep621_scope", mutated("pep621", {}), "Renovate pep621 must cover"),
            ("missing_residual_root", mutated("pep621", {
                "includePaths": baseline["pep621"]["includePaths"][1:]
            }), "Renovate pep621 must cover"),
            ("overlapping_updaters", mutated("pep621", {
                "includePaths": baseline["pep621"]["includePaths"] + [native_manifest]
            }), "Renovate pep621 must cover"),
            ("missing_pep621", mutated("enabledManagers", []), "Renovate must own Python PEP 621"),
            (
                "missing_mise",
                mutated("enabledManagers", ["pep621"]),
                "Renovate must own Mise toolchain",
            ),
            (
                "duplicate_npm_manager",
                mutated("enabledManagers", [*baseline["enabledManagers"], "npm"]),
                "Renovate enabledManagers must not repeat a manager",
            ),
            (
                "npm_without_linked_nodenv_manager",
                mutated("enabledManagers", [
                    manager for manager in baseline["enabledManagers"] if manager != "nodenv"
                ]),
                "Renovate enabledManagers must match the assigned manifests",
            ),
            (
                "renovate_npm_lock_maintenance_overlaps_dependabot",
                mutated("npm", {**baseline["npm"], "lockFileMaintenance": {"enabled": True}}),
                "Renovate npm: expected exact engine scope without lock or artifact writes",
            ),
            (
                "renovate_npm_scope_expands_beyond_the_two_engines",
                mutated("npm", {**baseline["npm"], "includePaths": ["**/package.json"]}),
                "Renovate npm: expected exact engine scope without lock or artifact writes",
            ),
            ("lock_maintenance_off", mutated("lockFileMaintenance", {"enabled": False}), "Renovate must refresh uv.lock"),
            ("automerge_without_owner_cdc", mutated("automerge", True), "Python dependency upgrades require consumer verification"),
            (
                "lock_maintenance_automerge_without_cdc",
                mutated("lockFileMaintenance", {"enabled": True, "automerge": True}),
                "Renovate uv.lock maintenance must not bypass consumer verification",
            ),
        )
        for name, override, marker in fault_cases:
            with self.subTest(name=name):
                result = self.run_contract(
                    invalid=False, optimized=False, renovate_override=override
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(marker, result.stderr)

        duplicate = self.run_contract(
            invalid=False, optimized=False, duplicate_uv=True
        )
        self.assertNotEqual(duplicate.returncode, 0, duplicate.stdout + duplicate.stderr)
        self.assertIn("uv: expected exactly one root update entry", duplicate.stderr)

    def test_native_git_path_inventory_keeps_newlines_and_non_utf8_bytes(self) -> None:
        """Git file identity is NUL-delimited bytes, not display lines."""
        import importlib.util
        import os
        from unittest import mock

        sys.path.insert(0, str(SCRIPT.parent))
        spec = importlib.util.spec_from_file_location("governance_git_bytes_test", SCRIPT)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        governance = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(governance)

        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            unusual = ["apps/newline\nin-path/Cargo.lock"]
            if os.name != "nt":
                unusual.append(os.fsdecode(b"apps/nonutf8-\xff/Cargo.lock"))
            for name in unusual:
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("lock", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "--all"], check=True)
            with mock.patch.object(governance, "ROOT", repo):
                self.assertEqual(
                    set(governance.tracked("**/Cargo.lock")),
                    set(unusual),
                )
                self.assertEqual(
                    governance.dirs_for_lock("**/Cargo.lock", "Cargo.lock"),
                    {"/" + str(Path(path).parent) for path in unusual},
                )

    def test_local_composite_action_cannot_escape_sha_pin_authority(self) -> None:
        """Reproduce the historic local-only composite Action nested-uses bypass."""
        import importlib.util
        from unittest import mock

        sys.path.insert(0, str(SCRIPT.parent))
        spec = importlib.util.spec_from_file_location("governance_action_test", SCRIPT)
        assert spec is not None and spec.loader is not None
        governance = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(governance)
        with tempfile.TemporaryDirectory() as directory:
            action = Path(directory) / "action.yml"
            action.write_text(
                "name: nested\nruns:\n  using: composite\n  steps:\n"
                "    - uses: actions/checkout@v7\n", encoding="utf-8"
            )
            rglob_original = Path.rglob

            def source_action_files(folder: Path, pattern: str):
                if folder == ROOT / ".github" / "actions":
                    return iter([action]) if pattern == "action.yml" else iter([])
                return rglob_original(folder, pattern)

            with mock.patch.object(Path, "rglob", source_action_files):
                with self.assertRaisesRegex(AssertionError, "non-SHA action references"):
                    governance.main()
                action.write_text(
                    "name: nested\nruns:\n  using: composite\n  steps:\n"
                    "    - uses: actions/checkout@" + "f" * 40 + "\n"
                    "    - uses: $/.github/actions/another\n",
                    encoding="utf-8",
                )
                self.assertEqual(governance.main(), 0)

    def test_mise_action_version_is_consumer_coherence_not_frozen_old_sha(self) -> None:
        """A coherent immutable update is admissible; partial/floating updates are not."""
        import importlib.util
        import re
        from unittest import mock

        sys.path.insert(0, str(SCRIPT.parent))
        spec = importlib.util.spec_from_file_location("governance_mise_pin_test", SCRIPT)
        assert spec is not None and spec.loader is not None
        governance = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(governance)
        old_read = Path.read_text
        setup = ROOT / ".github/actions/setup-root-verification/action.yml"
        paths = [setup, *sorted((ROOT / ".github/workflows").glob("*.yml"))]
        consumers = [path for path in paths if "jdx/mise-action@" in old_read(path)]
        self.assertGreater(len(consumers), 1)
        for label, targets, replacement, expected in (
            ("all-pinned", consumers, "e" * 40, None),
            ("partial-pinned", [setup], "e" * 40, "Mise action consumer pin drift"),
            ("floating", consumers, "v5", "non-SHA action references"),
        ):
            with self.subTest(case=label):
                def read(path, *args, **kwargs):
                    text = old_read(path, *args, **kwargs)
                    if path in targets:
                        return re.sub(r"jdx/mise-action@[0-9a-f]{40}",
                                      "jdx/mise-action@" + replacement, text)
                    return text

                with mock.patch.object(Path, "read_text", read):
                    if expected is None:
                        self.assertEqual(governance.main(), 0)
                    else:
                        with self.assertRaisesRegex(AssertionError, expected):
                            governance.main()

        # Exercise the natural updater coverage against a missing real manifest.
        def uncovered(path, *args, **kwargs):
            text = old_read(path, *args, **kwargs)
            if path == ROOT / ".github/dependabot.yml":
                return text.replace('      - "/.github/actions/setup-root-verification"\n', "")
            return text

        with mock.patch.object(Path, "read_text", uncovered):
            with self.assertRaisesRegex(AssertionError, "GitHub Actions dependency coverage drift"):
                governance.main()

    def test_codeql_dependency_group_is_atomic(self) -> None:
        import importlib.util
        from unittest import mock

        sys.path.insert(0, str(SCRIPT.parent))
        spec = importlib.util.spec_from_file_location("governance_codeql_group_test", SCRIPT)
        assert spec is not None and spec.loader is not None
        governance = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(governance)
        finally:
            sys.path.pop(0)
        old_read = Path.read_text
        import yaml

        for label in ("missing", "late", "split"):
            with self.subTest(case=label):
                def read(path, *args, **kwargs):
                    text = old_read(path, *args, **kwargs)
                    if path != DEPENDABOT:
                        return text
                    config = yaml.safe_load(text)
                    groups = next(
                        update["groups"] for update in config["updates"]
                        if update["package-ecosystem"] == "github-actions"
                    )
                    group = groups.pop("codeql-release")
                    if label == "late":
                        groups["codeql-release"] = group
                    elif label == "split":
                        group["group-by"] = "dependency-name"
                        update = next(
                            row for row in config["updates"]
                            if row["package-ecosystem"] == "github-actions"
                        )
                        update["groups"] = {"codeql-release": group, **groups}
                    return yaml.safe_dump(config, sort_keys=False)

                with mock.patch.object(Path, "read_text", read):
                    with self.assertRaisesRegex(AssertionError, "CodeQL release family"):
                        governance.main()

    def test_bash_source_cache_does_not_promote_target_or_unverified_bytes(self) -> None:
        import hashlib
        import os
        import shutil

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            repo = folder / "repo"
            tools = repo / "tools/repo"
            tools.mkdir(parents=True)
            script = tools / "install_latest_stable_bash.sh"
            shutil.copyfile(ROOT / "tools/repo/install_latest_stable_bash.sh", script)
            upstream = folder / "upstream"
            upstream.mkdir()
            names = ["bash-5.3.tar.gz", *(f"bash53-{i:03d}" for i in range(1, 21))]
            manifest = []
            for name in names:
                content = ("exact input " + name).encode()
                (upstream / name).write_bytes(content)
                manifest.append(hashlib.sha256(content).hexdigest() + "  " + name)
            (tools / "bash-5.3.20.sha256").write_text("\n".join(manifest) + "\n")
            bin_dir = folder / "bin"
            bin_dir.mkdir()
            calls = folder / "curl-calls"
            marker = folder / "extraction"
            target_marker = folder / "unqualified-target-executed"
            target = folder / "target"
            (target / "bin").mkdir(parents=True)
            fake = target / "bin/bash"
            fake.write_text('#!/bin/sh\ntouch "$TARGET_MARKER"\nexit 0\n')
            fake.chmod(0o755)
            curl = bin_dir / "curl"
            curl.write_text(
                '#!/usr/bin/env bash\n'
                'printf "network\\n" >> "$CALLS"\n'
                '[[ "$NETWORK" == 1 ]] || exit 28\n'
                'while [[ $# -gt 0 ]]; do if [[ "$1" == -o ]]; then shift; dst="$1"; fi; shift; done\n'
                'cp "$UPSTREAM/$(basename "$dst")" "$dst"\n'
            )
            curl.chmod(0o755)
            tar = bin_dir / "tar"
            # Observe only the source-to-build boundary. The native build is
            # qualified separately with genuine publisher bytes.
            tar.write_text('#!/bin/sh\ntouch "$MARKER"\nexit 42\n')
            tar.chmod(0o755)
            cache = folder / "cache"
            env = os.environ.copy()
            env.pop("ORDIVON_BASH_DIST_DIR", None)
            env.update({
                "PATH": str(bin_dir) + os.pathsep + env["PATH"],
                "ORDIVON_BASH_DIST_CACHE_DIR": str(cache),
                "RUNNER_TEMP": str(folder), "UPSTREAM": str(upstream),
                "CALLS": str(calls), "NETWORK": "1",
                "MARKER": str(marker), "TARGET_MARKER": str(target_marker),
            })
            def invoke():
                marker.unlink(missing_ok=True)
                return subprocess.run(["/usr/bin/bash", str(script), str(target)],
                                      env=env, capture_output=True, text=True, timeout=30)

            cold = invoke()
            self.assertEqual(cold.returncode, 42, cold.stderr)
            self.assertTrue(marker.exists())
            self.assertFalse(target_marker.exists())
            self.assertEqual(len(calls.read_text().splitlines()), 21)
            self.assertEqual({p.name for p in cache.iterdir()}, set(names))
            env["NETWORK"] = "0"
            warm = invoke()
            self.assertEqual(warm.returncode, 42, warm.stderr)
            self.assertTrue(marker.exists())
            self.assertEqual(len(calls.read_text().splitlines()), 21)

            (cache / names[-1]).write_bytes(b"wrong")
            rejected = invoke()
            self.assertNotEqual(rejected.returncode, 0)
            self.assertFalse(marker.exists())
            env["NETWORK"] = "1"
            repaired = invoke()
            self.assertEqual(repaired.returncode, 42, repaired.stderr)
            self.assertEqual((cache / names[-1]).read_bytes(), (upstream / names[-1]).read_bytes())

            # Explicit offline source overrides even a valid cache and may
            # not fall through to official mirrors on invalid bytes.
            offline = folder / "offline"
            shutil.copytree(upstream, offline)
            (offline / names[0]).write_bytes(b"wrong")
            env["ORDIVON_BASH_DIST_DIR"] = str(offline)
            count = calls.read_text()
            bad_offline = invoke()
            self.assertEqual(bad_offline.returncode, 7, bad_offline.stderr)
            self.assertFalse(marker.exists())
            self.assertEqual(calls.read_text(), count)
            self.assertFalse(target_marker.exists())

    def test_mise_signed_pair_cache_is_source_bound_and_reverified(self) -> None:
        import yaml

        steps = yaml.safe_load((ROOT / ".github/actions/setup-root-verification/action.yml")
                               .read_text())["runs"]["steps"]
        cache = next(step for step in steps if step.get("name") == "Cache signed mise release material")
        install = next(step for step in steps if step.get("name") ==
                       "Network - acquire verified mise via official GitHub API")
        toolchain = next(step for step in steps if step.get("name") == "Install monorepo toolchain")
        self.assertLess(steps.index(cache), steps.index(install))
        self.assertLess(steps.index(install), steps.index(toolchain))
        self.assertRegex(cache["uses"], r"^actions/cache@[a-f0-9]{40}$")
        self.assertIn("hashFiles('platform/network/consumers/developer-egress/github_release_mise.py')",
                      cache["with"]["key"])
        self.assertNotIn("restore-keys", cache["with"])
        self.assertEqual(cache["with"]["path"],
                         install["env"]["ORDIVON_MISE_SIGNED_PAIR_CACHE_DIR"])
        self.assertNotIn("if", install)
        self.assertNotIn("continue-on-error", install)
        self.assertIn("github_release_mise.py", install["run"])

        # A tagged publishing consumer still performs signed acquisition from
        # official upstream; it must not restore PR-writable caches.
        release = yaml.safe_load((ROOT / ".github/workflows/runtime-release.yml")
                                 .read_text())["jobs"]["runtime-release"]["steps"]
        release_install = next(step for step in release if step.get("name") ==
                               "Network - acquire verified mise via official GitHub API")
        self.assertNotIn("ORDIVON_MISE_SIGNED_PAIR_CACHE_DIR", release_install["env"])
        self.assertFalse(any("actions/cache@" in step.get("uses", "") for step in release))

    def test_python_archive_cache_action_is_source_bound_and_reverified(self) -> None:
        import yaml

        steps = yaml.safe_load((ROOT / ".github/actions/setup-root-verification/action.yml")
                               .read_text())["runs"]["steps"]
        cache = next(step for step in steps if step.get("name") == "Cache verified Python distribution bytes")
        install = next(step for step in steps if step.get("name") ==
                       "Network - acquire verified Python via official GitHub API")
        self.assertLess(steps.index(cache), steps.index(install))
        self.assertRegex(cache["uses"], r"^actions/cache@[a-f0-9]{40}$")
        self.assertIn("hashFiles('platform/network/consumers/developer-egress/github_release_mise.py')",
                      cache["with"]["key"])
        self.assertNotIn("restore-keys", cache["with"])
        self.assertEqual(cache["with"]["path"], install["env"]["ORDIVON_PYTHON_ARCHIVE_CACHE_DIR"])
        self.assertNotIn("if", install)
        self.assertNotIn("continue-on-error", install)
        release = yaml.safe_load((ROOT / ".github/workflows/runtime-release.yml")
                                 .read_text())["jobs"]["runtime-release"]["steps"]
        release_install = next(step for step in release if step.get("name") ==
                               "Network - acquire verified Python via official GitHub API")
        self.assertNotIn("ORDIVON_PYTHON_ARCHIVE_CACHE_DIR", release_install["env"])

    def test_bash_source_cache_action_is_manifest_bound(self) -> None:
        import yaml

        steps = yaml.safe_load((ROOT / ".github/actions/setup-root-verification/action.yml")
                               .read_text())["runs"]["steps"]
        restore = next(step for step in steps if step.get("name") == "Cache verified GNU Bash source bytes")
        install = next(step for step in steps if step.get("name") == "Install verified GNU Bash 5.3.20")
        self.assertLess(steps.index(restore), steps.index(install))
        self.assertRegex(restore["uses"], r"^actions/cache@[a-f0-9]{40}$")
        self.assertIn("tools/repo/bash-5.3.20.sha256", restore["with"]["key"])
        self.assertIn("tools/repo/install_latest_stable_bash.sh", restore["with"]["key"])
        self.assertEqual(restore["with"]["path"], install["env"]["ORDIVON_BASH_DIST_CACHE_DIR"])
        self.assertNotIn("restore-keys", restore["with"])
        self.assertNotIn("if", install)

    def test_optimized_mode_refuses_assert_based_governance_verification(self) -> None:
        result = self.run_contract(invalid=False, optimized=True)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("optimized Python", result.stderr)


    def test_codeowners_effective_coverage_and_override_contract(self) -> None:
        """A valid catch-all covers every owner root; malformed overrides still fail."""
        import importlib.util

        sys.path.insert(0, str(SCRIPT.parent))
        spec = importlib.util.spec_from_file_location(
            "github_codeowner_native_gate", SCRIPT
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        governance = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(governance)

        canonical = (ROOT / ".github/CODEOWNERS").read_text(encoding="utf-8")
        default = next(line for line in canonical.splitlines() if line.startswith("* "))
        principal = default.split()[1]
        uniform = default + "\n"
        defects = {
            "commented_only": "# " + default,
            "ownerless_default": "*",
            "ownerless_override": uniform + "/services/runtime/\n",
            "later_unowned_catchall": uniform + "*",
            "duplicate_default": uniform + uniform,
            "orphan_override": uniform + "/__missing_codeowner_root__/ " + principal,
            "unsupported_pattern": uniform + "/services/*/ " + principal,
            "oversized_ignored_by_github": uniform + "# " + ("x" * 3_000_000),
        }
        with tempfile.TemporaryDirectory() as folder:
            relocated = Path(folder) / "CODEOWNERS"
            governance.CODEOWNERS = relocated
            for source in (uniform, uniform + "/services/runtime/ @example-maintainer\n"):
                with self.subTest(valid=source):
                    relocated.write_text(source, encoding="utf-8")
                    self.assertEqual(governance.main(), 0)
            for name, source in defects.items():
                with self.subTest(name=name):
                    relocated.write_text(source, encoding="utf-8")
                    with self.assertRaisesRegex(AssertionError, "CODEOWNERS"):
                        governance.main()

    def test_governance_checks_both_mise_sources_even_without_manifest_rows(self) -> None:
        from unittest.mock import patch
        self.enterContext(patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]))
        from tools.repo import check_github_governance as governance

        with patch.object(governance, "verification_projects", return_value=()):
            with self.assertRaisesRegex(AssertionError, "no verification projects"):
                governance.main()

        original = Path.read_text
        for source, old, new, expected in (
            ("mise.toml", 'dir = "apps/chaoxing-autosign"', 'dir = "apps/web"', "chaoxing-autosign:verify"),
            ("mise.toml", '[tasks."gateway:verify"]', '[tasks."gateway:missing"]', "gateway:verify"),
            ("services/harness/mise.toml", "[tasks.queue]", "[tasks.missing]", "//services/harness:queue"),
            ("services/host/mise.toml", "[tasks.verify]", "[tasks.missing]", "//services/host:verify"),
        ):
            def read(path, *args, **kwargs):
                text = original(path, *args, **kwargs)
                if path == ROOT / source:
                    self.assertEqual(text.count(old), 1)
                    return text.replace(old, new)
                return text

            with self.subTest(source=source, task=expected), patch.object(Path, "read_text", read):
                with self.assertRaisesRegex(AssertionError, expected):
                    governance.main()

    def test_artifact_native_verification_replaces_nondiscovered_nested_ci(self) -> None:
        """Use root GitHub CI plus Artifact's pinned native queue, not nested CI.

        This source routing test is not deployed Artifact/provider verification.
        """
        import tomllib

        nested = ROOT / "capabilities/artifact/.github/workflows/ci.yml"
        self.assertFalse(nested.exists(), "nested owner CI cannot be discovered by root Actions")
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("  pull_request:", workflow)
        self.assertIn("  merge_group:", workflow)
        self.assertIn("root-verification:", workflow)
        self.assertLess(workflow.index("Select affected owners"), workflow.index("Verify affected owners"))
        self.assert_native_project("capabilities/artifact", "verify", "queue")
        root = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))
        for task_name, native in (("artifact:queue", "queue"), ("artifact:verify", "verify")):
            self.assertEqual(root["tasks"][task_name]["depends"], [f"//capabilities/artifact:{native}"])
        artifact_mise = tomllib.loads(
            (ROOT / "capabilities/artifact/mise.toml").read_text(encoding="utf-8")
        )
        for task_name in ("queue", "verify"):
            native = artifact_mise["tasks"][task_name]["run"]
            for required in ("uv lock --check", "uv sync --locked", "uv run ruff check",
                             'uv run python -m pytest -m "not integration"'):
                self.assertIn(required, native)
        source_selection = subprocess.run(
            [sys.executable, str(ROOT / "tools/repo/affected_owners.py"),
             "--changed-file", "capabilities/artifact/.github/workflows/ci.yml",
             "--format", "queue-tasks"],
            cwd=ROOT, capture_output=True, text=True, timeout=25, check=False,
        )
        self.assertEqual(source_selection.returncode, 0, source_selection.stderr)
        self.assertEqual(source_selection.stdout.strip(), "//capabilities/artifact:queue")
        self.assertIn("--deselect=", artifact_mise["tasks"]["queue"]["run"])
        self.assertNotIn("--deselect=", artifact_mise["tasks"]["verify"]["run"])

    def test_workstation_native_ci_replaces_nondiscovered_nested_ci(self) -> None:
        """GitHub current-monorepo CI delegates to current Workstation native CI.

        A standalone extracted Workstation repo or installed Windows runner
        is a DIFFERENT source namespace and not qualified by this assertion.
        """
        import tomllib

        self.assertFalse(
            (ROOT / "platform/workstation/.github/workflows/ci.yml").exists(),
            "nested GitHub Actions owner CI is not discovered in this monorepo",
        )
        root_workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("  pull_request:", root_workflow)
        self.assertIn("  merge_group:", root_workflow)
        self.assertLess(root_workflow.index("Select affected owners"),
                        root_workflow.index("Verify affected owners"))
        self.assert_native_project("platform/workstation", "ci", "ci")
        root_mise = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))
        for outer, inner in (("workstation:ci", "ci"), ("workstation:verify", "verify")):
            self.assertEqual(root_mise["tasks"][outer]["depends"], [f"//platform/workstation:{inner}"])
        native = tomllib.loads((ROOT / "platform/workstation/mise.toml").read_text(encoding="utf-8"))
        self.assert_exact_python_lock("platform/workstation", native["tools"]["python"])
        self.assertEqual(native["tools"]["pnpm"], "12.16.1")
        ci = native["tasks"]["ci"]["run"]
        for required in (
            "uv lock --check", "uv sync --locked", "uv run ruff check .",
            "uv run python -m pytest", "pnpm install --frozen-lockfile",
            "pnpm run ci", "shellcheck",
        ):
            self.assertIn(required, ci)
        self.assertNotIn("--ignore=tests/test_workstation_consequences.py", ci)
        self.assertIn("env -u ORDIVON_PICT_EXECUTABLE uv run python -m pytest -m 'not workstation_host'",
                      ci.splitlines())
        self.assertIn("uv run python -m pytest -q -m workstation_host tests/test_workstation_consequences.py",
                      native["tasks"]["verify"]["run"].splitlines())
        config = tomllib.loads((ROOT / "platform/workstation/pyproject.toml").read_text())
        self.assertTrue(any(marker.split(":", 1)[0] == "workstation_host"
                            for marker in config["tool"]["pytest"]["ini_options"]["markers"]))
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools/repo/affected_owners.py"),
             "--changed-file", "platform/workstation/.github/workflows/ci.yml",
             "--format", "queue-tasks"],
            cwd=ROOT, capture_output=True, text=True, timeout=25, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "//platform/workstation:ci")


    def test_security_and_decision_index_reuse_current_repo_governance(self) -> None:
        """Missing root security and ADR navigation are checked without duplicating peer templates."""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        decisions = (ROOT / "docs/architecture/DECISIONS.md").read_text(encoding="utf-8")
        self.assertIn("SECURITY.md", readme)
        self.assertIn("docs/architecture/DECISIONS.md", readme)
        self.assertIn("https://github.com/ordivon-org/ordivon/security/advisories/new", security)
        self.assertIn("private vulnerability reporting", security)
        for target in ("CURRENT_ARCHITECTURE.md", "STRUCTURE_R2.md", "OWNER_DEPENDENCY_BOUNDARY_R1.md"):
            self.assertIn(target, decisions)
            self.assertTrue((ROOT / "docs/architecture" / target).is_file())
        self.assertIn("not a new architectural authority", decisions)



class RootSetupConsumerScopeTests(unittest.TestCase):
    """Native setup resource scope is not permission to omit verification."""

    def test_repository_mechanics_task_routing(self):
        import tomllib
        tasks = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]
        ci = tasks["repo:ci"]["run"]
        assert "tools/repo/test_affected_owners.py" in ci
        assert "mise run repo:integration:test" in ci.splitlines()
        integration = tasks["repo:integration:test"]["run"]
        assert "tools/repo/migration/test-integrate-main.sh" in integration.splitlines()
        assert "tools/repo/check_owner_boundaries.py" in ci

    def test_sql_tools_only_preflight_can_explicitly_opt_out(self) -> None:
        import os
        import yaml

        action = yaml.safe_load(
            (ROOT / ".github/actions/setup-root-verification/action.yml").read_text()
        )
        self.assertEqual(action["inputs"]["sql-verifiers"]["default"], "true")
        steps = action["runs"]["steps"]
        guard = next(s for s in steps if s["name"] == "Validate SQL tool scope")
        self.assertEqual(guard["env"]["SQL_VERIFIERS"], "$" + "{{ inputs.sql-verifiers }}")
        self.assertNotIn("if", guard)
        self.assertNotIn("continue-on-error", guard)
        for value, expected in (("true", 0), ("false", 0), ("", 2),
                                ("False", 2), ("typo", 2), ("true; exit 0", 2)):
            with self.subTest(value=value):
                result = subprocess.run(
                    ["bash", "-c", guard["run"]],
                    env=dict(os.environ, SQL_VERIFIERS=value),
                    capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
        sql_steps = [s for s in steps if s["name"] in (
            "Cache verified SQL distribution bytes", "Install pinned SQL validation CLIs")]
        self.assertEqual(len(sql_steps), 2)
        for step in sql_steps:
            self.assertEqual(step["if"], "inputs.sql-verifiers == 'true'")
            self.assertLess(steps.index(guard), steps.index(step))
        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        for name in ("root-preflight", "repo-mechanics", "owner-verification"):
            caller = next(s for s in jobs[name]["steps"]
                          if s.get("uses") == "./.github/actions/setup-root-verification")
            with self.subTest(job=name):
                self.assertNotIn("if", caller)
                self.assertEqual(caller.get("with", {}).get("sql-verifiers", "true"),
                                 "false" if name == "root-preflight" else "true")
        # The independent repository mechanics job still runs its original
        # real SQL oracle as part of repo:ci; do not turn a setup opt-out into
        # a test opt-out.
        self.assertIn("mise run repo:ci", next(s["run"] for s in jobs["repo-mechanics"]["steps"]
                         if s.get("name") == "Repository mechanics"))
        self.assertIn("python tools/repo/check_sql_dialects.py",
                      (ROOT / "mise.toml").read_text())


class HostedPostgresWorkflowTests(unittest.TestCase):
    def test_selected_runtime_uses_native_fixture_and_required_gate(self):
        source = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertNotIn("      runtime_postgres:", source)
        setup = source.split("Start native Runtime PostgreSQL fixture", 1)[1].split("\n      - name:", 1)[0]
        stop = source.split("Stop native Runtime PostgreSQL fixture", 1)[1].split("\n      - name:", 1)[0]
        cook = "contains(matrix.tasks, '//services/runtime:verify')"
        self.assertIn("if: " + cook, setup)
        self.assertIn("if: always() && " + cook, stop)
        self.assertIn('python3 "$fixture" start runtime', setup)
        self.assertIn('python3 "$fixture" stop runtime', stop)
        self.assertNotIn("sudo", setup)
        self.assertNotIn("continue-on-error", setup + stop)
        self.assertIn("RUNTIME_PG_SOCKET: /var/tmp/ordivon-runtime-ci-pg", source)
        for obligation in ("registry:hosted", "registry:quint-physical", "registry:operator-physical"):
            self.assertIn(obligation, source)
        self.assertIn("name: root-verification", source)


    def test_paper_tcp_fixture_is_scoped_to_finance_harness_and_still_required(self):
        source = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertNotIn("      paper_postgres:", source)
        policy = "contains(matrix.tasks, '//domains/finance:verify') || contains(matrix.tasks, '//services/harness:queue')"
        setup = source.split("Start native Paper PostgreSQL fixture", 1)[1].split("\n      - name:", 1)[0]
        stop = source.split("Stop native Paper PostgreSQL fixture", 1)[1].split("\n  root-verification:", 1)[0]
        self.assertIn("if: " + policy, setup)
        self.assertIn("if: always() && (" + policy + ")", stop)
        self.assertIn("PAPER_PG_PORT: " + "$" + "{{ steps.paper-postgres.outputs.port }}", source)
        self.assertIn("ORDIVON_FINANCE_REQUIRE_PHYSICAL_PG=1", source)
        for step in (setup, stop):
            self.assertIn('cmp -s - "$fixture"', step)
            self.assertNotIn("continue-on-error", step)

    def test_fixed_socket_never_reuses_existing_directory_or_symlink(self):
        from tools.repo import ci_postgres_fixture as fixtures
        with TemporaryDirectory() as folder:
            parent = Path(folder)
            existing = parent / "foreign"
            existing.mkdir(mode=0o700)
            target = parent / "socket"
            target.symlink_to(existing, target_is_directory=True)
            for name in (existing, target):
                with self.assertRaises(FileExistsError):
                    fixtures.claim_fixture(parent / "state", name)
                self.assertFalse((parent / "state").exists())
            self.assertTrue(target.is_symlink())
            self.assertTrue(existing.is_dir())

    def test_marker_write_failure_releases_only_newly_claimed_directories(self):
        from tools.repo import ci_postgres_fixture as fixtures
        with TemporaryDirectory() as folder:
            parent = Path(folder)
            state, socket_dir = parent / "state", parent / "socket"
            with patch.object(fixtures.os, "fsync", side_effect=OSError("intentional failure")):
                with self.assertRaisesRegex(OSError, "intentional failure"):
                    fixtures.claim_fixture(state, socket_dir)
            self.assertFalse(state.exists())
            self.assertFalse(socket_dir.exists())

    def test_wrong_hosted_os_fails_before_probing_native_install(self):
        from tools.repo import ci_postgres_fixture as fixtures
        with (
            patch.object(fixtures.platform, "freedesktop_os_release",
                         return_value={"ID": "ubuntu", "VERSION_ID": "24.04", "VERSION_CODENAME": "noble"}),
            patch.object(fixtures, "native") as invoke,
        ):
            with self.assertRaisesRegex(ValueError, "CI_PG_HOSTED_IMAGE_NOT_QUALIFIED"):
                fixtures.preinstalled_bin()
            invoke.assert_not_called()


class ParallelRootVerificationTests(unittest.TestCase):
    """Protect the real GitHub required check and native task partition."""

    def test_matrix_tasks_and_required_check_identity(self) -> None:
        import yaml

        jobs = yaml.safe_load(
            (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        )["jobs"]
        self.assertEqual(set(jobs),
                         {"root-preflight", "repo-mechanics", "owner-verification", "moon-gateway-owner",
                          "moon-network-owner", "root-verification"})
        preflight, owners, required = (
            jobs["root-preflight"], jobs["owner-verification"],
            jobs["root-verification"],
        )
        self.assertEqual(required["name"], "root-verification")
        self.assertEqual(required["needs"], ["root-preflight", "repo-mechanics", "owner-verification",
                                              "moon-gateway-owner", "moon-network-owner"])
        self.assertEqual(required["if"], "always()")
        self.assertEqual(owners["strategy"]["fail-fast"], False)
        self.assertEqual(owners["strategy"]["max-parallel"], 4)
        self.assertEqual(
            owners["strategy"]["matrix"],
            "$" + "{{ fromJSON(needs.root-preflight.outputs.shards) }}",
        )
        self.assertEqual(
            owners["if"], "needs.root-preflight.outputs.has_owner_tasks == 'true'"
        )
        selected = next(step["run"] for step in preflight["steps"]
                        if step["name"] == "Select affected owners")
        self.assertIn("tools/repo/ci_owner_shards.py", selected)
        runner = next(step for step in owners["steps"]
                      if step["name"] == "Verify affected owners")
        self.assertEqual(runner["env"]["OWNER_TASKS_JSON"],
                         "$" + "{{ toJSON(matrix.tasks) }}")
        self.assertIn('mise run "$task"', runner["run"])
        self.assertIn("git --no-replace-objects show HEAD:mise.toml",
                      runner["run"])
        self.assertNotIn("services", owners)
        paper_start = next(step for step in owners["steps"]
                           if step["name"] == "Start native Paper PostgreSQL fixture")
        paper_stop = next(step for step in owners["steps"]
                          if step["name"] == "Stop native Paper PostgreSQL fixture")
        paper_selected = ("contains(matrix.tasks, '//domains/finance:verify') || "
                          "contains(matrix.tasks, '//services/harness:queue')")
        self.assertEqual(paper_start["if"], paper_selected)
        self.assertEqual(paper_stop["if"], "always() && (" + paper_selected + ")")
        self.assertEqual(paper_start["id"], "paper-postgres")
        self.assertIn('python3 "$fixture" start paper', paper_start["run"])
        self.assertIn('git --no-replace-objects show "HEAD:$fixture" | cmp -s - "$fixture"',
                      paper_start["run"])
        self.assertIn('python3 "$fixture" stop paper', paper_stop["run"])
        self.assertIn('git --no-replace-objects show "HEAD:$fixture" | cmp -s - "$fixture"',
                      paper_stop["run"])
        runtime_start = next(step for step in owners["steps"]
                             if step["name"] == "Start native Runtime PostgreSQL fixture")
        runtime_stop = next(step for step in owners["steps"]
                            if step["name"] == "Stop native Runtime PostgreSQL fixture")
        runtime_selected = "contains(matrix.tasks, '//services/runtime:verify')"
        self.assertEqual(runtime_start["if"], runtime_selected)
        self.assertEqual(runtime_stop["if"], "always() && " + runtime_selected)
        self.assertIn('python3 "$fixture" start runtime', runtime_start["run"])
        self.assertIn('git --no-replace-objects show "HEAD:$fixture" | cmp -s - "$fixture"',
                      runtime_start["run"])
        self.assertIn('python3 "$fixture" stop runtime', runtime_stop["run"])
        self.assertIn('git --no-replace-objects show "HEAD:$fixture" | cmp -s - "$fixture"',
                      runtime_stop["run"])
        self.assertEqual(runner["env"]["RUNTIME_PG_SOCKET"], "/var/tmp/ordivon-runtime-ci-pg")
        self.assertEqual(runner["env"]["PAPER_PG_PORT"],
                         "$" + "{{ steps.paper-postgres.outputs.port }}")
        self.assertIn("ORDIVON_FINANCE_REQUIRE_PHYSICAL_PG=1", runner["run"])
        self.assertNotIn("services", preflight)
        mechanics = jobs["repo-mechanics"]
        self.assertNotIn("needs", mechanics)
        self.assertNotIn("needs", preflight)
        self.assertIn("Repository mechanics",
                      [step["name"] for step in mechanics["steps"]])
        self.assertNotIn("Repository mechanics",
                         [step["name"] for step in preflight["steps"]])

    def test_owner_pg_service_port_is_required_only_by_its_consumers(self) -> None:
        import os
        import shutil
        import yaml

        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        step = next(x for x in jobs["owner-verification"]["steps"]
                    if x["name"] == "Verify affected owners")
        script = step["run"].replace("$" + "{{ needs.root-preflight.outputs.formal }}", "false")
        script = script.replace("$" + "{{ github.run_id }}", "12345")
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            repo = folder / "repo"
            registry = repo / "tools/repo"
            registry.mkdir(parents=True)
            for name in ("affected_owners.py", "owners.toml", "ci_mise_source_witness.py"):
                if (ROOT / "tools/repo" / name).exists():
                    shutil.copy2(ROOT / "tools/repo" / name, registry / name)
            (repo / "mise.toml").write_text(
                'monorepo_root = true\n[monorepo]\nconfig_roots = ["domains/*", "services/*"]\n'
            )
            for path in ("domains/finance", "services/runtime", "services/harness", "domains/game"):
                (repo / path).mkdir(parents=True)
                manifest = '[tasks.verify]\nrun = "true"\n'
                if path == "services/harness":
                    manifest += '[tasks.queue]\nalias = "ci:verify"\nrun = "true"\n'
                (repo / path / "mise.toml").write_text(manifest)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test",
                            "-c", "user.email=test@local.invalid", "commit", "-qm", "fixture"],
                           check=True)
            binary = folder / "bin"
            binary.mkdir()
            native = shutil.which("mise")
            self.assertIsNotNone(native)
            mock = binary / "mise"
            mock.write_text(
                '#!/usr/bin/env bash\n'
                'set -euo pipefail\n'
                'if [[ "$1" == --cd && "$3" == config && "$4" == ls ]]; then '
                'exec "$NATIVE_MISE" "$@"; fi\n'
                'if [[ "$*" == "run //domains/finance:verify" ]]; then\n'
                '  [[ "$ORDIVON_CAPITAL_PG_TEST_DSN" == *" port=45432 "* ]]\n'
                '  [[ "$ORDIVON_CAPITAL_PAPER_PG_TEST_DSN" == *" port=45432 "* ]]\n'
                'elif [[ "$*" == "--cd domains/finance run verify:nonlive:nautilus" ]]; then\n'
                '  [[ "$ORDIVON_CAPITAL_PAPER_PG_TEST_DSN" == *" port=45432 "* ]]\n'
                '  [[ "$ORDIVON_FINANCE_REQUIRE_PHYSICAL_PG" == 1 ]]\n'
                'elif [[ "$*" == "run //services/harness:queue" ]]; then\n'
                '  [[ "$HARNESS_PG_TEST_DSN" == *" port=45432 "* ]]\n'
                'elif [[ "$*" == "run //services/runtime:verify" ]]; then\n'
                '  [[ -z "${ORDIVON_PG_TEST_DSN:-}" ]]\n'
                'elif [[ "$*" == "--cd services/runtime run test:postgres-registry:hosted" || '
                '"$*" == "--cd services/runtime run test:postgres-registry:quint-physical" ]]; then\n'
                '  [[ "$ORDIVON_PG_TEST_DSN" == *" host=$RUNTIME_PG_SOCKET port=5432 "* ]]\n'
                'elif [[ "$*" == "--cd services/runtime run test:postgres-registry:operator-physical" ]]; then\n'
                '  [[ "$ORDIVON_PG_RECLAIM_TEST_DSN" == dbname=ordivon_reclaim_test* ]]\n'
                '  [[ "$ORDIVON_PG_BUILDCACHE_TEST_DSN" == dbname=ordivon_buildcache_test* ]]\n'
                'fi\n'
                'printf "%s\n" "$*" >> "$TRACE"\n'
                'if [[ "$*" == "$FAIL_TASK" ]]; then exit 37; fi\n')
            mock.chmod(0o755)
            trace = folder / "trace"
            env = dict(os.environ, PATH=str(binary)+os.pathsep+os.environ["PATH"],
                       RUNNER_TEMP=str(folder), NATIVE_MISE=native, TRACE=str(trace),
                       MISE_TRUSTED_CONFIG_PATHS=str(repo))
            env.pop("GITHUB_SHA", None)

            import socket
            with socket.socket(socket.AF_UNIX) as fixture_socket:
                fixture_socket.bind(str(folder / ".s.PGSQL.5432"))

            def run(task, port, pg_socket="", *, fail=""):
                trace.write_text("")
                result = subprocess.run(
                    ["/usr/bin/bash", "-c", script], cwd=repo,
                    env=dict(env, OWNER_TASKS_JSON=json.dumps([task]), PAPER_PG_PORT=port,
                             RUNTIME_PG_SOCKET=pg_socket, FAIL_TASK=fail),
                    capture_output=True, text=True, timeout=15)
                return result, trace.read_text().splitlines()

            env.pop("ORDIVON_PG_TEST_DSN", None)
            env.pop("ORDIVON_PG_STAGE_TEST_DSN", None)
            env["GATEWAY_OBSERVATION_FORMAL"] = "false"
            for task in ("//domains/finance:verify", "//services/harness:queue"):
                for invalid in ("", "0", "65536", "bad"):
                    with self.subTest(task=task, port=invalid):
                        result, calls = run(task, invalid)
                        self.assertEqual(result.returncode, 44, result.stderr)
                        self.assertEqual(calls, [])
                result, calls = run(task, "45432")
                self.assertEqual(result.returncode, 0, result.stderr)
                expected = ["run " + task]
                if task == "//domains/finance:verify":
                    expected.append("--cd domains/finance run verify:nonlive:nautilus")
                self.assertEqual(calls, expected)
                for i, failed in enumerate(expected):
                    result, calls = run(task, "45432", fail=failed)
                    self.assertEqual(result.returncode, 37, result.stderr)
                    self.assertEqual(calls, expected[:i + 1])
            for rejected in ("finance:verify", "runtime:verify", "harness:queue", "//services/harness:verify",
                             "gateway:verify", "//platform/network:ci"):
                result, calls = run(rejected, "45432")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, [])
            for invalid_socket in ("", "relative", str(folder / "missing")):
                result, calls = run("//services/runtime:verify", "", invalid_socket)
                self.assertEqual(result.returncode, 44, result.stderr)
                self.assertEqual(calls, [])
            result, calls = run("//services/runtime:verify", "", str(folder))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(calls, [
                "run //services/runtime:verify",
                "--cd services/runtime run test:postgres-registry:hosted",
                "--cd services/runtime run test:postgres-registry:quint-physical",
                "--cd services/runtime run test:postgres-registry:operator-physical",
            ])
            result, calls = run("//domains/game:verify", "")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(calls, ["run //domains/game:verify"])

    def test_native_moon_leaf_receipts_are_required_and_never_fall_back_to_legacy(self) -> None:
        import os
        import yaml

        jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
        shell = next(step["run"] for step in jobs["root-verification"]["steps"]
                     if step["name"] == "Enforce both native Moon Owner obligations")
        skipped = ("false", "false", "skipped", "")
        passed = ("true", "true", "success", "passed")
        for gateway, network, expected in (
            (skipped, skipped, True),
            (passed, skipped, True),
            (skipped, passed, True),
            (passed, passed, True),
            (("true", "false", "skipped", ""), passed, False),
            (("false", "true", "success", "passed"), skipped, False),
            (("true", "true", "success", ""), skipped, False),
            (("true", "true", "failure", "passed"), passed, False),
            (("true", "true", "cancelled", "passed"), skipped, False),
            (("true", "true", "skipped", ""), skipped, False),
            (("false", "false", "success", ""), skipped, False),
            (("false", "false", "skipped", "passed"), skipped, False),
            (("", "", "skipped", ""), skipped, False),
            (skipped, ("true", "true", "success", "completed"), False),
        ):
            with self.subTest(gateway=gateway, network=network):
                env = os.environ.copy()
                for owner, values in (("GATEWAY", gateway), ("NETWORK", network)):
                    for name, value in zip(("REQUIRED", "SELECTED", "RESULT", "EFFECT"), values, strict=True):
                        env[f"{owner}_{name}"] = value
                result = subprocess.run(
                    ["/usr/bin/bash", "-c", shell], env=env, cwd=ROOT,
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(result.returncode == 0, expected, result.stderr)

        self.assertNotIn("strategy", jobs["moon-gateway-owner"])
        self.assertNotIn("strategy", jobs["moon-network-owner"])
        self.assertEqual(jobs["moon-gateway-owner"]["env"]["MOON_TARGET"], "gateway:verify")
        self.assertEqual(jobs["moon-network-owner"]["env"]["MOON_TARGET"], "network:verify")
        formal = [(j["name"], j["if"]) for j in jobs["moon-gateway-owner"]["steps"]
                  if j.get("name") == "Verify admitted Gateway observation formal"]
        self.assertEqual(formal, [("Verify admitted Gateway observation formal",
                                   "env.MOON_TARGET == 'gateway:verify' && "
                                   "needs.root-preflight.outputs.gateway_observation_formal == 'true'")])

    def test_required_check_fails_on_any_failed_or_skipped_required_lane(self) -> None:
        import os
        import yaml

        jobs = yaml.safe_load(
            (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        )["jobs"]
        script = jobs["root-verification"]["steps"][0]["run"]
        from itertools import product

        statuses = ("success", "failure", "cancelled", "skipped", "", "unknown")
        selections = ("true", "false", "", "unknown")
        for before, mechanics, owner, selected in product(
            statuses, statuses, statuses, selections
        ):
            # Specification: only two states admit integration. All missing
            # or unrecognized values are non-admitting, not successful.
            should_pass = (before, mechanics, owner, selected) in {
                ("success", "success", "success", "true"),
                ("success", "success", "skipped", "false"),
            }
            with self.subTest(before=before, mechanics=mechanics, owner=owner, selected=selected):
                completed = subprocess.run(
                    ["/usr/bin/bash", "-c", script],
                    cwd=ROOT, text=True, capture_output=True, timeout=10,
                    check=False,
                    env={**os.environ, "PREFLIGHT_RESULT": before,
                         "OWNER_RESULT": owner, "REPO_MECHANICS_RESULT": mechanics,
                         "HAS_OWNER_TASKS": selected},
                )
                self.assertEqual(completed.returncode == 0, should_pass,
                                 completed.stderr)


if __name__ == "__main__":
    unittest.main()
