import asyncio
import io
import json
import os
import secrets
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from ordivon_security_gateway_authzen.server import make_app
from starlette.testclient import TestClient
from urllib3.response import HTTPResponse

from ordivon_gateway.security.access_auth import (
    CloudflareAccessConfig,
    CloudflareAccessVerifier,
)
from ordivon_gateway.security.authzen_authorizer import (
    AuthZenPrincipalAuthorizer,
)
from ordivon_gateway.transport.upstream import McpOwnerCaller

arg = sys.argv[1]
assert os.getuid() == os.geteuid() == 62003 and os.getgid() == 62003
td = TemporaryDirectory(dir="/tmp")
T = Path(td.name)
cfg = json.loads(Path("/etc/ordivon/gateway/finance-observer.json").read_text())
issuer = "https://fixture.invalid"
aud = "lab"
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
now = int(time.time())
tok = jwt.encode(
    dict(iss=issuer, aud=[aud], sub="fixed-fixture", iat=now - 1, exp=now + 240),
    key,
    algorithm="RS256",
    headers={"kid": "fixture"},
)
verifier = CloudflareAccessVerifier(
    CloudflareAccessConfig(issuer=issuer, audience=aud, jwks_url=issuer + "/local"),
    key_resolver=lambda token: key.public_key(),
)
principal = verifier.verify_identity(tok).principal
secret = secrets.token_hex(24)
# The in-process test PDP requires a file handle. Its private synthetic bearer stays in RAM;
# do not materialize it in a working directory even briefly or reuse the native Runtime bearer.
pdp_fd = os.memfd_create("synthetic-pdp", os.MFD_CLOEXEC)
os.fchmod(pdp_fd, 0o400)
os.write(pdp_fd, secret.encode("ascii"))
tokenfile = Path(f"/proc/self/fd/{pdp_fd}")
policyfile = T / "data"


def active(on, *, expires_at=None):
    now = int(time.time())
    g = dict(
        active=True,
        role="operator",
        principalId=principal,
        issuer=issuer,
        action="finance.binance.read_account_configuration",
        purpose="futures_account_configuration",
        nodeId="linux-pg",
        requestId=cfg["requestId"],
        carrierGeneration=cfg["carrierGeneration"],
        workerRelease=cfg["workerRelease"],
        validFrom=now - 1,
        validUntil=expires_at if expires_at is not None else now + 90,
    )
    policyfile.write_text(
        json.dumps(
            {
                "ordivon": {
                    "security": {
                        "gateway_artifact_config": {"cf_issuer": issuer},
                        "gateway_finance_binance_observer_grants": [g] if on else [],
                    }
                }
            }
        )
    )


active(arg != "denied")
cl = TestClient(
    make_app(
        token_path=str(tokenfile),
        policy="/opt/repo/platform/security/services/gateway-authzen/policies/gateway_artifact.rego",
        policy_data=str(policyfile),
        opa="/usr/bin/opa",
    )
)


class Sess:
    def __init__(self):
        self.n = 0
        self.opa_ms = []

    def post(self, url, **k):
        if arg == "authority-down":
            raise requests.Timeout("isolated authority transport failure")
        barrier = None
        if self.n == 1 and arg in {"allowed", "expired-boundary"}:
            # Delay the already-returned second OPA decision, not OPA's own clock.
            # For expiry keep the signed native policy current until this exact boundary.
            barrier = int(time.time()) + (2 if arg == "expired-boundary" else 1)
            if arg == "expired-boundary":
                active(True, expires_at=barrier)
        started = time.monotonic_ns()
        x = cl.post("/access/v1/evaluation", json=k["json"], headers=k["headers"])
        self.opa_ms.append(round((time.monotonic_ns() - started) / 1_000_000, 2))
        self.n += 1
        if barrier is not None:
            assert x.json()["decision"] is True
            time.sleep(max(0, barrier + 0.02 - time.time()))
        if arg == "revoked" and self.n == 1:
            active(False)
        r = requests.Response()
        r.status_code = x.status_code
        r.headers = requests.structures.CaseInsensitiveDict(x.headers)
        r.raw = HTTPResponse(body=io.BytesIO(x.content), preload_content=False)
        return r


pdp = Sess()
pep = AuthZenPrincipalAuthorizer(
    "http://127.0.0.1:80/access/v1/evaluation",
    bearer_token_provider=lambda: secret,
    session=pdp,
    allow_insecure_loopback=True,
)

if arg == "provisioned":
    # Independent PDP: no TestClient, hand-injected grant or remote network in this case.
    session = requests.Session()
    session.trust_env = False
    session.hooks["response"].append(
        lambda r, *a, **kw: print("fixture-pdp-status", r.status_code, str(r.json())[:110], flush=True)
        and None
    )
    for _ in range(100):
        try:
            if session.get("http://127.0.0.1:18787/health", timeout=0.2).status_code == 200:
                break
        except requests.ConnectionError:
            pass
        time.sleep(0.05)
    pep = AuthZenPrincipalAuthorizer(
        "http://127.0.0.1:18787/access/v1/evaluation",
        bearer_token_provider=lambda: Path("/run/gw-fixture-pdp-token").read_text().strip(),
        session=session,
        allow_insecure_loopback=True,
    )

