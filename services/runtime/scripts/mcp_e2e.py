#!/usr/bin/env python3
"""Run a real public-protocol Ordivon Runtime end-to-end journey."""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any


MODERN_PROTOCOL_VERSION = "2026-07-28"
LEGACY_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18")
SCHEMA_VERSION = 1
EXPECTED_TOOLS = {
    "artifact.content",
    "artifact.read",
    "credential.materialize",
    "input.ingest",
    "release.apply",
    "release.get",
    "runtime.describe",
    "job.cancel",
    "job.get",
    "job.list",
    "job.observe",
    "workspace.changes",
    "workspace.close",
    "workspace.content",
    "workspace.diff",
    "workspace.file",
    "workspace.exec",
    "workspace.execBound",
    "workspace.execBoundTrusted",
    "workspace.execCredentialBoundTrusted",
    "workspace.execPlan",
    "workspace.get",
    "workspace.list",
    "workspace.mutate",
    "workspace.open",
    "workspace.read",
}
TERMINAL = {"succeeded", "failed", "timed_out", "cancelled", "lost", "orphaned"}
PNG_FIXTURE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
BINARY_FIXTURE = b"PK\x03\x04\x00ordivon-binary\xff\x10payload"


def digest_bytes(value: bytes) -> str:
    return f"sha256:{hashlib.sha256(value).hexdigest()}"


def write_systemd_encrypted_credential(path: Path, plaintext: bytes) -> str:
    """Provision one non-sensitive E2E fixture through the systemd credential owner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    encrypted = path.with_name(f".{path.name}.encrypted-{uuid.uuid4().hex}")
    try:
        subprocess.run(
            [
                "systemd-creds",
                "encrypt",
                "--with-key=host",
                f"--name={path.name}",
                "-",
                str(encrypted),
            ],
            input=plaintext,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            pass_fds=subprocess_capability_fds(),
        )
        encrypted.chmod(0o600)
        encrypted.replace(path)
    finally:
        encrypted.unlink(missing_ok=True)
    return digest_bytes(plaintext)


def subprocess_capability_fds() -> tuple[int, ...]:
    """Preserve Runtime-presented FD capabilities across Python child spawns."""
    target = os.environ.get("CARGO_TARGET_DIR")
    prefix = "/proc/self/fd/"
    if not target or not target.startswith(prefix):
        return ()
    suffix = target[len(prefix) :]
    if not suffix.isdecimal():
        return ()
    fd = int(suffix)
    try:
        os.fstat(fd)
    except OSError as error:
        raise RuntimeError(
            "CARGO_TARGET_DIR references an unavailable Runtime capability FD"
        ) from error
    return (fd,)


def command(*argv: str, cwd: Path) -> str:
    result = subprocess.run(
        argv,
        cwd=cwd,
        check=True,
        text=True,
        capture_output=True,
        pass_fds=subprocess_capability_fds(),
    )
    return result.stdout.strip()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def live_docker_socket(
    candidates: tuple[Path, ...] = (Path("/run/docker.sock"), Path("/var/run/docker.sock")),
) -> Path | None:
    """Return a Docker socket only after a real _ping succeeds.

    A stale Unix socket inode is not host Docker capability and must not make the
    trusted-local acceptance path fail spuriously.
    """
    for path in candidates:
        if not path.exists():
            continue
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(1.0)
        try:
            client.connect(str(path))
            client.sendall(b"GET /_ping HTTP/1.0\r\n\r\n")
            response = http.client.HTTPResponse(client)
            response.begin()
            if response.status == 200 and response.read(64).strip() == b"OK":
                return path
        except (OSError, http.client.HTTPException, ValueError):
            pass
        finally:
            client.close()
    return None


def make_trusted_host_probe_script(probe_port: int, docker_socket: Path | None) -> str:
    return "\n".join(
        [
            "import http.client, json, os, pathlib, socket, subprocess",
            f"connection = socket.create_connection(('127.0.0.1', {probe_port}), timeout=3)",
            "network = connection.recv(128).decode('utf-8')",
            "connection.close()",
            f"docker_path = {str(docker_socket)!r}",
            "docker_ping = None",
            "if docker_path:",
            "    docker = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)",
            "    docker.settimeout(3)",
            "    try:",
            "        docker.connect(docker_path)",
            r"        docker.sendall(b'GET /_ping HTTP/1.0\r\n\r\n')",
            "        response = http.client.HTTPResponse(docker)",
            "        response.begin()",
            "        docker_ping = response.status == 200 and response.read(64).strip() == b'OK'",
            "    except (OSError, http.client.HTTPException, ValueError):",
            "        docker_ping = False",
            "    finally:",
            "        docker.close()",
            "systemd = subprocess.run(['/usr/bin/systemctl', 'show', '--property=Version', '--value'], text=True, capture_output=True)",
            r"pathlib.Path('job-created.txt').write_text('created-by-trusted-job\n')",
            "print(json.dumps({",
            "    'network': network,",
            "    'home': os.environ.get('HOME'),",
            "    'pathPresent': bool(os.environ.get('PATH')),",
            "    'sshVisible': pathlib.Path('/root/.ssh').exists(),",
            "    'configVisible': pathlib.Path('/root/.config').exists(),",
            "    'dockerSocket': docker_path,",
            "    'dockerPing': docker_ping,",
            "    'systemdExit': systemd.returncode,",
            "    'systemdVersion': systemd.stdout.strip(),",
            "}, sort_keys=True))",
        ]
    )


def host_network_probe() -> tuple[int, threading.Thread]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = int(listener.getsockname()[1])

    def serve() -> None:
        try:
            connection, _ = listener.accept()
            with connection:
                connection.sendall(b"ORDIVON_HOST_NETWORK_OK")
        finally:
            listener.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return port, thread


def parse_http_response(content_type: str, body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    text = body.decode("utf-8")
    if "text/event-stream" in content_type:
        lines = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
        if not lines:
            raise ValueError("SSE response contained no data event")
        return json.loads(lines[-1])
    return json.loads(text)


class McpRequestError(ValueError):
    def __init__(self, method: str, status: int, error: dict[str, Any]) -> None:
        super().__init__(f"MCP {method} failed with HTTP {status}: {error}")
        self.method = method
        self.status = status
        self.error = error


class McpClient:
    def __init__(
        self,
        endpoint: str,
        token: str,
        *,
        protocol_version: str = MODERN_PROTOCOL_VERSION,
        lifecycle: str = "modern",
        timeout: float = 15.0,
    ) -> None:
        if lifecycle not in {"modern", "legacy"}:
            raise ValueError("lifecycle must be modern or legacy")
        self.endpoint = endpoint
        self.token = token
        self.protocol_version = protocol_version
        self.lifecycle = lifecycle
        self.timeout = timeout
        self.request_id = 0
        self.session_id: str | None = None
        self.discovery: dict[str, Any] | None = None
        self.last_request_headers: list[tuple[str, str]] = []

    def _metadata(self) -> dict[str, Any]:
        return {
            "io.modelcontextprotocol/protocolVersion": self.protocol_version,
            "io.modelcontextprotocol/clientInfo": {
                "name": "ordivon-runtime-mcp-e2e",
                "version": "1",
            },
            "io.modelcontextprotocol/clientCapabilities": {},
        }

    def _headers(self, method: str, params: dict[str, Any] | None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol_version,
        }
        if self.lifecycle == "modern":
            headers["Mcp-Method"] = method
            if method == "tools/call" and isinstance(params, dict):
                name = params.get("name")
                if isinstance(name, str):
                    headers["Mcp-Name"] = name
        elif self.session_id is not None:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _payload(
        self,
        method: str,
        params: dict[str, Any] | None,
        request_id: int | None,
        *,
        include_modern_metadata: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if request_id is not None:
            payload["id"] = request_id
        request_params = dict(params or {})
        if self.lifecycle == "modern" and include_modern_metadata:
            request_params["_meta"] = self._metadata()
        if request_params:
            payload["params"] = request_params
        return payload

    def exchange(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        notification: bool = False,
        include_modern_metadata: bool = True,
        header_method: str | None = None,
        header_version: str | None = None,
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        request_id: int | None = None
        if not notification:
            self.request_id += 1
            request_id = self.request_id
        payload = self._payload(
            method,
            params,
            request_id,
            include_modern_metadata=include_modern_metadata,
        )
        headers = self._headers(method, params)
        if header_method is not None:
            headers["Mcp-Method"] = header_method
        if header_version is not None:
            headers["MCP-Protocol-Version"] = header_version
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        self.last_request_headers = request.header_items()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status = int(response.status)
                message = parse_http_response(response.headers.get("Content-Type", ""), response.read())
                response_headers = {key.lower(): value for key, value in response.headers.items()}
        except urllib.error.HTTPError as error:
            status = int(error.code)
            message = parse_http_response(error.headers.get("Content-Type", ""), error.read())
            response_headers = {key.lower(): value for key, value in error.headers.items()}
        if request_id is not None and (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or message.get("id") != request_id
            or ("result" in message) == ("error" in message)
        ):
            raise ValueError(f"invalid JSON-RPC response for {method}: {message}")
        return status, message, response_headers

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        status, message, _ = self.exchange(method, params)
        error = message.get("error")
        if status >= 400 or isinstance(error, dict):
            raise McpRequestError(method, status, error if isinstance(error, dict) else message)
        result = message.get("result")
        if not isinstance(result, dict):
            raise ValueError(f"MCP {method} returned no object result: {message}")
        return result

    def request_error(
        self, method: str, params: dict[str, Any] | None = None, **exchange_options: Any
    ) -> tuple[int, dict[str, Any]]:
        status, message, _ = self.exchange(method, params, **exchange_options)
        error = message.get("error")
        if status < 400 and not isinstance(error, dict):
            raise AssertionError(
                f"MCP {method} unexpectedly succeeded with headers {self.last_request_headers}: {message}"
            )
        return status, error if isinstance(error, dict) else message

    def discover(self) -> dict[str, Any]:
        if self.lifecycle != "modern":
            raise ValueError("server/discover belongs to the modern lifecycle")
        self.discovery = self.request("server/discover", {})
        if self.session_id is not None:
            raise ValueError("modern discovery unexpectedly created a Session")
        return self.discovery

    def initialize(self) -> dict[str, Any]:
        if self.lifecycle != "legacy":
            raise ValueError("initialize belongs to the legacy lifecycle")
        status, message, headers = self.exchange(
            "initialize",
            {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "ordivon-runtime-mcp-e2e", "version": "1"},
            },
        )
        error = message.get("error")
        if status >= 400 or isinstance(error, dict):
            raise McpRequestError("initialize", status, error if isinstance(error, dict) else message)
        session_id = headers.get("mcp-session-id")
        if not session_id:
            raise ValueError("legacy initialize omitted Mcp-Session-Id")
        self.session_id = session_id
        result = message.get("result")
        if not isinstance(result, dict):
            raise ValueError(f"initialize returned no object result: {message}")
        notify_status, _, _ = self.exchange("notifications/initialized", notification=True)
        if notify_status not in {200, 202, 204}:
            raise ValueError(f"initialized notification failed: HTTP {notify_status}")
        return result

    def tool_result(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.tool_result(name, arguments)
        if result.get("isError") is True:
            raise ValueError(f"tool {name} returned an error: {result}")
        structured = result.get("structuredContent")
        if not isinstance(structured, dict):
            raise ValueError(f"tool {name} omitted structuredContent: {result}")
        return structured


@dataclass
class ServerProcess:
    process: subprocess.Popen[str]
    log_path: Path

    def stop(self) -> None:
        if self.process.poll() is not None:
            return
        self.process.send_signal(signal.SIGINT)
        try:
            self.process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)


def wait_for_server(process: subprocess.Popen[str], endpoint: str, token: str, log_path: Path) -> McpClient:
    deadline = time.monotonic() + 15
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
            raise RuntimeError(f"ordivon-runtime exited early with {process.returncode}:\n{log[-8000:]}")
        client = McpClient(endpoint, token)
        try:
            client.discover()
            return client
        except (OSError, ValueError, urllib.error.URLError) as error:
            last_error = error
            time.sleep(0.1)
    raise RuntimeError(f"ordivon-runtime did not become ready: {last_error}")


def start_server(
    repo: Path,
    target_dir: Path,
    root: Path,
    port: int,
    token: str,
    *,
    max_runtime_ms: int | None = None,
    max_output_bytes: int | None = None,
    input_authorities: list[dict[str, str]] | None = None,
    credential_authorities: list[dict[str, Any]] | None = None,
    release_source_repo: Path | None = None,
    release_receipt_root: Path | None = None,
) -> ServerProcess:
    log_path = root / "server.log"
    log_handle = log_path.open("a", encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "RUST_LOG": "ordivon_runtime_mcp=info,rmcp=warn",
            "ORDIVON_BIND": f"127.0.0.1:{port}",
            "ORDIVON_BEARER_TOKEN": token,
            "ORDIVON_STORE_ROOT": str(root / "store"),
            "ORDIVON_REGISTRY_ROOT": str(root / "registry"),
            "ORDIVON_RUNNER_PATH": str(target_dir / "debug/ordivon-runtime-runner"),
            "ORDIVON_TRACE_PATH": str(root / "registry/runtime-trace.jsonl"),
        }
    )
    if max_runtime_ms is not None:
        env["ORDIVON_MAX_RUNTIME_MS"] = str(max_runtime_ms)
    if max_output_bytes is not None:
        env["ORDIVON_MAX_OUTPUT_BYTES"] = str(max_output_bytes)
    if input_authorities is not None:
        env["ORDIVON_INPUT_AUTHORITIES_JSON"] = json.dumps(input_authorities, separators=(",", ":"))
    if credential_authorities is not None:
        env["ORDIVON_CREDENTIAL_AUTHORITIES_JSON"] = json.dumps(
            credential_authorities, separators=(",", ":")
        )
    if release_source_repo is not None:
        receipt_root = release_receipt_root or (root / "release-receipts")
        release_env = root / "release-runtime.env"
        release_env.write_text("ORDIVON_BIND=127.0.0.1:1\n", encoding="utf-8")
        env.update(
            {
                "ORDIVON_RELEASE_SOURCE_REPO": str(release_source_repo),
                "ORDIVON_RELEASE_INSTALL_DIR": str(root / "release-install"),
                "ORDIVON_RELEASE_ENV_FILE": str(release_env),
                "ORDIVON_RELEASE_RECEIPT_ROOT": str(receipt_root),
                "ORDIVON_RELEASE_REQUIRED_REF": "HEAD",
                "ORDIVON_RELEASE_TIMEOUT_MS": "10000",
                "ORDIVON_RECONCILE_INTERVAL_MS": "100",
            }
        )
    process = subprocess.Popen(
        [str(target_dir / "debug/ordivon-runtime")],
        cwd=repo,
        env=env,
        text=True,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        pass_fds=subprocess_capability_fds(),
    )
    log_handle.close()
    return ServerProcess(process=process, log_path=log_path)


def create_source_repo(root: Path) -> tuple[Path, str]:
    source = root / "source-repo"
    source.mkdir(parents=True)
    command("git", "init", "-q", cwd=source)
    command("git", "config", "user.name", "Ordivon Acceptance", cwd=source)
    command("git", "config", "user.email", "acceptance@ordivon.invalid", cwd=source)
    (source / "README.md").write_text("hello\n", encoding="utf-8")
    (source / "append.txt").write_text("first\n", encoding="utf-8")
    (source / "pixel.png").write_bytes(PNG_FIXTURE)
    (source / "binary-fixture.bin").write_bytes(BINARY_FIXTURE)
    command("git", "add", ".", cwd=source)
    command("git", "commit", "-q", "-m", "acceptance source", cwd=source)
    return source, command("git", "rev-parse", "HEAD", cwd=source)


def create_fake_release_candidate(source: Path, revision: str) -> tuple[Path, str]:
    candidate = (
        source
        / "target"
        / "ordivon-release-candidates"
        / revision
        / "release"
    )
    candidate.mkdir(parents=True)
    manifest = candidate / "ordivon-deployment-manifest.json"
    manifest.write_text(
        json.dumps(
            {"schemaVersion": 2, "commit": revision, "kind": "mcp-e2e-release-candidate"},
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    deployer = candidate / "ordivon-runtime-deploy"
    deployer.write_text(
        """#!/usr/bin/python3
