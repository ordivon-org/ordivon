"""Exact task-local verifier references and compatibility with labeled v1 records."""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, TypedDict

from .json_evidence import CircuitContractError


class VerifierRef(TypedDict, closed=True):
    id: str
    digest: str


class PinnedVerifier(TypedDict, closed=True):
    verifierRef: VerifierRef


class LegacyVerifier(TypedDict, closed=True):
    verifierOwnerId: str


type Verifier = PinnedVerifier | LegacyVerifier


def declared_verifier(gate: Mapping[str, Any]) -> Verifier:
    """Copy one schema-validated declaration, keeping the two wire forms disjoint."""
    if "verifierRef" in gate:
        ref = gate["verifierRef"]
        return {"verifierRef": {"id": ref["id"], "digest": ref["digest"]}}
    return {"verifierOwnerId": gate["verifierOwnerId"]}


def check_verifier(expected: Mapping[str, Any], actual: Mapping[str, Any], label: str) -> None:
    """A binding always names its provider. A legacy requirement also binds its label."""
    if expected.get("verifierOwnerId") != actual.get("verifierOwnerId"):
        raise CircuitContractError(f"{label} owner mismatch")
    if "verifierRef" in expected and expected["verifierRef"] != actual.get("verifierRef"):
        raise CircuitContractError(f"{label} reference mismatch")


@dataclass(frozen=True)
class SourceVerifier:
    """Identify a single adapter source file. This does not attest execution or dependencies."""

    identifier: str
    source: Path

    def reference(self) -> VerifierRef:
        return {
            "id": self.identifier,
            "digest": "sha256:" + sha256(self.source.read_bytes()).hexdigest(),
        }

    def result_fields(self, gate: Mapping[str, Any]) -> Verifier:
        if "verifierRef" not in gate:
            return declared_verifier(gate)
        return {"verifierRef": self.reference()}

    def add_argument(self, parser: argparse.ArgumentParser) -> None:
        class PrintReference(argparse.Action):
            def __call__(action, parser, namespace, values, option_string=None):
                print(json.dumps(self.reference(), sort_keys=True))
                parser.exit()

        parser.add_argument(
            "--verifier-ref",
            action=PrintReference,
            nargs=0,
            help="Print this adapter's source id and SHA-256 for a verifierRef, then exit",
        )
