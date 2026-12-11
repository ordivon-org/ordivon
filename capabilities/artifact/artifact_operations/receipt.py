from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from artifact_core.contracts import FileCommitment
from artifact_core.json_validation import load_json

Producer = Callable[[Path], tuple[dict[str, str], dict[str, Any]]]


def operation_file_fact(path: Path) -> dict[str, Any]:
    return FileCommitment.from_path(path).as_dict()


def expected_file(value: dict[str, Any], label: str) -> Path:
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} must be a file commitment object")
    unknown = set(value) - {"path", "sha256", "name", "size"}
    if unknown:
        raise RuntimeError(f"{label} contains unsupported fields: {sorted(unknown)}")
    if not isinstance(value.get("path"), str) or not isinstance(value.get("sha256"), str):
        raise RuntimeError(f"{label}.path and sha256 are required")
    path = Path(value["path"]).resolve()
    actual = operation_file_fact(path)
    if actual["sha256"] != value["sha256"]:
        raise RuntimeError(f"{label} SHA-256 drift")
    if value.get("name") is not None and value["name"] != actual["name"]:
        raise RuntimeError(f"{label} name drift")
    if value.get("size") is not None and value["size"] != actual["size"]:
        raise RuntimeError(f"{label} size drift")
    return path


def _same_json_value(left: object, right: object) -> bool:
    """Type-sensitive JSON identity; object member order is not semantic."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _same_json_value(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _same_json_value(a, b) for a, b in zip(left, right, strict=True)
        )
    return left == right


def operation_key(operation_kind: str, operation_id: str) -> str:
    return hashlib.sha256(f"{operation_kind}\0{operation_id}".encode()).hexdigest()


def _committed_output_path(opdir: Path, relative: object, label: str) -> Path:
    """Resolve one receipt role/output inside the operation's committed boundary."""
    if not isinstance(relative, str) or not relative:
        raise RuntimeError(f"{label} must be a non-empty relative output path")
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or path == Path("."):
        raise RuntimeError(f"{label} escapes the committed operation path")
    root = opdir.resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        raise RuntimeError(f"{label} escapes the committed operation path")
    return target


class ReceiptFence:
    """Generic exactly-once local commit fence for Artifact operations.

    This class knows operation identity and exact output bytes only. It does not know
    Artifact profiles, builders, verifiers, trust policy, OCI, or Temporal.
    """

    def __init__(self, state_root: Path) -> None:
        self.state_root = state_root.resolve()
        (self.state_root / "operations").mkdir(parents=True, exist_ok=True)
        (self.state_root / "locks").mkdir(parents=True, exist_ok=True)

    def _receipt_view(
        self,
        opdir: Path,
        receipt: dict[str, Any],
        observed: dict[str, dict[str, Any]],
        *,
        replayed: bool,
    ) -> dict[str, Any]:
        # Project the exact byte observations already made under the operation
        # lock. A second unvalidated read is not a stronger evidence claim.
        # Each independent invocation still observes every committed output.
        roles = {role: dict(observed[rel]) for role, rel in receipt["roles"].items()}
        return {
            "schemaVersion": 1,
            "kind": "ordivon.artifact-operation-result",
            "operationKind": receipt["operationKind"],
            "operationId": receipt["operationId"],
            "replayed": replayed,
            "operationDirectory": str(opdir),
            "inputs": receipt["inputs"],
            "roles": roles,
            "metadata": receipt.get("metadata", {}),
        }

    def _verify_receipt(
        self,
        opdir: Path,
        receipt: dict[str, Any],
        operation_kind: str,
        operation_id: str,
        inputs: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        if (
            not isinstance(receipt, dict)
            or type(receipt.get("schemaVersion")) is not int
            or receipt["schemaVersion"] != 1
            or receipt.get("kind") != "ordivon.artifact-operation-receipt"
            or receipt.get("operationKind") != operation_kind
            or receipt.get("operationId") != operation_id
        ):
            raise RuntimeError("committed operation receipt identity mismatch")
        if not _same_json_value(receipt.get("inputs"), inputs):
            raise RuntimeError("operationId reuse attempted with different immutable inputs")
        outputs = receipt.get("outputs")
        roles = receipt.get("roles")
        if not isinstance(outputs, dict) or not outputs:
            raise RuntimeError("committed operation receipt has no outputs")
        if not isinstance(roles, dict) or not roles:
            raise RuntimeError("committed operation receipt has no roles")
        if any(not isinstance(role, str) or not role for role in roles) or set(
            roles.values()
        ) != set(outputs):
            raise RuntimeError("committed receipt role/output binding mismatch")
        for role, relative in roles.items():
            _committed_output_path(opdir, relative, f"receipt role {role}")
        observed: dict[str, dict[str, Any]] = {}
        for relative, expected in outputs.items():
            if not isinstance(expected, dict):
                raise RuntimeError("committed receipt output is not a file fact")
            actual = operation_file_fact(_committed_output_path(opdir, relative, "receipt output"))
            if (
                actual["sha256"] != expected.get("sha256")
                or type(expected.get("size")) is not int
                or actual["size"] != expected.get("size")
            ):
                raise RuntimeError(f"committed operation output drift: {relative}")
            observed[relative] = actual
        return observed

    def run(
        self,
        operation_kind: str,
        operation_id: str,
        inputs: dict[str, Any],
        producer: Producer,
    ) -> dict[str, Any]:
        if not operation_id:
            raise RuntimeError("operationId is required")
        key = operation_key(operation_kind, operation_id)
        operation_root = self.state_root / "operations" / operation_kind
        operation_root.mkdir(parents=True, exist_ok=True)
        final = operation_root / key
        with (self.state_root / "locks" / f"{key}.lock").open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            receipt_path = final / "activity-receipt.json"
            if receipt_path.is_file():
                try:
                    receipt = load_json(receipt_path)
                except (ValueError, UnicodeError, OSError) as error:
                    raise RuntimeError("committed operation receipt unreadable") from error
                observed = self._verify_receipt(
                    final, receipt, operation_kind, operation_id, inputs
                )
                return self._receipt_view(final, receipt, observed, replayed=True)

            if final.exists():
                shutil.rmtree(final)
            final.mkdir(parents=True)
            try:
                roles, metadata = producer(final)
                outputs: dict[str, Any] = {}
                observed: dict[str, dict[str, Any]] = {}
                normalized_roles: dict[str, str] = {}
                for role, relative in roles.items():
                    if not isinstance(role, str) or not role:
                        raise RuntimeError("operation output role must be a non-empty string")
                    output_path = _committed_output_path(
                        final, relative, f"operation output role {role}"
                    )
                    relative_key = Path(relative).as_posix()
                    normalized_roles[role] = relative_key
                    if relative_key not in observed:
                        fact = operation_file_fact(output_path)
                        observed[relative_key] = fact
                        outputs[relative_key] = {
                            key: fact[key] for key in ("sha256", "size", "name")
                        }
                if not outputs:
                    raise RuntimeError("operation producer returned no outputs")
                receipt = {
                    "schemaVersion": 1,
                    "kind": "ordivon.artifact-operation-receipt",
                    "operationKind": operation_kind,
                    "operationId": operation_id,
                    "inputs": inputs,
                    "roles": normalized_roles,
                    "outputs": outputs,
                    "metadata": metadata,
                }
                temporary = final / ".activity-receipt.json.tmp"
                with temporary.open("w") as handle:
                    handle.write(
                        json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False) + "\n"
                    )
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, receipt_path)
                return self._receipt_view(final, receipt, observed, replayed=False)
            except Exception:
                shutil.rmtree(final, ignore_errors=True)
                raise
