#!/usr/bin/env python3
"""Read-only Network v2 capability router.

The caller provides explicit network requirements. The router selects among current compatible
routes but does not mutate networking, grant authority, materialize credentials, or infer task
requirements from natural language.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable, Mapping

NETWORK_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY = NETWORK_ROOT / "config/network-capability-routes.json"


def canonical_digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def load_policy(path: Path = DEFAULT_POLICY) -> dict[str, Any]:
    value = _read_json(path)
    if value.get("schemaVersion") != 1 or value.get("kind") != "ordivon.network-v2.route-policy":
        raise ValueError("network route policy identity mismatch")
    routes = value.get("routes")
    if not isinstance(routes, list) or not routes:
        raise ValueError("network route policy requires routes")
    seen: set[str] = set()
    normalized = []
    for raw in routes:
        if not isinstance(raw, dict):
            raise ValueError("network route must be an object")
        route_id = raw.get("routeId")
        priority = raw.get("priority")
        provides = raw.get("provides")
        readiness = raw.get("readiness")
        provider_profile = raw.get("providerProfileId")
        dependencies = raw.get("requiresReadyRoutes", [])
        if (
            not isinstance(route_id, str) or not route_id or route_id in seen
            or type(priority) is not int or priority < 0
            or not isinstance(provides, list) or not provides
            or any(not isinstance(x, str) or not x or x != x.strip() for x in provides)
            or len(set(provides)) != len(provides)
            or not isinstance(readiness, dict) or not isinstance(readiness.get("kind"), str)
            or (provider_profile is not None and (not isinstance(provider_profile, str) or not provider_profile))
            or not isinstance(dependencies, list)
            or any(not isinstance(x, str) or not x or x != x.strip() for x in dependencies)
            or len(set(dependencies)) != len(dependencies)
        ):
            raise ValueError(f"invalid network route: {route_id!r}")
        seen.add(route_id)
        normalized.append(dict(raw))

    route_ids = {route["routeId"] for route in normalized}
    for route in normalized:
        route_id = route["routeId"]
        dependencies = route.get("requiresReadyRoutes", [])
        unknown = [dep for dep in dependencies if dep not in route_ids]
        if unknown:
            raise ValueError(f"unknown readiness dependency for {route_id}: {unknown}")
        if route_id in dependencies:
            raise ValueError(f"route cannot depend on itself: {route_id}")

    graph = {route["routeId"]: tuple(route.get("requiresReadyRoutes", [])) for route in normalized}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(route_id: str) -> None:
        if route_id in visited:
            return
        if route_id in visiting:
            raise ValueError(f"network route dependency cycle at {route_id}")
        visiting.add(route_id)
        for dependency_id in graph[route_id]:
            visit(dependency_id)
        visiting.remove(route_id)
        visited.add(route_id)

    for route_id in graph:
        visit(route_id)

    return {
        "schemaVersion":1,
        "kind":value["kind"],
        "routes":normalized,
        "nonClaims":value.get("nonClaims", []),
        "policyDigest":canonical_digest(value),
    }


def validate_request(value: Mapping[str, Any], policy: Mapping[str, Any]) -> dict[str, Any]:
    if value.get("schemaVersion") != 1:
        raise ValueError("network route request requires schemaVersion=1")
    request_id=value.get("requestId")
    if not isinstance(request_id, str) or not request_id or request_id != request_id.strip():
        raise ValueError("requestId must be non-empty trimmed text")

    def features(name: str) -> tuple[str, ...]:
        raw=value.get(name, [])
        if not isinstance(raw, list) or any(
            not isinstance(x, str) or not x or x != x.strip() for x in raw
        ):
            raise ValueError(f"{name} must be a list of non-empty trimmed strings")
        if len(set(raw)) != len(raw):
            raise ValueError(f"{name} must not contain duplicates")
        return tuple(raw)

    required=features("requiredFeatures")
    preferred=features("preferredFeatures")
    known={f for route in policy["routes"] for f in route["provides"]}
    unknown=sorted((set(required)|set(preferred))-known)
    if unknown:
        raise ValueError(f"unknown network routing features: {unknown}")

    provider=value.get("providerProfileId")
    if provider is not None and (not isinstance(provider, str) or not provider or provider != provider.strip()):
        raise ValueError("providerProfileId must be null or non-empty trimmed text")
    explicit=value.get("explicitRouteId")
    if explicit is not None and (not isinstance(explicit, str) or not explicit or explicit != explicit.strip()):
        raise ValueError("explicitRouteId must be null or non-empty trimmed text")
    if explicit is not None and explicit not in {r["routeId"] for r in policy["routes"]}:
        raise ValueError(f"unknown explicitRouteId: {explicit}")

    return {
        "schemaVersion":1,
        "requestId":request_id,
        "requiredFeatures":required,
        "preferredFeatures":preferred,
        "providerProfileId":provider,
        "explicitRouteId":explicit,
    }


def _nested_get(value: Mapping[str, Any], dotted: str) -> Any:
    cur: Any=value
    for part in dotted.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur=cur[part]
    return cur


def _verify_local_evidence(path: Path) -> dict[str, Any]:
    script = NETWORK_ROOT / "scripts" / "capability-report.py"
    if not script.is_file():
        return {"valid": False, "standing": "VERIFIER_UNAVAILABLE"}
    proc = subprocess.run(
        [sys.executable, str(script), "verify-local", "--output", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=20,
        check=False,
    )
    return {
        "valid": proc.returncode == 0,
        "standing": "CURRENT_COMMITTED" if proc.returncode == 0 else "EVIDENCE_NOT_CURRENT_COMMITTED",
        "returnCode": proc.returncode,
    }


def probe_route(route: Mapping[str, Any], *, current_kernel: str | None = None) -> dict[str, Any]:
    readiness=route["readiness"]
    kind=readiness["kind"]
    if kind == "systemd-active":
        unit=readiness.get("unit")
        proc=subprocess.run(
            ["/usr/bin/systemctl","is-active","--quiet",str(unit)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False,
        )
        return {"ready":proc.returncode==0,"standing":"READY" if proc.returncode==0 else "UNIT_INACTIVE","unit":unit}
    if kind == "command-json":
        command=readiness.get("command")
        if not isinstance(command, str) or not command.startswith("/") or not Path(command).is_file():
            return {"ready":False,"standing":"READINESS_COMMAND_UNAVAILABLE"}
        source_path=readiness.get("sourcePath")
        if source_path is not None:
            if not isinstance(source_path, str) or not source_path or source_path.startswith("/"):
                return {"ready":False,"standing":"READINESS_SOURCE_INVALID"}
            source=NETWORK_ROOT / source_path
            if not source.is_file():
                return {"ready":False,"standing":"READINESS_SOURCE_UNAVAILABLE"}
            try:
                if source.read_bytes() != Path(command).read_bytes():
                    return {"ready":False,"standing":"READINESS_SOURCE_DRIFT"}
            except OSError:
                return {"ready":False,"standing":"READINESS_SOURCE_UNAVAILABLE"}
        proc=subprocess.run(
            [command], text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, check=False,
        )
        value=None
        try:
            value=json.loads(proc.stdout)
        except json.JSONDecodeError:
            pass
        expected_kind=readiness.get("expectedKind")
        expected_standing=readiness.get("expectedStanding")
        ready=(
            proc.returncode==0 and isinstance(value, dict)
            and value.get("kind")==expected_kind
            and value.get("standing")==expected_standing
        )
        return {
            "ready":ready,
            "standing":"READY" if ready else "OWNER_READINESS_FAILED",
            "ownerKind":value.get("kind") if isinstance(value,dict) else None,
            "ownerStanding":value.get("standing") if isinstance(value,dict) else None,
            "providerSite":value.get("providerSite") if isinstance(value,dict) else None,
            "probeReturnCode":proc.returncode,
        }
    if kind == "evidence-current-kernel":
        path=NETWORK_ROOT / str(readiness.get("evidencePath") or "")
        if not path.is_file():
            return {"ready":False,"standing":"QUALIFICATION_EVIDENCE_UNAVAILABLE"}
        verification=_verify_local_evidence(path)
        if verification.get("valid") is not True:
            return {
                "ready":False,
                "standing":"QUALIFICATION_EVIDENCE_INVALID",
                "evidenceStanding":verification.get("standing"),
                "evidenceVerifierReturnCode":verification.get("returnCode"),
            }
        evidence=_read_json(path)
        evidence_kernel=_nested_get(evidence,"platformEvidence.kernelRelease")
        actual=current_kernel or platform.release()
        claims=readiness.get("requiredClaims", {})
        claims_ok=isinstance(claims,dict) and all(_nested_get(evidence,k)==v for k,v in claims.items())
        if evidence_kernel != actual:
            return {
                "ready":False,
                "standing":"QUALIFICATION_STALE",
                "evidenceStanding":verification.get("standing"),
                "evidenceKernel":evidence_kernel,
                "currentKernel":actual,
                "claimsSatisfied":claims_ok,
            }
        return {
            "ready":bool(claims_ok),
            "standing":"READY" if claims_ok else "QUALIFICATION_CLAIM_MISSING",
            "evidenceStanding":verification.get("standing"),
            "evidenceKernel":evidence_kernel,
            "currentKernel":actual,
            "claimsSatisfied":claims_ok,
        }
    return {"ready":False,"standing":"UNKNOWN_READINESS_KIND"}


def plan(
    request_value: Mapping[str, Any],
    *,
    policy: Mapping[str, Any] | None = None,
    readiness_provider: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    policy=policy or load_policy()
    request=validate_request(request_value, policy)
    required=set(request["requiredFeatures"])
    preferred=set(request["preferredFeatures"])
    explicit=request["explicitRouteId"]
    provider=request["providerProfileId"]
    probe=readiness_provider or probe_route
    route_by_id={route["routeId"]: route for route in policy["routes"]}
    readiness_cache: dict[str, dict[str, Any]] = {}

    def resolve_readiness(route: Mapping[str, Any], stack: tuple[str, ...] = ()) -> dict[str, Any]:
        route_id=str(route["routeId"])
        if route_id in readiness_cache:
            return dict(readiness_cache[route_id])
        if route_id in stack:
            return {
                "ready":False,
                "standing":"DEPENDENCY_ROUTE_CYCLE",
                "dependencyCycle":list((*stack, route_id)),
            }
        try:
            own=dict(probe(route))
        except Exception as exc:
            own={
                "ready":False,
                "standing":"READINESS_PROBE_ERROR",
                "errorType":type(exc).__name__,
            }
        if own.get("ready") is not True:
            readiness_cache[route_id]=own
            return dict(own)

        dependencies=[]
        for dependency_id in route.get("requiresReadyRoutes", []):
            dependency_route=route_by_id.get(dependency_id)
            if dependency_route is None:
                dependency={
                    "routeId":dependency_id,
                    "ready":False,
                    "standing":"DEPENDENCY_ROUTE_UNKNOWN",
                }
            else:
                dependency_readiness=resolve_readiness(dependency_route, (*stack, route_id))
                dependency={
                    "routeId":dependency_id,
                    "ready":dependency_readiness.get("ready") is True,
                    "standing":dependency_readiness.get("standing"),
                }
            dependencies.append(dependency)

        if dependencies and any(dep["ready"] is not True for dep in dependencies):
            combined={
                "ready":False,
                "standing":"DEPENDENCY_ROUTE_NOT_READY",
                "ownerReadiness":own,
                "dependencies":dependencies,
            }
        else:
            combined=dict(own)
            if dependencies:
                combined["dependencies"]=dependencies
        readiness_cache[route_id]=combined
        return dict(combined)

    candidates=[]
    for route in policy["routes"]:
        route_id=route["routeId"]
        if explicit is not None and route_id != explicit:
            continue
        provides=set(route["provides"])
        if not required.issubset(provides):
            continue
        route_provider=route.get("providerProfileId")
        if provider is not None and route_provider != provider:
            continue
        readiness=resolve_readiness(route)
        preferred_matches=sorted(preferred & provides)
        candidates.append({
            "routeId":route_id,
            "priority":route["priority"],
            "providerProfileId":route_provider,
            "provides":route["provides"],
            "preferredMatches":preferred_matches,
            "preferredMatchCount":len(preferred_matches),
            "readiness":readiness,
        })

    ready=[c for c in candidates if c["readiness"].get("ready") is True]
    ready.sort(key=lambda c:(-c["preferredMatchCount"],c["priority"],c["routeId"]))
    selected=ready[0] if ready else None
    standing="SELECTED_ROUTE" if selected else "HOLD_NO_READY_ROUTE"
    return {
        "schemaVersion":1,
        "kind":"ordivon.network-v2.route-plan",
        "standing":standing,
        "requestId":request["requestId"],
        "requestDigest":canonical_digest(dict(request_value)),
        "policyDigest":policy["policyDigest"],
        "selectedRoute":selected,
        "candidates":candidates,
        "nonClaims":[
            "plan-is-not-network-authority",
            "plan-is-not-provider-effect-authority",
            "plan-does-not-mutate-network-state",
        ],
    }


def main() -> int:
    ap=argparse.ArgumentParser()
    sub=ap.add_subparsers(dest="command", required=True)
    catalog=sub.add_parser("catalog")
    catalog.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    plan_p=sub.add_parser("plan")
    plan_p.add_argument("--request", type=Path, required=True)
    plan_p.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    args=ap.parse_args()
    policy=load_policy(args.policy)
    if args.command=="catalog":
        print(json.dumps(policy, sort_keys=True))
        return 0
    request=_read_json(args.request)
    result=plan(request, policy=policy)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["standing"]=="SELECTED_ROUTE" else 3


if __name__=="__main__":
    raise SystemExit(main())
