#!/usr/bin/env python3
"""Validate canonical Harness documents and public repository contracts."""

from __future__ import annotations

import ast
import re
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / ".ordivon/project.yaml"
REQUIRED_FRONTMATTER = {
    "schema_version",
    "id",
    "title",
    "type",
    "profile",
    "lifecycle",
    "source_role",
    "visibility",
    "owners",
    "audience",
    "updated",
    "summary",
    "evidence_status",
    "readiness",
    "applies_to",
}
REQUIRED_README_HEADINGS = {
    "Responsibility boundary",
    "Status",
    "What works",
    "What it does not do",
    "Requirements",
    "Quick start",
    "Public API",
    "Operator interface",
    "Documentation map",
    "Security and data",
    "License",
}
STABLE_API = {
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
LINK_PATTERN = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class DocumentError(ValueError):
    pass


def parse_frontmatter(path: Path) -> dict[str, object] | None:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 4)
    if end < 0:
        raise DocumentError(f"{path.relative_to(ROOT)} has unterminated frontmatter")
    values: dict[str, object] = {}
    active: str | None = None
    for line_number, raw in enumerate(text[4:end].splitlines(), start=2):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith("  - "):
            if active is None:
                raise DocumentError(f"{path.relative_to(ROOT)}:{line_number} list item has no key")
            value = values.setdefault(active, [])
            if not isinstance(value, list):
                raise DocumentError(f"{path.relative_to(ROOT)}:{line_number} mixes list and scalar")
            value.append(raw[4:].strip())
            continue
        match = re.fullmatch(r"([a-z][a-z0-9_]*)\s*:\s*(.*)", raw)
        if match is None:
            raise DocumentError(f"{path.relative_to(ROOT)}:{line_number} unsupported frontmatter")
        key, scalar = match.groups()
        if key in values:
            raise DocumentError(f"{path.relative_to(ROOT)} repeats {key}")
        active = key if not scalar else None
        values[key] = scalar if scalar else []
    return values


def managed_paths() -> list[Path]:
    active = False
    paths: list[Path] = []
    for line in PROJECT.read_text(encoding="utf-8").splitlines():
        if line == "managed_paths:":
            active = True
            continue
        if active and re.match(r"^[a-zA-Z_]", line):
            break
        if active and line.startswith("  - "):
            paths.append(ROOT / line[4:].strip())
    if not paths:
        raise DocumentError("project manifest has no managed_paths")
    return paths


def validate_frontmatter() -> list[str]:
    errors: list[str] = []
    ids: dict[str, Path] = {}
    for path in managed_paths():
        if not path.is_file():
            errors.append(f"managed path is missing: {path.relative_to(ROOT)}")
            continue
        values = parse_frontmatter(path)
        if values is None:
            errors.append(f"managed document lacks frontmatter: {path.relative_to(ROOT)}")
            continue
        missing = sorted(REQUIRED_FRONTMATTER - values.keys())
        if missing:
            errors.append(f"{path.relative_to(ROOT)} lacks keys: {', '.join(missing)}")
        identifier = values.get("id")
        if not isinstance(identifier, str) or not identifier:
            errors.append(f"{path.relative_to(ROOT)} has no scalar id")
        elif identifier in ids:
            errors.append(
                f"duplicate id {identifier}: {ids[identifier].relative_to(ROOT)} and {path.relative_to(ROOT)}"
            )
        else:
            ids[identifier] = path
        updated = values.get("updated")
        if not isinstance(updated, str) or DATE_PATTERN.fullmatch(updated) is None:
            errors.append(f"{path.relative_to(ROOT)} has invalid updated date")
        if values.get("source_role") != "canonical":
            errors.append(f"managed document is not canonical: {path.relative_to(ROOT)}")
    return errors


def validate_links() -> list[str]:
    errors: list[str] = []
    for path in ROOT.rglob("*.md"):
        if any(part in {".git", ".venv", "build", "dist"} for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8")
        for match in LINK_PATTERN.finditer(text):
            target = match.group(1).strip().strip("<>").split(maxsplit=1)[0]
            if not target or target.startswith(("#", "https://", "http://", "mailto:")):
                continue
            relative = target.split("#", 1)[0].split("?", 1)[0]
            resolved = (path.parent / relative).resolve()
            try:
                resolved.relative_to(ROOT)
            except ValueError:
                errors.append(f"{path.relative_to(ROOT)} links outside repository: {target}")
                continue
            if not resolved.exists():
                errors.append(f"{path.relative_to(ROOT)} has broken link: {target}")
    return errors


def module_api_exports(relative: str) -> set[str]:
    tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets
        ):
            return {
                item.value
                for item in node.value.elts
                if isinstance(item, ast.Constant) and isinstance(item.value, str)
            }
    return set()