import argparse, json
from pathlib import Path

p = argparse.ArgumentParser(add_help=False)
p.add_argument('mode')
p.add_argument('--commit', required=True)
p.add_argument('--receipt-root', required=True)
p.add_argument('--effect-id', required=True)
p.add_argument('--effect-request-digest', required=True)
p.add_argument('--candidate-manifest-digest', required=True)
p.add_argument('--expected-tool-count', required=True, type=int)
args, _ = p.parse_known_args()
receipt = Path(args.receipt_root) / f'effect-{args.effect_id}'
receipt.mkdir(parents=True, exist_ok=True)
effect = {
    'contract': 'runtime_release_v1',
    'effectId': args.effect_id,
    'requestDigest': args.effect_request_digest,
    'commit': args.commit,
    'candidateManifestDigest': args.candidate_manifest_digest,
    'expectedToolCount': args.expected_tool_count,
}
(receipt / 'effect-request.json').write_text(json.dumps(effect, sort_keys=True) + chr(10))
(receipt / 'result.json').write_text(json.dumps({
    'schemaVersion': 2,
    'status': 'deployed',
    'commit': args.commit,
    'releaseEffect': effect,
    'probe': {
        'toolCount': args.expected_tool_count,
        'toolCatalogDigest': 'sha256:' + 'a' * 64,
    },
}, sort_keys=True) + chr(10))
print(json.dumps({'status': 'deployed', 'receipt': str(receipt)}, sort_keys=True))
""",
        encoding="utf-8",
    )
    deployer.chmod(0o755)
    return manifest, digest_bytes(manifest.read_bytes())


def wait_release_terminal(
    client: McpClient, client_request_id: str, timeout: float = 20.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = client.tool(
            "release.get",
            {"schemaVersion": SCHEMA_VERSION, "clientRequestId": client_request_id},
        )
        if last.get("effectTerminal") is True:
            return last
        time.sleep(0.1)
    raise TimeoutError(f"Runtime Release effect did not become terminal: {last}")


def reconciliation_required(observation: dict[str, Any]) -> bool:
    """Return true only when Runtime explicitly asks this exact Job to be reconciled."""
    return (
        observation.get("deliveryDisposition") == "reconciliation_required"
        and observation.get("recoveryRequired") is True
    )


def settle_reconciliation_required(
    client: McpClient, initial: dict[str, Any], timeout: float = 10.0
) -> tuple[dict[str, Any], bool]:
    """Targeted same-Job/same-Attempt reconciliation with no redispatch."""
    if not reconciliation_required(initial):
        return initial, False
    job_id = initial.get("jobId")
    attempt_id = initial.get("attemptId")
    if not isinstance(job_id, str) or not isinstance(attempt_id, str):
        raise AssertionError(f"reconciliation-required projection omitted exact identity: {initial}")
    deadline = time.monotonic() + timeout
    last = initial
    while reconciliation_required(last) and time.monotonic() < deadline:
        poll_after_ms = last.get("pollAfterMs")
        if isinstance(poll_after_ms, int) and poll_after_ms > 0:
            time.sleep(min(poll_after_ms / 1000.0, max(0.0, deadline - time.monotonic())))
        last = client.tool(
            "job.observe",
            {
                "schemaVersion": SCHEMA_VERSION,
                "jobId": job_id,
                "waitMs": 500,
                "waitUntil": "change_or_terminal",
                "stdoutTailBytes": 8192,
                "stderrTailBytes": 8192,
            },
        )
        if last.get("jobId") != job_id or last.get("attemptId") != attempt_id:
            raise AssertionError(
                "targeted reconciliation changed Job/Attempt identity: "
                f"{job_id}/{attempt_id} -> {last.get('jobId')}/{last.get('attemptId')}"
            )
    if reconciliation_required(last):
        raise TimeoutError(
            "reconciliation-required Job did not converge on the same Job/Attempt: "
            f"{last}"
        )
    return last, True


def wait_terminal(client: McpClient, job_id: str, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = client.tool(
            "job.observe",
            {
                "schemaVersion": SCHEMA_VERSION,
                "jobId": job_id,
                "waitMs": 500,
                "stdoutTailBytes": 8192,
                "stderrTailBytes": 8192,
            },
        )
        if reconciliation_required(last):
            remaining = max(0.1, deadline - time.monotonic())
            last, _ = settle_reconciliation_required(client, last, timeout=remaining)
        if last.get("status") in TERMINAL and not reconciliation_required(last):
            return last
    raise TimeoutError(f"Job did not become terminal: {last}")


def terminal_evidence_for_observation(
    client: McpClient, observation: dict[str, Any]
) -> dict[str, Any]:
    """Select retained terminal evidence that matches the observation's current standing."""
    job_id = observation.get("jobId")
    attempt_id = observation.get("attemptId")
    execution_disposition = observation.get("executionDisposition")
    delivery_disposition = observation.get("deliveryDisposition")
    reason_code = observation.get("executionReasonCode")
    if not isinstance(job_id, str) or not isinstance(attempt_id, str):
        raise AssertionError(f"terminal observation omitted exact identity: {observation}")
    descriptors = [
        artifact
        for artifact in observation.get("artifacts", [])
        if artifact.get("kind") == "terminal_evidence"
    ]
    observed: list[dict[str, Any]] = []
    for descriptor in descriptors:
        artifact_id = descriptor.get("artifactId")
        if not isinstance(artifact_id, str):
            continue
        artifact = client.tool(
            "artifact.read",
            {
                "schemaVersion": SCHEMA_VERSION,
                "jobId": job_id,
                "artifactId": artifact_id,
                "offset": 0,
                "maxBytes": 65_536,
            },
        )
        evidence = json.loads(artifact.get("content", "{}"))
        observed.append(evidence)
        if (
            evidence.get("attemptId") == attempt_id
            and evidence.get("executionDisposition") == execution_disposition
            and evidence.get("deliveryDisposition") == delivery_disposition
            and evidence.get("reasonCode") == reason_code
        ):
            return evidence
    raise AssertionError(
        "no retained terminal evidence matches current observation standing: "
        f"observation={observation} evidence={observed}"
    )


