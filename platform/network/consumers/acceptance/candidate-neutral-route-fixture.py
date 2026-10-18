#!/usr/bin/env python3
"""Source consumer policy acceptance through real sing-box and local fixtures.

Normal mode proves allowlist/rejection routing through a local CONNECT upstream.
--provider-loss reserves an unreachable local upstream and proves fail-closed behavior.
Neither mode touches Gluetun, Legacy WireGuard, live consumers, secrets, or external state.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONSUMER_FILES = {
    "model-provider": (("api.deepseek.com",), "consumers/model-provider/config/egress.json"),
    "supply-chain": (("registry-1.docker.io", "production.cloudfront.docker.com"), "consumers/supply-chain/config/egress.json"),
    "x-reality": (("api.x.com",), "consumers/x-reality/config/egress.json"),
    "finance": ((
        "openapi.okx.com", "fapi.binance.com", "ws.okx.com",
        "fstream.binance.com", "data-api.binance.vision",
        "data-stream.binance.vision", "api.binance.com",
    ), "consumers/finance/config/egress.json"),
    "windows-real-chrome": (("example.com",), "consumers/windows-real-chrome/config/sing-box.json"),
}
EXPECTED = b"NV2_CONSUMER_POLICY_ACCEPTED"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_listener(process: subprocess.Popen, port: int) -> None:
    for _ in range(65):
        if process.poll() is not None:
            raise AssertionError("sing-box policy fixture exited unexpectedly")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.1)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise AssertionError("sing-box policy fixture listener never became ready")


def request(port: int, url: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "/usr/bin/curl", "-q", "-4", "--fail", "--noproxy", "",
            "--proxy", f"http://127.0.0.1:{port}",
            "--connect-timeout", "2", "--max-time", "5",
            "--silent", "--show-error", url,
        ], text=True, capture_output=True, check=False, timeout=8,
    )



def raw_connect_effect(port: int, host: str) -> tuple[str, bytes]:
    """Send an exact CONNECT authority and inspect the resulting tunnel effect.

    sing-box may optimistically return HTTP 200 before denying a route. A 200
    handshake is therefore not proof that any upstream connect occurred.
    """
    target = f"{host}:49123"
    with socket.create_connection(("127.0.0.1", port), timeout=3) as peer:
        peer.settimeout(3)
        peer.sendall(
            (f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n")
            .encode("ascii")
        )
        received = b""
        while b"\r\n\r\n" not in received and len(received) < 8192:
            chunk = peer.recv(4096)
            if not chunk:
                break
            received += chunk
        if not received.startswith(b"HTTP/1.1 ") or b"\r\n" not in received:
            raise AssertionError(f"proxy gave no HTTP CONNECT response for {host}")
        status = received.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
        if not status.startswith("HTTP/1.1 200"):
            return status, received
        try:
            peer.sendall(
                (f"GET /private-rejected HTTP/1.1\r\nHost: {target}\r\n"
                 "Connection: close\r\n\r\n").encode("ascii")
            )
            body = received
            while len(body) < 8192:
                chunk = peer.recv(4096)
                if not chunk:
                    break
                body += chunk
            return status, body
        except (BrokenPipeError, ConnectionResetError):
            return status, received


def main() -> int:
    provider_loss = len(sys.argv) == 4 and sys.argv[3] == "--provider-loss"
    if len(sys.argv) not in (3, 4) or sys.argv[1] not in CONSUMER_FILES or (len(sys.argv) == 4 and not provider_loss):
        raise ValueError("usage: candidate-neutral-route-fixture.py [model-provider|supply-chain|x-reality|finance|windows-real-chrome] DOMAIN [--provider-loss]")
    name, domain = sys.argv[1:3]
    allowed, relative = CONSUMER_FILES[name]
    if domain not in allowed:
        raise ValueError("requested domain is not the designated known permitted probe")
    source = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    is_finance = name == "finance"
    is_chrome = name == "windows-real-chrome"
    allowed_port = 443
    finance_inbound = None
    if is_finance:
        # Finance intentionally has separate PUBLIC-DIRECT routes for Treasury/FRED.
        # Exercise every provider-bound inlet independently while keeping direct lanes inert.
        if not any(o == {"type": "direct", "tag": "public-direct"} for o in source["outbounds"]):
            raise ValueError("source finance public-direct contract changed")
        provider_routes = [
            r for r in source["route"]["rules"] if r.get("outbound") == "provider-carrier"
        ]
        if len(provider_routes) != 7:
            raise ValueError("Finance provider-carrier route set changed")
        match = next((r for r in provider_routes if r.get("domain") == domain), None)
        if match is None or len(match.get("inbound", [])) != 1:
            raise ValueError("Finance designated provider route missing")
        finance_inbound = match["inbound"][0]
        allowed_port = int(match["port"])
        if not any(i["tag"] == finance_inbound for i in source["inbounds"]):
            raise ValueError("Finance designated inbound missing")
    elif len(source["inbounds"]) != 1 or len(source["outbounds"]) != 1:
        raise ValueError("consumer source must have exactly one inlet and outlet")
    if is_chrome:
        if not any(r.get("ip_is_private") is True and r.get("action") == "reject"
                   for r in source["route"]["rules"]):
            raise ValueError("Chrome source private destination reject missing")
        if not any(r.get("ip_version") == 6 and r.get("action") == "reject"
                   for r in source["route"]["rules"]):
            raise ValueError("Chrome source IPv6 reject missing")
        if source["route"].get("final") != "provider-carrier":
            raise ValueError("Chrome source must lower public traffic to provider-carrier")
    else:
        if source["route"]["rules"][-1] != {"action": "reject"}:
            raise ValueError("consumer must end in catch-all rejection")
    upstream = next((o for o in source["outbounds"] if o.get("tag") == "provider-carrier"), None)
    if upstream is None or upstream["type"] != "http":
        raise ValueError("consumer provider-carrier outlet missing")

    seen: list[str] = []
    class ProxyFixture(BaseHTTPRequestHandler):
        def do_CONNECT(self) -> None:
            seen.append(self.path)
            self.send_response(200, "Connection Established")
            self.end_headers()
            self.connection.settimeout(3)
            data = b""
            while b"\r\n\r\n" not in data and len(data) < 8192:
                chunk = self.connection.recv(4096)
                if not chunk:
                    break
                data += chunk
            if not data.startswith(b"GET "):
                raise AssertionError(f"unexpected HTTP method tunneled {data[:50]!r}")
            self.connection.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                + b"Content-Length: " + str(len(EXPECTED)).encode()
                + b"\r\nConnection: close\r\n\r\n" + EXPECTED
            )

        def log_message(self, *args: object) -> None:
            return

    proxy = None
    server_thread = None
    dead_socket = None
    if provider_loss:
        dead_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        dead_socket.bind(("127.0.0.1", 0))
        upstream_port = dead_socket.getsockname()[1]
    else:
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), ProxyFixture)
        upstream_port = proxy.server_port
        server_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        server_thread.start()

    process = None
    try:
        config = json.loads(json.dumps(source))
        if is_finance:
            config["inbounds"] = [i for i in config["inbounds"] if i["tag"] == finance_inbound]
        config["outbounds"] = [
            dict(outbound, server="127.0.0.1", server_port=upstream_port)
            if outbound.get("tag") == "provider-carrier" else outbound
            for outbound in config["outbounds"]
        ]
        listener = free_port()
        config["inbounds"][0].update(listen="127.0.0.1", listen_port=listener)
        with tempfile.TemporaryDirectory(prefix="nv2-consumer-policy-fixture-") as tmp:
            file = Path(tmp) / "consumer.json"
            file.write_text(json.dumps(config), encoding="utf-8")
            check = subprocess.run(["/usr/bin/sing-box", "check", "-c", str(file)],
                capture_output=True, text=True, timeout=8, check=False)
            if check.returncode:
                raise AssertionError("candidate-neutral source config rejected: " + check.stderr[-400:])
            process = subprocess.Popen(["/usr/bin/sing-box", "run", "-c", str(file)],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            wait_listener(process, listener)
            valid = request(listener, f"http://{domain}:{allowed_port}/allowed-test")
            if provider_loss:
                if valid.returncode == 0:
                    raise AssertionError("provider-loss fixture unexpectedly returned success")
                if seen:
                    raise AssertionError(f"provider-loss fixture reached an upstream proxy unexpectedly: {seen!r}")
                print(json.dumps({
                    "schemaVersion":1,"kind":"ordivon.network-v2.consumer-provider-loss-fixture",
                    "standing":"CONSUMER_PROVIDER_LOSS_FIXTURE_PASS",
                    "consumer":name,"allowedDomain":domain,"allowedPort":allowed_port,
                    "providerConnectionFailedClosed":True,
                    "usesLegacyWireguard":False,
                    "productionNetworkMutation":False,"gluetunRuntimeProven":False,
                },separators=(",",":")))
                return 0

            if valid.returncode or valid.stdout.encode() != EXPECTED:
                raise AssertionError(f"whitelist through upstream failed: rc={valid.returncode} stderr={valid.stderr[-300:]}")
            if seen != [f"{domain}:{allowed_port}"]:
                raise AssertionError(f"allowed route did not reach exactly one upstream CONNECT: {seen!r}")
            invalid_url = "http://127.0.0.1:49123/private-rejected" if is_chrome else "http://example.com:443/rejected-test"
            invalid = request(listener, invalid_url)
            if invalid.returncode == 0 or invalid.stdout.encode() == EXPECTED or len(seen) != 1:
                raise AssertionError("forbidden destination reached provider fixture or returned success")
            if is_chrome:
                for host in ("localhost", "localhost.", "foo.localhost", "localhost.localdomain", "127.1", "127.0.1", "0x7f000001", "2130706433", "metadata.google.internal"):
                    before = len(seen)
                    status, payload = raw_connect_effect(listener, host)
                    if EXPECTED in payload or len(seen) != before:
                        raise AssertionError(
                            "Chrome private-host alias escaped through provider: "
                            + host + " status=" + repr(status)
                            + " upstream=" + repr(seen[before:])
                        )
                    wait_listener(process, listener)
            host_confusable_rejected = False
            if name == "supply-chain":
                before = len(seen)
                spoof = request(listener, "http://production.cloudfront.docker.com.attacker.invalid:443/spoof")
                host_confusable_rejected = spoof.returncode != 0 and len(seen) == before
                if not host_confusable_rejected:
                    raise AssertionError("exact CDN host rule accepted a suffix-confusable hostname")
        print(json.dumps({
            "schemaVersion":1,"kind":"ordivon.network-v2.candidate-neutral-consumer-route-fixture",
            "standing":"CONSUMER_POLICY_FIXTURE_PASS",
            "consumer":name,"allowedDomain":domain,"allowedPort":allowed_port,"upstreamConnects":len(seen),
            "unknownDestinationRejected":not is_chrome,
            "hostSuffixConfusableRejected":host_confusable_rejected if name == "supply-chain" else None,
            "privateDestinationRejected":is_chrome,
            "fixtureScope":"provider-carrier-private-reject" if is_chrome else
                            "finance-provider-allowlist-only" if is_finance else "consumer-domain-allowlist",
            "usesLegacyWireguard":False,
            "productionNetworkMutation":False,"gluetunRuntimeProven":False,
        },separators=(",",":")))
        return 0
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try: process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=2)
        if proxy is not None:
            proxy.shutdown()
            proxy.server_close()
        if server_thread is not None:
            server_thread.join(timeout=2)
        if dead_socket is not None:
            dead_socket.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"candidate-neutral fixture FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
