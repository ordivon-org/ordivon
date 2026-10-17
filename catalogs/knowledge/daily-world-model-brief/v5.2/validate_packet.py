#!/usr/bin/env python3
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent
SCHEMA = json.loads((ROOT / "schemas/research-packet.schema.json").read_text(encoding="utf-8"))
GATE_SET = {
    "prior_state", "temporal", "evidence", "uncertainty",
    "causality", "judgment", "scope", "editorial_rendering",
}
DELTA_TYPES = {"NEW", "UNCHANGED", "STRENGTHENED", "WEAKENED", "REVISED", "REVERSED", "WITHDRAWN"}


class SemanticError(ValueError):
    pass


def semantic_validate(packet: dict) -> None:
    mode = packet["runtimeMode"]
    prior = packet.get("priorState") or {"status": "UNAVAILABLE"}
    if mode == "STATEFUL" and prior.get("status") != "VERIFIED":
        raise SemanticError("STATEFUL requires VERIFIED priorState")

    evidence_ids = {x["evidenceId"] for x in packet["evidence"]}
    claim_ids = {x["claimId"] for x in packet["claims"]}
    judgment_ids = {x["judgmentId"] for x in packet["judgments"]}

    if len(evidence_ids) != len(packet["evidence"]):
        raise SemanticError("duplicate evidenceId")
    if len(claim_ids) != len(packet["claims"]):
        raise SemanticError("duplicate claimId")
    if len(judgment_ids) != len(packet["judgments"]):
        raise SemanticError("duplicate judgmentId")

    for claim in packet["claims"]:
        missing = set(claim["evidenceIds"]) - evidence_ids
        missing |= set(claim.get("contraryEvidenceIds", [])) - evidence_ids
        if missing:
            raise SemanticError(f"claim {claim['claimId']} references missing evidence: {sorted(missing)}")

    for judgment in packet["judgments"]:
        missing = set(judgment["supportingClaimIds"]) - claim_ids
        missing |= set(judgment.get("contraryClaimIds", [])) - claim_ids
        if missing:
            raise SemanticError(f"judgment {judgment['judgmentId']} references missing claims: {sorted(missing)}")
        change = judgment.get("changeType", "NOT_APPLICABLE")
        binding = judgment.get("priorStateBinding")
        if mode == "SNAPSHOT" and (change in DELTA_TYPES or binding is not None):
            raise SemanticError(f"SNAPSHOT forbids cross-edition delta in {judgment['judgmentId']}")
        if change in DELTA_TYPES and not binding:
            raise SemanticError(f"cross-edition change {change} requires priorStateBinding")
        if change in DELTA_TYPES and prior.get("status") != "VERIFIED":
            raise SemanticError(f"cross-edition change {change} requires VERIFIED priorState")

    for news in packet["newsObjects"]:
        missing_claims = set(news["claimIds"]) - claim_ids
        missing_judgments = set(news["judgmentIds"]) - judgment_ids
        if missing_claims or missing_judgments:
            raise SemanticError(f"newsObject {news['newsId']} contains unresolved references")

    for thread in packet["threadEvaluations"]:
        missing_evidence = set(thread.get("guardEvidenceIds", [])) - evidence_ids
        if missing_evidence:
            raise SemanticError(f"thread {thread['threadKey']} references missing guard evidence")
        if thread["transitionStatus"] == "ELIGIBLE":
            if thread["stateOwnerStatus"] != "VERIFIED" or not thread.get("priorState") or not thread.get("proposedState"):
                raise SemanticError(f"eligible transition requires verified state owner and source/target state: {thread['threadKey']}")
            if not thread.get("guardEvidenceIds"):
                raise SemanticError(f"eligible transition requires guard evidence: {thread['threadKey']}")

    gates = packet["verification"]["gates"]
    names = [g["gate"] for g in gates]
    if len(names) != 8 or set(names) != GATE_SET:
        raise SemanticError("verification must contain exactly the eight unique hard gates")
    statuses = {g["status"] for g in gates}
    overall = packet["verification"]["overall"]
    if "FAIL" in statuses and overall != "FAIL":
        raise SemanticError("any failed gate requires verification.overall=FAIL")
    if "UNKNOWN" in statuses and overall == "PASS":
        raise SemanticError("unknown gate cannot yield overall PASS")
    if statuses == {"PASS"} and overall != "PASS":
        raise SemanticError("all-pass gates require overall PASS")


def validate_packet(packet: dict) -> None:
    Draft202012Validator(SCHEMA).validate(packet)
    semantic_validate(packet)


def negative_snapshot_probe(packet: dict) -> None:
    bad = copy.deepcopy(packet)
    bad["judgments"][0]["changeType"] = "STRENGTHENED"
    bad["judgments"][0]["priorStateBinding"] = "invented:prior"
    try:
        validate_packet(bad)
    except SemanticError:
        return
    raise AssertionError("negative probe failed: SNAPSHOT false delta was accepted")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: validate_packet.py <research-packet.json>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    packet = json.loads(path.read_text(encoding="utf-8"))
    validate_packet(packet)
    probe = "NOT_APPLICABLE"
    if packet["runtimeMode"] == "SNAPSHOT" and packet["judgments"]:
        negative_snapshot_probe(packet)
        probe = "PASS_FALSE_DELTA_REJECTED"
    print(json.dumps({
        "standing": "PASS_RESEARCH_PACKET_V52",
        "runtimeMode": packet["runtimeMode"],
        "semanticNegativeProbe": probe
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