def run_journey(repo: Path, keep: bool, output: Path | None) -> dict[str, Any]:
    if os.geteuid() != 0:
        raise ValueError("MCP E2E requires root for systemd-run")
    if Path("/proc/1/comm").read_text(encoding="utf-8").strip() != "systemd":
        raise ValueError("MCP E2E requires systemd as PID 1")
    repo = repo.resolve()
    command("cargo", "build", "-p", "ordivon-runtime-core", "--no-default-features", "--features", "transactional-runtime", "--bin", "ordivon-runtime-runner", cwd=repo)
    command("cargo", "build", "-p", "ordivon-runtime-mcp", "--no-default-features", "--features", "legacy-runtime", "--bin", "ordivon-runtime", cwd=repo)
    metadata = json.loads(command("cargo", "metadata", "--no-deps", "--format-version", "1", cwd=repo))
    target_dir = Path(metadata["target_directory"])
    binary_digests: dict[str, str] = {}
    build_started_ns = time.time_ns()
    for binary in ("ordivon-runtime", "ordivon-runtime-runner"):
        path = target_dir / "debug" / binary
        if not path.is_file():
            raise RuntimeError(f"Cargo did not produce required binary: {binary}")
        binary_digests[binary] = digest_bytes(path.read_bytes())
        if path.stat().st_mtime_ns <= 0 or path.stat().st_size == 0:
            raise RuntimeError(f"Cargo produced an invalid binary: {path}")

    root = Path("/root/.local/share/ordivon-acceptance") / f"mcp-e2e-{uuid.uuid4()}"
    root.mkdir(parents=True)
    source, revision = create_source_repo(root)
    release_manifest, release_manifest_digest = create_fake_release_candidate(source, revision)
    release_receipt_root = root / "release-receipts"
    token = secrets.token_urlsafe(48)
    input_authority_root = root / "input-authorities/finance-prepared"
    input_authority_root.mkdir(parents=True)
    input_authority_source = input_authority_root / "payload.txt"
    input_authority_source.write_text("S0\n", encoding="utf-8")
    input_authorities = [{"name": "finance-prepared", "root": str(input_authority_root)}]
    credential_authority_root = root / "credential-authorities/finance-test"
    credential_authority_source = credential_authority_root / "api_key"
    credential_v1 = b"ORDIVON_E2E_CREDENTIAL_V1\n"
    credential_v2 = b"ORDIVON_E2E_CREDENTIAL_V2\n"
    credential_v1_digest = write_systemd_encrypted_credential(
        credential_authority_source, credential_v1
    )
    credential_authorities = [
        {
            "name": "finance-test",
            "root": str(credential_authority_root),
            "allowedPrincipals": ["principal:local-owner"],
        }
    ]
    port = free_port()
    endpoint = f"http://127.0.0.1:{port}/mcp"
    server = start_server(
        repo,
        target_dir,
        root,
        port,
        token,
        input_authorities=input_authorities,
        credential_authorities=credential_authorities,
        release_source_repo=source,
        release_receipt_root=release_receipt_root,
    )
    running_executable = Path(f"/proc/{server.process.pid}/exe").resolve()
    running_digest = digest_bytes(running_executable.read_bytes())
    if running_digest != binary_digests["ordivon-runtime"]:
        server.stop()
        raise RuntimeError(
            "running server binary does not match the built candidate: "
            f"{running_executable} {running_digest} != "
            f"{binary_digests['ordivon-runtime']}"
        )
    attempt_ids: list[str] = []
    result: dict[str, Any] = {
        "schemaVersion": 1,
        "head": command("git", "rev-parse", "HEAD", cwd=repo),
        "root": str(root),
        "endpoint": endpoint,
        "candidateBinaries": binary_digests,
        "runningServerExecutable": str(running_executable),
        "runningServerDigest": running_digest,
        "buildObservedAtNs": build_started_ns,
        "checks": [],
    }

    def check(name: str, condition: bool, detail: object = None) -> None:
        if not condition:
            raise AssertionError(f"check failed: {name}: {detail}")
        result["checks"].append({"name": name, "detail": detail})

    try:
        client = wait_for_server(server.process, endpoint, token, server.log_path)
        discovered = client.discovery or client.discover()
        discovery_meta = discovered.get("_meta", {})
        server_info = discovery_meta.get("io.modelcontextprotocol/serverInfo", {})
        check("discover-name", server_info.get("name") == "ordivon-runtime-mcp", server_info)
        check("discover-title", server_info.get("title") == "Ordivon Runtime", server_info)
        check(
            "discover-supported-versions",
            discovered.get("supportedVersions") == [MODERN_PROTOCOL_VERSION, *LEGACY_PROTOCOL_VERSIONS],
            discovered,
        )
        check(
            "discover-private-no-cache",
            discovered.get("ttlMs") == 0 and discovered.get("cacheScope") == "private",
            discovered,
        )
        catalog_digest = discovery_meta.get("com.ordivon/runtime/toolCatalogDigest")
        check(
            "discover-catalog-digest",
            isinstance(catalog_digest, str) and catalog_digest.startswith("sha256:") and len(catalog_digest) == 71,
            catalog_digest,
        )

        listed = client.request("tools/list")
        tool_entries = {
            tool.get("name"): tool
            for tool in listed.get("tools", [])
            if isinstance(tool, dict) and isinstance(tool.get("name"), str)
        }
        names = set(tool_entries)
        check("tool-catalog", names == EXPECTED_TOOLS, sorted(names))
        input_ingest_meta = tool_entries.get("input.ingest", {}).get("_meta", {})
        check(
            "input-ingest-default-no-file-param-advertisement",
            "openai/fileParams" not in input_ingest_meta,
            input_ingest_meta,
        )
        for legacy_version in LEGACY_PROTOCOL_VERSIONS:
            legacy = McpClient(
                endpoint,
                token,
                protocol_version=legacy_version,
                lifecycle="legacy",
            )
            initialized = legacy.initialize()
            check(
                f"legacy-initialize-{legacy_version}",
                initialized.get("protocolVersion") == legacy_version and legacy.session_id is not None,
                initialized,
            )
            legacy_tools = legacy.request("tools/list").get("tools", [])
            legacy_names = {
                tool.get("name")
                for tool in legacy_tools
                if isinstance(tool, dict) and isinstance(tool.get("name"), str)
            }
            check(
                f"legacy-catalog-{legacy_version}",
                legacy_names == names,
                sorted(legacy_names),
            )

        mismatch_status, mismatch_error = client.request_error("tools/list", header_method="tools/call")
        check(
            "modern-header-method-mismatch",
            mismatch_status == 400 and isinstance(mismatch_error.get("code"), int),
            mismatch_error,
        )
        missing_meta_status, missing_meta_error = client.request_error(
            "tools/list",
            {"_meta": {"io.modelcontextprotocol/protocolVersion": MODERN_PROTOCOL_VERSION}},
            include_modern_metadata=False,
        )
        check(
            "modern-inline-metadata-required",
            missing_meta_status == 400
            and missing_meta_error.get("code") == -32602
            and "required fields" in str(missing_meta_error.get("message"))
            and "io.modelcontextprotocol/" in str(missing_meta_error.get("message")),
            missing_meta_error,
        )
        for tool_name in sorted(EXPECTED_TOOLS - {"job.list"}):
            version_schema = (
                tool_entries.get(tool_name, {}).get("inputSchema", {}).get("properties", {}).get("schemaVersion", {})
            )
            check(
                f"schema-version-{tool_name}",
                version_schema.get("const") == SCHEMA_VERSION
                and version_schema.get("minimum") == SCHEMA_VERSION
                and version_schema.get("maximum") == SCHEMA_VERSION,
                version_schema,
            )
        exec_schema_text = json.dumps(tool_entries["workspace.exec"].get("inputSchema", {}), sort_keys=True)
        check(
            "exec-path-contract",
            "Absolute host path" in exec_schema_text
            and "Workspace root" in exec_schema_text
            and "hostDependencies" in exec_schema_text
            and "expectedDigest" in exec_schema_text,
            exec_schema_text,
        )
        bound_schema = tool_entries["workspace.execBound"].get("inputSchema", {})
        bound_schema_text = json.dumps(bound_schema, sort_keys=True)
        bound_execution = bound_schema.get("$defs", {}).get("WorkspaceExecBoundExecution", {})
        bound_input = bound_schema.get("$defs", {}).get("InputBindingRequest", {})
        check(
            "exec-bound-authority-contract",
            "sourcePath" not in bound_schema_text
            and "executionProfile" not in bound_execution.get("properties", {})
            and bound_schema.get("properties", {}).get("inputs", {}).get("minItems") == 1
            and set(bound_input.get("required", []))
            == {"authority", "relativeObject", "expectedDigest", "presentationRelativePath"},
            bound_schema,
        )
        credential_schema = tool_entries["workspace.execCredentialBoundTrusted"].get("inputSchema", {})
        credential_schema_text = json.dumps(credential_schema, sort_keys=True)
        credential_binding = credential_schema.get("$defs", {}).get("CredentialBindingRequest", {})
        check(
            "exec-credential-bound-contract",
            credential_schema.get("properties", {}).get("credentials", {}).get("minItems") == 1
            and set(credential_binding.get("required", [])) == {"authority", "credential"}
            and set(credential_binding.get("properties", {})) == {"authority", "credential"}
            and "expectedDigest" not in credential_schema_text
            and "relativeObject" not in credential_schema_text
            and "presentationName" not in credential_schema_text
            and "sourcePath" not in credential_schema_text,
            credential_schema,
        )
        changes_schema = tool_entries["workspace.changes"].get("inputSchema", {})
        changes_cursor = changes_schema.get("$defs", {}).get("WorkspaceChangeCursor", {})
        check(
            "changes-schema-contract",
            changes_schema.get("properties", {}).get("limit", {}).get("default") == 64
            and changes_schema.get("properties", {}).get("limit", {}).get("maximum") == 1024
            and changes_schema.get("properties", {}).get("maxBytes", {}).get("default") == 256 * 1024
            and changes_schema.get("properties", {}).get("maxBytes", {}).get("maximum") == 4 * 1024 * 1024
            and {"changeSetDigest", "afterPath", "afterKind"}
            <= set(changes_cursor.get("properties", {})),
            changes_schema,
        )
        mutate_schema_text = json.dumps(tool_entries["workspace.mutate"].get("inputSchema", {}), sort_keys=True)
        check(
            "mutation-digest-contract",
            "Required when the target already exists" in mutate_schema_text,
            mutate_schema_text,
        )

        runtime_description = client.tool(
            "runtime.describe",
            {"schemaVersion": SCHEMA_VERSION},
        )
        runtime_description_text = json.dumps(runtime_description, sort_keys=True)
        check(
            "describe-credential-authority-names-only",
            runtime_description.get("credentialAuthorities") == ["finance-test"]
            and str(credential_authority_root) not in runtime_description_text
            and "allowedPrincipals" not in runtime_description_text
            and "principal:local-owner" not in runtime_description_text,
            runtime_description,
        )
        described_targets = {
            target.get("target"): target
            for target in runtime_description.get("targets", [])
            if isinstance(target, dict)
        }
        linux_description = described_targets.get("local_linux", {})
        windows_description = described_targets.get("windows_native", {})
        windows_authorities = windows_description.get("windowsAuthorities", [])
        windows_immutable_authorities = windows_description.get(
            "windowsImmutableInputAuthorities", []
        )
        windows_contract_valid = not windows_description or (
            windows_description.get("hostDependencyCommitments") is False
            and windows_description.get("hostDependencyContinuityScope") is None
            and isinstance(windows_authorities, list)
            and isinstance(windows_immutable_authorities, list)
            and windows_immutable_authorities
            == (["limited"] if "limited" in windows_authorities else [])
            and windows_description.get("immutableInputs")
            is bool(windows_immutable_authorities)
        )
        check(
            "runtime-describe",
            runtime_description.get("schemaVersion") == SCHEMA_VERSION
            and isinstance(runtime_description.get("globalExecutionLimit"), int)
            and runtime_description.get("globalExecutionLimit", 0) > 0
            and isinstance(runtime_description.get("allowedExecutableRoots"), list)
            and isinstance(runtime_description.get("inputAuthorities"), list)
            and linux_description.get("configured") is True
            and linux_description.get("available") is True
            and set(linux_description.get("executionProfiles", []))
            == {"trusted_local", "contained_local"}
            and linux_description.get("structuredPlan") is True
            and linux_description.get("immutableInputs") is True
            and linux_description.get("hostDependencyCommitments") is True
            and linux_description.get("hostDependencyContinuityScope")
            == "runtime_host_namespace_path_witness"
            and windows_contract_valid
            and isinstance(linux_description.get("executionProvider"), dict)
            and str(linux_description.get("executionProvider", {}).get("executableDigest", "")).startswith(
                "sha256:"
            )
            and runtime_description.get("structuredReleaseConfigured") is True,
            runtime_description,
        )

        missing_revision_workspace_id = f"acceptance-missing-revision-{uuid.uuid4()}"
        missing_revision = client.tool_result(
            "workspace.open",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": missing_revision_workspace_id,
                "sourceRepo": str(source),
                "sourceRevision": "definitely-missing-revision",
            },
        )
        missing_revision_error = missing_revision.get("structuredContent", {}).get("error", {})
        check(
            "workspace-open-missing-revision",
            missing_revision.get("isError") is True
            and missing_revision_error.get("code") == "REVISION_NOT_FOUND"
            and missing_revision_error.get("field") == "sourceRevision"
            and missing_revision_error.get("commitState") == "not_committed"
            and missing_revision_error.get("retryClass") == "never",
            missing_revision,
        )
        missing_revision_lookup = client.tool_result(
            "workspace.get",
            {"schemaVersion": SCHEMA_VERSION, "workspaceId": missing_revision_workspace_id},
        )
        missing_revision_lookup_error = missing_revision_lookup.get("structuredContent", {}).get(
            "error", {}
        )
        check(
            "workspace-open-missing-revision-no-create",
            missing_revision_lookup.get("isError") is True
            and missing_revision_lookup_error.get("code") == "WORKSPACE_NOT_FOUND",
            missing_revision_lookup,
        )

        workspace_id = f"acceptance-{uuid.uuid4()}"
        opened = client.tool(
            "workspace.open",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "sourceRepo": str(source),
                "sourceRevision": revision,
            },
        )
        check("workspace-open", opened.get("sourceRevision") == revision, opened)
        workspace_get = client.tool(
            "workspace.get",
            {"schemaVersion": SCHEMA_VERSION, "workspaceId": workspace_id},
        )
        check(
            "workspace-get",
            workspace_get.get("workspaceId") == workspace_id
            and workspace_get.get("headMode") == "detached"
            and workspace_get.get("sourceRevision") == revision
            and workspace_get.get("currentHeadRevision") == revision,
            workspace_get,
        )
        workspace_list = client.tool("workspace.list", {"schemaVersion": SCHEMA_VERSION})
        listed_workspace = next(
            (item for item in workspace_list.get("workspaces", []) if item.get("workspaceId") == workspace_id),
            None,
        )
        check(
            "workspace-list",
            listed_workspace is not None
            and listed_workspace.get("sourceRevision") == revision
            and listed_workspace.get("currentHeadRevision") == revision,
            workspace_list,
        )

        release_request_id = f"release:{uuid.uuid4()}"
        release_apply_args = {
            "schemaVersion": SCHEMA_VERSION,
            "clientRequestId": release_request_id,
            "workspaceId": workspace_id,
            "commit": revision,
            "candidateManifestDigest": release_manifest_digest,
            "expectedToolCount": len(EXPECTED_TOOLS),
        }
        admitted_release = client.tool("release.apply", release_apply_args)
        admitted_projection = admitted_release.get("release", {})
        release_job_id = admitted_projection.get("jobId")
        check(
            "release-apply-admitted-before-background-dispatch",
            admitted_release.get("replayed") is False
            and admitted_projection.get("effectDisposition") == "admitted"
            and admitted_projection.get("effectTerminal") is False
            and admitted_projection.get("attemptState") == "accepted"
            and isinstance(release_job_id, str),
            admitted_release,
        )
        released = wait_release_terminal(client, release_request_id)
        check(
            "release-get-reconciles-receipt",
            released.get("effectDisposition") == "deployed"
            and released.get("effectTerminal") is True
            and released.get("receiptAvailable") is True
            and released.get("deployedToolCount") == len(EXPECTED_TOOLS)
            and released.get("jobId") == release_job_id
            and released.get("semanticCompletionEvaluated") is False,
            released,
        )
        release_execution = wait_terminal(client, str(release_job_id))
        check(
            "release-execution-converges-after-effect-receipt",
            release_execution.get("status") == "succeeded"
            and release_execution.get("executionTerminal") is True
            and release_execution.get("deliveryDisposition") == "committed",
            release_execution,
        )
        effect_id = released.get("effectId")
        deterministic_receipt = release_receipt_root / f"effect-{effect_id}"
        check(
            "release-deterministic-receipt",
            isinstance(effect_id, str)
            and len(effect_id) == 64
            and deterministic_receipt.is_dir()
            and (deterministic_receipt / "result.json").is_file(),
            {"effectId": effect_id, "receipt": str(deterministic_receipt)},
        )

        # Exact replay must return historical release truth before consulting current
        # candidate bytes; mutate the candidate manifest to prove no physical repeat.
        release_manifest.write_text("candidate-drift-after-effect\n", encoding="utf-8")
        replayed_release = client.tool("release.apply", release_apply_args)
        check(
            "release-exact-replay-ignores-current-candidate-drift",
            replayed_release.get("replayed") is True
            and replayed_release.get("release", {}).get("jobId") == release_job_id
            and replayed_release.get("release", {}).get("effectDisposition") == "deployed"
            and len(list(release_receipt_root.glob("effect-*"))) == 1,
            replayed_release,
        )

        full = client.tool(
            "workspace.read",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "relativePath": "README.md",
                "mode": "FULL",
                "offset": 0,
                "maxBytes": 4096,
            },
        )
        check("workspace-read-full", full.get("content") == "hello\n", full)

        file_result = client.tool_result(
            "workspace.file",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "relativePath": "binary-fixture.bin",
                "expectedDigest": digest_bytes(BINARY_FIXTURE),
                "maxBytes": 4096,
                "mediaType": "application/octet-stream",
            },
        )
        file_structured = file_result.get("structuredContent")
        file_blocks = file_result.get("content")
        file_block = (
            file_blocks[0]
            if isinstance(file_blocks, list) and len(file_blocks) == 1 and isinstance(file_blocks[0], dict)
            else {}
        )
        file_resource = file_block.get("resource")
        file_blob = file_resource.get("blob") if isinstance(file_resource, dict) else None
        decoded_file = base64.b64decode(file_blob, validate=True) if isinstance(file_blob, str) else b""
        check(
            "workspace-file-binary-resource",
            file_result.get("isError") is False
            and isinstance(file_structured, dict)
            and file_structured.get("workspaceId") == workspace_id
            and file_structured.get("relativePath") == "binary-fixture.bin"
            and file_structured.get("digest") == digest_bytes(BINARY_FIXTURE)
            and file_structured.get("byteLength") == len(BINARY_FIXTURE)
            and file_structured.get("mediaType") == "application/octet-stream"
            and file_structured.get("mediaTypeStanding") == "CALLER_DECLARED_UNVERIFIED"
            and file_block.get("type") == "resource"
            and isinstance(file_resource, dict)
            and file_resource.get("mimeType") == "application/octet-stream"
            and decoded_file == BINARY_FIXTURE,
            {
                "structuredContent": file_structured,
                "blockType": file_block.get("type"),
                "resourceMimeType": file_resource.get("mimeType") if isinstance(file_resource, dict) else None,
                "decodedDigest": digest_bytes(decoded_file),
            },
        )
        stale_file = client.tool_result(
            "workspace.file",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "relativePath": "binary-fixture.bin",
                "expectedDigest": "sha256:" + "0" * 64,
                "maxBytes": 4096,
            },
        )
        stale_file_structured = stale_file.get("structuredContent")
        stale_file_error = stale_file_structured.get("error") if isinstance(stale_file_structured, dict) else None
        check(
            "workspace-file-digest-binding",
            stale_file.get("isError") is True
            and isinstance(stale_file_error, dict)
            and stale_file_error.get("code") == "REVISION_MISMATCH"
            and stale_file_error.get("field") == "expectedDigest",
            stale_file,
        )

        content_request = {
            "schemaVersion": SCHEMA_VERSION,
            "workspaceId": workspace_id,
            "relativePath": "pixel.png",
            "expectedDigest": digest_bytes(PNG_FIXTURE),
            "maxBytes": 4096,
        }
        native_content = client.tool_result("workspace.content", content_request)
        native_structured = native_content.get("structuredContent")
        native_blocks = native_content.get("content")
        native_block = (
            native_blocks[0]
            if isinstance(native_blocks, list) and len(native_blocks) == 1 and isinstance(native_blocks[0], dict)
            else {}
        )
        native_data = native_block.get("data")
        decoded_native = (
            base64.b64decode(native_data, validate=True) if isinstance(native_data, str) else b""
        )
        check(
            "workspace-content-native-image",
            native_content.get("isError") is False
            and isinstance(native_structured, dict)
            and native_structured.get("workspaceId") == workspace_id
            and native_structured.get("relativePath") == "pixel.png"
            and native_structured.get("digest") == digest_bytes(PNG_FIXTURE)
            and native_structured.get("mediaType") == "image/png"
            and native_structured.get("byteLength") == len(PNG_FIXTURE)
            and native_block.get("type") == "image"
            and native_block.get("mimeType") == "image/png"
            and decoded_native == PNG_FIXTURE,
            {
                "structuredContent": native_structured,
                "blockType": native_block.get("type"),
                "mimeType": native_block.get("mimeType"),
                "decodedDigest": digest_bytes(decoded_native),
            },
        )

        stale_content_request = dict(content_request)
        stale_content_request["expectedDigest"] = "sha256:" + "0" * 64
        stale_content = client.tool_result("workspace.content", stale_content_request)
        stale_structured = stale_content.get("structuredContent")
        stale_error = (
            stale_structured.get("error") if isinstance(stale_structured, dict) else None
        )
        check(
            "workspace-content-digest-binding",
            stale_content.get("isError") is True
            and isinstance(stale_error, dict)
            and stale_error.get("code") == "REVISION_MISMATCH"
            and stale_error.get("field") == "expectedDigest",
            stale_content,
        )

        sliced = client.tool(
            "workspace.read",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "relativePath": "README.md",
                "mode": "SLICE",
                "offset": 1,
                "maxBytes": 3,
            },
        )
        check("workspace-read-slice", sliced.get("content") == "ell", sliced)
        missing_digest = client.tool_result(
            "workspace.mutate",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "mutations": [
                    {
                        "relativePath": "README.md",
                        "mode": "REPLACE_EXACT",
                        "content": "replacement",
                        "expectedText": "hello\n",
                    }
                ],
            },
        )
        missing_digest_error = missing_digest.get("structuredContent", {}).get("error", {})
        check(
            "mutation-existing-requires-digest",
            missing_digest.get("isError") is True
            and missing_digest_error.get("field") == "mutations[0].expectedDigest",
            missing_digest,
        )

        mutated = client.tool(
            "workspace.mutate",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "mutations": [
                    {
                        "relativePath": "generated.txt",
                        "mode": "WRITE",
                        "content": "generated\n",
                    },
                    {
                        "relativePath": "append.txt",
                        "mode": "APPEND",
                        "content": "second\n",
                        "expectedDigest": digest_bytes(b"first\n"),
                    },
                    {
                        "relativePath": "README.md",
                        "mode": "REPLACE_EXACT",
                        "content": "hello accepted\n",
                        "expectedDigest": full["digest"],
                        "expectedText": "hello\n",
                    },
                ],
            },
        )
        check("workspace-mutate", len(mutated.get("mutations", [])) == 3, mutated)

        changes_first = client.tool(
            "workspace.changes",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "limit": 1,
                "maxBytes": 4096,
            },
        )
        first_change_entries = changes_first.get("entries", [])
        first_change_cursor = changes_first.get("nextCursor")
        check(
            "workspace-changes-page-1",
            len(first_change_entries) == 1
            and changes_first.get("complete") is False
            and isinstance(changes_first.get("changeSetDigest"), str)
            and isinstance(first_change_cursor, dict)
            and changes_first.get("entryBytes", 0) <= 4096
            and changes_first.get("totalEntries", 0) >= 2
            and changes_first.get("remainingEntries", 0) >= 1,
            changes_first,
        )
        changes_second = client.tool(
            "workspace.changes",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "limit": 1,
                "maxBytes": 4096,
                "cursor": first_change_cursor,
            },
        )
        second_change_entries = changes_second.get("entries", [])
        check(
            "workspace-changes-page-2",
            len(second_change_entries) == 1
            and changes_second.get("changeSetDigest") == changes_first.get("changeSetDigest")
            and first_change_entries[0] != second_change_entries[0]
            and changes_second.get("entryBytes", 0) <= 4096
            and changes_second.get("remainingEntries", 0) < changes_first.get("remainingEntries", 0),
            changes_second,
        )
        client.tool(
            "workspace.mutate",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "mutations": [
                    {
                        "relativePath": "changes-drift.txt",
                        "mode": "WRITE",
                        "content": "new change-set member\n",
                    }
                ],
            },
        )
        stale_changes = client.tool_result(
            "workspace.changes",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "limit": 1,
                "maxBytes": 4096,
                "cursor": first_change_cursor,
            },
        )
        stale_changes_error = stale_changes.get("structuredContent", {}).get("error", {})
        check(
            "workspace-changes-cursor-drift",
            stale_changes.get("isError") is True
            and stale_changes_error.get("code") == "WORKSPACE_STATE_MISMATCH"
            and stale_changes_error.get("field") == "cursor.changeSetDigest",
            stale_changes,
        )

        diff = client.tool(
            "workspace.diff",
            {"schemaVersion": SCHEMA_VERSION, "workspaceId": workspace_id, "maxBytes": 65_536},
        )
        check("workspace-diff", "hello accepted" in diff.get("diff", ""), diff)
        check("workspace-untracked", "generated.txt" in diff.get("untrackedPaths", []), diff)

        proposal_request_id = f"request:{uuid.uuid4()}"
        proposal_execution = {
            "workspaceId": workspace_id,
            "executable": "/usr/bin/python3",
            "args": ["-c", "print('PROPOSAL_DEFAULTS', flush=True)"],
            "cwdRelative": ".",
            "env": {},
        }
        proposal_submitted = client.tool(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": proposal_request_id,
                "execution": proposal_execution,
                "waitMs": 30_000,
                "stdoutTailBytes": 4096,
                "stderrTailBytes": 4096,
            },
        )
        proposal_submitted, _ = settle_reconciliation_required(client, proposal_submitted)
        proposal_job_id = str(proposal_submitted["jobId"])
        proposal_attempt_id = str(proposal_submitted["attemptId"])
        attempt_ids.append(proposal_attempt_id)
        check(
            "proposal-default-resolution",
            proposal_submitted.get("status") == "succeeded"
            and proposal_submitted.get("stdoutTail") == "PROPOSAL_DEFAULTS\n"
            and proposal_submitted.get("effectiveLimits")
            == {
                "timeoutMs": 900_000,
                "stdoutLimitBytes": 16 * 1024 * 1024,
                "stderrLimitBytes": 16 * 1024 * 1024,
            },
            proposal_submitted,
        )

        expected_stdout = "MCP_E2E_🙂\n"
        execution_request_id = f"request:{uuid.uuid4()}"
        execution = {
            "workspaceId": workspace_id,
            "executable": "/usr/bin/python3",
            "args": [
                "-c",
                "import sys; print('MCP_E2E_🙂', flush=True); print('stderr-e2e', file=sys.stderr, flush=True)",
            ],
            "cwdRelative": ".",
            "env": {},
            "timeoutMs": 10_000,
            "stdoutLimitBytes": 65_536,
            "stderrLimitBytes": 65_536,
        }
        submitted = client.tool(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": execution_request_id,
                "execution": execution,
                "waitMs": 30_000,
                "stdoutTailBytes": 8192,
                "stderrTailBytes": 8192,
            },
        )
        submitted, _ = settle_reconciliation_required(client, submitted)
        check("workspace-exec", submitted.get("status") == "succeeded", submitted)
        job_id = str(submitted["jobId"])
        attempt_id = str(submitted["attemptId"])
        attempt_ids.append(attempt_id)
        check("exec-stdout", submitted.get("stdoutTail") == expected_stdout, submitted)

        host_dependency = root / "host-runtime-prerequisite.txt"
        host_dependency.write_bytes(b"HOST_DEP_V1\n")
        host_dependency_v1_digest = digest_bytes(host_dependency.read_bytes())
        host_dependency_request_id = f"request:host-dependency:{uuid.uuid4()}"
        host_dependency_execution = {
            "workspaceId": workspace_id,
            "executable": "/usr/bin/cat",
            "args": [str(host_dependency)],
            "cwdRelative": ".",
            "env": {},
            "hostDependencies": [{"path": str(host_dependency), "expectedDigest": host_dependency_v1_digest}],
        }
        host_dependency_initial = client.tool(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": host_dependency_request_id,
                "execution": host_dependency_execution,
                "waitMs": 30_000,
                "stdoutTailBytes": 4096,
                "stderrTailBytes": 4096,
            },
        )
        host_dependency_first, host_dependency_reconciled = settle_reconciliation_required(
            client, host_dependency_initial
        )
        host_dependency_first_job = str(host_dependency_first["jobId"])
        if host_dependency_reconciled:
            check(
                "host-dependency-reconciliation-same-attempt",
                host_dependency_first.get("jobId") == host_dependency_initial.get("jobId")
                and host_dependency_first.get("attemptId")
                == host_dependency_initial.get("attemptId"),
                {"initial": host_dependency_initial, "reconciled": host_dependency_first},
            )
        check(
            "host-dependency-v1-exec",
            host_dependency_first.get("status") == "succeeded"
            and host_dependency_first.get("stdoutTail") == "HOST_DEP_V1\n",
            host_dependency_first,
        )
        host_dependency_first_inspection = client.tool(
            "job.get",
            {"schemaVersion": SCHEMA_VERSION, "jobId": host_dependency_first_job, "eventLimit": 10},
        )
        host_dependency_v1_operation = host_dependency_first_inspection.get("job", {}).get("operationDigest")
        host_dependency_evidence = terminal_evidence_for_observation(
            client, host_dependency_first
        )
        check(
            "host-dependency-terminal-evidence",
            host_dependency_evidence.get("hostDependencies")
            == [{"path": str(host_dependency), "expectedDigest": host_dependency_v1_digest}]
            and host_dependency_evidence.get("hostDependencyContinuity")
            == "no_runtime_path_drift_observed"
            and host_dependency_evidence.get("hostDependencyContinuityScope")
            == "runtime_host_namespace_path_witness",
            host_dependency_evidence,
        )
        if host_dependency_reconciled:
            check(
                "host-dependency-recovery-lineage-separate-from-outcome",
                isinstance(host_dependency_evidence.get("supersedesArtifactId"), str)
                and host_dependency_evidence.get("reasonCode")
                == host_dependency_first.get("executionReasonCode")
                and host_dependency_evidence.get("reasonCode")
                != "LATE_IDENTITY_BOUND_RUNNER_RESULT",
                host_dependency_evidence,
            )

        host_dependency.write_bytes(b"HOST_DEP_V2\n")
        host_dependency_v2_digest = digest_bytes(host_dependency.read_bytes())
        host_dependency_replay = client.tool(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": host_dependency_request_id,
                "execution": host_dependency_execution,
                "waitMs": 30_000,
                "stdoutTailBytes": 4096,
                "stderrTailBytes": 4096,
            },
        )
        check(
            "host-dependency-exact-replay-before-current-world",
            host_dependency_replay.get("jobId") == host_dependency_first_job
            and host_dependency_replay.get("status") == "succeeded"
            and host_dependency_replay.get("stdoutTail") == "HOST_DEP_V1\n",
            host_dependency_replay,
        )

        stale_host_dependency = client.tool_result(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": f"request:host-dependency-stale:{uuid.uuid4()}",
                "execution": host_dependency_execution,
                "waitMs": 0,
                "stdoutTailBytes": 4,
                "stderrTailBytes": 4,
            },
        )
        stale_host_dependency_error = stale_host_dependency.get("structuredContent", {}).get("error", {})
        check(
            "host-dependency-stale-new-admission-fails",
            stale_host_dependency.get("isError") is True
            and stale_host_dependency_error.get("code") == "INVALID_REQUEST"
            and stale_host_dependency_error.get("commitState") == "not_committed",
            stale_host_dependency,
        )

        host_dependency_execution_v2 = json.loads(json.dumps(host_dependency_execution))
        host_dependency_execution_v2["hostDependencies"][0]["expectedDigest"] = host_dependency_v2_digest
        host_dependency_v2 = client.tool(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": f"request:host-dependency-v2:{uuid.uuid4()}",
                "execution": host_dependency_execution_v2,
                "waitMs": 30_000,
                "stdoutTailBytes": 4096,
                "stderrTailBytes": 4096,
            },
        )
        host_dependency_v2, _ = settle_reconciliation_required(client, host_dependency_v2)
        host_dependency_v2_job = str(host_dependency_v2["jobId"])
        host_dependency_v2_inspection = client.tool(
            "job.get",
            {"schemaVersion": SCHEMA_VERSION, "jobId": host_dependency_v2_job, "eventLimit": 10},
        )
        host_dependency_v2_operation = host_dependency_v2_inspection.get("job", {}).get("operationDigest")
        check(
            "host-dependency-v2-binds-distinct-operation",
            host_dependency_v2.get("status") == "succeeded"
            and host_dependency_v2.get("stdoutTail") == "HOST_DEP_V2\n"
            and isinstance(host_dependency_v1_operation, str)
            and isinstance(host_dependency_v2_operation, str)
            and host_dependency_v1_operation != host_dependency_v2_operation,
            {"v1": host_dependency_first_inspection, "v2": host_dependency_v2_inspection},
        )

        bound_request_id = f"request:{uuid.uuid4()}"
        bound_expected_digest = digest_bytes(b"S0\n")
        bound_script = "\n".join(
            [
                "import json, os, pathlib",
                "root = pathlib.Path(os.environ['ORDIVON_INPUT_ROOT'])",
                "path = root / 'finance-lab/payload.txt'",
                "value = path.read_text()",
                "try:",
                "    path.write_text('MUTATED\\n')",
                "    write = 'unexpected-success'",
                "except OSError as error:",
                "    write = str(error)",
                "pathlib.Path('bound-scratch.txt').write_text('scratch-ok\\n')",
                "print(json.dumps({'input': value, 'write': write, 'inputRoot': str(root)}, sort_keys=True))",
            ]
        )
        bound_request = {
            "schemaVersion": SCHEMA_VERSION,
            "clientRequestId": bound_request_id,
            "execution": {
                "workspaceId": workspace_id,
                "executable": "/usr/bin/python3",
                "args": ["-c", bound_script],
                "cwdRelative": ".",
                "env": {},
            },
            "inputs": [
                {
                    "authority": "finance-prepared",
                    "relativeObject": "payload.txt",
                    "expectedDigest": bound_expected_digest,
                    "presentationRelativePath": "finance-lab/payload.txt",
                }
            ],
            "waitMs": 30_000,
            "stdoutTailBytes": 8192,
            "stderrTailBytes": 8192,
        }
        bound = client.tool("workspace.execBound", bound_request)
        bound, _ = settle_reconciliation_required(client, bound)
        bound_job_id = str(bound["jobId"])
        bound_attempt_id = str(bound["attemptId"])
        attempt_ids.append(bound_attempt_id)
        bound_stdout = json.loads(bound.get("stdoutTail", "").strip())
        check(
            "exec-bound-contained-read-only",
            bound.get("status") == "succeeded"
            and bound_stdout.get("input") == "S0\n"
            and "Read-only file system" in str(bound_stdout.get("write"))
            and bound_stdout.get("inputRoot") == "/run/ordivon/inputs",
            {"observation": bound, "stdout": bound_stdout},
        )
        bound_scratch = client.tool(
            "workspace.read",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "relativePath": "bound-scratch.txt",
                "mode": "FULL",
                "offset": 0,
                "maxBytes": 4096,
            },
        )
        check("exec-bound-workspace-scratch", bound_scratch.get("content") == "scratch-ok\n", bound_scratch)
        bound_evidence = terminal_evidence_for_observation(client, bound)
        bound_terminal_text = json.dumps(bound_evidence, sort_keys=True)
        effective_inputs = bound_evidence.get("effectiveInputs", [])
        check(
            "exec-bound-terminal-input-closure",
            isinstance(bound_evidence.get("inputSetId"), str)
            and len(effective_inputs) == 1
            and effective_inputs[0].get("authority") == "finance-prepared"
            and effective_inputs[0].get("digest") == bound_expected_digest
            and effective_inputs[0].get("presentationRelativePath") == "finance-lab/payload.txt"
            and effective_inputs[0].get("access") == "read_only"
            and str(input_authority_root) not in bound_terminal_text
            and "input-materializations/" not in bound_terminal_text
            and "job-inputs/" not in bound_terminal_text,
            bound_evidence,
        )
        input_authority_source.write_text("S1\n", encoding="utf-8")
        bound_replay = client.tool("workspace.execBound", bound_request)
        check(
            "exec-bound-replay-ignores-current-authority",
            bound_replay.get("jobId") == bound_job_id
            and bound_replay.get("attemptId") == bound_attempt_id
            and json.loads(bound_replay.get("stdoutTail", "").strip()).get("input") == "S0\n",
            bound_replay,
        )
        conflicting_bound_request = json.loads(json.dumps(bound_request))
        conflicting_bound_request["inputs"][0]["expectedDigest"] = digest_bytes(b"S1\n")
        bound_conflict = client.tool_result("workspace.execBound", conflicting_bound_request)
        bound_conflict_error = bound_conflict.get("structuredContent", {}).get("error", {})
        check(
            "exec-bound-idempotency-conflict",
            bound_conflict.get("isError") is True
            and bound_conflict_error.get("code") == "IDEMPOTENCY_CONFLICT",
            bound_conflict,
        )

        credential_request_id = f"request:credential:{uuid.uuid4()}"
        credential_script = "\n".join(
            [
                "import hashlib, json, os, pathlib",
                "root = pathlib.Path(os.environ['CREDENTIALS_DIRECTORY'])",
                "path = root / 'api_key'",
                "data = path.read_bytes()",
                "print(json.dumps({'credentialSha256': 'sha256:' + hashlib.sha256(data).hexdigest(), 'regular': path.is_file()}, sort_keys=True))",
            ]
        )
        credential_request = {
            "schemaVersion": SCHEMA_VERSION,
            "clientRequestId": credential_request_id,
            "execution": {
                "workspaceId": workspace_id,
                "executable": "/usr/bin/python3",
                "args": ["-c", credential_script],
                "cwdRelative": ".",
                "env": {},
            },
            "credentials": [
                {"authority": "finance-test", "credential": "api_key"}
            ],
            "waitMs": 30_000,
            "stdoutTailBytes": 8192,
            "stderrTailBytes": 8192,
        }
        credential_first = client.tool(
            "workspace.execCredentialBoundTrusted", credential_request
        )
        credential_first, _ = settle_reconciliation_required(client, credential_first)
        credential_job_id = str(credential_first["jobId"])
        credential_attempt_id = str(credential_first["attemptId"])
        attempt_ids.append(credential_attempt_id)
        if credential_first.get("status") not in TERMINAL:
            credential_first = wait_terminal(client, credential_job_id)
        credential_first_text = credential_first.get("stdoutTail", "").strip()
        credential_first_stdout = (
            json.loads(credential_first_text) if credential_first_text else {}
        )
        check(
            "exec-credential-bound-v1",
            credential_first.get("status") == "succeeded"
            and credential_first_stdout.get("credentialSha256") == credential_v1_digest
            and credential_first_stdout.get("regular") is True
            and credential_v1.decode().strip() not in credential_first.get("stdoutTail", ""),
            {"observation": credential_first, "stdout": credential_first_stdout},
        )

        with closing(sqlite3.connect(root / "registry/registry.sqlite3")) as connection, connection:
            row = connection.execute(
                "SELECT execution_plan_json FROM jobs WHERE job_id=?",
                (credential_job_id,),
            ).fetchone()
        check("exec-credential-plan-present", row is not None, row)
        credential_plan_text = str(row[0])
        credential_plan = json.loads(credential_plan_text)
        check(
            "exec-credential-durable-plan-minimal",
            isinstance(credential_plan.get("credentialSetId"), str)
            and "effectiveCredentials" not in credential_plan
            and "credentials" not in credential_plan
            and "credentialAuthorities" not in credential_plan
            and "finance-test" not in credential_plan_text
            and str(credential_authority_root) not in credential_plan_text
            and credential_v1_digest not in credential_plan_text,
            credential_plan,
        )

        credential_owned_root = root / "store/job-credentials" / credential_job_id
        cleanup_deadline = time.monotonic() + 5
        while credential_owned_root.exists() and time.monotonic() < cleanup_deadline:
            time.sleep(0.05)
        check(
            "exec-credential-terminal-ciphertext-reclaimed",
            not credential_owned_root.exists(),
            str(credential_owned_root),
        )

        credential_v2_digest = write_systemd_encrypted_credential(
            credential_authority_source, credential_v2
        )
        credential_replay = client.tool(
            "workspace.execCredentialBoundTrusted", credential_request
        )
        credential_replay, _ = settle_reconciliation_required(client, credential_replay)
        if credential_replay.get("status") not in TERMINAL:
            credential_replay = wait_terminal(client, credential_job_id)
        credential_replay_text = credential_replay.get("stdoutTail", "").strip()
        credential_replay_stdout = (
            json.loads(credential_replay_text) if credential_replay_text else {}
        )
        check(
            "exec-credential-replay-ignores-rotated-authority",
            credential_replay.get("jobId") == credential_job_id
            and credential_replay.get("attemptId") == credential_attempt_id
            and credential_replay_stdout.get("credentialSha256") == credential_v1_digest
            and not credential_owned_root.exists(),
            credential_replay,
        )

        credential_v2_request = json.loads(json.dumps(credential_request))
        credential_v2_request["clientRequestId"] = f"request:credential-v2:{uuid.uuid4()}"
        credential_second = client.tool(
            "workspace.execCredentialBoundTrusted", credential_v2_request
        )
        credential_second, _ = settle_reconciliation_required(client, credential_second)
        credential_second_job_id = str(credential_second["jobId"])
        if credential_second.get("status") not in TERMINAL:
            credential_second = wait_terminal(client, credential_second_job_id)
        credential_second_text = credential_second.get("stdoutTail", "").strip()
        credential_second_stdout = (
            json.loads(credential_second_text) if credential_second_text else {}
        )
        check(
            "exec-credential-new-request-sees-rotated-version",
            credential_second.get("status") == "succeeded"
            and credential_second.get("jobId") != credential_job_id
            and credential_second_stdout.get("credentialSha256") == credential_v2_digest,
            {"observation": credential_second, "stdout": credential_second_stdout},
        )

        exec_plan = client.tool(
            "workspace.execPlan",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": f"request:{uuid.uuid4()}",
                "execution": {
                    "workspaceId": workspace_id,
                    "steps": [
                        {
                            "id": "prepare",
                            "executable": "/usr/bin/python3",
                            "args": ["-c", "print('PLAN_PREPARE', flush=True)"],
                            "cwdRelative": ".",
                            "env": {},
                            "timeoutMs": 5_000,
                        },
                        {
                            "id": "fail",
                            "executable": "/usr/bin/python3",
                            "args": ["-c", "print('PLAN_FAIL', flush=True); raise SystemExit(7)"],
                            "cwdRelative": ".",
                            "env": {},
                            "timeoutMs": 5_000,
                        },
                        {
                            "id": "must-not-run",
                            "executable": "/usr/bin/python3",
                            "args": ["-c", "print('PLAN_MUST_NOT_RUN', flush=True)"],
                            "cwdRelative": ".",
                            "env": {},
                            "timeoutMs": 5_000,
                        },
                    ],
                    "stdoutLimitBytes": 65_536,
                    "stderrLimitBytes": 65_536,
                },
                "waitMs": 30_000,
                "stdoutTailBytes": 8192,
                "stderrTailBytes": 8192,
            },
        )
        exec_plan, _ = settle_reconciliation_required(client, exec_plan)
        attempt_ids.append(str(exec_plan["attemptId"]))
        check(
            "workspace-exec-plan-fail-fast",
            exec_plan.get("status") == "failed"
            and exec_plan.get("failedStepId") == "fail"
            and exec_plan.get("failedStepIndex") == 1
            and exec_plan.get("completedSteps") == 1
            and exec_plan.get("totalSteps") == 3
            and "PLAN_PREPARE" in exec_plan.get("stdoutTail", "")
            and "PLAN_FAIL" in exec_plan.get("stdoutTail", "")
            and "PLAN_MUST_NOT_RUN" not in exec_plan.get("stdoutTail", ""),
            exec_plan,
        )

        probe_port, probe_thread = host_network_probe()
        docker_socket = live_docker_socket()
        probe_script = make_trusted_host_probe_script(probe_port, docker_socket)
        host_probe = client.tool(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": f"request:{uuid.uuid4()}",
                "execution": {
                    **execution,
                    "args": ["-c", probe_script],
                },
                "waitMs": 30_000,
                "stdoutTailBytes": 16_384,
                "stderrTailBytes": 16_384,
            },
        )
        host_probe, _ = settle_reconciliation_required(client, host_probe)
        probe_thread.join(timeout=5)
        check("trusted-host-job", host_probe.get("status") == "succeeded", host_probe)
        probe = json.loads(host_probe.get("stdoutTail", "").strip())
        check("trusted-host-network", probe.get("network") == "ORDIVON_HOST_NETWORK_OK", probe)
        check(
            "trusted-host-environment",
            probe.get("home") == os.environ.get("HOME") and probe.get("pathPresent") is True,
            probe,
        )
        check("trusted-host-config", probe.get("sshVisible") is True and probe.get("configVisible") is True, probe)
        if docker_socket is not None:
            check("trusted-host-docker", probe.get("dockerPing") is True, probe)
        check(
            "trusted-host-systemd",
            probe.get("systemdExit") == 0 and bool(probe.get("systemdVersion")),
            probe,
        )
        created = client.tool(
            "workspace.read",
            {
                "schemaVersion": SCHEMA_VERSION,
                "workspaceId": workspace_id,
                "relativePath": "job-created.txt",
                "mode": "FULL",
                "offset": 0,
                "maxBytes": 4096,
            },
        )
        check("trusted-host-workspace-write", created.get("content") == "created-by-trusted-job\n", created)

        inspected = client.tool(
            "job.get",
            {
                "schemaVersion": SCHEMA_VERSION,
                "jobId": job_id,
                "eventLimit": 50,
            },
        )
        inspected_timeline = inspected.get("timeline", [])
        check(
            "task-get-projection",
            inspected.get("job", {}).get("jobId") == job_id
            and inspected.get("job", {}).get("workspaceId") == workspace_id
            and inspected.get("job", {}).get("semanticCompletionEvaluated") is False
            and isinstance(inspected.get("attempts"), list)
            and all("detail" not in event for event in inspected_timeline),
            inspected,
        )

        observed = client.tool(
            "job.observe",
            {
                "schemaVersion": SCHEMA_VERSION,
                "jobId": job_id,
                "waitMs": 0,
                "stdoutTailBytes": 8192,
                "stderrTailBytes": 8192,
            },
        )
        check("task-observe", observed.get("status") == "succeeded", observed)

        too_small = client.tool_result(
            "job.observe",
            {
                "schemaVersion": SCHEMA_VERSION,
                "jobId": job_id,
                "waitMs": 0,
                "stdoutTailBytes": 1,
                "stderrTailBytes": 1,
                "stdoutOffset": len("MCP_E2E_".encode("utf-8")),
                "stderrOffset": 0,
            },
        )
        check("observe-utf8-hard-bound", too_small.get("isError") is True, too_small)
        too_small_error = too_small.get("structuredContent", {}).get("error", {})
        check(
            "observe-utf8-hard-bound-field",
            too_small_error.get("code") == "INVALID_REQUEST" and too_small_error.get("field") == "stdoutTailBytes",
            too_small,
        )

        offset = 0
        incremental_parts: list[str] = []
        while True:
            incremental = client.tool(
                "job.observe",
                {
                    "schemaVersion": SCHEMA_VERSION,
                    "jobId": job_id,
                    "waitMs": 0,
                    "stdoutTailBytes": 4,
                    "stderrTailBytes": 4,
                    "stdoutOffset": offset,
                    "stderrOffset": 0,
                },
            )
            incremental_parts.append(incremental.get("stdoutTail", ""))
            next_offset = incremental.get("stdoutNextOffset")
            check("observe-offset-progress", isinstance(next_offset, int) and next_offset >= offset, incremental)
            offset = int(next_offset)
            if incremental.get("stdoutEof") is True:
                break
        check("observe-incremental", "".join(incremental_parts) == expected_stdout, incremental_parts)

        task_list = client.tool("job.list", {"limit": 100})
        jobs = task_list.get("jobs", [])
        listed_job = next((job for job in jobs if job.get("jobId") == job_id), None)
        check("task-list", listed_job is not None, task_list)
        check(
            "task-list-semantic-summary",
            listed_job.get("clientRequestId") == execution_request_id
            and listed_job.get("workspaceId") == workspace_id
            and str(listed_job.get("executableName", "")).startswith("python3")
            and isinstance(listed_job.get("durationMs"), int),
            listed_job,
        )
        created = [job.get("createdAtMs", 0) for job in jobs]
        check("task-list-newest-first", created == sorted(created, reverse=True), created)
        tasks_status, tasks_error = client.request_error("tasks/list", {})
        check(
            "legacy-core-tasks-retired",
            tasks_error.get("code") == -32601 and tasks_status == 404,
            {"status": tasks_status, "error": tasks_error},
        )

        artifact_id = f"{attempt_id}.stdout"
        artifact = client.tool(
            "artifact.read",
            {
                "schemaVersion": SCHEMA_VERSION,
                "jobId": job_id,
                "artifactId": artifact_id,
                "offset": 0,
                "maxBytes": 65_536,
            },
        )
        check("artifact-content", artifact.get("content") == expected_stdout, artifact)
        check("artifact-digest", artifact.get("digest") == digest_bytes(artifact["content"].encode("utf-8")), artifact)

        artifact_binary = client.tool_result(
            "artifact.content",
            {
                "schemaVersion": SCHEMA_VERSION,
                "jobId": job_id,
                "artifactId": artifact_id,
                "maxBytes": 65_536,
            },
        )
        artifact_binary_structured = artifact_binary.get("structuredContent")
        artifact_binary_blocks = artifact_binary.get("content")
        artifact_binary_block = (
            artifact_binary_blocks[0]
            if isinstance(artifact_binary_blocks, list) and len(artifact_binary_blocks) == 1 and isinstance(artifact_binary_blocks[0], dict)
            else {}
        )
        artifact_binary_resource = artifact_binary_block.get("resource")
        artifact_blob = artifact_binary_resource.get("blob") if isinstance(artifact_binary_resource, dict) else None
        decoded_artifact = base64.b64decode(artifact_blob, validate=True) if isinstance(artifact_blob, str) else b""
        check(
            "artifact-binary-resource",
            artifact_binary.get("isError") is False
            and isinstance(artifact_binary_structured, dict)
            and artifact_binary_structured.get("jobId") == job_id
            and artifact_binary_structured.get("artifactId") == artifact_id
            and artifact_binary_structured.get("digest") == digest_bytes(expected_stdout.encode("utf-8"))
            and artifact_binary_structured.get("byteLength") == len(expected_stdout.encode("utf-8"))
            and artifact_binary_structured.get("registeredMediaType") == "text/plain; charset=utf-8"
            and artifact_binary_structured.get("truncated") is False
            and artifact_binary_block.get("type") == "resource"
            and isinstance(artifact_binary_resource, dict)
            and decoded_artifact == expected_stdout.encode("utf-8"),
            {
                "structuredContent": artifact_binary_structured,
                "blockType": artifact_binary_block.get("type"),
                "resourceMimeType": artifact_binary_resource.get("mimeType") if isinstance(artifact_binary_resource, dict) else None,
                "decodedDigest": digest_bytes(decoded_artifact),
            },
        )

        cancel_gate = root / f"cancel-gate-{uuid.uuid4()}"
        cancel_program = (
            "import pathlib,time\n"
            f"gate=pathlib.Path({str(cancel_gate)!r})\n"
            "print('CANCEL_READY', flush=True)\n"
            "while not gate.exists():\n"
            "    time.sleep(0.1)\n"
        )
        long_task = client.tool(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": f"request:{uuid.uuid4()}",
                "execution": {
                    **execution,
                    "args": ["-c", cancel_program],
                    "timeoutMs": 600_000,
                },
                "waitMs": 0,
                "stdoutTailBytes": 4096,
                "stderrTailBytes": 4096,
            },
        )
        cancel_job_id = str(long_task["jobId"])
        cancel_attempt_id = str(long_task["attemptId"])
        attempt_ids.append(cancel_attempt_id)
        cancel_ready = None
        cancel_ready_deadline = time.monotonic() + 120.0
        while time.monotonic() < cancel_ready_deadline:
            cancel_ready = client.tool(
                "job.observe",
                {
                    "schemaVersion": SCHEMA_VERSION,
                    "jobId": cancel_job_id,
                    "waitMs": 1_000,
                    "waitUntil": "change_or_terminal",
                    "stdoutTailBytes": 4096,
                    "stderrTailBytes": 4096,
                },
            )
            if reconciliation_required(cancel_ready):
                cancel_ready, _ = settle_reconciliation_required(client, cancel_ready)
            if cancel_ready.get("status") in TERMINAL:
                raise AssertionError(
                    f"cancel target became terminal before cancellation phase: {cancel_ready}"
                )
            if "CANCEL_READY\n" in (cancel_ready.get("stdoutTail") or ""):
                break
        else:
            raise TimeoutError(f"cancel target never reached READY phase: {cancel_ready}")
        check(
            "cancel-ready-running",
            cancel_ready.get("executionTerminal") is False
            and "CANCEL_READY\n" in (cancel_ready.get("stdoutTail") or ""),
            cancel_ready,
        )
        active_close = client.tool_result(
            "workspace.close",
            {"schemaVersion": SCHEMA_VERSION, "workspaceId": workspace_id, "force": True},
        )
        check("workspace-close-active-blocked", active_close.get("isError") is True, active_close)
        active_structured = active_close.get("structuredContent", {})
        active_code = active_structured.get("code") or active_structured.get("error", {}).get("code")
        check("workspace-close-active-code", active_code == "WORKSPACE_BUSY", active_close)
        cancelled = client.tool("job.cancel", {"schemaVersion": SCHEMA_VERSION, "jobId": cancel_job_id})
        cancelled, _ = settle_reconciliation_required(client, cancelled)
        if cancelled.get("status") not in TERMINAL:
            cancelled = wait_terminal(client, cancel_job_id)
        check("task-cancel", cancelled.get("status") == "cancelled", cancelled)

        server.stop()
        server = start_server(
            repo,
            target_dir,
            root,
            port,
            token,
            max_runtime_ms=5_000,
            max_output_bytes=4_096,
            input_authorities=input_authorities,
            credential_authorities=credential_authorities,
        )
        restarted_executable = Path(f"/proc/{server.process.pid}/exe").resolve()
        restarted_digest = digest_bytes(restarted_executable.read_bytes())
        check(
            "restart-binary-identity",
            restarted_digest == binary_digests["ordivon-runtime"],
            {
                "path": str(restarted_executable),
                "digest": restarted_digest,
            },
        )
        client = wait_for_server(server.process, endpoint, token, server.log_path)
        restarted_discovery = client.discovery or client.discover()
        restarted_meta = restarted_discovery.get("_meta", {})
        check(
            "restart-catalog-identity",
            restarted_meta.get("com.ordivon/runtime/toolCatalogDigest") == catalog_digest,
            restarted_meta,
        )
        after_restart = client.tool(
            "job.observe",
            {
                "schemaVersion": SCHEMA_VERSION,
                "jobId": job_id,
                "waitMs": 0,
                "stdoutTailBytes": 8192,
                "stderrTailBytes": 8192,
            },
        )
        after_restart, _ = settle_reconciliation_required(client, after_restart)
        check("restart-observe", after_restart.get("status") == "succeeded", after_restart)

        bound_restart_replay = client.tool("workspace.execBound", bound_request)
        check(
            "exec-bound-restart-replay-ignores-current-authority-policy",
            bound_restart_replay.get("jobId") == bound_job_id
            and bound_restart_replay.get("attemptId") == bound_attempt_id
            and json.loads(bound_restart_replay.get("stdoutTail", "").strip()).get("input") == "S0\n",
            bound_restart_replay,
        )

        credential_restart_replay = client.tool(
            "workspace.execCredentialBoundTrusted", credential_request
        )
        credential_restart_replay, _ = settle_reconciliation_required(client, credential_restart_replay)
        if credential_restart_replay.get("status") not in TERMINAL:
            credential_restart_replay = wait_terminal(client, credential_job_id)
        credential_restart_text = credential_restart_replay.get("stdoutTail", "").strip()
        credential_restart_stdout = (
            json.loads(credential_restart_text) if credential_restart_text else {}
        )
        check(
            "exec-credential-restart-replay-without-snapshot",
            credential_restart_replay.get("jobId") == credential_job_id
            and credential_restart_replay.get("attemptId") == credential_attempt_id
            and credential_restart_stdout.get("credentialSha256") == credential_v1_digest
            and not credential_owned_root.exists(),
            credential_restart_replay,
        )

        proposal_replay = client.tool(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": proposal_request_id,
                "execution": proposal_execution,
                "waitMs": 0,
                "stdoutTailBytes": 4096,
                "stderrTailBytes": 4096,
            },
        )
        check(
            "proposal-replay-ignores-current-policy",
            proposal_replay.get("jobId") == proposal_job_id
            and proposal_replay.get("status") == "succeeded"
            and proposal_replay.get("effectiveLimits")
            == {
                "timeoutMs": 900_000,
                "stdoutLimitBytes": 16 * 1024 * 1024,
                "stderrLimitBytes": 16 * 1024 * 1024,
            },
            proposal_replay,
        )

        current_policy_proposal = client.tool(
            "workspace.exec",
            {
                "schemaVersion": SCHEMA_VERSION,
                "clientRequestId": f"request:{uuid.uuid4()}",
                "execution": {
                    "workspaceId": workspace_id,
                    "executable": "/usr/bin/true",
                    "args": [],
                    "cwdRelative": ".",
                    "env": {},
                },
                "waitMs": 30_000,
                "stdoutTailBytes": 4096,
                "stderrTailBytes": 4096,
            },
        )
        current_policy_proposal, _ = settle_reconciliation_required(client, current_policy_proposal)
        attempt_ids.append(str(current_policy_proposal["attemptId"]))
        check(
            "proposal-new-admission-uses-current-policy",
            current_policy_proposal.get("status") == "succeeded"
            and current_policy_proposal.get("effectiveLimits")
            == {
                "timeoutMs": 5_000,
                "stdoutLimitBytes": 4_096,
                "stderrLimitBytes": 4_096,
            },
            current_policy_proposal,
        )

        dirty_close = client.tool_result(
            "workspace.close",
            {"schemaVersion": SCHEMA_VERSION, "workspaceId": workspace_id},
        )
        check("workspace-close-dirty-blocked", dirty_close.get("isError") is True, dirty_close)
        dirty_structured = dirty_close.get("structuredContent", {})
        dirty_code = dirty_structured.get("code") or dirty_structured.get("error", {}).get("code")
        check("workspace-close-dirty-code", dirty_code == "WORKSPACE_DIRTY", dirty_close)
        closed = client.tool(
            "workspace.close",
            {"schemaVersion": SCHEMA_VERSION, "workspaceId": workspace_id, "force": True, "consumerReleased": True},
        )
        check(
            "workspace-close",
            closed.get("workspaceId") == workspace_id and closed.get("removed") is True,
            closed,
        )
        result["status"] = "passed"
    finally:
        server.stop()
        for attempt_id in attempt_ids:
            unit = f"ordivon-{attempt_id}.service"
            subprocess.run(["systemctl", "stop", unit], text=True, capture_output=True)
            subprocess.run(["systemctl", "reset-failed", unit], text=True, capture_output=True)
        if output:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        if not keep:
            shutil.rmtree(root, ignore_errors=True)
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the real Ordivon Runtime and systemd execution journey.")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path)
    parser.add_argument("--keep", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    result = run_journey(args.repo.expanduser().resolve(), args.keep, args.output)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AssertionError, OSError, RuntimeError, TimeoutError, ValueError, urllib.error.URLError) as error:
        print(f"MCP E2E failed: {error}", file=sys.stderr)
        raise SystemExit(1) from error
