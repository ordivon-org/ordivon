#!/usr/bin/env python3
"""Validate one Host-free Ordivon Harness wheel and isolated installation."""

from __future__ import annotations

import argparse
from email import policy
from email.parser import BytesParser
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
from zipfile import ZipFile

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_API = {
    "HarnessAgentExecution",
    "HarnessAgentRun",
    "HarnessAgentRunCompositionError",
    "HarnessToolBridgeFactory",
    "PluginGatewayExecutionBridgeFactory",
    "PluginGatewayExecutionGrant",
    "AgentPluginComposition",
    "AgentPluginCompositionError",
    "OfficialMcpClient",
    "PluginMcpObservationBridge",
    "HarnessCognitionProfile",
    "HarnessCognitionSeed",
    "HarnessCognitionSeedSource",
    "HarnessWorkingViewSource",
    "AgentTurnAdapter",
    "AgentTurnRequest",
    "AgentTurnResult",
    "DeepSeekSettings",
    "DeepSeekTurnAdapter",
    "HarnessBoundReference",
    "HarnessExecutionBinding",
    "AgentToolDefinition",
    "DomainToolBridge",
    "DomainToolCatalog",
    "DomainToolLoopPlan",
    "DomainToolLoopRunner",
    "ToolBridgeError",
    "ToolBridgeErrorKind",
    "HarnessToolObservation",
    "HarnessPrivacyPolicy",
    "HarnessRunContract",
    "HarnessRuntimeClient",
    "HarnessRuntimeClientError",
    "HarnessRuntimeErrorDetail",
    "HarnessRuntimeToolRejected",
    "INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST",
    "INDEPENDENT_SEARCH_TOOL_SURFACE_DIGEST",
    "NO_TOOL_AGENT_GRANT_DIGEST",
    "NO_TOOL_AGENT_SURFACE_DIGEST",
    "IndependentCompletionProposal",
    "IndependentHarnessRunReceipt",
    "RunBudget",
    "RunStopCode",
    "STRUCTURED_COMPLETION_MODE",
    "decode_structured_completion_result",
    "structured_completion_contract_digest",
    "structured_completion_result_schema",
}
REQUIRED_MEMBERS = {
    "anc_canonical/__init__.py",
    "anc_canonical/canonical.py",
    "ordivon_harness/cli.py",
    "ordivon_harness/stdout_cli.py",
    "ordivon_harness/runtime_reattachment.py",
    "ordivon_harness/runtime_stdout.py",
    "ordivon_harness/agent_run.py",
    "ordivon_harness/agent_plugin.py",
    "ordivon_harness/api.py",
    "ordivon_harness/plugin_gateway_effect.py",
    "ordivon_harness/plugin_mcp.py",
    "ordivon_harness/completion.py",
    "ordivon_harness/core_contracts.py",
    "ordivon_harness/independent_cli.py",
    "ordivon_harness/independent_result.py",
    "ordivon_harness/postgres_store.py",
    "ordivon_harness/standalone.py",
    "ordivon_harness/store.py",
    "ordivon_harness/tool_program.py",
    "ordivon_harness/tool_program_recovery.py",
    "ordivon_harness/ordivon/loop.py",
    "ordivon_harness/ordivon/model.py",
    "ordivon_harness/ordivon/agent_bridge.py",
    "ordivon_harness/ordivon/run_continuity.py",
    "ordivon_harness/ordivon/runtime_bridge.py",
}
FORBIDDEN_MEMBERS = {
    "ordivon_harness/store_ops.py",
    "ordivon_harness/recovery.py",
    "ordivon_harness/ordivon/sqlite_repository_repair_bridge.py",
    "ordivon_harness/tool_program_durable_recovery.py",
    "ordivon_harness/errors.py",
    "ordivon_harness/interaction_context.py",
    "ordivon_harness/observation_tool_surface.py",
    "ordivon_harness/telemetry.py",
    "ordivon_harness/provider_use_policy.py",
    "ordivon_harness/loop_driver.py",
    "ordivon_harness/deliberation.py",
    "ordivon_harness/mandate.py",
    "ordivon_harness/strategy_selection.py",
    "ordivon_harness/claim_standing.py",
    "ordivon_harness/run_tool_surface.py",
    "ordivon_harness/capability_discovery.py",
    "ordivon_harness/capability_catalog.py",
    "ordivon_harness/knowledge_topology.py",
    "ordivon_harness/workbench.py",
    "ordivon_harness/ordivon/atlas_first_look_runtime_bridge.py",
    "ordivon_harness/ordivon/finance_observe_runtime_bridge.py",
    "ordivon_harness/ordivon/finance_research_runtime_bridge.py",
    "ordivon_harness/core.py",
    "ordivon_harness/projected_no_tool.py",
    "ordivon_harness/observation_export.py",
    "ordivon_harness/subprocess_lifecycle.py",
    "ordivon_harness/tool_semantics.py",
    "ordivon_harness/host_external_adapter.py",
    "ordivon_harness/host.py",
    "ordivon_harness/host_api.py",
    "ordivon_harness/runner.py",
    "ordivon_harness/cutover.py",
    "ordivon_harness/history.py",
    "ordivon_harness/contracts.py",
    "ordivon_harness/models.py",
    "ordivon_harness/ordivon/run_store.py",
}
FORBIDDEN_PREFIXES = {"ordivon_harness/skills/"}
CLI_COMMANDS = (
    "doctor",
    "status",
    "inspect",
    "inspect-stdout",
    "explain",
    "run",
    "resume",
    "gateway-profile",
    "store-init",
    "store-doctor",
    "store-inspect",
    "store-events",
)


