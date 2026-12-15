#!/usr/bin/env python3
"""Fail-closed currentness gate from RuntimeDispatchR1 to stable Runtime contract seams.

This gate validates named semantic seams and proving-test identities. It deliberately does not
bind source-code body fragments and is not a Rust↔TLA+ refinement proof.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import platform
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TRACE = ROOT / "formal/RuntimeDispatchR1.trace-r1.json"
INVARIANTS = ROOT / "planning/invariants-r1.json"

REQUIRED_SEAMS = {
    "Registry.dispatchCAS",
    "AttemptLifecycle.singleDispatch",
    "ExecutionProvider.realize",
}
REQUIRED_TESTS = {
    "RuntimeDispatch.registryDispatchCAS",
    "RuntimeDispatch.ambiguityHeld",
    "ExecutionProvider.guaranteeNegativeControl",
    "RuntimeDispatch.terminalEvidence",
    "RuntimeDispatch.parallelAdmissionUnique",
}
# Root/cgroup-bound Rust tests exist, but #[ignore] means CI does not execute them.
# These are conditional external acceptance witnesses, never active proving tests.
REQUIRED_OPT_IN_TESTS = {
    "RuntimeDispatch.concurrentObservers",
    "RuntimeDispatch.ambiguityNoRedrive",
}
REQUIRED_SUPPORTING_CONTRACTS = {
    "ExecutionProvider.assumeGuarantee",
}
REQUIRED_MODEL_BINDINGS = {
    "RuntimeDispatch.Dispatch",
    "RuntimeDispatch.AtMostOnceDispatchPerAttempt",
    "RuntimeDispatch.AmbiguityRequiresReconciliation",
    "RuntimeDispatch.TerminalEvidenceIsCommitted",
    "RuntimeDispatch.NoCompetingLiveAttempts",
    "RuntimeDispatch.NoDetachedLiveAttempt",
    "RuntimeDispatch.HeldOrphanIsFenced",
}
REQUIRED_RUNTIME_INVARIANT_BINDINGS = {"I05", "I11"}
PG_WAKE_V2_OPERATOR_MIGRATION = "services/runtime/sql/pg_wake_v2.sql"


# The PG-native slice observes bounded contracts, not full model refinement.
# Keep one verifier; the original trace remains the explicit legacy slice.
NATIVE_PROFILE_FEATURES = {"legacy": "transactional-runtime", "pg": "postgres-registry-admission"}
# Stable semantic test symbols, not file layout; changing the obligation
# mapping requires explicit review of the independent verification contract.
PG_WITNESS_CONTRACTS = {
    'PG.providerContract': (
        'always-on',
        'provider_replacement_cannot_weaken_r1_guarantees',
        frozenset({'ExecutionProvider.assumeGuarantee'}),
    ),
    'PG.terminalContract': (
        'always-on',
        'terminal_evidence_requires_result_finish_matching_resolution_and_no_current_attempt',
        frozenset({'RuntimeDispatch.TerminalEvidenceIsCommitted'}),
    ),
    'PG.terminalProjection': (
        'always-on',
        'terminal_requires_corresponding_attempt_evidence_and_released_capacity',
        frozenset({'RuntimeDispatch.TerminalEvidenceIsCommitted'}),
    ),
    'PG.orphanProjection': (
        'always-on',
        'orphan_never_projects_as_released_capacity',
        frozenset({'RuntimeDispatch.HeldOrphanIsFenced'}),
    ),
    'PG.dispatchCAS': (
        'physical-opt-in',
        'pg18_bundle_and_dispatch_commit_before_external_effect',
        frozenset({'RuntimeDispatch.AtMostOnceDispatchPerAttempt'}),
    ),
    'PG.concurrentDispatchCAS': (
        'physical-opt-in',
        'pg18_concurrent_dispatch_has_one_committed_issuer',
        frozenset({'RuntimeDispatch.AtMostOnceDispatchPerAttempt'}),
    ),
    'PG.admissionUnique': (
        'physical-opt-in',
        'pg18_concurrent_duplicate_never_creates_second_job',
        frozenset({'RuntimeDispatch.NoCompetingLiveAttempts'}),
    ),
    'PG.terminalOrphanCAS': (
        'physical-opt-in',
        'pg18_terminal_cas_replay_orphan_hold_and_atomic_rollback',
        frozenset({'RuntimeDispatch.HeldOrphanIsFenced', 'RuntimeDispatch.TerminalEvidenceIsCommitted'}),
    ),
    'PG.staleTerminal': (
        'physical-opt-in',
        'pg18_stale_attempt_cannot_terminalize_current_job',
        frozenset({'RuntimeDispatch.TerminalEvidenceIsCommitted'}),
    ),
    'PG.composedTerminal': (
        'physical-opt-in',
        'pg18_composed_admit_dispatch_artifact_terminal_is_one_consumer_chain',
        frozenset({'RuntimeDispatch.TerminalEvidenceIsCommitted', 'RuntimeDispatch.AtMostOnceDispatchPerAttempt'}),
    ),
}


def native_profile_trace(trace: dict[str, Any], profile: str) -> dict[str, Any]:
    if profile == "legacy":
        return trace
    if profile != "pg":
        raise ValueError(f"unknown native witness profile: {profile}")
    rows = trace["pgNativeWitnesses"]
    return {
        "contractSeams": [],
        "supportingContracts": trace["supportingContracts"],
        "provingTests": [row for row in rows if row["evidenceMode"] == "always-on"],
        "conditionalAcceptanceTests": [row for row in rows if row["evidenceMode"] == "physical-opt-in"],
    }


def validate_pg_witnesses(trace: dict[str, Any]) -> list[str]:
    rows = trace.get("pgNativeWitnesses")
    if not isinstance(rows, list) or len(rows) != len(PG_WITNESS_CONTRACTS) or set(_ids(rows)) != set(PG_WITNESS_CONTRACTS):
        return ["PG native witness identities missing or duplicated"]
    errors = []
    identities = set()
    for row in rows:
        if not isinstance(row, dict):
            return ["PG native witness is not an object"]
        identity = row["id"]
        mode = row.get("evidenceMode")
        expected_mode, expected_symbol, expected_relations = PG_WITNESS_CONTRACTS[identity]
        if mode != expected_mode:
            errors.append(f"PG native witness {identity} has invalid evidence role")
        path, symbol = row.get("path"), row.get("symbol")
        if not isinstance(path, str) or not isinstance(symbol, str):
            errors.append(f"PG native witness {identity} has incomplete source identity")
            continue
        if symbol != expected_symbol:
            errors.append(f"PG native witness {identity} has invalid semantic test identity")
        if (path, symbol) in identities:
            errors.append(f"PG native witness {identity} duplicates another native case")
        identities.add((path, symbol))
        errors.extend(require_test_source(ROOT / path, symbol))
        relations = row.get("modelRelations")
        if (
            not isinstance(relations, list)
            or any(not isinstance(x, str) for x in relations)
            or len(relations) != len(expected_relations)
            or frozenset(relations) != expected_relations
        ):
            errors.append(f"PG native witness {identity} has invalid model relations")
        if not isinstance(row.get("scope"), str) or not row["scope"].strip():
            errors.append(f"PG native witness {identity} lacks bounded scope")
        if mode == "physical-opt-in":
            if not symbol.startswith("pg18_"):
                errors.append(f"PG native witness {identity} is not selected by physical PG18 lane")
            if not isinstance(row.get("condition"), str) or not row["condition"].strip():
                errors.append(f"PG native witness {identity} lacks physical qualification condition")
    return errors



# These are the actual existing RuntimeDispatchR1.cfg obligations, not a
# substitute for TLC. Their independent currentness check prevents a
# refreshed hash from laundering a weaker (or entirely vacuous) check.
REQUIRED_TLC_INVARIANTS = {
    "TypeOK",
    "AtMostOnceDispatchPerAttempt",
    "AmbiguityRequiresReconciliation",
    "NoUnusedAttemptWasDispatched",
    "TerminalAttemptWasDispatched",
    "LocalCancellationNeverDispatched",
    # Preserve RW9 real result provenance and the independent CEGAR
    # ability to recover a matching observation after foreign evidence.
    "MatchingResultRequiredForTerminal",
    "NoForeignResultIsTerminal",
    "ForeignResultDoesNotDisableMatchingRecovery",
}
REQUIRED_TLC_PROPERTIES = {"ProgressToFirstDecision"}


def check_tlc_config_obligations(content: str, claimed_invariants: set[str] | None = None) -> list[str]:
    checked: dict[str, set[str]] = {"INVARIANTS": set(), "PROPERTIES": set()}
    specification: list[str] = []
    retry_bound_sets: list[set[str]] = []
    unreviewed_state_filters: set[str] = set()
    section = ""
    for raw in content.splitlines():
        # TLA+ configuration comments start at backslash-star.
        line = raw.split("\\*", 1)[0].strip()
        if not line:
            continue
        attempts = re.fullmatch(r"Attempts\s*=\s*\{([^{}]*)\}", line)
        if attempts:
            members = [member.strip() for member in attempts.group(1).split(",")]
            retry_bound_sets.append(set(members))
            if len(members) != len(set(members)) or any(not member for member in members):
                retry_bound_sets.append(set())
        parts = line.split()
        marker = parts[0]
        if marker in {"CONSTRAINT", "CONSTRAINTS", "ACTION_CONSTRAINT", "SYMMETRY", "VIEW"}:
            unreviewed_state_filters.add(marker)
        if marker in {
            "SPECIFICATION",
            "INVARIANTS",
            "INVARIANT",
            "PROPERTIES",
            "PROPERTY",
            "CONSTANTS",
            "CONSTANT",
            "CHECK_DEADLOCK",
            "CONSTRAINT",
            "SYMMETRY",
            "VIEW",
            "ALIAS",
            "INIT",
            "NEXT",
        }:
            section = {"INVARIANT": "INVARIANTS", "PROPERTY": "PROPERTIES"}.get(marker, marker)
            if marker == "SPECIFICATION":
                specification.append(" ".join(parts[1:]))
            elif section in checked:
                checked[section].update(parts[1:])
        elif section in checked:
            checked[section].update(parts)

    errors = []
    if unreviewed_state_filters:
        errors.append(f"TLC config unreviewed state-space restrictions: {sorted(unreviewed_state_filters)}")
    if specification != ["FairSpec"]:
        errors.append(f"TLC config must check FairSpec including fairness, got {specification!r}")
    if len(retry_bound_sets) != 1 or len(retry_bound_sets[0]) < 3:
        errors.append("TLC config must bind at least three distinct Attempts to explore consecutive explicit retries")
    for section, required in (
        ("INVARIANTS", REQUIRED_TLC_INVARIANTS),
        ("PROPERTIES", REQUIRED_TLC_PROPERTIES),
    ):
        expected = required | (claimed_invariants or set()) if section == "INVARIANTS" else required
        missing = expected - checked[section]
        if missing:
            errors.append(f"TLC config missing checked {section}: {sorted(missing)}")
    return errors


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _runtime_source_identity_error(path: Path) -> str | None:
    """Proof references must name exact Runtime SourceCut bytes, not aliases."""
    # Anchor relative names at the canonical Runtime root. A caller may
    # legitimately mount that root through an outer alias, but a proof
    # reference must never redirect below the Owner root.
    try:
        relative = path.relative_to(ROOT)
    except ValueError:
        return f"{path} escapes Runtime source"
    canonical = ROOT.resolve() / relative
    resolved = path.resolve()
    if not resolved.is_relative_to(ROOT.resolve()):
        return f"{path} escapes Runtime source"
    if resolved != canonical:
        return f"{path} is not an exact Runtime source"
    return None


# Four existing Runtime trace seams have exactly three compiler-owned tests.
# This is a fixed trace contract, not a LEGO registry or Rust syntax parser.
NATIVE_CONTRACT_WITNESSES = {
    "Registry.dispatchCAS": (
        "crates/ordivon-runtime-core/src/runtime/registry/lifecycle.rs",
        "impl",
        "Registry",
        "mark_dispatch_issued",
        "runtime::registry::native_formal_mark_dispatch_issued_contract",
    ),
    "AttemptLifecycle.singleDispatch": (
        "crates/ordivon-runtime-core/src/runtime/engine/execution.rs",
        "impl",
        "Runtime",
        "ensure_attempt_dispatched",
        "runtime::engine::native_formal_runtime_dispatch_methods_contract",
    ),
    "ExecutionProvider.realize": (
        "crates/ordivon-runtime-core/src/runtime/engine/execution.rs",
        "impl",
        "Runtime",
        "dispatch_attempt",
        "runtime::engine::native_formal_runtime_dispatch_methods_contract",
    ),
    "ExecutionProvider.assumeGuarantee": (
        "crates/ordivon-runtime-core/src/runtime/execution_provider.rs",
        "trait",
        "ExecutionProviderSpi",
        "realize",
        "runtime::execution_provider::local_linux_adapter_tests::native_formal_execution_provider_spi_contract",
    ),
}


def native_contract_expected(binding: dict[str, Any]) -> str:
    """Fail closed if a manifest relabels the actual compiler-bound seam."""
    expected = NATIVE_CONTRACT_WITNESSES.get(binding.get("id"))
    actual = tuple(binding.get(key) for key in ("path", "ownerKind", "owner", "symbol"))
    if expected is None or actual != expected[:4]:
        raise ValueError(f"native Rust contract seam identity drift: {binding.get('id')}")
    return expected[4]


def require_contract_source(
    path: Path,
    owner_kind: str,
    owner: str,
    symbol: str,
) -> list[str]:
    """Preserve exact Git source provenance; rustc checks owner methods/types."""
    errors = require_test_source(path, symbol)
    if owner_kind not in {"impl", "trait"} or not isinstance(owner, str):
        errors.append(f"{path}: invalid contract owner identity")
    return errors


def require_test_source(path: Path, symbol: str) -> list[str]:
    """Check source provenance; rustc/libtest owns Rust syntax and test truth."""
    error = _runtime_source_identity_error(path)
    if error:
        return [error]
    if not path.is_file() or path.suffix != ".rs":
        return [f"{path}: missing exact Rust source"]
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z_]\w*", symbol):
        return [f"{path}: invalid native test symbol"]
    return []


def _ids(items: Any) -> list[str]:
    if not isinstance(items, list):
        return []
    return [item.get("id") for item in items if isinstance(item, dict) and isinstance(item.get("id"), str)]


def validate(trace: dict[str, Any], invariant_manifest: dict[str, Any]) -> list[str]:
    errors: list[str] = []

    if trace.get("schemaVersion") != 2 or trace.get("kind") != "ordivon.runtime-formal-implementation-trace":
        errors.append("trace manifest identity/schema is invalid")
    if trace.get("truthRole") != "traceability-gate-not-mechanized-refinement-proof":
        errors.append("trace manifest must retain the non-refinement truth boundary")

    # Source-body fragment binding is intentionally retired in schema v2.
    encoded = json.dumps(trace, sort_keys=True)
    if "requiredFragments" in encoded:
        errors.append("schema v2 must not bind source-code body fragments")

    formal = trace.get("formalSpecification", {})
    if not isinstance(formal, dict):
        errors.append("formalSpecification must be an object")
        formal = {}
    for path_key, digest_key in (("modulePath", "moduleSha256"), ("configPath", "configSha256")):
        relative = formal.get(path_key)
        expected = formal.get(digest_key)
        if not isinstance(relative, str) or not isinstance(expected, str):
            errors.append(f"formalSpecification lacks {path_key}/{digest_key}")
            continue
        path = ROOT / relative
        identity_error = _runtime_source_identity_error(path)
        if identity_error:
            if "escapes Runtime source" in identity_error:
                errors.append(f"formal source escapes Runtime source: {relative}")
            else:
                errors.append(f"formal source {identity_error}: {relative}")
            continue
        if not path.is_file():
            errors.append(f"formal source missing: {relative}")
            continue
        observed = sha256(path)
        if observed != expected:
            errors.append(f"formal source drift: {relative}: expected {expected}, observed {observed}")

    config = formal.get("configPath")
    if isinstance(config, str) and (ROOT / config).is_file():
        model_claims = formal.get("modelBindings", [])
        claimed = (
            {
                item["symbol"]
                for item in model_claims
                if isinstance(item, dict) and item.get("kind") == "invariant" and isinstance(item.get("symbol"), str)
            }
            if isinstance(model_claims, list)
            else set()
        )
        try:
            errors.extend(check_tlc_config_obligations((ROOT / config).read_text(encoding="utf-8"), claimed))
        except (OSError, UnicodeError) as error:
            errors.append(f"TLC config unreadable: {error}")

    model_bindings = formal.get("modelBindings", [])
    model_ids = _ids(model_bindings)
    if len(model_ids) != len(set(model_ids)):
        errors.append("formal model binding IDs are not unique")
    if set(model_ids) != REQUIRED_MODEL_BINDINGS:
        errors.append(
            f"formal model binding set drift: expected {sorted(REQUIRED_MODEL_BINDINGS)}, observed {sorted(model_ids)}"
        )
    module_path = ROOT / str(formal.get("modulePath", ""))
    module = module_path.read_text(encoding="utf-8") if module_path.is_file() else ""
    for binding in model_bindings if isinstance(model_bindings, list) else []:
        if not isinstance(binding, dict):
            errors.append("formal model binding must be an object")
            continue
        symbol = binding.get("symbol")
        kind = binding.get("kind")
        if kind not in {"transition", "invariant"} or not isinstance(symbol, str):
            errors.append(f"invalid formal model binding: {binding!r}")
            continue
        binding_id = binding.get("id")
        # A named formal obligation must denote its exact TLA operator, not
        # merely any operator found in the same checked model.
        if isinstance(binding_id, str) and binding_id != f"RuntimeDispatch.{symbol}":
            errors.append(f"formal model binding identity drift: {binding_id!r} cannot bind {symbol!r}")
        expected_kind = "transition" if binding_id == "RuntimeDispatch.Dispatch" else "invariant"
        if kind != expected_kind:
            errors.append(f"formal model binding type drift: {binding_id!r}: expected {expected_kind}, observed {kind}")
        if not re.search(rf"(?m)^\s*{re.escape(symbol)}\s*==", module):
            errors.append(f"formal symbol missing from module: {symbol!r}")

    invariants = {item.get("id"): item for item in invariant_manifest.get("invariants", []) if isinstance(item, dict)}
    conditional_refs = {
        f"{item['path']}::{item['symbol']}"
        for item in trace.get("conditionalAcceptanceTests", [])
        if isinstance(item, dict) and isinstance(item.get("path"), str) and isinstance(item.get("symbol"), str)
    }
    declared_always_on = {
        f"{test['path']}::{test['symbol']}"
        for test in trace.get("provingTests", [])
        if isinstance(test, dict) and isinstance(test.get("path"), str) and isinstance(test.get("symbol"), str)
    }
    runtime_bindings = trace.get("runtimeInvariantBindings", [])
    runtime_ids = _ids(runtime_bindings)
    if not isinstance(runtime_bindings, list) or len(runtime_ids) != len(set(runtime_ids)):
        errors.append("Runtime invariant binding IDs are invalid or duplicated")
    if set(runtime_ids) != REQUIRED_RUNTIME_INVARIANT_BINDINGS:
        errors.append(
            f"Runtime invariant binding set drift: expected {sorted(REQUIRED_RUNTIME_INVARIANT_BINDINGS)}, "
            f"observed {sorted(set(runtime_ids))}"
        )
    for binding in runtime_bindings if isinstance(runtime_bindings, list) else []:
        if not isinstance(binding, dict):
            errors.append("Runtime invariant binding must be an object")
            continue
        item = invariants.get(binding.get("id"))
        if item is None:
            errors.append(f"Runtime invariant missing: {binding.get('id')}")
            continue
        if item.get("name") != binding.get("name"):
            errors.append(
                f"Runtime invariant name drift: {binding.get('id')}: expected {binding.get('name')!r}, observed {item.get('name')!r}"
            )
        required_refs = binding.get("requiredProofRefs")
        if (
            not isinstance(required_refs, list)
            or not required_refs
            or any(not isinstance(ref, str) or not ref for ref in required_refs)
        ):
            errors.append(f"Runtime invariant {binding.get('id')} has no required proof references")
            continue
        proofs = set(item.get("proof", []))
        for required in required_refs:
            if required not in declared_always_on:
                errors.append(f"Runtime invariant {binding.get('id')} lacks declared native proving test")
            if required in conditional_refs:
                errors.append(f"Runtime invariant {binding.get('id')} uses conditional opt-in proof")
            if required not in proofs:
                errors.append(f"Runtime invariant {binding.get('id')} lost proof binding {required}")
                continue
            if "::" not in required:
                errors.append(f"Runtime invariant {binding.get('id')} has malformed proof reference {required!r}")
                continue
            path, symbol = required.split("::", 1)
            errors.extend(require_test_source(ROOT / path, symbol))

    seams = trace.get("contractSeams", [])
    seam_ids = _ids(seams)
    if len(seam_ids) != len(set(seam_ids)):
        errors.append("contract seam IDs are not unique")
    if set(seam_ids) != REQUIRED_SEAMS:
        errors.append(f"contract seam set drift: expected {sorted(REQUIRED_SEAMS)}, observed {sorted(seam_ids)}")
    for binding in seams if isinstance(seams, list) else []:
        if not isinstance(binding, dict):
            errors.append("contract seam binding must be an object")
            continue
        if binding.get("symbolKind") != "method":
            errors.append(f"unsupported contract symbolKind for {binding.get('id')}: {binding.get('symbolKind')!r}")
            continue
        relative = binding.get("path")
        owner_kind = binding.get("ownerKind")
        owner = binding.get("owner")
        symbol = binding.get("symbol")
        if not all(isinstance(value, str) for value in (relative, owner_kind, owner, symbol)):
            errors.append(f"contract seam {binding.get('id')} has incomplete owner identity")
            continue
        errors.extend(require_contract_source(ROOT / relative, owner_kind, owner, symbol))
        try:
            native_contract_expected(binding)
        except ValueError as error:
            errors.append(str(error))

    supporting = trace.get("supportingContracts", [])
    supporting_ids = _ids(supporting)
    if len(supporting_ids) != len(set(supporting_ids)):
        errors.append("supporting contract IDs are not unique")
    if set(supporting_ids) != REQUIRED_SUPPORTING_CONTRACTS:
        errors.append(
            f"supporting contract set drift: expected {sorted(REQUIRED_SUPPORTING_CONTRACTS)}, observed {sorted(supporting_ids)}"
        )
    for binding in supporting if isinstance(supporting, list) else []:
        if not isinstance(binding, dict):
            errors.append("supporting contract binding must be an object")
            continue
        relative = binding.get("path")
        owner_kind = binding.get("ownerKind")
        owner = binding.get("owner")
        symbol = binding.get("symbol")
        if binding.get("symbolKind") != "method" or not all(
            isinstance(value, str) for value in (relative, owner_kind, owner, symbol)
        ):
            errors.append(f"supporting contract {binding.get('id')} has incomplete owner identity")
            continue
        errors.extend(require_contract_source(ROOT / relative, owner_kind, owner, symbol))
        try:
            native_contract_expected(binding)
        except ValueError as error:
            errors.append(str(error))

    tests = trace.get("provingTests", [])
    test_ids = _ids(tests)
    if len(test_ids) != len(set(test_ids)):
        errors.append("proving test IDs are not unique")
    if set(test_ids) != REQUIRED_TESTS:
        errors.append(f"proving test set drift: expected {sorted(REQUIRED_TESTS)}, observed {sorted(test_ids)}")
    known_targets = REQUIRED_SEAMS | REQUIRED_SUPPORTING_CONTRACTS | REQUIRED_MODEL_BINDINGS
    proved: set[str] = set()
    for binding in tests if isinstance(tests, list) else []:
        if not isinstance(binding, dict):
            errors.append("proving test binding must be an object")
            continue
        relative = binding.get("path")
        symbol = binding.get("symbol")
        if not isinstance(relative, str) or not isinstance(symbol, str):
            errors.append(f"proving test {binding.get('id')} has incomplete symbol identity")
            continue
        errors.extend(require_test_source(ROOT / relative, symbol))
        if f"{relative}::{symbol}" in conditional_refs:
            errors.append(f"proving test {binding.get('id')} is conditional opt-in evidence")
        targets = binding.get("proves", [])
        if not isinstance(targets, list) or not targets:
            errors.append(f"proving test {binding.get('id')} has no proves bindings")
            continue
        for target in targets:
            if target not in known_targets:
                errors.append(f"proving test {binding.get('id')} references unknown target {target!r}")
            elif isinstance(target, str):
                proved.add(target)

    # Disjoint evidence roles: existence of a conditional physical test does not
    # count toward always-on implementation witnesses or model refinement.
    conditional = trace.get("conditionalAcceptanceTests", [])
    conditional_ids = _ids(conditional)
    if len(conditional_ids) != len(set(conditional_ids)) or set(conditional_ids) != REQUIRED_OPT_IN_TESTS:
        errors.append("conditional acceptance test set drift")
    for binding in conditional if isinstance(conditional, list) else []:
        if not isinstance(binding, dict):
            errors.append("conditional acceptance binding must be an object")
            continue
        relative = binding.get("path")
        symbol = binding.get("symbol")
        if binding.get("evidenceMode") != "physical-opt-in" or not all(
            isinstance(value, str) for value in (relative, symbol)
        ):
            errors.append(f"conditional acceptance {binding.get('id')} lost opt-in evidence type")
            continue
        errors.extend(require_test_source(ROOT / relative, symbol))

    for seam in REQUIRED_SEAMS:
        if seam not in proved:
            errors.append(f"contract seam lacks proving test binding: {seam}")
    for contract in REQUIRED_SUPPORTING_CONTRACTS:
        if contract not in proved:
            errors.append(f"supporting contract lacks proving test binding: {contract}")
    for model in REQUIRED_MODEL_BINDINGS - {"RuntimeDispatch.Dispatch"}:
        if model not in proved:
            errors.append(f"formal safety property lacks proving test binding: {model}")

    non_claims = trace.get("nonClaims", [])
    if not isinstance(non_claims, list) or not any(
        isinstance(item, str) and "not a mechanized refinement proof" in item for item in non_claims
    ):
        errors.append("trace manifest lost explicit refinement non-claim")

    errors.extend(validate_pg_witnesses(trace))
    return errors


# Build/toolchain inputs outside the Runtime source subtree can invalidate a
# Runtime proof witness just as Runtime-owned Rust input can. This is a bounded
# Git read-set guard, NOT complete build/runtime dependency qualification.
_ROOT_BUILD_INPUTS = frozenset(
    {
        "Cargo.toml",
        "Cargo.lock",
        "rust-toolchain",
        "rust-toolchain.toml",
        "mise.toml",
        "mise.lock",
    }
)


# Cargo/rustup/mise may resolve inputs in ancestors between the owner root
# and repository root, even when those paths did not exist at the base cut.
# Keep one scope for both change projection and physical checkout checks.
_ANCESTOR_BUILD_INPUTS = frozenset(
    prefix + name for prefix in ("", "services/") for name in _ROOT_BUILD_INPUTS
)
_ANCESTOR_CARGO_DIRS = (".cargo", "services/.cargo")


def _ancestor_build_input(path: str) -> bool:
    return path in _ANCESTOR_BUILD_INPUTS or any(
        path == directory or path.startswith(directory + "/")
        for directory in _ANCESTOR_CARGO_DIRS
    )


def _exact_source_git_environment() -> dict[str, str]:
    """Bind Git to the explicit checkout and literal ancestry, not parent overrides."""
    import os

    # Same native Git semantics as tools/repo/source_history_legos.py:
    # inherited GIT_WORK_TREE/GIT_DIR/GIT_INDEX_FILE/config may redirect source.
    # Disable local graft ancestry and replacement semantics in child processes.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_GRAFT_FILE"] = os.devnull
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    return env


def _native_libtest_depfile_receipt(executable: Path, source_head: str) -> dict[str, Any]:
    """Join one Cargo-selected libtest executable's rustc depfile to exact Git blobs.

    This is SOURCE evidence, not a complete build-input/readset proof. Fail
    closed on ambiguous, escaped, untracked or changed physical inputs.
    """
    import os
    import shlex
    import subprocess

    if not re.fullmatch(r"[0-9a-f]{40}", source_head):
        raise ValueError("compiler depfile requires exact Git SourceCut")
    if not executable.is_file() or executable.is_symlink():
        raise ValueError("compiler libtest executable must be a regular file")
    if not executable.name.startswith("ordivon_runtime_core-"):
        raise ValueError("compiler libtest target identity mismatch")
    depfile = Path(str(executable) + ".d")
    if not depfile.is_file() or depfile.is_symlink():
        raise ValueError("compiler libtest depfile missing or aliased")
    contents = depfile.read_text(encoding="utf-8")
    lines = contents.splitlines()
    if len(lines) < 4 or not lines[0].startswith(str(depfile) + ": "):
        raise ValueError("compiler depfile target/format mismatch")
    first_sources = shlex.split(lines[0].split(": ", 1)[1])
    second = [line for line in lines[1:] if line.startswith(str(executable) + ": ")]
    if len(second) != 1 or shlex.split(second[0].split(": ", 1)[1]) != first_sources:
        raise ValueError("compiler depfile libtest target/readset mismatch")
    if not first_sources or len(first_sources) != len(set(first_sources)) or len(first_sources) > 4096:
        raise ValueError("compiler depfile source cardinality invalid")
    # Cargo's parse_rustc_dep_info recognizes '# env-dep:' separately
    # from file rules. Qualify the one observed PG source-build dependency
    # against the actual checkout, rather than silently dropping comments.
    # Unreviewed environment variables remain UNKNOWN; do not leak values.
    compiler_environment = {}
    phony_rules = []
    for line in lines[1:]:
        if not line or line.startswith(str(executable) + ": "):
            continue
        if line.startswith("# env-dep:"):
            name, separator, value = line.removeprefix("# env-dep:").partition("=")
            if (
                name != "CARGO_MANIFEST_DIR"
                or not separator
                or name in compiler_environment
                or value != str(ROOT.resolve(strict=True) / "crates/ordivon-runtime-core")
            ):
                raise ValueError("compiler environment dependency unqualified")
            compiler_environment[name] = hashlib.sha256(value.encode("utf-8")).hexdigest()
        else:
            phony_rules.append(line)
    if sorted(phony_rules) != sorted(f"{source}:" for source in first_sources):
        raise ValueError("compiler depfile phony source rules disagree")
    # rustc -Z binary-dep-depinfo is not assumed: generated sources/build.rs,
    # toolchain and dynamic directory membership remain independent obligations.
    repo = ROOT.parents[1]
    rows = {}
    raw_paths_by_git_path = {}
    for name in first_sources:
        if "\\" in name:
            raise ValueError("compiler dependency outside accepted Runtime source")
        if os.path.isabs(name):
            # rustc records absolute include_str! input when Cargo's
            # package manifest directory was embedded in the expression.
            # Only the exactly bound current package, with no lexical
            # alias/parent traversal, is an admissible absolute input.
            package = ROOT.resolve(strict=True) / "crates/ordivon-runtime-core"
            if (
                "CARGO_MANIFEST_DIR" not in compiler_environment
                or not name.startswith(str(package) + "/")
                or name != os.path.normpath(name)
            ):
                raise ValueError("compiler absolute dependency outside qualified package")
            relative = str(Path(name).relative_to(ROOT.resolve(strict=True)))
        elif name.startswith("crates/"):
            relative = os.path.normpath(name)
        else:
            raise ValueError("compiler dependency outside accepted Runtime source")
        if "services/runtime/" + relative == PG_WAKE_V2_OPERATOR_MIGRATION:
            raise ValueError("operator-managed migration is outside Rust compiler witness authority")
        absolute = ROOT / relative
        # The native dispatcher binds these two committed unit files with
        # include_bytes!. They are real compiler inputs, not arbitrary
        # packaging-tree dependencies. Keep all existing alias/blob checks.
        packaged_dispatcher_units = {
            "packaging/systemd/ordivon-runtime-pg-release-dispatch.timer",
            "packaging/systemd/ordivon-runtime-pg-release-dispatch.service",
        }
        if (
            not (
                relative.startswith("crates/")
                or relative in packaged_dispatcher_units
                # Match the exact source-relative include_str! spelling, not
                # arbitrary aliases of the shared Runtime wake migration.
                or name == (
                    "crates/ordivon-runtime-core/src/pg_admission/live_pg_tests/"
                    "../../../../../sql/pg_wake_v1.sql"
                )
            )
            or not absolute.is_file()
            or absolute.is_symlink()
        ):
            raise ValueError("compiler dependency absent or outside Runtime source")
        canonical_absolute = ROOT.resolve(strict=True) / relative
        # Resolve the original spelling as well as its normalized path.
        # Otherwise a symlink before ".." can be erased by normpath.
        try:
            raw_absolute = Path(name) if os.path.isabs(name) else ROOT / name
            if absolute.resolve(strict=True) != canonical_absolute or raw_absolute.resolve(strict=True) != canonical_absolute:
                raise ValueError("compiler source path alias")
        except OSError as error:
            raise ValueError("compiler dependency absent or path alias") from error
        git_path = "services/runtime/" + relative.replace(os.sep, "/")
        found = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), "ls-tree", source_head, "--", git_path],
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
            env=_exact_source_git_environment(),
        ).stdout.rstrip("\n")
        parts = found.split("\t", 1)
        if len(parts) != 2 or parts[1] != git_path:
            raise ValueError("compiler dependency missing at Git SourceCut")
        header = parts[0].split()
        if len(header) != 3 or header[0] not in {"100644", "100755"} or header[1] != "blob":
            raise ValueError("compiler Git dependency is not a regular blob")
        committed = subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(repo), "show", f"{source_head}:{git_path}"],
            timeout=20,
            env=_exact_source_git_environment(),
        )
        if hashlib.sha256(absolute.read_bytes()).digest() != hashlib.sha256(committed).digest():
            raise ValueError("compiler dependency physical/Git blob mismatch")
        spellings = raw_paths_by_git_path.setdefault(git_path, [])
        if spellings:
            # One exact absolute/relative pair is an observed rustc
            # include_str representation, not a second source. Both
            # spellings independently passed physical and Git blob checks.
            # Unreviewed alias multiplicities and conflicting blobs fail.
            if (
                len(spellings) != 1
                or os.path.isabs(spellings[0]) == os.path.isabs(name)
                or rows[git_path] != header[2]
            ):
                raise ValueError("compiler depfile source path normalization collision")
        spellings.append(name)
        rows[git_path] = header[2]
    canonical = json.dumps(sorted(rows.items()), separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    aliases = {path: sorted(names) for path, names in raw_paths_by_git_path.items() if len(names) > 1}
    return {
        "sourceHead": source_head,
        "executableSha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
        "depfileSha256": hashlib.sha256(contents.encode("utf-8")).hexdigest(),
        "sourceGitBlobsDigest": hashlib.sha256(canonical).hexdigest(),
        "compilerEnvironmentDigest": _native_execution_context_digest(compiler_environment),
        "compilerEnvironmentNames": sorted(compiler_environment),
        "rawSourcePathCount": len(first_sources),
        "canonicalAliasPaths": sorted(aliases),
        "compilerSourceAliasDigest": _native_execution_context_digest(aliases),
        "sourcePaths": sorted(rows),
        "scope": "one-cargo-libtest-rustc-depfile; external/build/dynamic-completeness-UNKNOWN",
        "proofReuseAdmissible": False,
    }


def _qualify_current_compiler_readset(source_head: str, profile: str = "legacy") -> dict[str, Any]:
    """Reuse the existing Cargo artifact selector for one bound libtest depfile."""
    import os
    import subprocess

    target = os.environ.get("CARGO_TARGET_DIR", "")
    fds: tuple[int, ...] = ()
    if target.startswith("/proc/self/fd/") and target.rsplit("/", 1)[1].isdigit():
        fd = int(target.rsplit("/", 1)[1])
        os.fstat(fd)
        fds = (fd,)
    result = subprocess.run(
        [
            "cargo",
            "test",
            "--offline",
            "--locked",
            "-p",
            "ordivon-runtime-core",
            "--no-default-features",
            "--features",
            NATIVE_PROFILE_FEATURES[profile],
            "--lib",
            "--no-run",
            "--message-format=json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
        env={**_exact_source_git_environment(), "CARGO_TERM_COLOR": "never"},
        pass_fds=fds,
    )
    if result.returncode:
        raise ValueError("native compiler artifact selection failed")
    artifact = _native_cargo_test_artifact(result.stdout, profile)
    expected = (ROOT / "crates/ordivon-runtime-core/src/lib.rs").resolve(strict=True)
    if Path(artifact["target"]["src_path"]).resolve(strict=True) != expected:
        raise ValueError("Cargo selected unexpected libtest source")
    binary = Path(artifact["executable"])
    expected_root = Path(target or str(ROOT / "target")).resolve(strict=True)
    if not binary.resolve(strict=True).is_relative_to(expected_root):
        raise ValueError("Cargo libtest artifact outside target directory")
    receipt = _native_libtest_depfile_receipt(binary, source_head)
    receipt["implementationProfile"] = profile
    if _qualified_native_source_head() != source_head:
        raise ValueError("compiler source changed during Cargo artifact selection")
    return receipt


def project_proving_test_source_readsets(
    trace: dict[str, Any],
    invariant_manifest: dict[str, Any],
    compiler_inputs: set[str] | None = None,
    *,
    source_cut: str | None = None,
    profile: str = "legacy",
) -> dict[str, Any]:
    """Project Runtime-owned source readsets without making an impact decision.

    This is the natural-owner evidence half of incremental verification. It
    names positive source dependencies consumed by each existing proving test.
    The readsets are deliberately NOT claimed complete: compiler dep-info can
    add positive edges, but dynamic/build/environment closure remains unknown.
    """

    prefix = "services/runtime/"

    def owned(relative: str) -> str:
        if (
            not isinstance(relative, str)
            or not relative
            or (
                Path(relative).is_absolute()
                or any(part in {"", ".", ".."} for part in relative.split("/"))
                or "\\" in relative
            )
        ):
            raise ValueError("non-canonical Runtime source dependency")
        return prefix + relative

    common = {
        owned("formal/RuntimeDispatchR1.trace-r1.json"),
        owned("planning/invariants-r1.json"),
        owned("scripts/verify_formal_trace.py"),
        owned("scripts/tests/test_formal_trace.py"),
        owned("mise.toml"),
        # The actual Cargo --locked workspace invocation consumes these
        # positive build inputs even though rustc dep-info only names the
        # selected libtest source files. This is deliberately conservative:
        # the workspace lock/manifest may affect resolution without changing
        # a particular compiled witness's behavior.
        owned("Cargo.lock"),
        owned("Cargo.toml"),
        owned("rust-toolchain.toml"),
        owned("crates/ordivon-runtime-core/Cargo.toml"),
        owned("crates/ordivon-runtime-mcp/Cargo.toml"),
        # The formal model evidence is consumed through the pinned TLC runner.
        # These shared checker inputs are distinct from individual Rust witnesses.
        owned("formal/toolchain.lock.json"),
        owned("scripts/tla-formal"),
        owned("scripts/tests/test_tla_formal_external_jar.py"),
        owned(trace["formalSpecification"]["modulePath"]),
        owned(trace["formalSpecification"]["configPath"]),
    }
    if profile == "legacy":
        for item in invariant_manifest.get("invariants", []):
            if item.get("id") in REQUIRED_RUNTIME_INVARIANT_BINDINGS:
                for ref in item.get("proof", []):
                    if isinstance(ref, str) and "::" in ref:
                        common.add(owned(ref.split("::", 1)[0]))

    selected = native_profile_trace(trace, profile)
    carriers = {
        item["id"]: owned(item["path"])
        for key in ("contractSeams", "supportingContracts")
        for item in selected[key]
    }
    readsets: dict[str, set[str]] = {}
    witnesses = selected["provingTests"]
    if profile == "pg":
        witnesses = [*witnesses, *selected["conditionalAcceptanceTests"]]
    for witness in witnesses:
        files = set(common)
        files.add(owned(witness["path"]))
        targets = witness["modelRelations"] if profile == "pg" else witness["proves"]
        files.update(carriers[target] for target in targets if target in carriers)
        if profile == "pg" and witness["evidenceMode"] == "physical-opt-in":
            files.update(owned(path) for path in (
                "scripts/pg_disposable_physical.py",
                "scripts/tests/test_pg_physical_verification_contract.py",
                "scripts/tests/test_pg_disposable_physical.py",
            ))
        readsets[witness["id"]] = files

    if compiler_inputs is not None:
        if not isinstance(compiler_inputs, set) or any(
            not isinstance(path, str)
            or not path.startswith(prefix)
            or path.startswith("/")
            or "\\" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
            for path in compiler_inputs
        ):
            raise ValueError("compiler inputs must be normalized Runtime Git source paths")
        if PG_WAKE_V2_OPERATOR_MIGRATION in compiler_inputs:
            raise ValueError("operator-managed migration cannot qualify as a Rust compiler input")
        # One common Cargo libtest binary hosts all named Rust witnesses.
        # This establishes additional positive source edges only.
        for files in readsets.values():
            files.update(compiler_inputs)

    evidence: dict[str, Any] = {
        "kind": "ordivon.source-readset-evidence",
        "implementationProfile": profile,
        "truthRole": "runtime-owner-source-readsets-not-proof-or-consumer-authority",
        "scopePrefix": prefix,
        "items": [
            {
                "id": "proof:runtime:" + witness_id,
                "sourcePaths": sorted(readset),
                "dependenciesComplete": False,
            }
            for witness_id, readset in sorted(readsets.items())
        ],
        "dependencyQualification": (
            "DECLARED_PLUS_CARGO_POSITIVE_EDGES_NOT_CLOSED"
            if compiler_inputs is not None
            else "RUNTIME_MANIFEST_DECLARED_NOT_CLOSED"
        ),
        "proofReuseAdmissible": False,
        "nonClaims": [
            "Readset evidence names positive Runtime source dependencies only.",
            "dependenciesComplete=false because Rust/build/dynamic/environment closure is not proved.",
            "This evidence does not establish verifier PASS, implementation refinement, installed currentness, or domain acceptance.",
        ],
    }
    if source_cut is not None:
        if not isinstance(source_cut, str) or len(source_cut) not in (40, 64):
            raise ValueError("source readset evidence needs an exact Git object ID")
        if any(ch not in "0123456789abcdef" for ch in source_cut):
            raise ValueError("source readset evidence needs a lowercase hexadecimal Git object ID")
        evidence["sourceCut"] = source_cut
    return evidence


def project_proving_test_source_impact(
    trace: dict[str, Any],
    invariant_manifest: dict[str, Any],
    changed_paths: set[str],
    compiler_inputs: set[str] | None = None,
    *,
    profile: str = "legacy",
) -> dict[str, Any]:
    """Rebuild one Runtime-owned Git-source impact projection, never proof reuse."""

    prefix = "services/runtime/"
    if not isinstance(changed_paths, set) or any(
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or "\\" in path
        or any(part in {"", ".", ".."} for part in path.split("/"))
        for path in changed_paths
    ):
        raise ValueError("impact changed paths must be exact normalized Git paths")

    readset_evidence = project_proving_test_source_readsets(
        trace, invariant_manifest, compiler_inputs, profile=profile
    )
    readsets = {
        item["id"].removeprefix("proof:runtime:"): set(item["sourcePaths"])
        for item in readset_evidence["items"]
    }
    indexed = set().union(*(readsets.values() or [set()]))
    runtime_changed = {path for path in changed_paths if path.startswith(prefix)}
    unindexed = runtime_changed - indexed
    # Root build/toolchain inputs can invalidate the interpretation of every
    # Runtime source witness even when no Runtime-local path has changed.
    crosscutting_assumption_changes = {
        path
        for path in changed_paths
        if _ancestor_build_input(path)
    }
    rows = []
    for witness_id, readset in sorted(readsets.items()):
        hits = sorted(readset & changed_paths)
        standing = (
            "RECHECK_REQUIRED"
            if hits
            else "UNKNOWN"
            if runtime_changed or crosscutting_assumption_changes
            else "REUSE_CANDIDATE"
        )
        rows.append(
            {
                "id": witness_id,
                "standing": standing,
                "matchedChangedPaths": hits,
                "declaredReadSet": sorted(readset),
            }
        )
    return {
        "kind": "ordivon.runtime-formal-source-impact",
        "implementationProfile": profile,
        "truthRole": "non-authoritative-exact-git-source-projection",
        "standingByWitness": rows,
        "sourceReadsetEvidence": readset_evidence,
        "unindexedRuntimeChanges": sorted(unindexed),
        "compilerInputQualification": (
            "ONE_CARGO_LIBTEST_POSITIVE_SOURCE_EDGES"
            if compiler_inputs is not None
            else "NOT_OBSERVED"
        ),
        "crosscuttingAssumptionChanges": sorted(crosscutting_assumption_changes),
        "changedPaths": sorted(changed_paths),
        "scope": "Runtime tracked Git source plus declared ancestor build/toolchain assumption guards ONLY; no installed/configured/physical/runtime consumer claims",
        "proofReuseAdmissible": False,
        "nonClaims": [
            "REUSE_CANDIDATE is not proof PASS, implementation refinement, or installed acceptance.",
            "Declared source readsets are not demonstrated complete Rust build/runtime dependency closures.",
            "A no-hit Runtime source change is UNKNOWN even if its path is indexed by another witness; shared Rust callees are not exhaustively indexed.",
            "Changes outside Runtime are outside this projection's verified dependency scope.",
        ] + (
            [
                "SQL_MIGRATION_NOT_IN_COMPILER_INPUTS: "
                f"{PG_WAKE_V2_OPERATOR_MIGRATION} requires independent native migration and transport evidence: "
                "run repo:sql:verify and the Gateway test_native_wake_transport/test_native_wake_producer physical fixtures; "
                "no Rust formal witness coverage is inferred."
            ]
            if PG_WAKE_V2_OPERATOR_MIGRATION in unindexed else []
        ),
    }


def _git_source_changes(base: str, head: str) -> set[str]:
    """Derive exact source deltas from Git itself, not caller-authored changed refs."""
    import re as _re
    import subprocess

    if not all(_re.fullmatch(r"[0-9a-f]{40}", x) for x in (base, head)):
        raise ValueError("impact base/head must be exact 40-hex Git commits")
    repo = ROOT.parents[1]

    env = _exact_source_git_environment()

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        ).stdout

    # A replacement ref can make a nominal commit identify different bytes
    # and even hide a real source delta. Reject it rather than mix identities
    # with Cargo or other subprocesses that may use ordinary Git semantics.
    if git("for-each-ref", "--format=%(refname)", "refs/replace"):
        raise ValueError("impact Git replace refs invalidate exact SourceCut")
    top = Path(git("rev-parse", "--show-toplevel").decode().removesuffix("\n"))
    if top.resolve(strict=True) != repo.resolve(strict=True):
        raise ValueError("impact Git worktree is not the actual source checkout")
    actual_head = git("rev-parse", "HEAD").decode().strip()
    if head != actual_head:
        raise ValueError(f"impact HEAD is not checkout HEAD: {head} != {actual_head}")
    # Git status can hide edited tracked files when the index carries
    # assume-unchanged or skip-worktree bits. Such flags defeat a source
    # currentness claim even when --porcelain reports an empty worktree.
    source_scope = ("services/runtime", *sorted(_ANCESTOR_BUILD_INPUTS), *_ANCESTOR_CARGO_DIRS)
    index_rows = git("ls-files", "-v", "-z", "--", *source_scope)
    if any(not row.startswith(b"H ") for row in index_rows.split(b"\x00") if row):
        raise ValueError("impact Runtime/formal build tracked source has unsafe Git index flags")
    if git("status", "--porcelain", "--untracked-files=normal", "--", *source_scope):
        raise ValueError("impact Runtime/formal build worktree is dirty; Git source is not current checkout")
    for revision in (base, head):
        git("cat-file", "-e", f"{revision}^{{commit}}")
    # This mode measures changes FROM a frozen source cut TO this checkout.
    # Comparing two divergent branch tips incorrectly attributes changes
    # already on the target main branch to the candidate PR; callers needing
    # PR integration impact must compare main against an actual merge tree.
    try:
        git("merge-base", "--is-ancestor", base, head)
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            raise ValueError(
                "impact base must be an ancestor of checkout HEAD; "
                "use exact integration merge-tree source cut for divergent PRs"
            ) from error
        raise
    data = git("diff", "--no-renames", "--name-only", "-z", base, head, "--")
    return {path.decode("utf-8") for path in data.split(b"\x00") if path}


def _qualified_native_source_head() -> str:
    """Use the same frozen Git checkout guards as Runtime source impact.

    Cargo must not elevate a clean-looking checkout with hidden index flags,
    dirty root toolchain inputs or untracked Runtime sources into a witness.
    This checks two observations; it does not claim atomic source immutability.
    """
    import subprocess

    repo = ROOT.parents[1]
    try:
        head = (
            subprocess.check_output(
                ["git", "--no-replace-objects", "-C", str(repo), "rev-parse", "HEAD"],
                stderr=subprocess.PIPE,
                env=_exact_source_git_environment(),
            )
            .decode("ascii")
            .strip()
        )
        _git_source_changes(head, head)
    except (subprocess.CalledProcessError, UnicodeError) as error:
        raise ValueError("native witness Git SourceCut is unavailable") from error
    return head


def _native_witness_name(witness: dict[str, Any], registered: set[str] | frozenset[str]) -> str:
    """Require one compiled name at the declared Runtime-core source module."""
    path, symbol = witness["path"], witness["symbol"]
    prefix = "crates/ordivon-runtime-core/src/"
    if not isinstance(path, str) or not path.startswith(prefix) or not path.endswith(".rs"):
        raise ValueError("unsupported native witness path")
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z_]\w*", symbol):
        raise ValueError("invalid native witness symbol")
    module = path[len(prefix) : -3].replace("/", "::")
    matches = {f"{module}::{symbol}", f"{module}::tests::{symbol}"} & registered
    if len(matches) != 1:
        raise ValueError(f"native test not uniquely registered for {witness['id']}")
    return next(iter(matches))


def _require_native_test_role(
    witness: dict[str, Any],
    registered: set[str] | frozenset[str],
    ignored: set[str] | frozenset[str],
    *,
    require_ignored: bool,
) -> str:
    name = _native_witness_name(witness, registered)
    if (name in ignored) != require_ignored:
        raise ValueError(f"native witness {witness['id']} has invalid ignored/always-on evidence role")
    return name


LIBTEST_LISTED_CASE = re.compile(r"^(\S+): test$", re.M)
LIBTEST_INVENTORY_TOTAL = re.compile(r"^(\d+) tests?, \d+ benchmarks?$", re.M)
LIBTEST_EXECUTED_CASE = re.compile(r"^test (\S+) \.\.\. (.*)$", re.M)


def listed_native_tests(output: str) -> frozenset[str]:
    """Check libtest's own count before selecting or excluding any lane."""
    rows = LIBTEST_LISTED_CASE.findall(output)
    cases = frozenset(rows)
    totals = [int(n) for n in LIBTEST_INVENTORY_TOTAL.findall(output)]
    if not cases or len(cases) != len(rows) or totals != [len(cases)]:
        raise ValueError(
            f"native libtest inventory unqualified: rows={len(rows)} unique={len(cases)} totals={totals}"
        )
    return cases


