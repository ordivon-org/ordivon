"""Read-only first-receipt continuity evidence for the local REST trade tape."""

from typing import Annotated

from finance_universe_mcp import Symbol
from mcp.types import ToolAnnotations
from pydantic import Field

from ordivon_capital.markets.print_continuity import Certificate

Timestamp = Annotated[str, Field(pattern=r"^[0-9]{1,19}$")]


def register_continuity(server, request):
    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=True, open_world_hint=False, destructive_hint=False
        )
    )
    def finance_print_continuity(
        symbol: Symbol, start_ns: Timestamp, end_ns: Timestamp
    ) -> Certificate:
        """Check [start_ns,end_ns) local REST first receipts up to 300s. Head health is separate. UNAVAILABLE means no exact public repair observed yet. No fill or venue completeness inference."""
        return request("print_continuity", symbol=symbol, start_ns=start_ns, end_ns=end_ns)
