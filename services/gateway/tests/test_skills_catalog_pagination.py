"""Gateway must finish the current owner's catalog before exposing skills.call(describe)."""

import asyncio
import json

import httpx2
import pytest

from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport import upstream

NAMES = ("skills.list", "skills.read", "skills.search", "skills.resolve")


def page(names=(), **kwargs):
    return {
        "ttlMs": 0,
        "cacheScope": "private",
        "resultType": "complete",
        "tools": [{"name": name, "inputSchema": {"type": "object"}} for name in names],
        **kwargs,
    }


@pytest.fixture
def describe(monkeypatch, tmp_path):
    """Run the real downstream SDK; replace only the HTTP peer."""
    bearer = tmp_path / "skills"
    bearer.write_text("test-token")
    bearer.chmod(0o600)

    def run(pages, seen):
        def wire(request):
            rpc = json.loads(request.content)
            assert rpc["method"] == "tools/list"
            cursor = rpc.get("params", {}).get("cursor")
            seen.append(cursor)
            value = pages[cursor]
            if value is None:
                return httpx2.Response(503)
            return httpx2.Response(200, json={"jsonrpc": "2.0", "id": rpc["id"], "result": value})

        monkeypatch.setattr(
            upstream,
            "create_mcp_http_client",
            lambda **kwargs: httpx2.AsyncClient(transport=httpx2.MockTransport(wire), **kwargs),
        )
        endpoint = upstream.OwnerEndpoint(
            "http://skills.test/mcp", bearer_token_file=str(bearer), mcp_mode="2026-07-28"
        )

        async def invoke():
            caller = upstream.McpOwnerCaller({"skills": endpoint})
            try:
                return await GatewayService(caller).skills_call("describe", {})
            finally:
                await caller.aclose()

        return asyncio.run(invoke())

    return run


@pytest.mark.parametrize("cuts", range(8))
def test_describe_is_invariant_under_page_partition(describe, cuts):
    pages = {}
    start, cursor = 0, None
    for end in range(1, len(NAMES)):
        if cuts & (1 << (end - 1)):
            next_cursor = f"page:{end}"
            pages[cursor] = page(NAMES[start:end], nextCursor=next_cursor)
            start, cursor = end, next_cursor
    pages[cursor] = page(NAMES[start:])
    seen = []
    assert [tool["name"] for tool in describe(pages, seen)["tools"]] == list(NAMES)
    assert seen == list(pages)


def test_empty_cursor_and_empty_pages_are_not_end_of_catalog(describe):
    pages = {None: page(nextCursor=""), "": page(nextCursor="x +/%"), "x +/%": page(NAMES)}
    seen = []
    assert [tool["name"] for tool in describe(pages, seen)["tools"]] == list(NAMES)
    assert seen == list(pages)


@pytest.mark.parametrize(
    ("last", "message"),
    [
        (page(nextCursor="b"), "cursor"),
        (page([NAMES[0]]), "duplicate"),
        (page(nextCursor=4), "tools/list"),
        (page(resultType="input_required"), "tools/list"),
        (None, "tools/list"),
    ],
)
def test_describe_rejects_invalid_or_interrupted_continuation(describe, last, message):
    seen = []
    with pytest.raises(upstream.OwnerCallError, match=message):
        describe({None: page([NAMES[0]], nextCursor="b"), "b": last}, seen)
    assert seen == [None, "b"]


@pytest.mark.parametrize("overflow", [False, True])
def test_page_budget_checks_exhaustion_not_just_page_count(describe, overflow):
    cursors = [None, *(str(i) for i in range(1, 256))]
    pages = {cursor: page(nextCursor=str(i + 1)) for i, cursor in enumerate(cursors)}
    if not overflow:
        pages[cursors[-1]] = page(NAMES)
    seen = []
    if overflow:
        with pytest.raises(upstream.OwnerCallError, match="budget"):
            describe(pages, seen)
    else:
        assert [tool["name"] for tool in describe(pages, seen)["tools"]] == list(NAMES)
    assert seen == cursors
