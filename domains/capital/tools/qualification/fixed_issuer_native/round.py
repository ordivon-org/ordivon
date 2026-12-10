import json
import os
import sys
from pathlib import Path

sys.path[:0] = [
    "/opt/repo/services/gateway/src",
    "/opt/repo/platform/security/services/gateway-authzen/src",
]
arg = sys.argv[1]
os.initgroups("ordivon-gateway", 62003)
os.setgid(62003)
os.setuid(62003)
import asyncio
import io
import secrets
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from ordivon_gateway.security.access_auth import (
    CloudflareAccessConfig,
    CloudflareAccessMiddleware,
    CloudflareAccessVerifier,
)
from ordivon_gateway.security.authzen_authorizer import (
    AuthZenAuthorizerError,
    AuthZenPrincipalAuthorizer,
)
from ordivon_gateway.security.finance_observer_issuer import observe_once
from ordivon_security_gateway_authzen.server import make_app
from starlette.testclient import TestClient
from urllib3.response import HTTPResponse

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
tokenfile = T / "pdp"
tokenfile.write_text(secret)
tokenfile.chmod(0o600)
policyfile = T / "data"


def active(on):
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
        validUntil=now + 90,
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
    n = 0

    def post(self, url, **k):
        x = cl.post("/access/v1/evaluation", json=k["json"], headers=k["headers"])
        self.n += 1
        if arg == "revoked" and self.n == 1:
            active(False)
        r = requests.Response()
        r.status_code = x.status_code
        r.headers = requests.structures.CaseInsensitiveDict(x.headers)
        r.raw = HTTPResponse(body=io.BytesIO(x.content), preload_content=False)
        return r


pep = AuthZenPrincipalAuthorizer(
    "http://127.0.0.1:80/access/v1/evaluation",
    bearer_token_provider=lambda: secret,
    session=Sess(),
    allow_insecure_loopback=True,
)
from ordivon_gateway.transport.upstream import McpOwnerCaller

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


async def entry(scope, receive, send):
    try:
        s = await observe_once(owner, pep, SimpleNamespace(request=SimpleNamespace(scope=scope)))
    except AuthZenAuthorizerError:
        s = dict(standing="FINANCE_PURPOSE_NOT_AUTHORIZED")
    states.append(s["standing"])


mw = CloudflareAccessMiddleware(entry, verifier)


async def invoke():
    async def nop(*a):
        pass

    await mw(
        dict(
            type="http",
            path="/mcp",
            method="POST",
            state={},
            headers=[(b"cf-access-jwt-assertion", tok.encode())],
        ),
        nop,
        nop,
    )


async def run_qualified_case():
    await invoke()
    if arg == "allowed":
        jid = owner.submits[0][0]
        assert jid
        for unused in range(14):
            observed = await real.call_tool(
                "runtime.linux", "job.observe", dict(jobId=jid, waitMs=500, stdoutTailBytes=256)
            )
            if observed.get("executionTerminal") is True:
                break
        assert observed.get("executionTerminal") is True
        await invoke()
    await real.aclose()


asyncio.run(run_qualified_case())
expected = {
    "denied": ["FINANCE_PURPOSE_NOT_AUTHORIZED"],
    "revoked": ["FINANCE_PURPOSE_NOT_AUTHORIZED"],
    "wrong-release": ["WORKER_CUT_MISMATCH"],
    "bad-route": ["NETWORK_ROUTE_NOT_READY"],
    "allowed": ["SIGNED_READ_CONFIRMED", "PRIOR_SIGNED_READ_CONFIRMED_NO_NEW_READ"],
}
print("case", arg, "states", states, "submissions", owner.submits, "views", owner.views, flush=True)
assert states == expected[arg]
if arg == "denied":
    assert not owner.submits
if arg == "allowed":
    assert (
        len(owner.submits) == 2
        and owner.submits[0][0] == owner.submits[1][0]
        and all(x[1:] == (1, 0) for x in owner.views)
    )
