"""Consumer-facing checks for the Runtime TLA+ to Rust trace manifest.

Run by the existing Owner unittest discover entrypoint; no second runner
or LEGO test registry is needed.
"""

import copy
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/verify_formal_trace.py"
TRACE = ROOT / "formal/RuntimeDispatchR1.trace-r1.json"
INVARIANTS = ROOT / "planning/invariants-r1.json"


def load_module():
    spec = importlib.util.spec_from_file_location("verify_formal_trace", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def manifests():
    return (
        json.loads(TRACE.read_text(encoding="utf-8")),
        json.loads(INVARIANTS.read_text(encoding="utf-8")),
    )


class FormalTraceContractTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module()

    def test_live_attempt_identity_is_required_tlc_obligation(self):
        trace, invariant_manifest = manifests()
        bindings = {entry["id"] for entry in trace["formalSpecification"]["modelBindings"]}
        self.assertIn("RuntimeDispatch.NoDetachedLiveAttempt", bindings)
        self.assertIn("RuntimeDispatch.HeldOrphanIsFenced", bindings)
        witnesses = {target for item in trace["provingTests"] for target in item["proves"]}
        self.assertIn("RuntimeDispatch.NoDetachedLiveAttempt", witnesses)
        self.assertIn("RuntimeDispatch.HeldOrphanIsFenced", witnesses)
        admitted = next(
            entry for entry in trace["provingTests"] if entry["id"] == "RuntimeDispatch.parallelAdmissionUnique"
        )
        orphan = next(entry for entry in trace["provingTests"] if entry["id"] == "RuntimeDispatch.ambiguityHeld")
        self.assertIn("RuntimeDispatch.NoDetachedLiveAttempt", admitted["proves"])
        self.assertIn("RuntimeDispatch.HeldOrphanIsFenced", orphan["proves"])
        self.assertNotIn("RuntimeDispatch.NoDetachedLiveAttempt", orphan["proves"])
        self.assertEqual(self.module.validate(trace, invariant_manifest), [])
        modified = copy.deepcopy(trace)
        modified["formalSpecification"]["modelBindings"] = [
            item
            for item in modified["formalSpecification"]["modelBindings"]
            if item["id"] != "RuntimeDispatch.NoDetachedLiveAttempt"
        ]
        self.assertTrue(any("binding set drift" in err for err in self.module.validate(modified, invariant_manifest)))

        config = (ROOT / "formal/RuntimeDispatchR1.cfg").read_text(encoding="utf-8")
        checked = {row["symbol"] for row in trace["formalSpecification"]["modelBindings"] if row["kind"] == "invariant"}
        weaker_config = config.replace("    HeldOrphanIsFenced\n", "")
        self.assertNotEqual(config, weaker_config)
        self.assertTrue(
            any(
                "HeldOrphanIsFenced" in error
                for error in self.module.check_tlc_config_obligations(weaker_config, checked)
            )
        )

    def test_formal_trace_gate_passes_current_runtime_binding(self):
        # The full native execution is independently covered by Cargo jobs.
        # This unit test checks the source/schema driver only.
        from unittest.mock import patch

        with patch.object(self.module, "qualify_native_witnesses", return_value={}):
            self.assertEqual(self.module.main(), 0)

    def test_schema_v2_rejects_source_fragment_binding_regression(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["contractSeams"][0]["requiredFragments"] = ["implementation detail"]
        errors = self.module.validate(mutated, invariants)
        self.assertIn("schema v2 must not bind source-code body fragments", errors)

    def test_contract_seam_removal_fails_closed(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["contractSeams"] = mutated["contractSeams"][1:]
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(any("contract seam set drift" in error for error in errors))

    def test_production_realization_seam_is_runtime_dispatch_not_contract_probe(self):
        trace, _ = manifests()
        seam = next(item for item in trace["contractSeams"] if item["id"] == "ExecutionProvider.realize")
        self.assertEqual(seam["owner"], "Runtime")
        self.assertEqual(seam["symbol"], "dispatch_attempt")
        supporting = next(
            item for item in trace["supportingContracts"] if item["id"] == "ExecutionProvider.assumeGuarantee"
        )
        self.assertEqual(supporting["owner"], "ExecutionProviderSpi")
        self.assertEqual(supporting["symbol"], "realize")

    def test_unknown_proving_target_fails_closed(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["provingTests"][0]["proves"].append("Unknown.seam")
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(any("references unknown target" in error for error in errors))

    def test_physical_witness_must_be_explicitly_ignored(self):
        trace, _ = manifests()
        witness = copy.deepcopy(trace["conditionalAcceptanceTests"][0])
        name = "runtime::integration_tests::" + witness["symbol"]
        self.assertEqual(self.module._require_native_test_role(witness, {name}, {name}, require_ignored=True), name)
        witness["path"] = "crates/ordivon-runtime-core/src/runtime/tests.rs"
        witness["symbol"] = "orphaned_terminal_keeps_capacity_reserved"
        always_on = "runtime::tests::orphaned_terminal_keeps_capacity_reserved"
        with self.assertRaisesRegex(ValueError, "invalid ignored/always-on"):
            self.module._require_native_test_role(
                witness,
                {always_on},
                set(),
                require_ignored=True,
            )

    def test_missing_conditional_physical_witness_fails_closed(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated.pop("conditionalAcceptanceTests")
        errors = self.module.validate(mutated, invariants)
        self.assertIn("conditional acceptance test set drift", errors)

    def test_conditional_evidence_cannot_replace_always_on_oracle(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        physical = mutated["conditionalAcceptanceTests"][0]
        mutated["provingTests"][0]["path"] = physical["path"]
        mutated["provingTests"][0]["symbol"] = physical["symbol"]
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(any("conditional opt-in evidence" in e for e in errors), errors)
        native = "runtime::integration_tests::" + physical["symbol"]
        with self.assertRaisesRegex(ValueError, "invalid ignored/always-on"):
            self.module._require_native_test_role(
                mutated["provingTests"][0],
                {native},
                {native},
                require_ignored=False,
            )

    def test_changed_formal_model_digest_fails_closed(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["formalSpecification"]["moduleSha256"] = "0" * 64
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(any("formal source drift" in error for error in errors), errors)

    def test_terminal_evidence_math_kernel_has_one_native_owner_witness(self):
        """Terminal standing requires committed physical evidence."""
        trace, invariants = manifests()
        bindings = {item["id"] for item in trace["formalSpecification"]["modelBindings"]}
        self.assertIn("RuntimeDispatch.TerminalEvidenceIsCommitted", bindings)
        terminal = next(item for item in trace["provingTests"] if item["id"] == "RuntimeDispatch.terminalEvidence")
        self.assertEqual(
            terminal["path"],
            "crates/ordivon-runtime-core/src/runtime/job_attempt_state/lifecycle_tests.rs",
        )
        self.assertEqual(
            terminal["symbol"],
            "terminal_evidence_requires_result_finish_matching_resolution_and_no_current_attempt",
        )
        self.assertIn("RuntimeDispatch.TerminalEvidenceIsCommitted", terminal["proves"])
        self.assertEqual(self.module.validate(trace, invariants), [])

    def test_terminal_evidence_proof_cannot_be_dropped_without_rejection(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["formalSpecification"]["modelBindings"] = [
            row
            for row in mutated["formalSpecification"]["modelBindings"]
            if row["id"] != "RuntimeDispatch.TerminalEvidenceIsCommitted"
        ]
        self.assertTrue(
            any("formal model binding set drift" in error for error in self.module.validate(mutated, invariants))
        )
        mutated = copy.deepcopy(trace)
        mutated["provingTests"] = [
            row for row in mutated["provingTests"] if row["id"] != "RuntimeDispatch.terminalEvidence"
        ]
        self.assertTrue(any("proving test set drift" in error for error in self.module.validate(mutated, invariants)))

    def test_formal_binding_cannot_relabel_an_existing_tla_operator(self):
        """A present symbol is not proof that it denotes the declared contract."""
        trace, invariants = manifests()
        aliases = (
            ("RuntimeDispatch.Dispatch", "Admit"),
            ("RuntimeDispatch.AtMostOnceDispatchPerAttempt", "NoUnusedAttemptWasDispatched"),
            ("RuntimeDispatch.AmbiguityRequiresReconciliation", "TerminalAttemptWasDispatched"),
        )
        for binding_id, other_existing_operator in aliases:
            with self.subTest(binding=binding_id, alias=other_existing_operator):
                mutated = copy.deepcopy(trace)
                target = next(
                    item for item in mutated["formalSpecification"]["modelBindings"] if item["id"] == binding_id
                )
                target["symbol"] = other_existing_operator
                errors = self.module.validate(mutated, invariants)
                self.assertTrue(
                    any("formal model binding identity drift" in error for error in errors),
                    errors,
                )

    def test_formal_binding_cannot_retype_a_transition_as_an_invariant(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["formalSpecification"]["modelBindings"][0]["kind"] = "invariant"
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(
            any("formal model binding type drift" in error for error in errors),
            errors,
        )

    def test_no_competing_live_attempts_preserves_always_on_vs_conditional_evidence(self):
        trace, invariants = manifests()
        names = {row["id"] for row in trace["formalSpecification"]["modelBindings"]}
        self.assertIn("RuntimeDispatch.NoCompetingLiveAttempts", names)
        conditional = {row["id"]: row for row in trace["conditionalAcceptanceTests"]}
        self.assertEqual(conditional["RuntimeDispatch.concurrentObservers"]["evidenceMode"], "physical-opt-in")
        self.assertEqual(conditional["RuntimeDispatch.ambiguityNoRedrive"]["evidenceMode"], "physical-opt-in")
        witness = next(row for row in trace["provingTests"] if row["id"] == "RuntimeDispatch.parallelAdmissionUnique")
        self.assertEqual(witness["symbol"], "simultaneous_same_key_creates_one_job_and_one_attempt")
        self.assertIn("RuntimeDispatch.NoCompetingLiveAttempts", witness["proves"])
        self.assertEqual(self.module.validate(trace, invariants), [])

    def test_no_competing_live_attempts_model_binding_cannot_vanish(self):
        trace, invariants = manifests()
        trace["formalSpecification"]["modelBindings"] = [
            row
            for row in trace["formalSpecification"]["modelBindings"]
            if row["id"] != "RuntimeDispatch.NoCompetingLiveAttempts"
        ]
        errors = self.module.validate(trace, invariants)
        self.assertTrue(any("formal model binding set drift" in error for error in errors))

    def test_removed_formal_model_binding_fails_closed(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["formalSpecification"]["modelBindings"].pop()
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(any("formal model binding set drift" in error for error in errors), errors)

    def test_result_provenance_invariants_are_never_dropped_from_tlc_config(self):
        """An RW9 TLC PASS must check matching-result provenance, not only source hashes."""
        trace, _ = manifests()
        config = (ROOT / "formal/RuntimeDispatchR1.cfg").read_text(encoding="utf-8")
        claimed = {row["symbol"] for row in trace["formalSpecification"]["modelBindings"] if row["kind"] == "invariant"}
        for name in (
            "MatchingResultRequiredForTerminal",
            "NoForeignResultIsTerminal",
            "LocalCancellationNeverDispatched",
        ):
            with self.subTest(invariant=name):
                self.assertIn(f"    {name}\n", config)
                downgraded = config.replace(f"    {name}\n", "")
                errors = self.module.check_tlc_config_obligations(downgraded, claimed)
                self.assertTrue(
                    any(name in error for error in errors),
                    f"RW9 missing result-provenance TLC invariant was accepted: {name}, {errors}",
                )

    def test_new_model_invariant_cannot_be_claimed_without_a_tlc_check(self):
        # An independently added invariant must be checked, not merely
        # named in a proof manifest. No extra schema or proof engine is needed.
        config = (ROOT / "formal/RuntimeDispatchR1.cfg").read_text(encoding="utf-8")
        missing = self.module.check_tlc_config_obligations(config, {"NewlyClaimedFormalInvariant"})
        self.assertTrue(
            any("NewlyClaimedFormalInvariant" in error for error in missing),
            missing,
        )

    def test_foreign_result_recovery_is_a_checked_tlc_obligation(self):
        config = (ROOT / "formal/RuntimeDispatchR1.cfg").read_text(encoding="utf-8")
        self.assertIn("ForeignResultDoesNotDisableMatchingRecovery", config)
        weakened = config.replace("    ForeignResultDoesNotDisableMatchingRecovery\n", "")
        self.assertNotEqual(weakened, config)
        errors = self.module.check_tlc_config_obligations(weakened)
        self.assertTrue(any("ForeignResultDoesNotDisableMatchingRecovery" in e for e in errors))
        native = (ROOT / "scripts/tla-formal").read_text(encoding="utf-8")
        self.assertIn("check_foreign_result_recovery_counterexample", native)
        self.assertIn("ForeignResultIsUnreachable is violated.", native)
        self.assertIn("ForeignResultDoesNotDisableMatchingRecovery is violated.", native)

    def test_runtime_model_check_explores_two_explicit_retries(self):
        """An exact hashed two-Attempt source alone cannot qualify consecutive retries."""
        trace, invariants = manifests()
        config = (ROOT / "formal/RuntimeDispatchR1.cfg").read_text(encoding="utf-8")
        self.assertIn("Attempts = {A1, A2, A3}", config)
        downgraded = config.replace("Attempts = {A1, A2, A3}", "Attempts = {A1, A2}")
        self.assertNotEqual(downgraded, config)
        self.assertTrue(
            any(
                "at least three distinct Attempts" in error
                for error in self.module.check_tlc_config_obligations(downgraded)
            )
        )
        self.assertEqual(self.module.validate(trace, invariants), [])

    def test_tlc_checker_obligations_survive_source_digest_refresh(self):
        # Hash/currentness alone is not evidence that the model checker
        # actually checked the safety/liveness claim on the same source cut.
        trace, invariants = manifests()
        actual = (ROOT / "formal/RuntimeDispatchR1.cfg").read_text(encoding="utf-8")
        mutations = {
            "lost_safety": actual.replace("    AtMostOnceDispatchPerAttempt\n", ""),
            "lost_progress": actual.replace("    ProgressToFirstDecision\n", ""),
            "lost_fairness": actual.replace("SPECIFICATION FairSpec", "SPECIFICATION Spec"),
            "lost_retry_capacity": actual.replace("Attempts = {A1, A2, A3}", "Attempts = {A1}"),
            "lost_second_retry_capacity": actual.replace("Attempts = {A1, A2, A3}", "Attempts = {A1, A2}"),
            "vacuous_type_constraint": actual.replace(
                "CHECK_DEADLOCK FALSE", "CONSTRAINT TypeOK\nCHECK_DEADLOCK FALSE"
            ),
        }
        for variant, content in mutations.items():
            self.assertNotEqual(actual, content, variant)
            with self.subTest(variant=variant):
                with tempfile.TemporaryDirectory(dir=ROOT / "formal", prefix="model-cut-") as temp:
                    alternative = Path(temp) / "RuntimeDispatchR1.cfg"
                    alternative.write_text(content, encoding="utf-8")
                    fresh = copy.deepcopy(trace)
                    fresh["formalSpecification"]["configPath"] = str(alternative.relative_to(ROOT))
                    fresh["formalSpecification"]["configSha256"] = hashlib.sha256(alternative.read_bytes()).hexdigest()
                    errors = self.module.validate(fresh, invariants)
                    self.assertTrue(
                        any("TLC config" in error for error in errors),
                        f"source-bound {variant} was accepted without proof: {errors}",
                    )

    def test_erasing_all_runtime_invariant_bindings_is_rejected(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["runtimeInvariantBindings"] = []
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(any("Runtime invariant binding set drift" in error for error in errors), errors)

    def test_erasing_one_runtime_invariant_binding_is_rejected(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["runtimeInvariantBindings"].pop()
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(any("Runtime invariant binding set drift" in error for error in errors), errors)

    def test_formal_runtime_proof_cannot_import_foreign_owner_rust_test(self):
        # A syntactically valid #[test] outside Runtime is not Runtime evidence.
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as foreign:
            test = Path(foreign) / "external_proof.rs"
            test.write_text("#[test]\nfn foreign_proof() {}\n", encoding="utf-8")
            relative = "../" + str(test.relative_to(ROOT.parent))
            trace, invariants = manifests()
            original = trace["runtimeInvariantBindings"][0]["requiredProofRefs"][0]
            replacement = f"{relative}::foreign_proof"
            trace["runtimeInvariantBindings"][0]["requiredProofRefs"] = [replacement]
            entry = next(row for row in invariants["invariants"] if row["id"] == "I05")
            entry["proof"] = [replacement if ref == original else ref for ref in entry["proof"]]
            errors = self.module.validate(trace, invariants)
            self.assertTrue(any("escapes Runtime source" in error for error in errors), errors)

    def test_formal_runtime_seam_cannot_import_foreign_owner_impl(self):
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as foreign:
            source = Path(foreign) / "foreign_impl.rs"
            source.write_text("impl Foreign { fn fake_owner_method() {} }\n", encoding="utf-8")
            relative = "../" + str(source.relative_to(ROOT.parent))
            trace, invariants = manifests()
            seam = trace["contractSeams"][0]
            seam.update(path=relative, ownerKind="impl", owner="Foreign", symbol="fake_owner_method")
            errors = self.module.validate(trace, invariants)
            self.assertTrue(any("escapes Runtime source" in error for error in errors), errors)

    def test_formal_tla_module_and_config_must_be_runtime_owned(self):
        # Byte-for-byte identical TLA material in another Owner does not
        # establish the scoped Runtime model source identity.
        trace, invariants = manifests()
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as foreign:
            for filename, field in (
                ("RuntimeDispatchR1.tla", "modulePath"),
                ("RuntimeDispatchR1.cfg", "configPath"),
            ):
                external = Path(foreign) / filename
                external.write_bytes((ROOT / "formal" / filename).read_bytes())
                trace["formalSpecification"][field] = "../" + str(external.relative_to(ROOT.parent))
            errors = self.module.validate(trace, invariants)
            self.assertTrue(
                sum("formal source escapes Runtime source" in error for error in errors) == 2,
                errors,
            )

    def test_runtime_formal_manifest_inputs_must_not_be_source_aliases(self):
        """A formal proof manifest or invariant file cannot redirect within Owner."""
        for attribute in ("TRACE", "INVARIANTS"):
            with self.subTest(source=attribute):
                with tempfile.TemporaryDirectory(dir=ROOT / "formal") as folder:
                    link = Path(folder) / "redirected-input.json"
                    link.symlink_to(getattr(self.module, attribute))
                    original = getattr(self.module, attribute)
                    setattr(self.module, attribute, link)
                    try:
                        self.assertEqual(self.module.main(), 1)
                    finally:
                        setattr(self.module, attribute, original)

    def test_runtime_formal_same_owner_symlink_sources_are_not_proof(self):
        """Even same-owner symlinks are aliases, not exact source-cut witnesses."""
        trace, invariants = manifests()
        with tempfile.TemporaryDirectory(dir=ROOT / "formal") as folder:
            temp = Path(folder)
            model = temp / "model.tla"
            config = temp / "model.cfg"
            model.symlink_to(ROOT / "formal/RuntimeDispatchR1.tla")
            config.symlink_to(ROOT / "formal/RuntimeDispatchR1.cfg")
            mutated = copy.deepcopy(trace)
            mutated["formalSpecification"]["modulePath"] = str(model.relative_to(ROOT))
            mutated["formalSpecification"]["configPath"] = str(config.relative_to(ROOT))
            errors = self.module.validate(mutated, invariants)
            self.assertGreaterEqual(
                sum("is not an exact Runtime source" in e for e in errors),
                2,
                errors,
            )

    def test_runtime_proving_test_same_owner_symlink_is_not_its_own_witness(self):
        trace, _ = manifests()
        witness = trace["provingTests"][0]
        real = ROOT / witness["path"]
        with tempfile.TemporaryDirectory(dir=ROOT / "formal") as folder:
            alias = Path(folder) / "alias_proof.rs"
            alias.symlink_to(real)
            errors = self.module.require_test_source(alias, witness["symbol"])
            self.assertTrue(
                any("is not an exact Runtime source" in error for error in errors),
                errors,
            )

    def test_runtime_seam_same_owner_symlink_is_not_its_own_witness(self):
        trace, _ = manifests()
        seam = trace["contractSeams"][0]
        real = ROOT / seam["path"]
        with tempfile.TemporaryDirectory(dir=ROOT / "formal") as folder:
            alias = Path(folder) / "alias_contract.rs"
            alias.symlink_to(real)
            errors = self.module.require_contract_source(alias, seam["ownerKind"], seam["owner"], seam["symbol"])
            self.assertTrue(
                any("is not an exact Runtime source" in error for error in errors),
                errors,
            )

    def test_formal_runtime_test_symlink_cannot_leave_owner(self):
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as foreign:
            target = Path(foreign) / "foreign_proof.rs"
            target.write_text("#[test]\nfn foreign_proof() {}\n", encoding="utf-8")
            with tempfile.TemporaryDirectory(dir=ROOT) as local:
                link = Path(local) / "outside.rs"
                link.symlink_to(target)
                errors = self.module.require_test_source(link, "foreign_proof")
                self.assertTrue(any("escapes Runtime source" in error for error in errors), errors)

    def test_empty_proof_references_cannot_vacuously_pass(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["runtimeInvariantBindings"][0]["requiredProofRefs"] = []
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(any("has no required proof references" in error for error in errors), errors)

    def test_ignored_physical_proof_ref_cannot_claim_always_on_invariant(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        mutated["runtimeInvariantBindings"][0]["requiredProofRefs"] = [
            "crates/ordivon-runtime-core/src/runtime/integration_tests.rs::runtime_two_observers_do_not_race_dispatch_of_one_accepted_attempt"
        ]
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(
            any("uses conditional opt-in proof" in error for error in errors),
            errors,
        )

    def test_native_cargo_witness_rejects_hidden_git_index_and_toolchain_changes(self):
        """Source impact and Cargo witness admission share Git source guards."""
        import subprocess

        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            runtime = repo / "services/runtime"
            runtime.mkdir(parents=True)
            source = runtime / "crates/core.rs"
            source.parent.mkdir()
            source.write_text("pub fn sample() {}\n", encoding="utf-8")
            toolchain = repo / "mise.toml"
            toolchain.write_text('[tools]\nrust = "1.99.1"\n', encoding="utf-8")

            def git(*args):
                return (
                    subprocess.run(
                        ["git", "-C", str(repo), *args],
                        check=True,
                        capture_output=True,
                    )
                    .stdout.decode()
                    .strip()
                )

            git("init", "-q")
            git("add", ".")
            git("-c", "user.name=FormalTest", "-c", "user.email=test@example.invalid", "commit", "-qm", "source")
            expected = git("rev-parse", "HEAD")
            prior = self.module.ROOT
            self.module.ROOT = runtime
            try:
                self.assertEqual(self.module._qualified_native_source_head(), expected)
                for enable, disable in (
                    ("--skip-worktree", "--no-skip-worktree"),
                    ("--assume-unchanged", "--no-assume-unchanged"),
                ):
                    with self.subTest(flag=enable):
                        git("update-index", enable, "--", "services/runtime/crates/core.rs")
                        source.write_text("pub fn hidden_edit() {}\n", encoding="utf-8")
                        self.assertEqual(
                            git("status", "--porcelain", "--", "services/runtime"),
                            "",
                        )
                        # Pre-execution admission fails even before Cargo is run.
                        with self.assertRaisesRegex(ValueError, "unsafe Git index flags"):
                            self.module.qualify_native_witnesses({})
                        source.write_text("pub fn sample() {}\n", encoding="utf-8")
                        git("update-index", disable, "--", "services/runtime/crates/core.rs")

                toolchain.write_text('[tools]\nrust = "9.9.9"\n', encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "worktree is dirty"):
                    self.module.qualify_native_witnesses({})
                toolchain.write_text('[tools]\nrust = "1.99.1"\n', encoding="utf-8")
                self.assertEqual(self.module._qualified_native_source_head(), expected)
            finally:
                self.module.ROOT = prior

    def test_native_cargo_witness_missing_git_cut_reports_unknown_before_cargo(self):
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary) / "services/runtime"
            runtime.mkdir(parents=True)
            previous = self.module.ROOT
            self.module.ROOT = runtime
            try:
                with self.assertRaisesRegex(ValueError, "Git SourceCut is unavailable"):
                    self.module.qualify_native_witnesses({})
            finally:
                self.module.ROOT = previous

    def test_single_cargo_native_source_preflight_precedes_compiler(self):
        from unittest.mock import patch

        with (
            patch.object(
                self.module,
                "_qualified_native_source_head",
                side_effect=ValueError("source invalid"),
            ),
            patch("subprocess.run") as forbidden_cargo,
        ):
            with self.assertRaisesRegex(ValueError, "source invalid"):
                self.module.qualify_native_witnesses({})
            forbidden_cargo.assert_not_called()

    def test_single_cargo_artifact_rejects_postrun_head_drift(self):
        """The compiled-once path must still reject source movement after tests."""
        import os
        import subprocess
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            runtime = Path(temp) / "services/runtime"
            library = runtime / "crates/ordivon-runtime-core/src/lib.rs"
            library.parent.mkdir(parents=True)
            library.write_text("", encoding="utf-8")
            binary = runtime / "target/debug/deps/native-proof-test"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"compiled native fixture")
            artifact = {
                "reason": "compiler-artifact",
                "target": {
                    "name": "ordivon_runtime_core",
                    "kind": ["lib"],
                    "src_path": str(library),
                },
                "profile": {"test": True},
                "features": ["transactional-runtime"],
                "executable": str(binary),
            }
            observed = []
            trace, _ = manifests()
            proof = trace["provingTests"][0]
            name = "runtime::tests::" + proof["symbol"]

            def fake_run(cmd, **_kwargs):
                observed.append(tuple(str(x) for x in cmd))
                if cmd[0] == "cargo" and "--no-run" in cmd:
                    output = json.dumps(artifact) + "\n"
                elif "--list" in cmd:
                    output = ("opt_in: test\n1 test, 0 benchmarks" if "--ignored" in cmd else
                              f"{name}: test\nopt_in: test\n2 tests, 0 benchmarks")
                elif "--exact" in cmd:
                    output = f"test {name} ... ok\ntest result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 1 filtered out; finished in 0.00s"
                elif cmd[:3] == ["git", "rev-parse", "HEAD"]:
                    output = "a" * 40 + "\n"
                else:
                    output = ""
                return subprocess.CompletedProcess(cmd, 0, stdout=output, stderr="")

            selected = {
                "contractSeams": [],
                "supportingContracts": [],
                "provingTests": [proof],
                "conditionalAcceptanceTests": [],
            }
            original_root = self.module.ROOT
            self.module.ROOT = runtime
            try:
                with (
                    patch.object(
                        self.module,
                        "_qualified_native_source_head",
                        side_effect=["a" * 40, "b" * 40],
                    ),
                    patch.object(self.module, "_git_source_changes", return_value=set()),
                    # This test isolates the after-execution HEAD fence; the
                    # independent depfile contract has its own real fixtures.
                    patch.object(self.module, "_native_libtest_depfile_receipt", return_value={}),
                    patch("subprocess.run", side_effect=fake_run),
                    patch.dict(os.environ, {"CARGO_TARGET_DIR": str(runtime / "target")}),
                ):
                    with self.assertRaisesRegex(ValueError, "HEAD changed"):
                        self.module.qualify_native_witnesses(selected)
                assert any(command[0] == "cargo" and "--no-run" in command for command in observed)
                assert any(command[0] == str(binary) for command in observed)
            finally:
                self.module.ROOT = original_root

    def test_native_witness_identity_is_module_and_source_scoped(self):
        trace, _ = manifests()
        witness = trace["provingTests"][0]
        native = "runtime::tests::" + witness["symbol"]
        self.assertEqual(self.module._native_witness_name(witness, {native}), native)
        with self.assertRaisesRegex(ValueError, "not uniquely registered"):
            self.module._native_witness_name(witness, {"unrelated::tests::" + witness["symbol"]})

    def test_same_total_cannot_substitute_another_registered_native_case(self):
        summary = "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 1 filtered out; finished in 0.00s"
        good = "test a::witness ... ok\n" + summary
        expected = frozenset({"a::witness"})
        self.assertEqual(self.module.exact_test_count(good, expected), 1)
        for invalid in (
            good.replace("a::", "b::"), summary, good + "\ntest b::witness ... ok",
            good + "\n" + summary, good.replace("1 passed", "0 passed"), good.replace("0 ignored", "1 ignored"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.module.exact_test_count(invalid, expected)

    def test_native_method_contract_manifest_drift_is_rejected(self):
        trace, invariants = manifests()
        changed = copy.deepcopy(trace)
        changed["contractSeams"][0]["symbol"] = "mark_dispatch_from_text_only"
        errors = self.module.validate(changed, invariants)
        self.assertTrue(
            any("native Rust contract seam identity drift" in error for error in errors),
            errors,
        )

    def test_all_four_contracts_bind_only_three_compiler_owned_tests(self):
        trace, _ = manifests()
        seams = [*trace["contractSeams"], *trace["supportingContracts"]]
        self.assertEqual(len(seams), 4)
        names = [self.module.native_contract_expected(seam) for seam in seams]
        self.assertEqual(len(set(names)), 3)
        self.assertTrue(all(name.startswith("runtime::") and "native_formal_" in name for name in names))

    def test_runtime_required_proof_cannot_point_to_undeclared_native_test(self):
        trace, invariants = manifests()
        mutated = copy.deepcopy(trace)
        invariant_id = mutated["runtimeInvariantBindings"][0]["id"]
        foreign = "crates/ordivon-runtime-core/src/runtime/tests.rs::not_a_declared_compiler_test_witness"
        mutated["runtimeInvariantBindings"][0]["requiredProofRefs"] = [foreign]
        for row in invariants["invariants"]:
            if row["id"] == invariant_id:
                row["proof"].append(foreign)
        errors = self.module.validate(mutated, invariants)
        self.assertTrue(any("lacks declared native proving test" in e for e in errors), errors)

    def test_runtime_source_readset_evidence_is_typed_incomplete_and_source_bound(self):
        trace, invariants = manifests()
        source_cut = "a" * 40
        evidence = self.module.project_proving_test_source_readsets(
            trace,
            invariants,
            source_cut=source_cut,
        )
        self.assertEqual(evidence["kind"], "ordivon.source-readset-evidence")
        self.assertEqual(evidence["sourceCut"], source_cut)
        self.assertEqual(evidence["scopePrefix"], "services/runtime/")
        self.assertFalse(evidence["proofReuseAdmissible"])
        self.assertEqual(
            evidence["dependencyQualification"],
            "RUNTIME_MANIFEST_DECLARED_NOT_CLOSED",
        )
        self.assertEqual(len(evidence["items"]), len(trace["provingTests"]))
        for item in evidence["items"]:
            self.assertTrue(item["id"].startswith("proof:runtime:"))
            self.assertFalse(item["dependenciesComplete"])
            self.assertEqual(item["sourcePaths"], sorted(set(item["sourcePaths"])))
            self.assertTrue(
                all(path.startswith("services/runtime/") for path in item["sourcePaths"])
            )
        with self.assertRaisesRegex(ValueError, "exact Git object ID"):
            self.module.project_proving_test_source_readsets(
                trace, invariants, source_cut="HEAD"
            )

    def test_operator_wake_v2_never_becomes_a_compiler_witness(self):
        trace, invariants = manifests()
        migration = "services/runtime/sql/pg_wake_v2.sql"
        original_wake = "services/runtime/sql/pg_wake_v1.sql"
        with self.assertRaisesRegex(ValueError, "operator-managed migration"):
            self.module.project_proving_test_source_readsets(
                trace, invariants, compiler_inputs={migration}, profile="pg"
            )
        result = self.module.project_proving_test_source_impact(
            trace, invariants, {migration}, compiler_inputs={original_wake}, profile="pg"
        )
        self.assertEqual(result["unindexedRuntimeChanges"], [migration])
        self.assertTrue(all(x["standing"] == "UNKNOWN" for x in result["standingByWitness"]))
        self.assertFalse(result["proofReuseAdmissible"])
        self.assertTrue(any(migration in line and "independent native" in line
                            and "SQL_MIGRATION_NOT_IN_COMPILER_INPUTS" in line
                            and "repo:sql:verify" in line and "test_native_wake_transport" in line
                            for line in result["nonClaims"]))
        self.assertTrue(all(original_wake in x["sourcePaths"]
                            for x in result["sourceReadsetEvidence"]["items"]))

    def test_runtime_formal_source_impact_is_selective_for_exact_test_file(self):
        trace, invariants = manifests()
        changed = {"services/runtime/crates/ordivon-runtime-core/src/runtime/execution_provider.rs"}
        result = self.module.project_proving_test_source_impact(trace, invariants, changed)
        statuses = {row["id"]: row["standing"] for row in result["standingByWitness"]}
        self.assertEqual(statuses["ExecutionProvider.guaranteeNegativeControl"], "RECHECK_REQUIRED")
        self.assertEqual(statuses["RuntimeDispatch.ambiguityHeld"], "UNKNOWN")
        self.assertEqual(result["unindexedRuntimeChanges"], [])
        self.assertIn("not proof PASS", result["nonClaims"][0])

    def test_runtime_formal_indexed_shared_registry_callee_does_not_false_reuse(self):
        trace, invariants = manifests()
        # Actual Rust: runtime/tests.rs::orphaned_terminal_keeps_capacity_reserved
        # calls Registry::commit_terminal, implemented in registry/lifecycle.rs.
        # This path is indexed by registryDispatchCAS but not ambiguityHeld.
        changed = {"services/runtime/crates/ordivon-runtime-core/src/runtime/registry/lifecycle.rs"}
        result = self.module.project_proving_test_source_impact(trace, invariants, changed)
        statuses = {row["id"]: row["standing"] for row in result["standingByWitness"]}
        self.assertEqual(result["unindexedRuntimeChanges"], [])
        self.assertEqual(statuses["RuntimeDispatch.registryDispatchCAS"], "RECHECK_REQUIRED")
        self.assertEqual(statuses["RuntimeDispatch.ambiguityHeld"], "UNKNOWN")
        self.assertTrue(
            any("shared Rust callees" in note for note in result["nonClaims"]),
            result["nonClaims"],
        )

    def test_runtime_tlc_checker_source_changes_recheck_all_scoped_witnesses(self):
        """A model proof consumes the actual checker path, not only TLA bytes."""
        trace, invariants = manifests()
        for path in (
            "services/runtime/formal/toolchain.lock.json",
            "services/runtime/scripts/tla-formal",
            "services/runtime/scripts/tests/test_tla_formal_external_jar.py",
        ):
            with self.subTest(path=path):
                result = self.module.project_proving_test_source_impact(trace, invariants, {path})
                self.assertEqual(result["unindexedRuntimeChanges"], [])
                self.assertEqual(
                    {row["standing"] for row in result["standingByWitness"]},
                    {"RECHECK_REQUIRED"},
                )
                self.assertTrue(all(row["matchedChangedPaths"] == [path] for row in result["standingByWitness"]))

    def test_compiler_evidence_mixed_language_positive_read_edges(self):
        """Real rustc emits SQL as well as Rust; all five share one libtest binary."""
        trace, invariants = manifests()
        sql = "services/runtime/crates/ordivon-runtime-core/migrations/runtime/0001_runtime.sql"
        without = self.module.project_proving_test_source_impact(trace, invariants, {sql})
        self.assertEqual(without["unindexedRuntimeChanges"], [sql])
        self.assertEqual(
            {item["standing"] for item in without["standingByWitness"]},
            {"UNKNOWN"},
        )
        with_compiler = self.module.project_proving_test_source_impact(trace, invariants, {sql}, compiler_inputs={sql})
        self.assertEqual(with_compiler["unindexedRuntimeChanges"], [])
        self.assertEqual(
            {item["standing"] for item in with_compiler["standingByWitness"]},
            {"RECHECK_REQUIRED"},
        )
        self.assertTrue(all(item["matchedChangedPaths"] == [sql] for item in with_compiler["standingByWitness"]))
        self.assertIn("not proof PASS", with_compiler["nonClaims"][0])

    def test_compiler_inputs_do_not_authorize_unknown_negative_dependencies(self):
        trace, invariants = manifests()
        known = "services/runtime/crates/core/src/lib.rs"
        unknown = "services/runtime/crates/core/src/undeclared_dynamic_new.rs"
        result = self.module.project_proving_test_source_impact(trace, invariants, {unknown}, compiler_inputs={known})
        self.assertEqual(result["unindexedRuntimeChanges"], [unknown])
        self.assertEqual(
            {x["standing"] for x in result["standingByWitness"]},
            {"UNKNOWN"},
        )
        for invalid in (
            {"/absolute"},
            {"services/runtime/../escape"},
            {"README.md"},
            {"services/runtime/"},
            {"services/runtime/a//b"},
            {"services/runtime/a/./b"},
            {"services/runtime/a\\b"},
            {"services/runtime/a/"},
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "compiler inputs"):
                    self.module.project_proving_test_source_readsets(
                        trace, invariants, compiler_inputs=invalid, source_cut="a" * 40
                    )
                with self.assertRaisesRegex(ValueError, "compiler inputs"):
                    self.module.project_proving_test_source_impact(trace, invariants, {known}, compiler_inputs=invalid)

    def test_compiler_libtest_depfile_git_identity_and_escape_controls(self):
        """A small actual Git SourceCut proves both positive and fail-closed paths."""
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "services/runtime"
            rust = root / "crates/ordivon-runtime-core/src/lib.rs"
            sql = root / "crates/ordivon-runtime-core/migrations/schema.sql"
            rust.parent.mkdir(parents=True)
            (rust.parent / "runtime").mkdir()
            sql.parent.mkdir(parents=True)
            rust.write_text("fn original() {}\n", encoding="utf-8")
            sql.write_text("CREATE TABLE original(id INTEGER);\n", encoding="utf-8")
            wake = root / "sql/pg_wake_v1.sql"
            wake.parent.mkdir()
            wake.write_bytes(b"SELECT 1;")
            (wake.parent / "pg_wake_pilot_v1.sql").write_bytes(wake.read_bytes())
            (wake.parent / "pg_wake_v2.sql").write_bytes(wake.read_bytes())
            (rust.parent / "pg_admission/live_pg_tests").mkdir(parents=True)
            units = root / "packaging/systemd"
            units.mkdir(parents=True)
            names = (
                "ordivon-runtime-pg-release-dispatch.timer",
                "ordivon-runtime-pg-release-dispatch.service",
            )
            for name in (*names, "unrelated.service"):
                (units / name).write_text("[Unit]\nDescription=Fixture\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(base), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(base), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(base),
                    "-c",
                    "user.name=ProofTest",
                    "-c",
                    "user.email=proof@example.invalid",
                    "commit",
                    "-qm",
                    "source cut",
                ],
                check=True,
            )
            sha = subprocess.check_output(
                ["git", "-C", str(base), "rev-parse", "HEAD"],
                text=True,
            ).strip()
            bin_path = root / "target/debug/deps/ordivon_runtime_core-fixture"
            bin_path.parent.mkdir(parents=True)
            bin_path.write_bytes(b"real-executable-fixture")
            native_inputs = [
                "crates/ordivon-runtime-core/src/lib.rs",
                "crates/ordivon-runtime-core/src/runtime/../../migrations/schema.sql",
            ]
            joined = " ".join(native_inputs)
            depfile = Path(str(bin_path) + ".d")
            depfile.write_text(
                f"{depfile}: {joined}\n\n{bin_path}: {joined}\n\n" + "\n".join(f"{p}:" for p in native_inputs) + "\n",
                encoding="utf-8",
            )
            original = self.module.ROOT
            self.module.ROOT = root
            try:
                receipt = self.module._native_libtest_depfile_receipt(bin_path, sha)
                self.assertEqual(len(receipt["sourcePaths"]), 2)
                self.assertTrue(any(path.endswith(".sql") for path in receipt["sourcePaths"]))
                self.assertFalse(receipt["proofReuseAdmissible"])
                unextended = depfile.read_text(encoding="utf-8")
                # The actual Rust include_bytes paths resolve outside crates/,
                # but remain exactly bound to the two packaged dispatcher units.
                def unit_inputs(unit_names):
                    paths = [*native_inputs, *(
                        "crates/ordivon-runtime-core/src/runtime/../../../../packaging/systemd/" + name
                        for name in unit_names
                    )]
                    joined_paths = " ".join(paths)
                    return (
                        f"{depfile}: {joined_paths}\n\n{bin_path}: {joined_paths}\n\n"
                        + "\n".join(f"{path}:" for path in paths) + "\n"
                    )
                depfile.write_text(unit_inputs(names), encoding="utf-8")
                packaged = self.module._native_libtest_depfile_receipt(bin_path, sha)
                self.assertEqual(len(packaged["sourcePaths"]), 4)
                self.assertNotEqual(packaged["sourceGitBlobsDigest"], receipt["sourceGitBlobsDigest"])
                self.assertTrue(all("services/runtime/packaging/systemd/" + name in packaged["sourcePaths"] for name in names))
                unit = units / names[0]
                original_unit = unit.read_bytes()
                unit.write_bytes(b"drifted")
                with self.assertRaisesRegex(ValueError, "physical/Git blob mismatch"):
                    self.module._native_libtest_depfile_receipt(bin_path, sha)
                unit.write_bytes(original_unit)
                depfile.write_text(unit_inputs(("unrelated.service",)), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "outside Runtime source"):
                    self.module._native_libtest_depfile_receipt(bin_path, sha)
                depfile.write_text(unextended, encoding="utf-8")

                env_row = "# env-dep:CARGO_MANIFEST_DIR=" + str(root / "crates/ordivon-runtime-core") + "\n"
                depfile.write_text(unextended + env_row, encoding="utf-8")
                with_env = self.module._native_libtest_depfile_receipt(bin_path, sha)
                self.assertEqual(with_env["sourcePaths"], receipt["sourcePaths"])
                self.assertNotEqual(with_env["compilerEnvironmentDigest"], receipt["compilerEnvironmentDigest"])
                # Actual PG rustc dep-info includes SQL via absolute
                # include_str!(concat!(env!("CARGO_MANIFEST_DIR"), ...)).
                absolute_sql = str(sql)
                abs_depfile = unextended.replace(native_inputs[1], absolute_sql) + env_row
                depfile.write_text(abs_depfile, encoding="utf-8")
                absolute_receipt = self.module._native_libtest_depfile_receipt(bin_path, sha)
                self.assertEqual(absolute_receipt["sourcePaths"], receipt["sourcePaths"])
                self.assertEqual(absolute_receipt["sourceGitBlobsDigest"], receipt["sourceGitBlobsDigest"])
                # Only the source-relative wake include is an external SQL input.
                wake_input = (
                    "crates/ordivon-runtime-core/src/pg_admission/live_pg_tests/"
                    "../../../../../sql/pg_wake_v1.sql"
                )
                wake_rules = abs_depfile.replace(absolute_sql, wake_input)
                depfile.write_text(wake_rules, encoding="utf-8")
                wake_receipt = self.module._native_libtest_depfile_receipt(bin_path, sha)
                self.assertEqual(wake_receipt["sourcePaths"], [
                    "services/runtime/crates/ordivon-runtime-core/src/lib.rs",
                    "services/runtime/sql/pg_wake_v1.sql",
                ])
                wake.write_bytes(b"SELECT 2;")
                with self.assertRaisesRegex(ValueError, "physical/Git blob mismatch"):
                    self.module._native_libtest_depfile_receipt(bin_path, sha)
                wake.write_bytes(b"SELECT 1;")
                for invalid in (
                    wake_input.replace("pg_wake_", "pg_wake_pilot_"),
                    "crates/ordivon-runtime-core/../../sql/pg_wake_v1.sql",
                    str(root / "crates/ordivon-runtime-core/../../sql/pg_wake_v1.sql"),
                    str(wake),
                ):
                    with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "outside"):
                        depfile.write_text(wake_rules.replace(wake_input, invalid), encoding="utf-8")
                        self.module._native_libtest_depfile_receipt(bin_path, sha)
                depfile.write_text(wake_rules.replace("pg_wake_v1.sql", "pg_wake_v2.sql"), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "operator-managed migration"):
                    self.module._native_libtest_depfile_receipt(bin_path, sha)
                # Real PG rustc emits both a relative include and an
                # absolute include of the same tracked SQL blob.
                doubled_inputs = [*native_inputs, absolute_sql]
                joined_double = " ".join(doubled_inputs)
                paired = (
                    f"{depfile}: {joined_double}\n\n{bin_path}: {joined_double}\n\n"
                    + "\n".join(f"{path}:" for path in doubled_inputs)
                    + "\n" + env_row
                )
                depfile.write_text(paired, encoding="utf-8")
                merged = self.module._native_libtest_depfile_receipt(bin_path, sha)
                self.assertEqual(merged["sourcePaths"], receipt["sourcePaths"])
                self.assertEqual(merged["sourceGitBlobsDigest"], receipt["sourceGitBlobsDigest"])
                self.assertEqual(merged["rawSourcePathCount"], 3)
                self.assertEqual(merged["canonicalAliasPaths"], ["services/runtime/crates/ordivon-runtime-core/migrations/schema.sql"])
                self.assertNotEqual(merged["compilerSourceAliasDigest"], absolute_receipt["compilerSourceAliasDigest"])
                # A raw intermediate symlink changes path traversal before
                # normalization; normalized name alone is not evidence.
                (rust.parent / "foreign").symlink_to(base, target_is_directory=True)
                depfile.write_text(unextended.replace(native_inputs[1],
                    "crates/ordivon-runtime-core/src/foreign/../../migrations/schema.sql"), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "absent|alias|outside"):
                    self.module._native_libtest_depfile_receipt(bin_path, sha)
                (rust.parent / "foreign").unlink()
                for malformed in (
                    abs_depfile.replace(absolute_sql, str(base / "outside.sql")),
                    abs_depfile.replace(absolute_sql, str(sql.parent / ".." / "migrations/schema.sql")),
                    abs_depfile + absolute_sql + ":\n",
                    abs_depfile.removesuffix(env_row),
                ):
                    depfile.write_text(malformed, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        self.module._native_libtest_depfile_receipt(bin_path, sha)
                for bad in (
                    env_row + env_row,
                    "# env-dep:CARGO_MANIFEST_DIR=/elsewhere\n",
                    "# env-dep:UNKNOWN_KEY=opaque\n",
                    "# env-dep:CARGO_MANIFEST_DIR\n",
                ):
                    depfile.write_text(unextended + bad, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "compiler environment"):
                        self.module._native_libtest_depfile_receipt(bin_path, sha)
                depfile.write_text(unextended, encoding="utf-8")
                original_sql = sql.read_text(encoding="utf-8")
                sql.write_text("CREATE TABLE different(id TEXT);\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "physical/Git blob mismatch"):
                    self.module._native_libtest_depfile_receipt(bin_path, sha)
                sql.write_text(original_sql, encoding="utf-8")
                # A broken phony dependency list cannot impersonate rustc.
                original_depfile = depfile.read_text(encoding="utf-8")
                depfile.write_text(
                    original_depfile.replace(
                        native_inputs[0] + ":",
                        "foreign.rs:",
                    ),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "phony source rules disagree"):
                    self.module._native_libtest_depfile_receipt(bin_path, sha)
                depfile.write_text(original_depfile, encoding="utf-8")
                # An untracked extra include must never be silently certified.
                depfile.write_text(
                    depfile.read_text(encoding="utf-8").replace(
                        "crates/ordivon-runtime-core/src/lib.rs",
                        "crates/ordivon-runtime-core/src/../../../../outside.rs",
                    ),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "outside|absent"):
                    self.module._native_libtest_depfile_receipt(bin_path, sha)
            finally:
                self.module.ROOT = original

    def test_compiler_depfile_git_replace_does_not_rewrite_immutable_cut(self):
        """A local replace ref must not turn commit A into commit B for proof inputs."""
        import subprocess

        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            runtime = repo / "services/runtime"
            source = runtime / "crates/ordivon-runtime-core/src/lib.rs"
            source.parent.mkdir(parents=True)
            source.write_text("fn a() {}\n", encoding="utf-8")

            def git(*args):
                return (
                    subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.PIPE)
                    .decode("utf-8")
                    .strip()
                )

            git("init", "-q")
            git("add", ".")
            git("-c", "user.name=EvidenceTest", "-c", "user.email=evidence@invalid.test", "commit", "-qm", "cut A")
            cut_a = git("rev-parse", "HEAD")
            source.write_text("fn b() {}\n", encoding="utf-8")
            git("add", ".")
            git("-c", "user.name=EvidenceTest", "-c", "user.email=evidence@invalid.test", "commit", "-qm", "cut B")
            cut_b = git("rev-parse", "HEAD")
            git("replace", cut_a, cut_b)
            git_path = "services/runtime/crates/ordivon-runtime-core/src/lib.rs"
            self.assertEqual(
                git("show", f"{cut_a}:{git_path}"),
                source.read_text(encoding="utf-8").strip(),
            )
            self.assertNotEqual(
                subprocess.check_output(["git", "--no-replace-objects", "-C", str(repo), "show", f"{cut_a}:{git_path}"])
                .decode("utf-8")
                .strip(),
                source.read_text(encoding="utf-8").strip(),
            )
            executable = runtime / "target/debug/deps/ordivon_runtime_core-replaced"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"fixture-binary")
            depfile = Path(str(executable) + ".d")
            inputs = "crates/ordivon-runtime-core/src/lib.rs"
            depfile.write_text(
                f"{depfile}: {inputs}\n\n{executable}: {inputs}\n\n{inputs}:\n",
                encoding="utf-8",
            )
            original = self.module.ROOT
            self.module.ROOT = runtime
            try:
                self.assertEqual(
                    self.module._native_libtest_depfile_receipt(executable, cut_b)["sourceHead"],
                    cut_b,
                )
                with self.assertRaisesRegex(ValueError, "physical/Git blob mismatch"):
                    self.module._native_libtest_depfile_receipt(executable, cut_a)
            finally:
                self.module.ROOT = original

    def test_runtime_formal_source_impact_model_change_rechecks_all(self):
        trace, invariants = manifests()
        changed = {"services/runtime/formal/RuntimeDispatchR1.tla"}
        result = self.module.project_proving_test_source_impact(trace, invariants, changed)
        self.assertTrue(result["standingByWitness"])
        self.assertEqual(
            {row["standing"] for row in result["standingByWitness"]},
            {"RECHECK_REQUIRED"},
        )

    def test_runtime_formal_source_impact_unknown_unindexed_change_fails_closed(self):
        trace, invariants = manifests()
        changed = {"services/runtime/crates/ordivon-runtime-core/src/unknown_new_module.rs"}
        result = self.module.project_proving_test_source_impact(trace, invariants, changed)
        self.assertEqual(result["unindexedRuntimeChanges"], sorted(changed))
        self.assertEqual(
            {row["standing"] for row in result["standingByWitness"]},
            {"UNKNOWN"},
        )

    def test_native_cargo_build_inputs_are_positive_witness_edges(self):
        trace, invariants = manifests()
        for relative in ("Cargo.lock", "Cargo.toml", "rust-toolchain.toml",
                         "crates/ordivon-runtime-core/Cargo.toml",
                         "crates/ordivon-runtime-mcp/Cargo.toml"):
            with self.subTest(relative=relative):
                path = "services/runtime/" + relative
                result = self.module.project_proving_test_source_impact(trace, invariants, {path})
                self.assertEqual(
                    {r["standing"] for r in result["standingByWitness"]},
                    {"RECHECK_REQUIRED"},
                )
                self.assertTrue(all(path in r["matchedChangedPaths"] for r in result["standingByWitness"]))
                self.assertEqual(result["unindexedRuntimeChanges"], [])
                self.assertFalse(result["proofReuseAdmissible"])
                self.assertTrue(all(not r["dependenciesComplete"] for r in result["sourceReadsetEvidence"]["items"]))

    def test_runtime_formal_source_impact_known_recheck_not_erased_by_unknown(self):
        trace, invariants = manifests()
        changed = {
            "services/runtime/crates/ordivon-runtime-core/src/runtime/execution_provider.rs",
            "services/runtime/crates/ordivon-runtime-core/src/unknown_new_module.rs",
        }
        result = self.module.project_proving_test_source_impact(trace, invariants, changed)
        statuses = {row["id"]: row["standing"] for row in result["standingByWitness"]}
        self.assertEqual(statuses["ExecutionProvider.guaranteeNegativeControl"], "RECHECK_REQUIRED")
        self.assertEqual(statuses["RuntimeDispatch.ambiguityHeld"], "UNKNOWN")

    def test_runtime_formal_source_impact_shared_toolchain_changes_unknown(self):
        """Root build/toolchain inputs can invalidate a local Rust proof witness."""
        trace, invariants = manifests()
        for path in (
            "Cargo.lock",
            "Cargo.toml",
            "rust-toolchain.toml",
            ".cargo/config.toml",
            "mise.toml",
        ):
            with self.subTest(path=path):
                result = self.module.project_proving_test_source_impact(trace, invariants, {path})
                self.assertEqual(
                    {row["standing"] for row in result["standingByWitness"]},
                    {"UNKNOWN"},
                    result,
                )
                self.assertIn(path, result["crosscuttingAssumptionChanges"])

    def test_runtime_formal_source_impact_local_recheck_survives_toolchain_unknown(self):
        trace, invariants = manifests()
        changed = {
            "Cargo.lock",
            "services/runtime/crates/ordivon-runtime-core/src/runtime/execution_provider.rs",
        }
        result = self.module.project_proving_test_source_impact(trace, invariants, changed)
        statuses = {row["id"]: row["standing"] for row in result["standingByWitness"]}
        self.assertEqual(statuses["ExecutionProvider.guaranteeNegativeControl"], "RECHECK_REQUIRED")
        self.assertEqual(statuses["RuntimeDispatch.ambiguityHeld"], "UNKNOWN")

    def test_runtime_formal_source_impact_unrelated_repository_change_only_local_hint(self):
        trace, invariants = manifests()
        result = self.module.project_proving_test_source_impact(trace, invariants, {"README.md"})
        self.assertEqual(
            {row["standing"] for row in result["standingByWitness"]},
            {"REUSE_CANDIDATE"},
        )
        self.assertIn("ONLY", result["scope"])
        self.assertFalse(any("PASS" == row["standing"] for row in result["standingByWitness"]))

    def test_ancestor_toolchain_changes_are_not_unrelated_repository_changes(self):
        trace, invariants = manifests()
        for path in ("services/.cargo/config.toml", "services/rust-toolchain.toml",
                     "services/mise.toml", "services/Cargo.toml"):
            with self.subTest(path=path):
                result = self.module.project_proving_test_source_impact(trace, invariants, {path})
                self.assertEqual({r["standing"] for r in result["standingByWitness"]}, {"UNKNOWN"})
                self.assertIn(path, result["crosscuttingAssumptionChanges"])

    def test_native_source_cut_ignores_inherited_git_worktree_redirection(self):
        import os
        import subprocess
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repo = base / "repo"
            source = repo / "services/runtime"
            source.mkdir(parents=True)
            core = source / "core.rs"
            core.write_text("fn original() {}\n")
            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), "-c", "user.name=FormalTest",
                     "-c", "user.email=test@example.invalid", *args],
                    stderr=subprocess.PIPE,
                ).decode().strip()
            git("init", "-q")
            git("add", ".")
            git("commit", "-qm", "baseline")
            head = git("rev-parse", "HEAD")
            alternate = base / "clean-alternate"
            git("worktree", "add", "--detach", str(alternate), head)
            old_root = self.module.ROOT
            self.module.ROOT = source
            try:
                self.assertEqual(self.module._git_source_changes(head, head), set())
                core.write_text("fn changed() {}\n")
                with self.assertRaisesRegex(ValueError, "worktree is dirty"):
                    self.module._git_source_changes(head, head)
                with patch.dict(os.environ, {"GIT_WORK_TREE": str(alternate)}):
                    self.assertEqual(git("status", "--porcelain"), "")
                    with self.assertRaisesRegex(ValueError, "worktree is dirty"):
                        self.module._git_source_changes(head, head)
                    with self.assertRaisesRegex(ValueError, "worktree is dirty"):
                        self.module._qualified_native_source_head()
            finally:
                self.module.ROOT = old_root

    def test_exact_git_source_impact_rejects_replace_ref_and_ancestor_dirty_config(self):
        import subprocess

        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            source = repo / "services/runtime"
            source.mkdir(parents=True)
            (source / "core.rs").write_text("fn baseline() {}\n")
            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), "-c", "user.name=FormalTest",
                     "-c", "user.email=test@example.invalid", *args],
                    stderr=subprocess.PIPE,
                ).decode().strip()
            git("init", "-q")
            git("add", ".")
            git("commit", "-qm", "baseline")
            base = git("rev-parse", "HEAD")
            tree = git("rev-parse", "HEAD^{tree}")
            (source / "core.rs").write_text("fn changed() {}\n")
            git("add", ".")
            git("commit", "-qm", "changed")
            head = git("rev-parse", "HEAD")
            old_root = self.module.ROOT
            self.module.ROOT = source
            try:
                self.assertEqual(self.module._git_source_changes(base, head),
                                 {"services/runtime/core.rs"})
                config = repo / "services/.cargo/config.toml"
                config.parent.mkdir()
                config.write_text("[build]\nrustflags = []\n")
                with self.assertRaisesRegex(ValueError, "worktree is dirty"):
                    self.module._git_source_changes(base, head)
                config.unlink()
                config.parent.rmdir()
                substitute = git("commit-tree", tree, "-p", base, "-m", "substitute")
                git("replace", head, substitute)
                git("reset", "--hard", head)
                self.assertEqual(git("diff", "--name-only", base, head), "")
                self.assertEqual(git("status", "--porcelain"), "")
                with self.assertRaisesRegex(ValueError, "replace"):
                    self.module._git_source_changes(base, head)
            finally:
                self.module.ROOT = old_root

    def test_runtime_formal_source_impact_rejects_hidden_dirty_git_index_flags(self):
        import subprocess

        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "services/runtime").mkdir(parents=True)
            source = repo / "services/runtime/core.rs"
            original = "pub fn original() {}\\n"
            source.write_text(original, encoding="utf-8")
            # A clean earlier index entry must not mask a later flagged entry
            # when ls-files -z emits multiple NUL-delimited records.
            (repo / "services/runtime/a.rs").write_text("pub fn clean() {}\n", encoding="utf-8")

            def git(*args):
                return subprocess.run(
                    ["git", "-C", str(repo), *args],
                    check=True,
                    capture_output=True,
                ).stdout

            git("init", "-q")
            git("add", "--", "services/runtime/a.rs", "services/runtime/core.rs")
            git("-c", "user.name=FormalTest", "-c", "user.email=test@example.invalid", "commit", "-qm", "initial")
            commit = git("rev-parse", "HEAD").decode().strip()
            original_root = self.module.ROOT
            self.module.ROOT = repo / "services/runtime"
            try:
                self.assertEqual(self.module._git_source_changes(commit, commit), set())
                for enable, disable in (
                    ("--assume-unchanged", "--no-assume-unchanged"),
                    ("--skip-worktree", "--no-skip-worktree"),
                ):
                    with self.subTest(flag=enable):
                        git("update-index", enable, "--", "services/runtime/core.rs")
                        source.write_text("pub fn tampered() {}\\n", encoding="utf-8")
                        # This is the real Git behavior that invalidated the old
                        # --porcelain-only clean-worktree precondition.
                        self.assertEqual(
                            git("status", "--porcelain", "--untracked-files=normal", "--", "services/runtime"),
                            b"",
                        )
                        with self.assertRaisesRegex(ValueError, "unsafe Git index flags"):
                            self.module._git_source_changes(commit, commit)
                        source.write_text(original, encoding="utf-8")
                        git("update-index", disable, "--", "services/runtime/core.rs")
                self.assertEqual(self.module._git_source_changes(commit, commit), set())
            finally:
                self.module.ROOT = original_root

    def test_runtime_formal_source_impact_rejects_dirty_root_toolchain_and_hidden_flags(self):
        """A clean Runtime subtree is insufficient for a source-bound Rust witness."""
        import subprocess

        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / "services/runtime").mkdir(parents=True)
            (repo / ".cargo").mkdir()
            (repo / "services/runtime/core.rs").write_text("fn core() {}\n", encoding="utf-8")
            mise = repo / "mise.toml"
            mise_original = '[tools]\npython = "3.15.1"\n'
            mise.write_text(mise_original, encoding="utf-8")
            config = repo / ".cargo/config.toml"
            config.write_text("[build]\n", encoding="utf-8")

            def git(*args):
                return subprocess.run(
                    ["git", "-C", str(repo), *args],
                    check=True,
                    capture_output=True,
                ).stdout

            git("init", "-q")
            git("add", ".")
            git("-c", "user.name=FormalTest", "-c", "user.email=test@example.invalid", "commit", "-qm", "source-cut")
            commit = git("rev-parse", "HEAD").decode().strip()
            previous_root = self.module.ROOT
            self.module.ROOT = repo / "services/runtime"
            try:
                self.assertEqual(self.module._git_source_changes(commit, commit), set())
                mise.write_text('[tools]\npython = "0.0.0"\n', encoding="utf-8")
                self.assertEqual(git("status", "--porcelain", "--", "services/runtime"), b"")
                with self.assertRaisesRegex(ValueError, "worktree is dirty"):
                    self.module._git_source_changes(commit, commit)
                mise.write_text(mise_original, encoding="utf-8")

                git("update-index", "--skip-worktree", "--", "mise.toml")
                mise.write_text('[tools]\npython = "0.0.0"\n', encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "unsafe Git index flags"):
                    self.module._git_source_changes(commit, commit)
                mise.write_text(mise_original, encoding="utf-8")
                git("update-index", "--no-skip-worktree", "--", "mise.toml")

                config.write_text("[build]\nrustflags = []\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "worktree is dirty"):
                    self.module._git_source_changes(commit, commit)
                config.write_text("[build]\n", encoding="utf-8")
                self.assertEqual(self.module._git_source_changes(commit, commit), set())
            finally:
                self.module.ROOT = previous_root

    def test_runtime_formal_git_impact_requires_ancestor_source_cut(self):
        """Divergent PR tip diffs must not count target-only changes as PR impact."""
        import subprocess

        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            source = repo / "services/runtime"
            source.mkdir(parents=True)
            (source / "core.rs").write_text("fn baseline() {}\\n", encoding="utf-8")

            def git(*args):
                return (
                    subprocess.run(
                        ["git", "-C", str(repo), *args],
                        check=True,
                        capture_output=True,
                    )
                    .stdout.decode()
                    .strip()
                )

            def commit(msg):
                git("add", ".")
                git("-c", "user.name=FormalTest", "-c", "user.email=test@example.invalid", "commit", "-qm", msg)
                return git("rev-parse", "HEAD")

            git("init", "-q")
            root = commit("shared base")
            git("checkout", "-qb", "target-main")
            (source / "core.rs").write_text("fn main_only() {}\\n", encoding="utf-8")
            main_tip = commit("main-only Rust change")
            git("checkout", "-qb", "candidate-pr", root)
            (repo / "README.md").write_text("docs-only PR\\n", encoding="utf-8")
            candidate_tip = commit("PR-only docs change")

            original_root = self.module.ROOT
            self.module.ROOT = source
            try:
                self.assertEqual(
                    self.module._git_source_changes(root, candidate_tip),
                    {"README.md"},
                )
                self.assertNotEqual(main_tip, candidate_tip)
                # A direct diff of main vs PR would falsely attribute the
                # main-only changed Rust source to this docs-only PR.
                self.assertIn(
                    "services/runtime/core.rs",
                    git("diff", "--name-only", main_tip, candidate_tip),
                )
                with self.assertRaisesRegex(ValueError, "must be an ancestor"):
                    self.module._git_source_changes(main_tip, candidate_tip)
            finally:
                self.module.ROOT = original_root

    def test_runtime_formal_source_impact_rejects_untrusted_paths_and_git_ref(self):
        trace, invariants = manifests()
        for bad in ("../escape", "/absolute", "services//runtime/file", "services\\runtime\\bad"):
            with self.subTest(path=bad):
                with self.assertRaisesRegex(ValueError, "normalized Git paths"):
                    self.module.project_proving_test_source_impact(trace, invariants, {bad})
        with self.assertRaisesRegex(ValueError, "exact 40-hex"):
            self.module._git_source_changes("HEAD", "HEAD")

    def test_pg_profile_separates_executed_and_conditional_evidence(self):
        trace, invariants = manifests()
        selected = self.module.native_profile_trace(trace, "pg")
        self.assertEqual(self.module.validate(trace, invariants), [])
        self.assertEqual(
            {x["symbol"] for x in selected["provingTests"]},
            {
                "provider_replacement_cannot_weaken_r1_guarantees",
                "terminal_evidence_requires_result_finish_matching_resolution_and_no_current_attempt",
                "terminal_requires_corresponding_attempt_evidence_and_released_capacity",
                "orphan_never_projects_as_released_capacity",
            },
        )
        self.assertIn("pg18_concurrent_duplicate_never_creates_second_job",
                      {x["symbol"] for x in selected["conditionalAcceptanceTests"]})
        self.assertEqual(selected["contractSeams"], [])
        self.assertEqual(len(selected["supportingContracts"]), 1)
        for row in selected["conditionalAcceptanceTests"]:
            self.assertEqual(row["evidenceMode"], "physical-opt-in")
            native = self.module._native_witness_name(
                row, {row["path"].split("/src/")[1][:-3].replace("/", "::") + "::" + row["symbol"]}
            )
            with self.assertRaisesRegex(ValueError, "ignored/always-on"):
                self.module._require_native_test_role(row, {native}, set(), require_ignored=True)

    def test_pg_impact_selects_own_readset_and_never_infers_reuse(self):
        trace, invariants = manifests()
        sql = "services/runtime/crates/ordivon-runtime-core/src/pg_admission/live_pg_tests/dispatch_cases.rs"
        result = self.module.project_proving_test_source_impact(trace, invariants, {sql}, profile="pg")
        self.assertEqual(result["implementationProfile"], "pg")
        rows = {row["id"]: row for row in result["standingByWitness"]}
        self.assertEqual(set(rows), {row["id"] for row in trace["pgNativeWitnesses"]})
        self.assertEqual(rows["PG.dispatchCAS"]["standing"], "RECHECK_REQUIRED")
        self.assertEqual(rows["PG.terminalProjection"]["standing"], "UNKNOWN")
        self.assertFalse(result["proofReuseAdmissible"])
        observed = self.module.project_proving_test_source_impact(trace, invariants, {sql}, compiler_inputs={sql}, profile="pg")
        self.assertEqual({x["standing"] for x in observed["standingByWitness"]}, {"RECHECK_REQUIRED"})
        self.assertEqual(observed["sourceReadsetEvidence"]["implementationProfile"], "pg")

    def test_pg_obligation_rejects_valid_but_unrelated_native_witness(self):
        trace, invariants = manifests()
        # Swapping real, correctly registered, same-role tests previously
        # qualified the wrong property while preserving the complete set.
        swapped = copy.deepcopy(trace)
        rows = {row["id"]: row for row in swapped["pgNativeWitnesses"]}
        a, b = rows["PG.dispatchCAS"], rows["PG.admissionUnique"]
        for field in ("path", "symbol"):
            a[field], b[field] = b[field], a[field]
        self.assertTrue(self.module.validate(swapped, invariants))
        # Another genuine abstract relation is not interchangeable either.
        wrong = copy.deepcopy(trace)
        row = next(row for row in wrong["pgNativeWitnesses"] if row["id"] == "PG.dispatchCAS")
        row["modelRelations"] = ["RuntimeDispatch.TerminalEvidenceIsCommitted"]
        self.assertTrue(self.module.validate(wrong, invariants))

    def test_pg_readset_has_actual_runner_and_task_inputs(self):
        trace, invariants = manifests()
        evidence = self.module.project_proving_test_source_readsets(trace, invariants, profile="pg")
        rows = {row["id"]: row["sourcePaths"] for row in evidence["items"]}
        self.assertIn("services/runtime/mise.toml", rows["proof:runtime:PG.providerContract"])
        for path in (
            "services/runtime/scripts/pg_disposable_physical.py",
            "services/runtime/scripts/tests/test_pg_physical_verification_contract.py",
            "services/runtime/scripts/tests/test_pg_disposable_physical.py",
        ):
            self.assertIn(path, rows["proof:runtime:PG.dispatchCAS"])
            self.assertNotIn(path, rows["proof:runtime:PG.providerContract"])

    def test_pg_profile_rejects_missing_or_relabelled_witness(self):
        trace, invariants = manifests()
        for change in ("missing", "legacy-role", "unknown-relation", "missing-condition"):
            mutated = copy.deepcopy(trace)
            rows = mutated["pgNativeWitnesses"]
            if change == "missing":
                rows.pop()
            elif change == "legacy-role":
                next(row for row in rows if row["evidenceMode"] == "physical-opt-in")["evidenceMode"] = "always-on"
            elif change == "unknown-relation":
                rows[0]["modelRelations"] = ["Nonexistent"]
            else:
                next(row for row in rows if row["evidenceMode"] == "physical-opt-in").pop("condition")
            with self.subTest(change=change):
                self.assertTrue(self.module.validate(mutated, invariants))

    def test_cargo_profile_artifact_rejects_mixed_backend(self):
        artifact = {
            "reason": "compiler-artifact",
            "target": {"name": "ordivon_runtime_core", "kind": ["lib"]},
            "profile": {"test": True},
            "features": ["postgres-registry-admission", "runtime-contract"],
            "executable": "/build/test",
        }
        self.assertEqual(self.module._native_cargo_test_artifact(json.dumps(artifact), "pg"), artifact)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.module._native_cargo_test_artifact(json.dumps(artifact), "legacy")
        artifact["features"].append("transactional-runtime")
        for profile in ("pg", "legacy"):
            with self.assertRaisesRegex(ValueError, "exactly one"):
                self.module._native_cargo_test_artifact(json.dumps(artifact), profile)

    def test_cargo_compiler_artifact_is_not_inferred_from_filenames(self):
        import json

        correct = {
            "reason": "compiler-artifact",
            "target": {
                "name": "ordivon_runtime_core",
                "kind": ["lib"],
            },
            "profile": {"test": True, "opt_level": "0"},
            "features": ["transactional-runtime", "universal-executor"],
            "executable": "/build/native-test-binary",
        }
        self.assertEqual(
            self.module._native_cargo_test_artifact(json.dumps(correct)),
            correct,
        )
        for mutation in (
            lambda x: x.update({"reason": "build-script-executed"}),
            lambda x: x["target"].update({"kind": ["bin"]}),
            lambda x: x["profile"].update({"test": False}),
            lambda x: x.update({"features": ["universal-executor"]}),
            lambda x: x.update({"executable": None}),
        ):
            altered = copy.deepcopy(correct)
            mutation(altered)
            with self.subTest(altered=altered):
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    self.module._native_cargo_test_artifact(json.dumps(altered))
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.module._native_cargo_test_artifact(json.dumps(correct) + "\n" + json.dumps(correct))
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.module._native_cargo_test_artifact("not JSON")

    def test_same_executable_digest_cannot_hide_different_rustc_cfg(self):
        # Real Cargo experiment: --cfg can change rebuild assumptions without
        # changing the final binary's bytes. The qualification digest must differ.
        context = {
            "sourceHead": "a" * 40,
            "compiledTestArtifactSha256": "sha256:" + "1" * 64,
            "compiledTestFeatures": ["transactional-runtime", "universal-executor"],
            "compiledTestProfile": {"test": True, "opt_level": "0"},
            "cargoVersion": "cargo 1.99.1",
            "rustcVersionVerbose": "rustc 1.99.1",
            "cargoProfile": {"package": "ordivon-runtime-core"},
            "buildEnvironment": {"RUSTFLAGS": ""},
        }
        baseline = self.module._native_execution_context_digest(context)
        altered = copy.deepcopy(context)
        altered["buildEnvironment"]["RUSTFLAGS"] = "--cfg ordivon_native_receipt_counterexample"
        self.assertNotEqual(baseline, self.module._native_execution_context_digest(altered))
        self.assertEqual(
            context["compiledTestArtifactSha256"],
            altered["compiledTestArtifactSha256"],
        )
        self.assertEqual(
            baseline,
            self.module._native_execution_context_digest(dict(reversed(list(context.items())))),
        )
        changed_profile = copy.deepcopy(context)
        changed_profile["compiledTestProfile"]["test"] = False
        self.assertNotEqual(baseline, self.module._native_execution_context_digest(changed_profile))

    def test_cargo_build_configuration_is_part_of_witness_qualification(self):
        # Native Cargo -vv verified that CARGO_BUILD_RUSTFLAGS is forwarded
        # to rustc, even though both the source and binary hashes can match.
        source_env = {
            "RUSTFLAGS": "",
            "CARGO_BUILD_RUSTFLAGS": "",
            "RUSTC_WORKSPACE_WRAPPER": "",
            "CARGO_PROFILE_TEST_OPT_LEVEL": "0",
            "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS": "",
            "CARGO_REGISTRIES_CRATES_IO_TOKEN": "never-export-this-secret",
        }
        observed = self.module._native_cargo_build_environment(source_env)
        self.assertNotIn("CARGO_REGISTRIES_CRATES_IO_TOKEN", observed)
        self.assertNotIn("never-export-this-secret", str(observed))
        self.assertEqual(observed["CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS"], "")
        original = self.module._native_execution_context_digest(
            {"buildEnvironment": observed, "compiledTestArtifactSha256": "sha256:same"}
        )
        mutations = {
            "CARGO_BUILD_RUSTFLAGS": "--cfg ordivon_r51_native_proof_readset",
            "RUSTC_WORKSPACE_WRAPPER": "/usr/bin/env",
            "CARGO_PROFILE_TEST_OPT_LEVEL": "1",
            "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUSTFLAGS": "-C opt-level=1",
        }
        for key, value in mutations.items():
            changed_env = dict(source_env)
            changed_env[key] = value
            changed = self.module._native_cargo_build_environment(changed_env)
            with self.subTest(key=key):
                self.assertNotEqual(
                    original,
                    self.module._native_execution_context_digest(
                        {
                            "buildEnvironment": changed,
                            "compiledTestArtifactSha256": "sha256:same",
                        }
                    ),
                )
        changed_env = dict(source_env)
        changed_env["CARGO_REGISTRIES_CRATES_IO_TOKEN"] = "different-secret"
        self.assertEqual(observed, self.module._native_cargo_build_environment(changed_env))

    def test_cargo_source_readset_changes_proof_qualification_identity(self):
        # Keep the same source cut, compiler, flags and binary; a different
        # qualified depfile source membership must change proof evidence.
        context = {
            "sourceHead": "a" * 40,
            "compiledTestArtifactSha256": "sha256:" + "f" * 64,
            "buildEnvironment": {"CARGO_BUILD_RUSTFLAGS": ""},
            "compilerSourceReadset": {
                "sourceGitBlobsDigest": "1" * 64,
                "scope": "one-cargo-libtest-rustc-depfile",
            },
        }
        expected = self.module._native_execution_context_digest(context)
        altered = copy.deepcopy(context)
        altered["compilerSourceReadset"]["sourceGitBlobsDigest"] = "2" * 64
        self.assertNotEqual(expected, self.module._native_execution_context_digest(altered))
        altered = copy.deepcopy(context)
        altered["compilerSourceReadset"]["scope"] = "different-source-coverage"
        self.assertNotEqual(expected, self.module._native_execution_context_digest(altered))


if __name__ == "__main__":
    unittest.main()
