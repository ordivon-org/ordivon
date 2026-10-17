#!/usr/bin/env python3
from __future__ import annotations

import json
from pathlib import Path
from jsonschema import Draft202012Validator
from validate_packet import validate_packet, negative_snapshot_probe
from validate_render import validate_receipt

ROOT = Path(__file__).resolve().parent
SCHEMAS = ROOT / "schemas"


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_schema(path: Path):
    schema = load(path)
    Draft202012Validator.check_schema(schema)
    return schema


def validate(schema: dict, instance_path: Path):
    instance = load(instance_path)
    Draft202012Validator(schema).validate(instance)
    return instance


def require(condition: bool, message: str):
    if not condition:
        raise AssertionError(message)


def main():
    required = [
        "README.md", "bootstrap-contract.md", "runtime-modes.md", "core-contract.md",
        "hard-verifier.md", "renderer-contract.md", "MIGRATION.md", "ACCEPTANCE.md",
        "validate_packet.py", "validate_render.py", "domain-packs/markets.md",
        "domain-packs/ai-agents-compute.md", "domain-packs/macro-science-politics.md",
        "schemas/research-packet.schema.json", "schemas/thread-state.schema.json",
        "schemas/thread-spec.schema.json", "schemas/render-receipt.schema.json",
        "thread-specs/gulf-oil-risk-premium.json", "thread-specs/us-equity-concentration-fracture.json",
        "examples/example-research-packet.json", "examples/golden-brief-example.md", "examples/anti-patterns.md",
        "acceptance/high-news-20260930/packet.json", "acceptance/high-news-20260930/brief-v52.md",
        "acceptance/high-news-20260930/comparison.md", "acceptance/high-news-20260930/render-receipt.json",
        "acceptance/low-news-synthetic/packet.json", "acceptance/low-news-synthetic/brief-v52.md",
        "acceptance/low-news-synthetic/comparison.md", "acceptance/stale-clock-synthetic/packet.json",
        "acceptance/stale-clock-synthetic/comparison.md", "acceptance/source-conflict-synthetic/packet.json",
        "acceptance/source-conflict-synthetic/comparison.md",
    ]
    for rel in required:
        require((ROOT / rel).is_file(), f"missing required package file: {rel}")

    research_schema = check_schema(SCHEMAS / "research-packet.schema.json")
    check_schema(SCHEMAS / "thread-state.schema.json")
    thread_spec_schema = check_schema(SCHEMAS / "thread-spec.schema.json")
    check_schema(SCHEMAS / "render-receipt.schema.json")

    packet = validate(research_schema, ROOT / "examples/example-research-packet.json")
    validate_packet(packet)
    negative_snapshot_probe(packet)

    gates = [g["gate"] for g in packet["verification"]["gates"]]
    require(len(gates) == 8 and len(set(gates)) == 8, "example packet must contain exactly eight unique hard gates")

    for spec_path in sorted((ROOT / "thread-specs").glob("*.json")):
        spec = validate(thread_spec_schema, spec_path)
        state_names = {s["state"] for s in spec["states"]}
        require(len(state_names) == len(spec["states"]), f"duplicate state in {spec_path.name}")
        for transition in spec["transitions"]:
            require(transition["to"] in state_names, f"unknown transition target {transition['to']} in {spec_path.name}")
            for source in transition["from"]:
                require(source in state_names, f"unknown transition source {source} in {spec_path.name}")
            require(transition["requiresAll"] or transition["requiresAny"], f"unguarded transition in {spec_path.name}: {transition}")

    acceptance_packets = [
        ROOT / "acceptance/high-news-20260930/packet.json",
        ROOT / "acceptance/low-news-synthetic/packet.json",
        ROOT / "acceptance/stale-clock-synthetic/packet.json",
        ROOT / "acceptance/source-conflict-synthetic/packet.json",
    ]
    modes = []
    for packet_path in acceptance_packets:
        p = validate(research_schema, packet_path)
        validate_packet(p)
        modes.append(p["runtimeMode"])

    high_packet = load(ROOT / "acceptance/high-news-20260930/packet.json")
    high_receipt = load(ROOT / "acceptance/high-news-20260930/render-receipt.json")
    validate_receipt(high_packet, high_receipt)

    core = (ROOT / "core-contract.md").read_text(encoding="utf-8")
    require("thread:gulf-oil-risk-premium" not in core, "core contract must not hard-code Gulf thread")
    require("SNAPSHOT" in core, "core must expose snapshot-safe semantics")
    require("1–5%" in core and "95–99%" in core, "core must retain explicit likelihood range endpoints")

    renderer = (ROOT / "renderer-contract.md").read_text(encoding="utf-8")
    require("MUST NOT add" in renderer, "renderer authority boundary missing")
    require("RenderReceipt" in renderer, "renderer must retain a render receipt")

    print(json.dumps({
        "standing": "PASS_DAILY_BRIEF_V52_PACKAGE_VALIDATION",
        "schemaDraft": "2020-12",
        "requiredFiles": len(required),
        "threadSpecs": len(list((ROOT / "thread-specs").glob("*.json"))),
        "hardGates": len(gates),
        "fixtureMode": packet["runtimeMode"],
        "negativeProbe": "PASS_FALSE_DELTA_REJECTED",
        "acceptanceModes": modes,
        "renderReceipt": "PASS",
    }, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
