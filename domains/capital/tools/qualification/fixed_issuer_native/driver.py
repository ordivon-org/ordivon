#!/usr/bin/python3
import json
import urllib.request
from pathlib import Path

url = "http://127.0.0.1:17863/mcp"
token = Path("/run/fixture-token").read_text()


def call(name, arguments):
    params = {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        },
        "name": name,
        "arguments": arguments,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(dict(jsonrpc="2.0", id=1, method="tools/call", params=params)).encode(),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": "tools/call",
            "Mcp-Name": name,
            "Authorization": "Bearer " + token,
        },
    )
    body = (
        urllib.request.build_opener(urllib.request.ProxyHandler({}))
        .open(req, timeout=10)
        .read()
        .decode()
    )
    if body.startswith(("event:", "data:")):
        body = next(x[6:] for x in body.splitlines() if x.startswith("data: "))
    wire = json.loads(body)
    assert "error" not in wire, wire
    return wire["result"]["structuredContent"]


def checked(name, args):
    r = call(name, args)
    if "error" in r:
        raise RuntimeError(r)
    return r
