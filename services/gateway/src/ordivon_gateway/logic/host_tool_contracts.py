"""Shared Host MCP pagination boundaries and public action identity."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Annotated, Any

from pydantic import Field

# A request-local identity witness, NOT another authentication/authorization
# authority. The already installed MCP Security middleware binds the public
# Tool and its original args for precisely the duration of call_next(ctx).
# Natural Host and Security continue to own domain effects and PDP decisions.
_PUBLIC_TOOL_CALL: ContextVar[tuple[str, Mapping[str, Any]] | None] = ContextVar(
    "ordivon_gateway_public_tool_call", default=None
)


@contextmanager
def bind_public_tool_call(tool_name: str, arguments: Mapping[str, Any]) -> Iterator[None]:
    token = _PUBLIC_TOOL_CALL.set((tool_name, dict(arguments)))
    try:
        yield
    finally:
        _PUBLIC_TOOL_CALL.reset(token)


def current_public_tool_call() -> tuple[str, Mapping[str, Any]] | None:
    return _PUBLIC_TOOL_CALL.get()


# Non-authoritative projection of the Host owner wire. Native SDK tests exercise
# the exact integer domain; no coercion before forwarding to the owner.
HostCollectionBytes = Annotated[int, Field(strict=True, ge=16_384, le=4_194_304)]
HostMessageBytes = Annotated[int, Field(strict=True, ge=131_072, le=4_194_304)]
HostSpaceBytes = Annotated[int, Field(strict=True, ge=1_048_576, le=4_194_304)]
HostSmallPageLimit = Annotated[int, Field(strict=True, ge=1, le=200)]
HostPageLimit = Annotated[int, Field(strict=True, ge=1, le=500)]


# Single static allowlist for Host semantic tools. Security authorization remains separate.
SOCIAL_WORK_HOST_TOOLS = frozenset(
    {
        "host.status",
        "actor.declare",
        "work.create",
        "work.get",
        "work.list",
        "work.snapshot.commit",
        "space.create",
        "space.get",
        "space.list",
        "space.participation.set",
        "space.participation.list",
        "space.subject.list",
        "topic.create",
        "topic.cursor.ack",
        "topic.cursor.get",
        "topic.list",
        "topic.state.set",
        "topic.resume",
        "message.get",
        "message.post",
        "message.search",
        "message.relation.add",
        "message.relation.list",
        "subscription.follow",
        "subscription.list",
        "subscription.unfollow",
        "attention.get",
        "attention.delta",
        "attention.ack",
        "attention.reentry",
    }
)


# Canonical Host query selectors describe *wire semantics*, not grants.
# Security consumes these same fields for its independently enforced PDP.
# A new Host tool is treated as a write until explicitly registered here.
HOST_READ_SELECTORS: dict[str, tuple[str, ...]] = {
    "host.status": (),
    "work.get": ("workRef",),
    "work.list": (),
    "space.get": ("spaceRef",),
    "space.list": ("actorRef", "subjectRef"),
    "space.participation.list": ("spaceRef",),
    "space.subject.list": ("spaceRef",),
    "topic.cursor.get": ("actorRef", "topicRef"),
    "topic.list": ("spaceRef",),
    "topic.resume": ("topicRef",),
    "message.get": ("messageRef",),
    "message.search": ("spaceRef", "topicRef"),
    "message.relation.list": ("messageRef",),
    "subscription.list": ("actorRef",),
    "attention.get": ("actorRef",),
    "attention.delta": ("actorRef",),
    "attention.reentry": ("actorRef",),
}


HOST_READ_TOOLS = frozenset(HOST_READ_SELECTORS)
assert HOST_READ_TOOLS <= SOCIAL_WORK_HOST_TOOLS


def host_read_transport_route(caller: object) -> str:
    """Optional same-Host read endpoint, never a new semantic Owner.

    Only the real transport declares routes; fake/test callers without this
    optional method continue using the original Host endpoint.
    """
    declared = getattr(caller, "has_route", None)
    return "host.read" if callable(declared) and declared("host.read") is True else "host"
