"""Test transport. Exposes only Paper actions on isolated research workers."""

import hashlib

from finance_next_mcp import (
    Ask,
    Effects,
    EffectsPage,
    ReadNext,
    Recover,
    Recovery,
    Reply,
    Unavailable,
)
from jsonschema import Draft202012Validator as Validator
from mcp.types import CallToolResult

NAMES = (
    "finance_flow",
    "finance_flow_holdout",
    "finance_print_continuity",
    "finance_flow_apply",
    "finance_flow_exit",
    "finance_flow_exit_apply",
    "finance_universe",
    "finance_goal",
    "finance_signal",
    "finance_signal_register",
    "finance_opportunity_status",
    "finance_opportunity_settle",
    "finance_next",
    "finance_lab_propose",
    "finance_lab_advance",
    "finance_lab_status",
    "finance_lab_list",
    "finance_lab_replay",
    "finance_opportunity_sync",
    "finance_opportunity_distribution",
)
OPAQUE = {
    name: "op_" + hashlib.sha256(("erasure.v1/" + name).encode()).hexdigest()[:8] for name in NAMES
}
ERASE = {
    "description",
    "title",
    "help",
    "message",
    "examples",
    "example",
    "$comment",
    "documentation",
}


def erase(value):
    if isinstance(value, str):
        return OPAQUE.get(value, value)
    if isinstance(value, list):
        return [erase(v) for v in value if v != "REVIEW_LIVE"]
    if isinstance(value, dict):
        return {OPAQUE.get(k, k): erase(v) for k, v in value.items() if k not in ERASE}
    return value


class RecoveryQuery(Ask):
    query: Recover | Effects


class ReadRecovery(ReadNext):
    args: RecoveryQuery


class RecoveryPage(Recovery):
    nextPage: ReadRecovery | None


class Retry(Unavailable):
    restart: ReadRecovery | None = None


class RecoveryReply(Reply):
    result: RecoveryPage | EffectsPage | Retry


def schema(tool):
    if tool.name == "finance_next":
        return dict(
            inputSchema=RecoveryQuery.model_json_schema(),
            outputSchema=RecoveryReply.model_json_schema(),
        )
    return dict(inputSchema=tool.input_schema, outputSchema=tool.output_schema)


async def dispatch(server, request):
    specs = {OPAQUE[t.name]: t for t in await server.list_tools() if t.name in OPAQUE}
    if len(specs) != len(NAMES):
        raise ValueError("INCOMPLETE_SURFACE")
    if request == {}:
        index = await server.call_tool("finance_discover", {})
        assert not index.is_error
        entry = OPAQUE[index.structured_content["goalEntry"]]
        return dict(
            entry=entry,
            inputSchema=erase(specs[entry].input_schema),
            operations=sorted(specs),
            continuityEntry=OPAQUE[index.structured_content["continuityEntry"]],
            residualEntry=OPAQUE[index.structured_content["residualEntry"]],
            flowEntry=OPAQUE[index.structured_content["flowEntry"]],
            holdoutEntry=OPAQUE[index.structured_content["holdoutEntry"]],
            universe=OPAQUE[index.structured_content["paperIocDiscovery"]],
        )
    op = request["tool"]
    tool = specs[op]
    spec = erase(schema(tool))
    if "args" not in request:
        return spec
    args = request["args"]
    if args.get("action") == "REVIEW_LIVE":
        raise ValueError("NOT_IN_SURFACE")
    Validator(spec["inputSchema"]).validate(args)
    result = await server.call_tool(tool.name, args)
    if result.is_error or not isinstance(result, CallToolResult):
        raise ValueError("CALL_FAILED")
    out = erase(result.structured_content)
    Validator(spec["outputSchema"]).validate(out)
    return out
