#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent
RECEIPT_SCHEMA = json.loads((ROOT / "schemas/render-receipt.schema.json").read_text(encoding="utf-8"))


def validate_receipt(packet: dict, receipt: dict) -> None:
    Draft202012Validator(RECEIPT_SCHEMA).validate(receipt)
    if receipt["researchPacketEditionId"] != packet["editionId"]:
        raise ValueError("render receipt binds the wrong ResearchPacket edition")

    universes = {
        "usedEvidenceIds": {x["evidenceId"] for x in packet["evidence"]},
        "usedClaimIds": {x["claimId"] for x in packet["claims"]},
        "usedJudgmentIds": {x["judgmentId"] for x in packet["judgments"]},
        "usedNewsIds": {x["newsId"] for x in packet["newsObjects"]},
    }
    for field, universe in universes.items():
        unknown = set(receipt[field]) - universe
        if unknown:
            raise ValueError(f"{field} contains IDs absent from frozen ResearchPacket: {sorted(unknown)}")

    if receipt["status"] == "PASS" and packet["verification"]["overall"] != "PASS":
        raise ValueError("renderer cannot claim PASS over a non-PASS ResearchPacket")


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: validate_render.py <research-packet.json> <render-receipt.json>", file=sys.stderr)
        return 2
    packet = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    receipt = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    validate_receipt(packet, receipt)
    print(json.dumps({
        "standing": "PASS_RENDER_RECEIPT_V52",
        "editionId": receipt["editionId"],
        "packetEditionId": packet["editionId"],
        "unpacketizedAssertions": receipt["unpacketizedAssertions"],
        "newResearchPerformed": receipt["newResearchPerformed"]
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
