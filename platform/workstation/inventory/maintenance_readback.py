"""Discover scoped native maintenance and invoke one bounded local read, never a write."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import socket
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, NamedTuple

SOURCES = Path(__file__).with_name("sources.json")
IMPLEMENTATION_DIGEST = "sha256:" + hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
TASK = "//platform/workstation:maintenance:readback"
CATEGORIES = ("system", "hardware", "toolchains", "configuration",
              "services", "storage", "compute", "network")
NO_INSTALL = {"MISE_AUTO_INSTALL": "false", "MISE_OFFLINE": "1"}
SYSTEMS = {"win32": "windows", "linux": "linux"}


class Probe(NamedTuple):
    argv: tuple[str, ...]
    codec: str
    claim: str


def digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)
    return "sha256:" + hashlib.sha256(data.encode()).hexdigest()


def scope() -> str:
    if sys.platform == "linux" and "microsoft" in platform.release().lower():
        return "wsl"
    return SYSTEMS.get(sys.platform, "unsupported")


def native_os() -> str:
    return SYSTEMS.get(sys.platform, "unsupported")


def windows(script: str, claim: str) -> Probe:
    # System Windows PowerShell is used for inbox modules; no profile or user script.
    ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
        "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    prelude = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new(); "
    return Probe((str(ps), "-NoProfile", "-NonInteractive", "-Command", prelude + script),
                 "object", claim)


def probe_for(category: str, target: str | None) -> Probe | None:
    current = native_os()
    if current not in {"windows", "linux"}:
        return None
    if category == "toolchains":
        return Probe(("mise", "ls", "--current", "--json"), "tools",
                     "selected_mise_tools_not_running_or_accepted")
    if current == "linux":
        if category == "services" and target:
            return Probe(("/usr/bin/systemctl", "show", "--no-pager",
                          "--property=LoadState,ActiveState,SubState,MainPID,Result", "--", target),
                         "service", "one_systemd_unit_not_service_health")
        return {
            "system": Probe(("/usr/bin/uname", "-r"), "kernel", "current_kernel_not_update_availability"),
            "storage": Probe(("/usr/bin/df", "-B1", "--output=size,used,avail", "/"),
                             "filesystem", "root_filesystem_not_host_vhdx_allocation"),
            "compute": Probe(("/usr/bin/cat", "/proc/meminfo"), "memory",
                             "guest_memory_snapshot_not_host_memory_or_pressure"),
            "network": Probe(("/usr/bin/ip", "-j", "link", "show"), "network",
                             "current_namespace_link_states_not_end_to_end_reachability"),
        }.get(category)
    if category == "services" and target:
        return windows(
            f"$s=Get-CimInstance Win32_Service -Filter \"Name='{target}'\"; "
            "$r=if ($null -eq $s) {@{present=$false}} else "
            "{@{present=$true;state=$s.State;startMode=$s.StartMode;mainPid=[int]$s.ProcessId}}; "
            "$r | ConvertTo-Json -Compress",
            "one_service_visible_to_scm_not_service_health",
        )
    if category == "storage":
        letter = f"'{target}'" if target else "($env:SystemDrive)[0]"
        return windows(
            f"$v=Get-Volume -DriveLetter {letter}; "
            "if ($null -ne $v) {@{letter=[string]$v.DriveLetter;sizeBytes=[long]$v.Size;"
            "availableBytes=[long]$v.SizeRemaining;health=[string]$v.HealthStatus} "
            "| ConvertTo-Json -Compress}",
            "one_windows_volume_not_vhdx_allocation_or_disk_wear",
        )
    if category == "system":
        return windows(
            "$o=Get-CimInstance Win32_OperatingSystem; if ($null -ne $o) "
            "{@{version=$o.Version;build=$o.BuildNumber} | ConvertTo-Json -Compress}",
            "installed_windows_build_not_update_availability",
        )
    if category == "hardware":
        return windows(
            "$v=Get-ItemPropertyValue -LiteralPath "
            "'Registry::HKEY_LOCAL_MACHINE\\HARDWARE\\DESCRIPTION\\System\\BIOS' "
            "-Name BIOSVersion; if ($v) "
            "{@{biosVersion=[string]$v} | ConvertTo-Json -Compress}",
            "reported_bios_version_not_driver_binding_or_functional_acceptance",
        )
    if category == "compute":
        return windows(
            "$o=Get-CimInstance Win32_OperatingSystem; if ($null -ne $o) "
            "{@{totalKiB=[long]$o.TotalVisibleMemorySize;freeKiB=[long]$o.FreePhysicalMemory} "
            "| ConvertTo-Json -Compress}",
            "host_memory_snapshot_not_pressure_or_guest_memory",
        )
    if category == "network":
        return windows(
            "$s=@(Get-NetAdapter | Group-Object Status | Select-Object Name,Count); "
            "@{statusCounts=$s} | ConvertTo-Json -Depth 4 -Compress",
            "visible_windows_adapter_states_not_end_to_end_reachability",
        )
    return None


def capture(argv: tuple[str, ...]) -> tuple[int, str]:
    result = subprocess.run(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", timeout=15, check=False,
        env=os.environ | NO_INSTALL | {"LC_ALL": "C"},
    )
    return result.returncode, result.stdout


def linux_service(text: str) -> dict:
    props = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    if not props.get("LoadState") or not props.get("ActiveState"):
        raise ValueError("missing systemd unit properties")
    present = {"loaded": True, "masked": True, "not-found": False}.get(props["LoadState"])
    return {"present": present, "loadState": props["LoadState"],
            "activeState": props["ActiveState"], "subState": props.get("SubState"),
            "mainPid": int(props["MainPID"]) if props.get("MainPID") else None,
            "result": props.get("Result")}


def decode(codec: str, text: str) -> dict:
    if not text.strip() or len(text) > 131072:
        raise ValueError("empty or oversized native response")
    if codec == "kernel":
        release, = text.strip().splitlines()
        return {"kernelRelease": release}
    if codec == "service":
        return linux_service(text)
    if codec == "filesystem":
        _, sizes = text.strip().splitlines()
        total, used, available = map(int, sizes.split())
        return {"sizeBytes": total, "usedBytes": used, "availableBytes": available}
    if codec == "memory":
        matches = dict(re.findall(r"^(MemTotal|MemAvailable):\s+([0-9]+) kB$", text, re.M))
        return {"totalKiB": int(matches["MemTotal"]), "availableKiB": int(matches["MemAvailable"])}
    data = json.loads(text)
    if codec == "object" and isinstance(data, dict) and data:
        # The only Windows emitters are the closed, field-selecting scripts above.
        return data
    if codec == "network" and isinstance(data, list):
        return {"statusCounts": dict(Counter(row.get("operstate", "UNKNOWN") for row in data))}
    if codec == "tools" and isinstance(data, dict):
        def selector(value: object) -> str | None:
            return value if isinstance(value, str) and re.fullmatch(
                r"[A-Za-z0-9.*+~^<>=!_,-]{1,96}", value) else None

        rows = [
            {"name": name, "request": selector(row.get("requested_version")),
             "version": selector(row.get("version")),
             "installed": row.get("installed") if type(row.get("installed")) is bool else None,
             "active": row.get("active") if type(row.get("active")) is bool else None}
            for name, entries in data.items() if re.fullmatch(r"[A-Za-z0-9:_.+/-]+", name)
            for row in entries
        ]
        return {"selected": rows[:64], "reportedCount": len(rows), "truncated": len(rows) > 64}
    raise ValueError("unexpected native response")


def manifest() -> dict:
    return json.loads(SOURCES.read_text(encoding="utf-8"))["maintenance"]


def route(category: str, data: dict) -> dict:
    current = native_os()
    details = data[category].get(current, {})
    spec = probe_for(category, "<service-or-unit>" if category == "services" else None)
    return {"category": category, "standing": "not_observed",
            "readScope": details.get("readScope"),
            "target": details.get("target"),
            "nativeRead": {"argvTemplate": list(spec.argv) if spec else None,
                           "effects": ["read"],
                           "condition": (("target_required" if category == "services"
                                          else "provider_required") if spec
                                         else ("operator_bound_native_evidence"
                                               if category == "configuration" and details
                                               else "unsupported_on_target"))},
            "nativeNext": details.get("next", [])}


def discover() -> dict:
    data = manifest()
    owner = Path(__file__).resolve().parents[1]
    repo = (owner.parents[1] if (owner.name == "workstation" and owner.parent.name == "platform"
                                and (owner.parents[1] / "mise.toml").is_file()) else None)
    prefix = ["mise", "run", "--skip-tools", "--raw"]
    observe_args = ["--", "--observe", "<category>"]
    return {
        "kind": "ordivon.workstation.maintenance-discovery", "schemaVersion": 1,
        "scope": scope(), "effects": ["read"],
        "invocation": {
            "argv": [*prefix, "maintenance:readback"],
            "cwd": str(owner),
            "cwdScope": "workstation_owner_root",
            "observeArgs": observe_args,
            "directArgv": ["python", "-I", "-B", "inventory/maintenance_readback.py"],
            "requiredEnv": NO_INSTALL,
            "monorepo": {"argv": [*prefix, TASK], "cwd": str(repo) if repo else None,
                         "cwdScope": "ordivon_repository_root", "observeArgs": observe_args,
                         "ownerRelativePath": "platform/workstation",
                         "availableInThisCheckout": repo is not None},
        },
        "categories": [route(category, data) for category in CATEGORIES],
        "authorityGranted": False, "consumerAcceptanceEstablished": False,
    }


def observe(category: str, target: str | None) -> dict:
    catalog = SOURCES.read_text(encoding="utf-8")
    details = route(category, json.loads(catalog)["maintenance"])
    spec = probe_for(category, target)
    state: Literal["TARGET_REQUIRED", "UNSUPPORTED", "UNKNOWN", "OBSERVED"]
    native = None
    code = None
    reason = None
    if spec is None:
        state = ("TARGET_REQUIRED"
                 if native_os() != "unsupported" and category in {"services", "configuration"}
                 else "UNSUPPORTED")
        reason = "scope_binding_required" if state == "TARGET_REQUIRED" else "no_local_native_probe"
    else:
        state = "UNKNOWN"
        try:
            code, raw = capture(spec.argv)
            if code:
                reason = "native_exit_nonzero"
            else:
                native = decode(spec.codec, raw)
                state = "OBSERVED"
        except FileNotFoundError:
            reason = "provider_not_found"
        except PermissionError:
            reason = "provider_access_denied"
        except subprocess.TimeoutExpired:
            reason = "provider_timeout"
        except OSError:
            reason = "provider_io_error"
        except (ValueError, KeyError, TypeError, AttributeError):
            reason = "invalid_or_empty_native_response"
    facts = {
        "nativeObservation": {"OBSERVED": "supported", "UNSUPPORTED": "unsupported"}.get(
            state, "unknown"),
        "consumerPassed": "unsupported",
    }
    if category == "services" and native is not None and isinstance(native.get("present"), bool):
        facts["subjectPresent"] = "supported" if native["present"] else "refuted"
    command = list(spec.argv) if spec is not None else None
    try:
        account = os.getlogin()
    except OSError:
        account = None
    binding = {
        "owner": "workstation", "operation": "native.maintenance.observe",
        "subject": ":".join((scope(), category, target or "default")),
        "source": digest([IMPLEMENTATION_DIGEST, catalog, command, spec.claim if spec else None]),
        "context": digest([scope(), socket.gethostname(), str(Path.cwd()), account,
                           getattr(os, "geteuid", lambda: None)(), os.environ.get("PATH")]),
    }
    replay = None
    if state == "UNKNOWN" and command is not None:
        replay = {"argv": command, "env": NO_INSTALL | {"LC_ALL": "C"},
                  "cwd": str(Path.cwd()), "identity": "same_local_caller",
                  "effects": ["read"], "nativeStderrIncluded": False}
    result = {
        "kind": "ordivon.interface-readback", "schemaVersion": 1, "binding": binding,
        "effects": ["read"], "facts": facts,
        "values": {**details, "scope": scope(), "state": state, "reasonCode": reason,
                   "nativeExitCode": code, "nativeArgv": command, "native": native,
                   "localDiagnosticReplay": replay, "implementationDigest": IMPLEMENTATION_DIGEST,
                   "claimBoundary": spec.claim if spec else None,
                   "observedAt": datetime.now(UTC).isoformat(), "standing": facts["nativeObservation"]},
    }
    binding["sample"] = digest(result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe", choices=CATEGORIES, help="read exactly one category")
    parser.add_argument("--target", help="an exact service/unit name, or Windows volume letter")
    args = parser.parse_args()
    if args.target is not None and not (
        (args.observe == "services" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,127}", args.target))
        or (args.observe == "storage" and native_os() == "windows"
            and re.fullmatch(r"[A-Za-z]", args.target))
    ):
        parser.error("--target must be a literal service/unit name or Windows volume letter")
    print(json.dumps(observe(args.observe, args.target) if args.observe else discover(),
                     sort_keys=True, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
