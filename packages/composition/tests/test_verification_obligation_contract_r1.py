from __future__ import annotations

import copy
from itertools import product

import pytest
from verification_fixtures import _binding_set, _digest, _manifest

from ordivon_composition.cognitive_circuit_r1 import CircuitContractError, canonical_digest
from ordivon_composition.verification_obligation_r1 import (
    compile_verification_obligations,
    resolve_verifier_bindings,
    validate_obligation_set,
)


def test_compile_obligations_is_deterministic_and_gate_compatible() -> None:
    manifest = _manifest()
    first = compile_verification_obligations(manifest)
    second = compile_verification_obligations(copy.deepcopy(manifest))

    assert first == second
    assert first["requiredGateIds"] == ["gate:candidate-contract"]
    obligation = first["obligations"][0]
    assert obligation["gateId"] == "gate:candidate-contract"
    assert obligation["requiredStanding"] == "SATISFIED"
    assert obligation["resultKind"] == "ordivon.composition-gate-result"
    assert obligation["circuitRef"] == first["circuitRef"]


def test_obligation_digest_tampering_fails_closed() -> None:
    obligation_set = compile_verification_obligations(_manifest())
    obligation_set["obligations"][0]["guarantee"] = "widened guarantee"

    with pytest.raises(CircuitContractError, match="obligation digest mismatch"):
        validate_obligation_set(obligation_set)


def test_cross_circuit_obligation_is_rejected_even_with_consistent_digests() -> None:
    obligation_set = compile_verification_obligations(_manifest())
    obligation = obligation_set["obligations"][0]
    obligation["circuitRef"] = {
        "id": "circuit:unrelated",
        "digest": _digest("unrelated-circuit"),
    }

    # Both hashes remain self-consistent: integrity is not identity binding.
    obligation_body = dict(obligation)
    del obligation_body["obligationDigest"]
    obligation["obligationDigest"] = canonical_digest(obligation_body)
    set_body = dict(obligation_set)
    del set_body["obligationSetDigest"]
    obligation_set["obligationSetDigest"] = canonical_digest(set_body)

    with pytest.raises(CircuitContractError, match="circuitRef mismatch"):
        validate_obligation_set(obligation_set)


def test_binding_resolution_matches_finite_set_oracle() -> None:
    # Exhaust every combination of optional/required and absent/present
    # bindings for zero through three gates, including mixed gate sets.
    template = _manifest()
    seed = template["gateRequirements"][0]
    for size in range(4):
        for states in product(
            ((False, False), (False, True), (True, False), (True, True)), repeat=size
        ):
            manifest = copy.deepcopy(template)
            manifest["gateRequirements"] = [
                {**seed, "id": f"gate:g{i}", "required": required}
                for i, (required, _) in enumerate(states)
            ]
            obligations = compile_verification_obligations(manifest)
            by_id = {row["gateId"]: row for row in obligations["obligations"]}
            required = {f"gate:g{i}" for i, (r, _) in enumerate(states) if r}
            present = {f"gate:g{i}" for i, (_, b) in enumerate(states) if b}
            binding_set = {
                "schemaVersion": 1,
                "kind": "ordivon.task-local-verifier-binding-set",
                "circuitRef": obligations["circuitRef"],
                "obligationSetDigest": obligations["obligationSetDigest"],
                "bindings": [
                    _binding_set(
                        {
                            "circuitRef": obligations["circuitRef"],
                            "obligationSetDigest": obligations["obligationSetDigest"],
                            "obligations": [by_id[gate]],
                        }
                    )["bindings"][0]
                    for gate in sorted(present, reverse=True)
                ],
                "nonClaims": ["No verification has occurred."],
            }
            result = resolve_verifier_bindings(obligations, binding_set)
            closed = bool(required) and required <= present
            assert result["mechanicalResolution"] is closed, states
            assert result["standing"] == (
                "VERIFIER_BINDINGS_RESOLVED" if closed else "VERIFIER_BINDINGS_OPEN"
            ), states
            assert result["missingRequiredGateIds"] == sorted(required - present)
            assert result["unboundOptionalGateIds"] == sorted(set(by_id) - required - present)
            assert [row["gateId"] for row in result["resolvedBindings"]] == sorted(present)
            assert result["executionAuthorityGranted"] is False
            assert result["domainAcceptanceEstablished"] is False


def test_stale_obligation_set_binding_fails_closed() -> None:
    obligation_set = compile_verification_obligations(_manifest())
    binding_set = _binding_set(obligation_set)
    binding_set["obligationSetDigest"] = _digest("stale-obligation-set")

    with pytest.raises(CircuitContractError, match="stale/different obligation set"):
        resolve_verifier_bindings(obligation_set, binding_set)


