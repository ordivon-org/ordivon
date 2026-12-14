from finance_lab_mcp import Key
from finance_signal_mcp import Effects
from mcp.types import ToolAnnotations
from pydantic import TypeAdapter

from ordivon_capital.research.flow_exit import Action, Report


def register_exit(server, request):
    response = TypeAdapter(Report)

    def invoke(**args) -> Report:
        r = response.validate_python(request("flow_exit", **args))
        if r["experiment"] != args["experiment"] or (
            args.get("opportunity") and r["opportunity"] != args["opportunity"]
        ):
            raise ValueError("EXIT_RESPONSE_MISMATCH")
        return r

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def finance_flow_exit(experiment: Key, opportunity: Key | None = None) -> Report:
        return invoke(experiment=experiment, opportunity=opportunity)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, open_world_hint=False, destructive_hint=False
        )
    )
    def finance_flow_exit_apply(
        experiment: Key, opportunity: Key, expected: Key, action: Action, allowedEffects: Effects
    ) -> Report:
        return invoke(
            experiment=experiment,
            opportunity=opportunity,
            expected=expected,
            action=action,
            allowedEffects=allowedEffects,
        )
