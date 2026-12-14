"""Public task-local composition mechanics for Ordivon."""

from .cognitive_circuit_r1 import (
    CircuitContractError,
    canonical_digest,
    compile_manifest,
    evaluate_gate_results,
    validate_gate_result,
    validate_manifest,
)
from .interface_contract_r2 import (
    currentness_standing,
    evaluate_interface,
    evaluate_readback,
)
from .operation_contract_r1 import project_operation
from .readback_qualification import compare_readbacks, explain_readback, qualify_readbacks
from .successor_contract_r1 import (
    compile_successor_contract,
    evaluate_successor_gates,
    validate_successor_contract,
    validate_successor_gate_result,
)
from .verification_obligation_r1 import (
    compile_verification_obligations,
    resolve_verifier_bindings,
    select_source_readset_impacts,
    validate_obligation_set,
)
from .work_readback_impact import select_work_readback_impacts

__all__ = [
    "CircuitContractError",
    "canonical_digest",
    "compile_manifest",
    "compile_successor_contract",
    "compile_verification_obligations",
    "currentness_standing",
    "evaluate_gate_results",
    "evaluate_interface",
    "evaluate_readback",
    "evaluate_successor_gates",
    "compare_readbacks",
    "explain_readback",
    "project_operation",
    "qualify_readbacks",
    "resolve_verifier_bindings",
    "select_source_readset_impacts",
    "select_work_readback_impacts",
    "validate_gate_result",
    "validate_manifest",
    "validate_obligation_set",
    "validate_successor_contract",
    "validate_successor_gate_result",
]