def test_binding_obligation_digest_mismatch_fails_closed() -> None:
    obligation_set = compile_verification_obligations(_manifest())
    binding_set = _binding_set(obligation_set)
    binding_set["bindings"][0]["obligationDigest"] = _digest("different-obligation")

    with pytest.raises(CircuitContractError, match="obligation digest mismatch"):
        resolve_verifier_bindings(obligation_set, binding_set)


def test_binding_owner_mismatch_fails_closed() -> None:
    obligation_set = compile_verification_obligations(_manifest())
    binding_set = _binding_set(obligation_set)
    binding_set["bindings"][0]["verifierOwnerId"] = "consumer"

    with pytest.raises(CircuitContractError, match="owner mismatch"):
        resolve_verifier_bindings(obligation_set, binding_set)


def test_binding_cannot_widen_support_scope() -> None:
    obligation_set = compile_verification_obligations(_manifest())
    binding_set = _binding_set(obligation_set)
    binding_set["bindings"][0]["supportScope"] = "all producer and consumer semantics"

    with pytest.raises(CircuitContractError, match="support scope mismatch"):
        resolve_verifier_bindings(obligation_set, binding_set)


def test_unknown_or_duplicate_binding_fails_closed() -> None:
    obligation_set = compile_verification_obligations(_manifest())
    unknown = _binding_set(obligation_set)
    unknown["bindings"][0]["gateId"] = "gate:unknown"

    with pytest.raises(CircuitContractError, match="unknown obligations"):
        resolve_verifier_bindings(obligation_set, unknown)

    duplicate = _binding_set(obligation_set)
    duplicate["bindings"].append(copy.deepcopy(duplicate["bindings"][0]))

    with pytest.raises(CircuitContractError, match="duplicate verifier binding"):
        resolve_verifier_bindings(obligation_set, duplicate)


def test_native_specification_reference_is_bound_but_not_interpreted() -> None:
    obligation_set = compile_verification_obligations(_manifest())
    resolution = resolve_verifier_bindings(
        obligation_set,
        _binding_set(obligation_set, native=True),
    )

    native = resolution["resolvedBindings"][0]["nativeSpecificationRef"]
    assert native is not None
    assert native["id"] == "spec:producer-contract-r1"
    assert resolution["executionAuthorityGranted"] is False


def test_binding_resolution_reuses_the_validated_obligation_index(monkeypatch) -> None:
    import ordivon_composition.verification_obligation_r1 as owner

    obligations = compile_verification_obligations(_manifest())
    bindings = _binding_set(obligations)
    original = owner._unique_by
    scans = []

    def observe(rows, key, label):
        if rows is obligations["obligations"]:
            scans.append(len(rows))
        return original(rows, key, label)

    monkeypatch.setattr(owner, "_unique_by", observe)
    result = resolve_verifier_bindings(obligations, bindings)
    assert result["mechanicalResolution"] is True
    assert result["executionAuthorityGranted"] is False
    assert result["domainAcceptanceEstablished"] is False
    assert scans == [len(obligations["obligations"])]


def test_exact_verifier_binding_survives_compilation_without_an_owner_label() -> None:
    manifest = _manifest()
    gate = manifest["gateRequirements"][0]
    del gate["verifierOwnerId"]
    ref = {"id": "verifier:producer-native-r1", "digest": _digest("producer-native-verifier")}
    gate["verifierRef"] = dict(ref)
    obligations = compile_verification_obligations(manifest)
    gate["verifierRef"]["id"] = "verifier:mutated"
    obligation = obligations["obligations"][0]
    assert obligation["verifierRef"] == ref and "verifierOwnerId" not in obligation
    bindings = _binding_set(obligations)
    verified = resolve_verifier_bindings(obligations, bindings)
    assert "declared verifier" in verified["claimBoundary"]
    resolved = verified["resolvedBindings"][0]
    assert resolved["verifierRef"] == ref and "verifierOwnerId" not in resolved
    assert not verified["executionAuthorityGranted"] and not verified["domainAcceptanceEstablished"]
    for change in [
        {"verifierRef": {**ref, "id": "verifier:other"}},
        {"verifierRef": {**ref, "digest": _digest("other")}},
        {"verifierOwnerId": "producer"},
    ]:
        invalid = copy.deepcopy(bindings)
        invalid["bindings"][0].update(change)
        with pytest.raises(CircuitContractError, match="mismatch"):
            resolve_verifier_bindings(obligations, invalid)
    del bindings["bindings"][0]["verifierRef"]
    with pytest.raises(CircuitContractError, match="schema violation"):
        resolve_verifier_bindings(obligations, bindings)