def validate_live_cli_examples(guides: dict[str, str] | None = None) -> list[str]:
    """Check present-tense operator shell examples against the real source CLI.

    Parse the native argparse definitions as source instead of introducing a
    separate command catalog or importing optional Provider/Python dependencies
    into the standalone docs checker. Runtime behavior is exercised separately
    in tests/test_cli_currentness.py.
    """
    if guides is None:
        guides = {
            name: (ROOT / name).read_text(encoding="utf-8")
            for name in (
                "README.md",
                "docs/QUICKSTART.md",
                "docs/OPERATIONS.md",
                "docs/STATUS.md",
            )
        }

    cli_tree = ast.parse((ROOT / "src/ordivon_harness/cli.py").read_text(encoding="utf-8"))
    supported = {
        call.args[0].value
        for call in ast.walk(cli_tree)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "add_parser"
        and call.args
        and isinstance(call.args[0], ast.Constant)
        and isinstance(call.args[0].value, str)
    }
    errors: list[str] = []
    for path, text in guides.items():
        if "The Harness SQLite Journal/CAS is the current Run writer" in text:
            errors.append(f"{path}: old SQLite writer is declared current")
        if "The only current writer is the Harness SQLite Journal/CAS" in text:
            errors.append(f"{path}: old SQLite writer is declared exclusive")

        for block in re.findall(r"```(?:bash|sh)\n(.*?)\n```", text, re.DOTALL):
            lines = iter(block.splitlines())
            for line in lines:
                command = line.strip()
                if not command.startswith("ordivon-harness "):
                    continue
                while command.endswith("\\"):
                    command = command[:-1] + " " + next(lines, "").strip()
                try:
                    words = shlex.split(command)
                except ValueError:
                    errors.append(f"{path}: invalid shell quoting in Harness CLI: {command}")
                    continue
                args = words[1:]
                if args[:1] == ["--deepseek-secret"]:
                    args = args[2:]
                if args[:1] and args[0].startswith("-"):
                    errors.append(f"{path}: unsupported Harness CLI global option: {command}")
                elif not args or args[0] not in supported:
                    errors.append(f"{path}: Harness CLI subcommand is not supported: {command}")
    return errors