def fail(message: str) -> None:
    print(f"wheel: {message}", file=sys.stderr)
    raise SystemExit(1)


def checked(args: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, text=True, capture_output=True, check=False)
    if result.returncode:
        if result.stdout:
            print(result.stdout, file=sys.stderr, end="")
        if result.stderr:
            print(result.stderr, file=sys.stderr, end="")
        fail(f"command failed ({result.returncode}): {' '.join(args)}")
    return result


def resolve(value: str) -> Path:
    path = Path(value).resolve()
    if path.is_file() and path.suffix == ".whl":
        return path
    wheels = sorted(path.glob("*.whl")) if path.is_dir() else []
    if len(wheels) != 1:
        fail(f"expected exactly one wheel, observed {len(wheels)}")
    return wheels[0]


def validate_archive(wheel: Path) -> str:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    with ZipFile(wheel) as archive:
        names = set(archive.namelist())
        metadata_names = [n for n in names if n.endswith(".dist-info/METADATA")]
        entry_names = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
        if len(metadata_names) != 1 or len(entry_names) != 1:
            fail("wheel metadata or entry point file is missing")
        missing = sorted(REQUIRED_MEMBERS - names)
        if missing:
            fail("wheel lacks required modules: " + ", ".join(missing))
        forbidden = sorted(FORBIDDEN_MEMBERS & names)
        if forbidden:
            fail("wheel still contains retired modules: " + ", ".join(forbidden))
        forbidden_prefixed = sorted(
            name for name in names if any(name.startswith(prefix) for prefix in FORBIDDEN_PREFIXES)
        )
        if forbidden_prefixed:
            fail("wheel still contains extracted owner namespace: " + ", ".join(forbidden_prefixed))
        metadata = BytesParser(policy=policy.default).parsebytes(archive.read(metadata_names[0]))
        entries = archive.read(entry_names[0]).decode()
    if metadata.get("Name") != project["name"] or metadata.get("Version") != project["version"]:
        fail("wheel name/version differs from pyproject")
    # Compare the actual wheel metadata with the current manifest using
    # PEP 508/440 parsing, not a second hardcoded set of version strings.
    requirements = {Requirement(item) for item in metadata.get_all("Requires-Dist", [])}
    expected_requirements = {Requirement(item) for item in project.get("dependencies", [])}
    extras = project.get("optional-dependencies", {})
    for extra, declared in extras.items():
        for item in declared:
            requirement = Requirement(item)
            marker = f'extra == "{canonicalize_name(extra)}"'
            requirement.marker = Marker(
                f"({requirement.marker}) and {marker}" if requirement.marker else marker
            )
            expected_requirements.add(requirement)
    if requirements != expected_requirements:
        fail("wheel dependency metadata differs from declared manifest")
    if {canonicalize_name(item) for item in metadata.get_all("Provides-Extra", [])} != {
        canonicalize_name(item) for item in extras
    }:
        fail("wheel extras differ from declared manifest")
    if SpecifierSet(metadata.get("Requires-Python", "")) != SpecifierSet(project["requires-python"]):
        fail("wheel Python requirement differs from declared manifest")
    forbidden = {"ordivon-host", "ordivon-protocol", "ordivon-computing"}
    if {canonicalize_name(item.name) for item in requirements} & forbidden:
        fail("wheel still exposes a retired cross-owner dependency")
    if "ordivon-harness = ordivon_harness.cli:entrypoint" not in entries:
        fail("wheel entry point differs")
    return project["version"]


