#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
from typing import Literal, TypedDict

CONTROL_PLANE_UNITS = (
    "ordivon-runtime.service",
    "ordivon-host-v2.service",
)


class UnitObservation(TypedDict):
    state: str
    standing: Literal["OBSERVED", "UNOBSERVED"]
    reason: str
    exitCode: int | None
    nextAction: Literal["NONE", "REOBSERVE_UNIT"]


def _unobserved(reason: str, code: int | None = None) -> UnitObservation:
    return {"state": "unknown", "standing": "UNOBSERVED", "reason": reason,
            "exitCode": code, "nextAction": "REOBSERVE_UNIT"}


def observe_unit(unit: str) -> UnitObservation:
    try:
        completed = subprocess.run(
            ["/usr/bin/systemctl", "is-active", unit],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        return _unobserved("QUERY_TIMEOUT")
    except OSError:
        return _unobserved("QUERY_OS_ERROR")
    state = completed.stdout.strip()
    code = completed.returncode
    if code == 4:
        return _unobserved("UNIT_STATE_UNAVAILABLE", code)
    if code not in (0, 3) or (state == "active" and code != 0):
        return _unobserved("QUERY_FAILED", code)
    if state not in {"active", "reloading", "refreshing", "inactive", "failed",
                     "activating", "deactivating", "maintenance"}:
        return _unobserved("UNRECOGNIZED_STATE", code)
    if (state in {"active", "reloading", "refreshing"}) != (code == 0):
        return _unobserved("QUERY_FAILED", code)
    return {"state": state, "standing": "OBSERVED",
            "reason": "OBSERVED_ACTIVE" if state == "active" else "OBSERVED_NONACTIVE",
            "exitCode": code, "nextAction": "NONE"}


def unit_state(unit: str) -> str:
    """Legacy scalar projection; use observe_unit for observation evidence."""
    return observe_unit(unit)["state"]


def probe_control_plane() -> dict:
    observations = {unit: observe_unit(unit) for unit in CONTROL_PLANE_UNITS}
    units = {unit: observation["state"] for unit, observation in observations.items()}
    healthy = all(state == "active" for state in units.values())
    if healthy:
        standing = "HEALTHY"
    elif any(o["standing"] == "OBSERVED" and o["state"] != "active"
             for o in observations.values()):
        standing = "UNHEALTHY"
    else:
        standing = "UNOBSERVED"
    return {
        "schemaVersion": 1,
        "kind": "ordivon.workstation.linux-service-observer",
        "providerId": "provider/linux-local/service-observer-v1",
        "capabilities": ["capability/service/probe"],
        "units": units,
        "healthy": healthy,
        "standing": standing,
        "observations": observations,
        "mutationAttempted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("probe-control-plane",))
    args = parser.parse_args()
    if args.command == "probe-control-plane":
        print(json.dumps(probe_control_plane(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