os.environ["ORDIVON_GATEWAY_LINUX_RUNTIME_URL"] = "http://127.0.0.1:17863/mcp"
os.environ["ORDIVON_GATEWAY_LINUX_RUNTIME_BEARER_TOKEN_FILE"] = "/run/gw-ephemeral-local-token"
real = McpOwnerCaller.from_env()


class Traced:
    def __init__(self):
        self.submits = []
        self.views = []

    async def call_tool(self, name, method, data):
        out = await real.call_tool(name, method, data)
        if method == "workspace.exec":
            self.submits.append(
                (out.get("jobId"), out.get("attemptId"), out.get("operationDigest"))
            )
        if method == "job.get":
            self.views.append(
                (
                    out["job"]["jobId"],
                    out["episodes"]["dispatches"],
                    out["episodes"]["duplicateDispatches"],
                )
            )
        return out


owner = Traced()
states = []


async def run_qualified_case():
    import socket

    import httpx2
    import uvicorn
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    from ordivon_gateway.mcp_server import build_http_app, build_server
    from ordivon_gateway.service import GatewayService

    action = "finance.binance.read_account_configuration"
    os.environ["ORDIVON_GATEWAY_FINANCE_OBSERVER"] = "1"
    app = build_http_app(
        build_server(
            service=GatewayService(owner),
            capability_authorizer=pep,
            require_http_execution_identity=True,
            protect_artifact_reads=True,
        ),
        host="127.0.0.1",
        path="/mcp",
        public_origin=None,
        access_verifier=verifier,
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
        )
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(200):
                if server.started:
                    break
                await asyncio.sleep(0.01)
            assert server.started
            async with httpx2.AsyncClient(
                headers={"Cf-Access-Jwt-Assertion": tok},
                timeout=httpx2.Timeout(15, read=80),
                trust_env=False,
            ) as http:
                async with Client(
                    streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http),
                    mode="2026-07-28",
                    raise_exceptions=False,
                ) as client:

                    async def invoke():
                        response = await client.call_tool(action, {})
                        assert not response.is_error, str(response.structured_content)[:200]
                        out = response.structured_content
                        assert set(out) == {"method", "standing", "externalFinancialWriteAttempted"}
                        assert (
                            out["method"] == "futures_account_configuration"
                            and out["externalFinancialWriteAttempted"] is False
                        )
                        states.append(out["standing"])

                    await invoke()
                    if arg in {"allowed", "provisioned"}:
                        assert owner.submits, (arg, states)
                        jid = owner.submits[0][0]
                        assert jid
                        for _ in range(14):
                            observed = await real.call_tool(
                                "runtime.linux",
                                "job.observe",
                                dict(jobId=jid, waitMs=500, stdoutTailBytes=256),
                            )
                            if observed.get("executionTerminal") is True:
                                break
                        assert observed.get("executionTerminal") is True
                        await invoke()
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, timeout=12)
            await real.aclose()


asyncio.run(run_qualified_case())
expected = {
    "provisioned": ["SIGNED_READ_CONFIRMED", "PRIOR_SIGNED_READ_CONFIRMED_NO_NEW_READ"],
    "denied": ["FINANCE_PURPOSE_NOT_AUTHORIZED"],
    "authority-down": ["FINANCE_AUTHORITY_UNAVAILABLE"],
    "revoked": ["FINANCE_PURPOSE_NOT_AUTHORIZED"],
    "expired-boundary": ["FINANCE_PURPOSE_NOT_AUTHORIZED"],
    "wrong-release": ["WORKER_CUT_MISMATCH"],
    "bad-binding": ["NETWORK_ROUTE_BINDING_UNAVAILABLE"],
    "bad-route": ["NETWORK_ROUTE_NOT_READY"],
    "allowed": ["SIGNED_READ_CONFIRMED", "PRIOR_SIGNED_READ_CONFIRMED_NO_NEW_READ"],
}
print("case", arg, "states", states, "submissions", owner.submits, "views", owner.views, flush=True)
print("PDP observations", arg, pdp.n, "native evaluation ms", pdp.opa_ms, flush=True)
assert states == expected[arg]
if arg == "expired-boundary":
    assert pdp.n == 3 and len(owner.submits) == 1
if arg == "allowed":
    assert pdp.n == 4  # admission, two final reads, and prior-status admission; one actual GET
if arg in {"denied", "authority-down"}:
    assert not owner.submits
if arg in {"allowed", "provisioned"}:
    assert (
        len(owner.submits) == 2
        and owner.submits[0][0] == owner.submits[1][0]
        and all(x[1:] == (1, 0) for x in owner.views)
    )
