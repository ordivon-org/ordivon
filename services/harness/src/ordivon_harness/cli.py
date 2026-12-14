from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from .ordivon.deepseek import DEFAULT_DEEPSEEK_SECRET_PATH
from .postgres_store import PostgresHarnessStore, configured_postgres


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ordivon-harness",
        description="Caller-neutral Harness Run execution and durable recovery.",
    )
    parser.add_argument(
        "--deepseek-secret",
        type=Path,
        default=DEFAULT_DEEPSEEK_SECRET_PATH,
        help="DeepSeek settings for the built-in no-Tool execution profile",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor")
    from .runtime_stdout import PagePolicy

    output = commands.add_parser(
        "inspect-stdout", help="verify original Runtime stdout without submitting a Job or printing content",
        allow_abbrev=False,
    )
    output.add_argument("submission", help="original Runtime submission reference as JSON")
    output.add_argument("--runtime-url", required=True)
    output.add_argument("--runtime-bearer-token-file", type=Path, required=True)
    PagePolicy.add_arguments(output)
    output.set_defaults(stdout_mode="selection")
    status = commands.add_parser("status")
    status.add_argument("harness_run_id")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("harness_run_id")
    explain = commands.add_parser(
        "explain",
        help="inspect one durable Run with explicit proof boundaries",
    )
    explain.add_argument("harness_run_id")
    run = commands.add_parser("run")
    run.add_argument("contract", type=Path)
    _add_input_options(run)
    _add_gateway_options(run)
    resume = commands.add_parser("resume")
    resume.add_argument("harness_run_id")
    _add_input_options(resume)
    _add_gateway_options(resume)
    gateway_profile = commands.add_parser(
        "gateway-profile",
        help="read current Gateway execution Tool surface and grant digests, without a Run",
    )
    _add_gateway_options(gateway_profile)
    commands.add_parser("store-init")
    commands.add_parser("store-doctor")
    store_inspect = commands.add_parser("store-inspect")
    store_inspect.add_argument("harness_run_id")
    store_events = commands.add_parser("store-events")
    store_events.add_argument("harness_run_id")
    store_events.add_argument("--after-sequence", type=int, default=0)
    return parser


def _add_input_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--message", action="append", default=[])
    parser.add_argument("--messages-json", type=Path)
    parser.add_argument(
        "--runtime-claim-url", help="independent local Runtime Claim owner at /harness/mcp"
    )
    parser.add_argument("--runtime-claim-bearer-token-file", type=Path)


def _add_gateway_options(parser: argparse.ArgumentParser) -> None:
    # Compose the existing MCP/Gateway Bridge instead of a second
    # transport, router, credential database, or Harness Journal.
    parser.add_argument("--gateway-url")
    parser.add_argument(
        "--gateway-capability", choices=("execution.linux", "execution.harness"),
        help="Runtime route (default execution.linux; execution.harness requires loopback Gateway)",
    )
    parser.add_argument("--gateway-workspace-id")
    parser.add_argument("--gateway-executable", action="append", default=[])
    parser.add_argument("--gateway-env-variable", action="append", default=[])
    parser.add_argument("--gateway-max-timeout-ms", type=int, default=300_000)
    parser.add_argument("--gateway-context")
    parser.add_argument("--gateway-bearer-token-file", type=Path)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "inspect-stdout":
            from .stdout_cli import inspect_stdout

            result = inspect_stdout(args)
        elif args.command.startswith("store-"):
            result = _dispatch_store(args)
        else:
            from .independent_cli import dispatch

            result = dispatch(args, clock_ms=_wall_clock_ms)
    except (
        FileNotFoundError,
        KeyError,
        PermissionError,
        ValueError,
        RuntimeError,
    ) as error:
        print(
            json.dumps(
                {"ok": False, "error": type(error).__name__, "message": str(error)},
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if result.get("ok", True) is True else 1


def _dispatch_store(args: argparse.Namespace) -> dict[str, object]:
    dsn, schema = configured_postgres()
    with PostgresHarnessStore(dsn, schema=schema, initialize=args.command == "store-init") as store:
        if args.command in {"store-init", "store-doctor"}:
            return {
                "ok": True,
                "backend": "postgresql",
                "stateRoot": None,
                "storageBackend": "postgresql",
                "schema": schema,
                "store": store.doctor(full=True),
            }
        if args.command == "store-inspect":
            return {
                "ok": True,
                "backend": "postgresql",
                "stateRoot": None,
                "storageBackend": "postgresql",
                "schema": schema,
                "run": store.load_run(args.harness_run_id).to_dict(),
            }
        if args.command == "store-events":
            events = store.list_run_events(args.harness_run_id, after_sequence=args.after_sequence)
            return {
                "ok": True,
                "backend": "postgresql",
                "stateRoot": None,
                "storageBackend": "postgresql",
                "schema": schema,
                "events": [event.to_dict() for event in events],
            }
    raise ValueError("unsupported Harness PG store command")


def _wall_clock_ms() -> int:
    return time.time_ns() // 1_000_000


def entrypoint() -> None:
    raise SystemExit(main())


if __name__ == "__main__":
    entrypoint()