def wheel_python_interpreter(
    requires_python: str, observed_python: str, interpreter: str
) -> str:
    """Bind the isolated wheel test to the exact current project interpreter.

    Do not resolve the venv using an unrelated cached interpreter or historical
    qualification version. The same bound executable seeds both base and MCP
    extra environments.
    """
    version = re.fullmatch(r"==([0-9]+\.[0-9]+\.[0-9]+)", requires_python)
    if version is None:
        fail(f"project requires-python must be an exact stable version: {requires_python}")
    if observed_python != version.group(1):
        fail(f"wheel Python mismatch: project={version.group(1)} actual={observed_python}")
    if not Path(interpreter).is_absolute():
        fail("wheel Python interpreter must be an absolute executable path")
    return interpreter


def check_host_free_postgresql(python: Path) -> bool:
    """Qualify real PG only with an explicit dedicated DSN, never a fake PASS."""
    if not os.environ.get("HARNESS_PG_TEST_DSN"):
        print(
            "wheel: Host-free PostgreSQL create/reopen/inspect NOT_RUN "
            "(HARNESS_PG_TEST_DSN absent; supply a dedicated test database)",
            file=sys.stderr,
        )
        return False
    checked([str(python), str(ROOT / "scripts/check_harness_without_host.py")])
    return True