def exact_test_count(output: str, expected: frozenset[str]) -> int:
    """Require every natively listed test actually pass once, including new modules."""
    # Do not discard failed or ignored rows, or a second, conflicting result.
    observed = LIBTEST_EXECUTED_CASE.findall(output)
    summaries = [line for line in output.splitlines() if line.startswith("test result:")]
    summary = (
        rf"test result: ok\. {len(expected)} passed; 0 failed; 0 ignored; "
        r"\d+ measured; \d+ filtered out; finished in .+"
    )
    if (
        not expected
        or Counter(observed) != Counter((name, "ok") for name in expected)
        or len(summaries) != 1
        or re.fullmatch(summary, summaries[0]) is None
    ):
        raise ValueError(
            f"native libtest result unqualified: expected={len(expected)} observed={len(observed)} summaries={summaries}"
        )
    return len(observed)


def _native_cargo_test_artifact(stdout: str, profile: str = "legacy") -> dict[str, Any]:
    """Select one Cargo-emitted compiler artifact, never guess target/deps names."""
    feature = NATIVE_PROFILE_FEATURES[profile]
    other_features = set(NATIVE_PROFILE_FEATURES.values()) - {feature}
    artifacts = []
    for line in stdout.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        target = row.get("target", {})
        if (
            row.get("reason") == "compiler-artifact"
            and isinstance(target, dict)
            and target.get("name") == "ordivon_runtime_core"
            and target.get("kind") == ["lib"]
            and row.get("profile", {}).get("test") is True
            and feature in row.get("features", [])
            and not other_features.intersection(row.get("features", []))
            and isinstance(row.get("executable"), str)
        ):
            artifacts.append(row)
    if len(artifacts) != 1:
        raise ValueError(f"Cargo must identify exactly one {feature} libtest binary")
    return artifacts[0]