def validate_public_contracts() -> list[str]:
    errors: list[str] = []
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    headings = set(re.findall(r"^## (.+)$", readme, re.MULTILINE))
    missing = sorted(REQUIRED_README_HEADINGS - headings)
    if missing:
        errors.append("README lacks headings: " + ", ".join(missing))
    if "/security/advisories/new" not in (ROOT / "SECURITY.md").read_text():
        errors.append("SECURITY.md lacks private reporting route")
    if "## Unreleased" not in (ROOT / "CHANGELOG.md").read_text():
        errors.append("CHANGELOG.md lacks Unreleased")
    if "enforcement: strict" not in PROJECT.read_text():
        errors.append("project documentation enforcement is not strict")

    required_repository_files = (
        ROOT / ".github/pull_request_template.md",
        ROOT / "scripts/check_wheel.py",
    )
    for path in required_repository_files:
        if not path.is_file():
            errors.append(f"required repository contract is missing: {path.relative_to(ROOT)}")

    canonical_guides = "\n".join(
        (ROOT / path).read_text(encoding="utf-8")
        for path in ("README.md", "CONTRIBUTING.md", "docs/QUICKSTART.md")
    )
    if "python -m ruff" in canonical_guides:
        errors.append("canonical setup still assumes Ruff is installed in the project environment")
    if "uvx ruff==" in canonical_guides:
        errors.append("canonical setup duplicates the owner Ruff version")
    if canonical_guides.count("scripts/check_wheel.py") < 3:
        errors.append("canonical setup omits isolated wheel verification")

    # Owner-local CI YAML was never registered by Monorepo GitHub Actions.
    # The live root CI consumes the native queue task; the standalone release
    # source is still an intentional, separate extracted-repository contract.
    release = (ROOT / ".github/workflows/release-acceptance.yml").read_text(encoding="utf-8")
    if (ROOT / ".github/workflows/ci.yml").exists():
        errors.append("retired, undiscovered owner CI workflow reappeared")
    # Native modes share the actual pipeline. Its behavior is verified by
    # consumer tests; the standalone release workflow remains independent.
    shared = (ROOT / "scripts/verify-harness").read_text(encoding="utf-8")
    for label, source in (("native verification", shared), ("release acceptance", release)):
        if "scripts/check_wheel.py" not in source:
            errors.append(f"{label} does not verify the built wheel")
        if "requirements-audit.txt" in source:
            errors.append(f"{label} still references the retired dependency snapshot")
        audit_export = "uv export --locked --no-default-groups --no-emit-project --format requirements-txt"
        audit_check = 'uvx pip-audit --disable-pip --require-hashes -r "$tmp/runtime-requirements.txt" --strict --progress-spinner off'
        if audit_export not in source or audit_check not in source:
            errors.append(f"{label} must audit the locked hashed runtime closure")
        if "uv run --locked ruff check src tests scripts" not in source:
            errors.append(f"{label} must use the locked Ruff owner")

    if 'tags:\n      - "v*"' not in release:
        errors.append("release acceptance is not triggered by version tags")
    if "actions/upload-artifact@" not in release:
        errors.append("release acceptance does not retain the verified wheel")
    if "fetch-depth: 0" not in release:
        errors.append(
            "release acceptance does not materialize full Git history for source-currentness checks"
        )

    pull_request = (ROOT / ".github/pull_request_template.md").read_text(encoding="utf-8")
    for heading in ("## Boundary", "## Evidence", "## Compatibility", "## Security and data"):
        if heading not in pull_request:
            errors.append(f"pull-request contract lacks heading: {heading}")

    public_api = module_api_exports("src/ordivon_harness/api.py")
    if public_api != STABLE_API:
        errors.append(
            f"stable Host-free API differs: expected={sorted(STABLE_API)} observed={sorted(public_api)}"
        )
    api_source = (ROOT / "src/ordivon_harness/api.py").read_text(encoding="utf-8")
    if "ordivon_host" in api_source or "_host_compat" in api_source or "from .runner" in api_source:
        errors.append("recommended API is no longer Host-free")

    architecture = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    for stale in (
        "thin generic extension port",
        "They are not exported from the package root",
    ):
        if stale in architecture:
            errors.append(f"ARCHITECTURE.md retains stale claim: {stale}")
    for required in (
        "durable cognitive execution substrate",
        "independent authority for one bounded Agent Run",
        "Canonical History",
        "Durable Cognition",
        "Interaction Cognition",
        "Attempt Cognition",
        "Execution Control",
        "History ≠ Cognition",
        "Semantic meaning belongs to the Agent; structural truth belongs to Harness",
    ):
        if required not in architecture:
            errors.append(f"ARCHITECTURE.md lacks current Harness world-model marker: {required}")

    data_privacy = (ROOT / "docs/DATA_AND_PRIVACY.md").read_text(encoding="utf-8")
    for stale in (
        "Assignment, Provider Call, Tool Step, Snapshot, Run receipt | Host Journal/CAS",
        "Harness has no separate database or retention engine",
        "Use Host backup/restore to export Harness-backed state",
    ):
        if stale in data_privacy:
            errors.append(f"DATA_AND_PRIVACY.md retains removed Host-backed state claim: {stale}")
    for required in ("independent Harness Journal/CAS", "PostgreSQL-native"):
        if required not in data_privacy:
            errors.append(f"DATA_AND_PRIVACY.md lacks current independent-state marker: {required}")

    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    for stale in ("Harness owns Assignment, Provider Call", "Host CAS and receipts may contain"):
        if stale in security:
            errors.append(f"SECURITY.md retains removed Host-backed boundary: {stale}")

    domain_bridge = (ROOT / "docs/DOMAIN-TOOL-BRIDGE-P0.md").read_text(encoding="utf-8")
    if "Use `HarnessRunner`" in domain_bridge:
        errors.append("DOMAIN-TOOL-BRIDGE-P0.md references removed HarnessRunner")

    verification = (ROOT / "docs/VERIFICATION.md").read_text(encoding="utf-8")
    if "Task, Assignment and Run identities" in verification:
        errors.append("VERIFICATION.md requires removed Host-backed Assignment identity")

    quickstart = (ROOT / "docs/QUICKSTART.md").read_text(encoding="utf-8")
    for required in (
        "max_tool_calls=0",
        "8,192-token completion ceiling",
        "HarnessRuntimeToolRejected",
        "HarnessExecutionBinding",
        "structured-result-v1",
        "decode_structured_completion_result",
        "unresolved unknowns",
    ):
        if required not in quickstart:
            errors.append(f"QUICKSTART.md lacks Agent-first authoring guidance: {required}")
    if "python scripts/check_wheel.py dist" in quickstart:
        errors.append("QUICKSTART.md passes a directory instead of a wheel to check_wheel.py")

    source_root = ROOT / "src/ordivon_harness"
    for path in source_root.rglob("*.py"):
        relative = path.relative_to(source_root)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.append(node.module)
            elif isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            for module in modules:
                if module == "ordivon_host" or module.startswith("ordivon_host."):
                    errors.append(
                        f"raw Host import in Harness source: {relative}:{node.lineno}:{module}"
                    )
    return errors


def main() -> int:
    errors: list[str] = []
    for validator in (
        validate_frontmatter,
        validate_links,
        validate_public_contracts,
        validate_live_cli_examples,
    ):
        try:
            errors.extend(validator())
        except (DocumentError, OSError, SyntaxError, UnicodeError) as error:
            errors.append(str(error))
    if errors:
        for error in sorted(set(errors)):
            print(f"docs: {error}", file=sys.stderr)
        return 1
    print("documentation contract: valid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
