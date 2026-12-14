from __future__ import annotations

import argparse
import json
import subprocess

from python_dependency_contract import INPUTS, ROOT, digest, environment_probe

RECEIPT = ROOT / ".venv" / ".ordivon-materialization.json"
PYTHON = ROOT / ".venv" / "bin" / "python"


def fail(message: str) -> int:
    target = "pnpm bootstrap:python"
    print("Studio Python dependencies are not currently materialized for this Workspace.")
    print(f"- {message}")
    print(f"Run `{target}` once, then replay the intended command.")
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Fail closed unless Studio's existing Python environment matches its exact materialization receipt.")
    parser.parse_args()
    if not PYTHON.is_file():
        return fail("missing .venv/bin/python")
    if not RECEIPT.is_file():
        return fail("missing .venv/.ordivon-materialization.json")
    try:
        receipt = json.loads(RECEIPT.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return fail("materialization receipt is unreadable")
    if (not isinstance(receipt, dict) or type(receipt.get("schemaVersion")) is not int
            or receipt["schemaVersion"] != 1
            or receipt.get("kind") != "ordivon.studio-python-materialization-receipt"):
        return fail("materialization receipt schema is unsupported")
    recorded = receipt.get("inputs")
    if not isinstance(recorded, dict):
        return fail("materialization receipt has no exact input bindings")
    for name in INPUTS:
        current = digest(ROOT / name)
        if recorded.get(name) != current:
            return fail(f"{name} differs from the materialized receipt")
    probe = environment_probe()
    result = subprocess.run([str(PYTHON), "-I", "-c", probe], cwd=ROOT, capture_output=True, text=True, timeout=30, check=False)
    if result.returncode != 0:
        return fail("installed Python package state does not satisfy the expected versions")
    print("studio_python_dependencies=ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
