from __future__ import annotations

import copy

from ordivon_composition.cognitive_circuit_r1 import canonical_digest
from ordivon_composition.verification_obligation_r1 import (
    select_impacted_obligations,
)


def _digest(label: str) -> str:
    return canonical_digest({"fixture": label})


def _manifest(*, required: bool = True) -> dict:
    return {
        "schemaVersion": 1,
        "kind": "ordivon.cognitive-circuit-manifest",
        "circuitId": "circuit:verification-obligation-r1",
        "objectiveRef": {
            "id": "objective:verified-composition",
            "digest": _digest("objective"),
        },
        "methodBindings": [],
        "capabilityBindings": [],
        "stages": [
            {
                "id": "stage:producer",
                "ownerId": "producer",
                "responsibility": "Produce exact bounded output.",
                "dependsOn": [],
                "methodBindings": [],
                "capabilityBindings": [],
                "inputs": ["input"],
                "outputs": ["candidate"],
            },
            {
                "id": "stage:consumer",
                "ownerId": "consumer",
                "responsibility": "Consume only a verified candidate.",
                "dependsOn": ["stage:producer"],
                "methodBindings": [],
                "capabilityBindings": [],
                "inputs": ["candidate"],
                "outputs": ["accepted"],
            },
        ],
        "edges": [
            {
                "id": "edge:producer-consumer",
                "from": {"stageId": "stage:producer", "port": "candidate"},
                "to": {"stageId": "stage:consumer", "port": "candidate"},
                "contractRef": "contract:candidate-r1",
            }
        ],
        "gateRequirements": [
            {
                "id": "gate:candidate-contract",
                "producerStageId": "stage:producer",
                "consumerStageId": "stage:consumer",
                "assumption": "Consumer receives a candidate satisfying contract:candidate-r1.",
                "guarantee": "Producer emits a candidate bound to contract:candidate-r1.",
                "verifierOwnerId": "producer",
                "supportScope": "candidate contract seam only",
                "required": required,
            }
        ],
        "unresolvedAssumptions": [],
        "nonClaims": [
            "Compilation grants no execution authority.",
            "Mechanical closure does not establish domain acceptance.",
        ],
    }


def _binding_set(obligation_set: dict, *, native: bool = False) -> dict:
    obligation = obligation_set["obligations"][0]
    return {
        "schemaVersion": 1,
        "kind": "ordivon.task-local-verifier-binding-set",
        "circuitRef": copy.deepcopy(obligation_set["circuitRef"]),
        "obligationSetDigest": obligation_set["obligationSetDigest"],
        "bindings": [
            {
                "gateId": obligation["gateId"],
                "obligationDigest": obligation["obligationDigest"],
                "verifierOwnerId": obligation["verifierOwnerId"],
                "verifierRef": {
                    "id": "verifier:producer-native-r1",
                    "digest": _digest("producer-native-verifier"),
                },
                "verifierClass": "owner-native",
                "nativeSpecificationRef": (
                    {
                        "id": "spec:producer-contract-r1",
                        "digest": _digest("producer-contract-spec"),
                    }
                    if native
                    else None
                ),
                "supportScope": obligation["supportScope"],
                "nonClaims": ["Binding identifies a verifier; it does not execute or certify it."],
            }
        ],
        "nonClaims": [
            "Bindings are caller-authored and task-local.",
            "This set is not a verifier registry or authority grant.",
        ],
    }


def _impact(*, graph=None, changed=None, unknown=None):
    return select_impacted_obligations(
        authority_refs=["source:runtime", "installed:runtime", "source:host"],
        obligations=graph
        if graph is not None
        else [
            {"id": "proof:runtime", "dependsOn": ["source:runtime"], "dependenciesComplete": True},
            {
                "id": "proof:composite",
                "dependsOn": ["proof:runtime", "installed:runtime"],
                "dependenciesComplete": True,
            },
            {"id": "proof:host", "dependsOn": ["source:host"], "dependenciesComplete": True},
        ],
        changed_refs=changed or [],
        unknown_refs=unknown or [],
    )


def _statuses(projection):
    return {r["id"]: r["standing"] for r in projection["standingByObligation"]}


def _two_gate_manifest() -> dict:
    manifest = _manifest()
    other = copy.deepcopy(manifest["gateRequirements"][0])
    other["id"] = "gate:unrelated-property"
    other["assumption"] = "Separate independent premise."
    other["guarantee"] = "Separate independent guarantee."
    # Independent source/consumer chain; a second Gate on the SAME consumer
    # would not be independent and must be invalidated by #851 scope semantics.
    producer = copy.deepcopy(manifest["stages"][0])
    producer.update(
        id="stage:unrelated-producer",
        ownerId="unrelated-producer",
        responsibility="Produce independent candidate",
        outputs=["independent-candidate"],
    )
    consumer = copy.deepcopy(manifest["stages"][1])
    consumer.update(
        id="stage:unrelated-consumer",
        ownerId="unrelated-consumer",
        responsibility="Consume independent candidate",
        dependsOn=["stage:unrelated-producer"],
        inputs=["independent-candidate"],
    )
    manifest["stages"].extend([producer, consumer])
    edge = copy.deepcopy(manifest["edges"][0])
    edge.update(id="edge:unrelated")
    edge["from"] = {"stageId": producer["id"], "port": "independent-candidate"}
    edge["to"] = {"stageId": consumer["id"], "port": "independent-candidate"}
    manifest["edges"].append(edge)
    other["producerStageId"] = producer["id"]
    other["consumerStageId"] = consumer["id"]
    manifest["gateRequirements"].append(other)
    return manifest