def install_smoke(wheel: Path, version: str) -> dict[str, object]:
    uv = shutil.which("uv")
    if uv is None:
        fail("uv is required")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    exact_python = wheel_python_interpreter(
        project["requires-python"], sys.version.split()[0], sys.executable
    )
    with tempfile.TemporaryDirectory(prefix="ordivon-harness-wheel-") as directory:
        root = Path(directory)
        checked([uv, "venv", "--python", exact_python, str(root)])
        python = root / "bin/python"
        cli = root / "bin/ordivon-harness"
        checked([uv, "pip", "install", "--link-mode", "copy", "--python", str(python), str(wheel)])
        checked([str(python), "-c", "import psycopg; print(psycopg.__version__)"])
        probe = json.loads(
            checked(
                [
                    str(python),
                    "-c",
                    "import importlib.metadata as m,importlib.util,json,sys; import ordivon_harness,ordivon_harness.api as api; "
                    "print(json.dumps({'version':m.version('ordivon-harness'),'api':sorted(api.__all__),"
                    "'root':sorted(ordivon_harness.__all__),'hostInstalled':importlib.util.find_spec('ordivon_host') is not None,"
                    "'hostLoaded':any(k=='ordivon_host' or k.startswith('ordivon_host.') for k in sys.modules),"
                    "'skillsInstalled':importlib.util.find_spec('ordivon_harness.skills') is not None,"
                    "'mcpInstalled':importlib.util.find_spec('mcp') is not None}))",
                ]
            ).stdout
        )
        if probe["version"] != version or set(probe["api"]) != EXPECTED_API:
            fail("installed API/version differs")
        if set(probe["root"]) != {"package_version"}:
            fail("package root must remain a minimal package-identity surface")
        if probe["hostInstalled"] or probe["hostLoaded"]:
            fail("Host appeared in isolated base installation")
        if probe["skillsInstalled"]:
            fail("extracted Skills owner reappeared in isolated Harness installation")
        if probe["mcpInstalled"]:
            fail("base Harness installation unexpectedly pulled the optional MCP adapter")
        checked([str(python), "-c", (
            "import inspect,sys;"
            "from ordivon_harness.api import HarnessAgentRun;"
            "assert tuple(inspect.signature(HarnessAgentRun.create).parameters)[:4]"
            " == ('dsn','schema','contract','adapter_factory');"
            "assert tuple(inspect.signature(HarnessAgentRun.open).parameters)[:4]"
            " == ('dsn','schema','harness_run_id','adapter_factory');"
            "assert 'state_root' not in HarnessAgentRun.__dataclass_fields__;"
            "assert 'ordivon_harness.sqlite_store' not in sys.modules"
        )])
        postgres_verified = check_host_free_postgresql(python)
        help_text = checked([str(cli), "--help"]).stdout
        for command in CLI_COMMANDS:
            if command not in help_text:
                fail(f"CLI lacks {command}")
        for removed in (
            "host",
            "telemetry",
            "capabilities",
            "cutover-status",
            "cutover-activate",
            "--harness-state-root",
            "--state-root",
            "store-backup",
            "store-verify-backup",
            "store-restore",
        ):
            if removed in help_text:
                fail(f"CLI still advertises removed surface: {removed}")

        mcp_root = root / "mcp-extra"
        checked([uv, "venv", "--python", exact_python, str(mcp_root)])
        mcp_python = mcp_root / "bin/python"
        checked(
            [
                uv,
                "pip",
                "install",
                "--link-mode",
                "copy",
                "--python",
                str(mcp_python),
                f"{wheel}[mcp]",
            ]
        )
        mcp_probe = json.loads(
            checked(
                [
                    str(mcp_python),
                    "-c",
                    "import importlib.metadata as m,json; import ordivon_harness.api as api; "
                    "print(json.dumps({'mcpVersion':m.version('mcp'),"
                    "'officialClient':hasattr(api,'OfficialMcpClient'),"
                    "'pluginComposition':hasattr(api,'AgentPluginComposition')}))",
                ]
            ).stdout
        )
        mcp_requirements = [
            Requirement(item) for item in project["optional-dependencies"]["mcp"]
            if canonicalize_name(Requirement(item).name) == "mcp"
        ]
        if (
            len(mcp_requirements) != 1
            or not mcp_requirements[0].specifier.contains(mcp_probe["mcpVersion"])
            or mcp_probe["officialClient"] is not True
            or mcp_probe["pluginComposition"] is not True
        ):
            fail(f"MCP adapter extra installation differs: {mcp_probe}")

        return {
            "installedVersion": version,
            "hostFreeHarnessVerified": postgres_verified,
            "hostFreePostgresStanding": "VERIFIED" if postgres_verified else "NOT_RUN",
            "baseMcpAbsentVerified": True,
            "mcpAdapterExtraVerified": True,
            "cliCommandsVerified": len(CLI_COMMANDS),
        }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("wheel")
    parser.add_argument("--metadata-only", action="store_true")
    args = parser.parse_args()
    wheel = resolve(args.wheel)
    version = validate_archive(wheel)
    result: dict[str, object] = {
        "status": "passed",
        "wheel": wheel.name,
        "version": version,
        "metadataOnly": bool(args.metadata_only),
    }
    if not args.metadata_only:
        result.update(install_smoke(wheel, version))
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
