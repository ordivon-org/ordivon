"""Project Host lookup failures into read suggestions bound to the dispatched request."""

from __future__ import annotations

from typing import Any, Literal, NamedTuple

from .host_tool_contracts import HOST_READ_TOOLS, SOCIAL_WORK_HOST_TOOLS
from .owner_protocol import OwnerCallError


class ReferenceHint(NamedTuple):
    kind: Literal["space", "topic", "message", "work", "actor"]
    tool: Literal["space.list", "topic.list", "message.search", "work.list"] | None
    required: tuple[Literal["spaceRef", "query"], ...] = ()

    def discovery(self) -> dict[str, Any]:
        return {"tool": self.tool, "effect": "read", "requiredInputs": list(self.required)}

    def display(self) -> str:
        if self.tool is None:
            return "NOT_FOUND resourceKind=actor verify actorRef. Actor references grant no permissions."
        return (
            f"NOT_FOUND resourceKind={self.kind} discovery={self.tool} effect=read "
            f"requiredInputs=[{','.join(self.required)}]"
        )


def request_references(arguments: dict[str, Any]) -> frozenset[tuple[str, str]]:
    """Take a value snapshot before awaiting transport, without retaining bodies or queries."""
    refs = set()
    for kind in ("work", "space", "topic", "message", "actor"):
        ref = arguments.get(kind + "Ref")
        if isinstance(ref, str) and ref.strip():
            refs.add((kind, ref))
    source = arguments.get("sourceMessageRef")
    if isinstance(source, str) and source.strip():
        refs.add(("message", source))
    target, ref = arguments.get("targetKind"), arguments.get("targetRef")
    if isinstance(ref, str) and ref.strip():
        if arguments.get("relation") in ("reply_to", "acknowledges", "supersedes"):
            refs.add(("message", ref))
        elif arguments.get("relation") == "mentions":
            refs.add(("actor", ref))
    if target in ("work", "space", "topic") and isinstance(ref, str) and ref.strip():
        refs.add((target, ref))
    return frozenset(refs)


def reference_hint(exc: OwnerCallError) -> ReferenceHint | None:
    error = exc.error
    if (
        exc.owner_id not in ("host", "host.read")
        or exc.tool_name not in SOCIAL_WORK_HOST_TOOLS
        or (exc.owner_id == "host.read" and exc.tool_name not in HOST_READ_TOOLS)
        or not error
        or error.get("kind") != "ordivon.host-domain-error"
        or type(error.get("schemaVersion")) is not int
        or error["schemaVersion"] != 1
        or error.get("code") != "NOT_FOUND"
        or error.get("retryable") is not False
        or "nextAction" in error
    ):
        return None
    kind, ref = error.get("resourceKind"), error.get("resourceRef")
    if (
        not isinstance(kind, str)
        or not isinstance(ref, str)
        or (kind, ref) not in exc.host_references
    ):
        return None
    match kind, error.get("suggestedAction"):
        case "actor", "verify-actor-reference" if "discovery" not in error:
            return ReferenceHint("actor", None)
        case "work", "discover-before-create" if "discovery" not in error:
            hint = ReferenceHint("work", "work.list")
        case "space", "discover-reference":
            hint = ReferenceHint("space", "space.list")
        case "topic", "discover-reference":
            hint = ReferenceHint("topic", "topic.list", ("spaceRef",))
        case "message", "discover-reference":
            hint = ReferenceHint("message", "message.search", ("query",))
        case _:
            return None
    if hint.tool not in HOST_READ_TOOLS:
        return None
    if kind != "work" and error.get("discovery") != hint.discovery():
        return None
    return hint