def _native_execution_context_digest(context: dict[str, Any]) -> str:
    """Content identity for captured native build assumptions, not a proof."""
    canonical = json.dumps(context, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"


def _native_cargo_build_environment(env: dict[str, str]) -> dict[str, str]:
    """Observed Cargo/rustc build inputs; not an exhaustive environment closure."""
    keys = {
        "RUSTFLAGS",
        "CARGO_ENCODED_RUSTFLAGS",
        "RUSTDOCFLAGS",
        "CARGO_BUILD_RUSTFLAGS",
        "CARGO_BUILD_RUSTDOCFLAGS",
        "CARGO_BUILD_TARGET",
        "RUSTC",
        "RUSTC_WRAPPER",
        "RUSTC_WORKSPACE_WRAPPER",
        "RUSTUP_TOOLCHAIN",
        "RUSTC_BOOTSTRAP",
        "CARGO_HOME",
    }
    keys.update(
        key
        for key in env
        if key.startswith("CARGO_PROFILE_") or (key.startswith("CARGO_TARGET_") and key.endswith("_RUSTFLAGS"))
    )
    return {key: env.get(key, "") for key in sorted(keys)}


def qualify_native_witnesses(trace: dict[str, Any], profile: str = "legacy") -> dict[str, Any]:
    """Compile once, execute the exact Cargo-provided binary, bind one native receipt.

    The executable and its Cargo target/profile are source-local CODE evidence,
    not a universal environment readset or a Rust-to-TLA refinement proof.
    """
    import os
    import subprocess

    feature = NATIVE_PROFILE_FEATURES[profile]
    cargo = [
        "cargo",
        "test",
        "--offline",
        "--locked",
        "-p",
        "ordivon-runtime-core",
        "--no-default-features",
        "--features",
        feature,
        "--lib",
        "--no-run",
        "--message-format=json",
    ]
    pre_execution_head = _qualified_native_source_head()
    env = _exact_source_git_environment()
    env["CARGO_TERM_COLOR"] = "never"
    # The libtest harness, not a test body's own stdout, owns execution rows.
    env.pop("RUST_TEST_NOCAPTURE", None)
    # Formal profiles register conditional PG witnesses but never run them.
    env.pop("ORDIVON_PG_TEST_DSN", None)
    env.pop("ORDIVON_PG_STAGE_TEST_DSN", None)
    target_dir = env.get("CARGO_TARGET_DIR", str(ROOT / "target"))
    # A Runtime-issued target directory may be an fd-bound path. Preserve it
    # in all child processes, including direct libtest execution.
    fds: tuple[int, ...] = ()
    if target_dir.startswith("/proc/self/fd/") and target_dir.rsplit("/", 1)[1].isdigit():
        fd = int(target_dir.rsplit("/", 1)[1])
        os.fstat(fd)
        fds = (fd,)

    def run(command: list[str], *, timeout: int = 180, workdir: Path = ROOT) -> str:
        result = subprocess.run(
            command,
            cwd=workdir,
            env=env,
            pass_fds=fds,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if result.returncode:
            raise ValueError(f"native witness command failed (exit {result.returncode}): {result.stderr[-350:]}")
        return result.stdout

    def provenance(command: list[str]) -> str:
        return run(command, timeout=20).strip()

    source_head = pre_execution_head
    # Reuse the existing Runtime Git readset guard: this includes indexed root
    # toolchains/.cargo and detects hidden assume-unchanged/skip-worktree flags.
    _git_source_changes(source_head, source_head)

    manifest_path = ROOT / "crates/ordivon-runtime-core/src/lib.rs"
    cargo_json = run(cargo)
    artifact = _native_cargo_test_artifact(cargo_json, profile)
    selected = native_profile_trace(trace, profile)
    if Path(artifact["target"]["src_path"]).resolve() != manifest_path.resolve():
        raise ValueError("Cargo emitted an unexpected test source module")
    test_binary = Path(artifact["executable"])
    if not test_binary.is_file() or not test_binary.resolve().is_relative_to(Path(target_dir).resolve()):
        raise ValueError("Cargo emitted test binary outside its build target")
    binary_before = sha256(test_binary)

    def libtest(*args: str) -> str:
        # Cargo runs each package's tests from the package root.
        return run(
            [str(test_binary), *args],
            workdir=ROOT / "crates/ordivon-runtime-core",
        )

    registered = listed_native_tests(libtest("--list"))
    ignored_names = listed_native_tests(libtest("--ignored", "--list"))
    if not ignored_names <= registered:
        raise ValueError("native ignored inventory outside compiled libtest inventory")
    contract_rows = []
    for binding in [*selected["contractSeams"], *selected["supportingContracts"]]:
        native_name = native_contract_expected(binding)
        if native_name not in registered or native_name in ignored_names:
            raise ValueError(f"compiler-owned contract witness absent/ignored: {native_name}")
        contract_rows.append(
            {
                "id": binding["id"],
                "nativeName": native_name,
                "standing": "COMPILED_TYPED_WITNESS_PASS",
            }
        )

    witness_rows = []
    for witness in selected["provingTests"]:
        name = _require_native_test_role(
            witness,
            registered,
            ignored_names,
            require_ignored=False,
        )
        witness_rows.append(
            {
                "id": witness["id"],
                "nativeName": name,
                "standing": "EXECUTED_PASS",
                **({key: witness[key] for key in ("modelRelations", "scope")} if profile == "pg" else {}),
            }
        )

    opt_in_rows = []
    for witness in selected["conditionalAcceptanceTests"]:
        name = _require_native_test_role(
            witness,
            registered,
            ignored_names,
            require_ignored=True,
        )
        opt_in_rows.append(
            {
                "id": witness["id"],
                "nativeName": name,
                "standing": "COMPILED_IGNORED_NOT_EXECUTED",
                **({key: witness[key] for key in ("modelRelations", "scope", "condition")} if profile == "pg" else {}),
            }
        )

    # Shared contract aliases retain separate evidence rows but execute once.
    expected = frozenset(row["nativeName"] for row in contract_rows + witness_rows)
    if not expected:
        raise ValueError("native witness selection is empty")
    execution = libtest(*sorted(expected), "--exact", "--test-threads=1")
    exact_test_count(execution, expected)

    if sha256(test_binary) != binary_before:
        raise ValueError("compiled libtest executable changed during verification")
    compiler_inputs = _native_libtest_depfile_receipt(test_binary, source_head)
    source_head_after = _qualified_native_source_head()
    if source_head_after != pre_execution_head or source_head_after != source_head:
        raise ValueError("native source checkout HEAD changed during Cargo witnesses")
    rust_env = _native_cargo_build_environment(env)
    cargo_version = provenance(["cargo", "--version"])
    rustc_version = provenance(["rustc", "-vV"])
    cargo_profile = {
        "package": "ordivon-runtime-core",
        "feature": feature,
        "noDefaultFeatures": True,
        "lib": True,
        "locked": True,
        "offline": True,
    }
    # An unchanged executable
    # alone cannot establish unchanged compilation assumptions.
    context = {
        "sourceHead": source_head,
        "cargoVersion": cargo_version,
        "rustcVersionVerbose": rustc_version,
        "buildEnvironment": rust_env,
        "cargoProfile": cargo_profile,
        "compiledTestArtifactSha256": f"sha256:{binary_before}",
        "compiledTestFeatures": sorted(artifact["features"]),
        "compiledTestProfile": artifact["profile"],
        # Bind qualified Git source membership/content, not raw depfile
        # formatting, into the exact proof-evidence identity.
        "compilerSourceReadset": {
            "sourceGitBlobsDigest": compiler_inputs["sourceGitBlobsDigest"],
            "compilerEnvironmentDigest": compiler_inputs["compilerEnvironmentDigest"],
            "compilerSourceAliasDigest": compiler_inputs["compilerSourceAliasDigest"],
            "scope": compiler_inputs["scope"],
        },
    }
    return {
        "kind": "ordivon.runtime-native-test-witness",
        "implementationProfile": profile,
        "truthRole": "scoped-code-test-evidence-not-formal-refinement",
        "executionPlatform": {"os": sys.platform, "machine": platform.machine() or None},
        "libtestExecution": {
            "registeredCount": len(registered),
            "ignoredCount": len(ignored_names),
            "executedNames": sorted(expected),
            "normalizedStdoutSha256": "sha256:" + hashlib.sha256(execution.encode("utf-8")).hexdigest(),
        },
        "witnesses": witness_rows,
        "conditionalOptInWitnesses": opt_in_rows,
        "typedContractWitnesses": contract_rows,
        "sourceHead": source_head,
        "declaredRustInputsClean": True,
        "sourceQualification": "EXACT_GIT_SOURCE_CUT_PRE_AND_POST_NATIVE_CARGO",
        "sourceSnapshotCompleteness": "PRE_POST_NOT_ATOMIC; EXTERNAL_READSET_UNKNOWN",
        "cargoVersion": cargo_version,
        "rustcVersionVerbose": rustc_version,
        "buildEnvironment": rust_env,
        "cargoProfile": cargo_profile,
        "buildQualificationDigest": _native_execution_context_digest(context),
        "buildQualificationScope": "CAPTURED_SOURCE_TOOLCHAIN_FLAGS_PROFILE_ARTIFACT_ONLY",
        "compilerSourceEvidence": compiler_inputs,
        "compiledTestArtifact": {
            "sha256": f"sha256:{binary_before}",
            "byteLength": test_binary.stat().st_size,
            "target": artifact["target"]["name"],
            "sourceModule": str(manifest_path.relative_to(ROOT)),
            "features": sorted(artifact["features"]),
            "profile": artifact["profile"],
        },
        "artifactCurrentness": "OBSERVED_WITHIN_THIS_NATIVE_EXECUTION_ONLY",
        "completeBuildDependencies": "UNKNOWN",
        "proofReuseAdmissible": False,
        "modelToImplementationRefinement": "UNKNOWN",
        "installedCurrentness": "UNKNOWN",
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--native-witnesses", action="store_true")
    parser.add_argument("--native-profile", choices=tuple(NATIVE_PROFILE_FEATURES), default="legacy")
    parser.add_argument("--impact-compiler", action="store_true")
    parser.add_argument("--impact-base", help="exact Git source base SHA")
    parser.add_argument("--impact-head", help="exact Git source HEAD SHA")
    args = parser.parse_args([] if argv is None else argv)
    if bool(args.impact_base) != bool(args.impact_head):
        parser.error("--impact-base and --impact-head must be supplied together")
    if args.impact_compiler and not args.impact_base:
        parser.error("--impact-compiler requires --impact-base and --impact-head")
    if args.native_witnesses and args.impact_base:
        parser.error("--native-witnesses cannot be combined with --impact-base")
    for source in (TRACE, INVARIANTS):
        error = _runtime_source_identity_error(source)
        if error:
            print(f"formal trace: {error}", file=sys.stderr)
            return 1
    try:
        trace = json.loads(TRACE.read_text(encoding="utf-8"))
        invariant_manifest = json.loads(INVARIANTS.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        print(f"formal trace: cannot load manifests: {error}", file=sys.stderr)
        return 1

    errors = validate(trace, invariant_manifest)
    if errors:
        for error in errors:
            print(f"formal trace: {error}", file=sys.stderr)
        return 1

    if args.impact_base:
        try:
            delta = _git_source_changes(args.impact_base, args.impact_head)
            compiler = _qualify_current_compiler_readset(args.impact_head, args.native_profile) if args.impact_compiler else None
            compiler_inputs = set(compiler["sourcePaths"]) if compiler else None
            projection = project_proving_test_source_impact(
                trace,
                invariant_manifest,
                delta,
                compiler_inputs=compiler_inputs,
                profile=args.native_profile,
            )
            projection["sourceReadsetEvidence"] = project_proving_test_source_readsets(
                trace,
                invariant_manifest,
                compiler_inputs,
                source_cut=args.impact_head,
                profile=args.native_profile,
            )
            if compiler:
                projection["compilerEvidence"] = compiler
        except (OSError, ValueError, __import__("subprocess").CalledProcessError) as error:
            print(f"formal source impact: UNKNOWN ({error})", file=sys.stderr)
            return 1
        projection["baseRevision"] = args.impact_base
        projection["headRevision"] = args.impact_head
        print(json.dumps(projection, sort_keys=True))
        return 0

    try:
        receipt = qualify_native_witnesses(trace, args.native_profile)
    except (OSError, ValueError, __import__("subprocess").TimeoutExpired) as error:
        print(f"formal native witness: UNKNOWN ({error})", file=sys.stderr)
        return 1
    if args.native_witnesses:
        print(json.dumps(receipt, sort_keys=True))
    else:
        selected = native_profile_trace(trace, args.native_profile)
        executed = len(selected["provingTests"])
        typed = len(selected["contractSeams"]) + len(selected["supportingContracts"])
        ignored = len(selected["conditionalAcceptanceTests"])
        print(
            f"formal trace: PASS (profile={args.native_profile}, Cargo native {executed}/{executed} executed "
            f"tests, {typed}/{typed} typed seams, {ignored} opt-in ignored; no Rust-to-TLA proof)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
