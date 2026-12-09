from __future__ import annotations

import argparse
import hashlib
import http.client
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODULE_PATH = ROOT / "scripts" / "ordivon_edge_client.py"
SPEC = importlib.util.spec_from_file_location("ordivon_edge_client", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Cannot load Edge client")
client = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = client
SPEC.loader.exec_module(client)


class FakeResponse:
    def __init__(self, body: bytes = b"{}", status: int = 200, headers: dict[str, str] | None = None):
        self.body = body
        self.status = status
        self.headers = headers or {"content-type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = client.Config(
            endpoint="https://edge.invalid",
            key_id="runtime-v1",
            secret=b"x" * 32,
        )

    def test_transport_retry_preserves_request_identity_and_body(self) -> None:
        calls = []

        def urlopen(request, timeout=0):
            calls.append(request)
            if len(calls) == 1:
                raise http.client.RemoteDisconnected("connection closed")
            return FakeResponse(b'{"ok":true}')

        sleeps: list[float] = []
        with mock.patch.object(client.urllib.request, "urlopen", side_effect=urlopen):
            status, _, body = client.request(
                self.config,
                "POST",
                "/v1/fetch",
                body=b'{"url":"https://example.com/"}',
                request_id="request_retry_001",
                sleep=sleeps.append,
            )

        self.assertEqual(status, 200)
        self.assertEqual(body, b'{"ok":true}')
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [0.25])
        for request in calls:
            self.assertEqual(request.headers["X-ordivon-request-id"], "request_retry_001")
            self.assertEqual(request.data, b'{"url":"https://example.com/"}')

    def test_operation_failure_keeps_original_request_id(self) -> None:
        for command in ("fetch", "browser-run"):
            for outcome in ("http", "transport", "invalid_json", "success"):
                with self.subTest(command=command, outcome=outcome):
                    args = client.parser().parse_args([command, "https://example.com/"])
                    stdout, stderr = io.StringIO(), io.StringIO()
                    calls = []

                    def request(config, method, path, **kwargs):
                        calls.append(kwargs["request_id"])
                        # The recovery coordinate must be flushed before dispatch.
                        self.assertEqual(json.loads(stderr.getvalue()), {
                            "event": "edge_request", "request_id": args.request_id,
                            "operation": "fetch" if command == "fetch" else "browser.run",
                        })
                        if outcome == "transport":
                            raise client.ClientError("connection lost")
                        if outcome == "http":
                            return 503, {}, b'{"error":"receipt_commit_unavailable"}'
                        if outcome == "invalid_json":
                            return 200, {}, b'not-json'
                        return 200, {}, b'{"receipt":{"status":"succeeded"}}'

                    invoke = client.command_fetch if command == "fetch" else client.command_browser_run
                    with (
                        mock.patch.object(client, "request", side_effect=request),
                        redirect_stdout(stdout),
                        mock.patch("sys.stderr", stderr),
                    ):
                        if outcome in ("transport", "invalid_json"):
                            with self.assertRaises(client.ClientError):
                                invoke(self.config, args)
                        else:
                            self.assertEqual(invoke(self.config, args), 1 if outcome == "http" else 0)
                    self.assertEqual(calls, [args.request_id])
                    if outcome == "http":
                        self.assertEqual(json.loads(stdout.getvalue()), {"error":"receipt_commit_unavailable"})
                    if outcome == "success":
                        self.assertEqual(json.loads(stdout.getvalue()), {"receipt":{"status":"succeeded"}})

    def test_explicit_source_cut_ignores_foreign_git_context_and_replace_refs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            def make_repo(name):
                repo = root / name
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
                def git(*args):
                    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
                git("config", "user.name", "Test")
                git("config", "user.email", "test@example.invalid")
                (repo / "src").mkdir()
                (repo / "src/index.ts").write_text(name)
                (repo / "wrangler.jsonc").write_text("{}")
                git("add", ".")
                git("commit", "-qm", "first")
                return repo, git
            a, ga = make_repo("a")
            b, gb = make_repo("b")
            first = ga("rev-parse", "HEAD")
            self.assertNotEqual(first, gb("rev-parse", "HEAD"))
            original = client.release_digest(a, first)
            with mock.patch.dict(os.environ, {
                "GIT_DIR": str(b / ".git"), "GIT_WORK_TREE": str(b),
                "GIT_INDEX_FILE": str(b / ".git/index"),
            }):
                self.assertEqual(client.resolve_commit(a, "HEAD"), first)
                self.assertEqual(client.release_digest(a, first), original)
            (a / "src/index.ts").write_text("replacement")
            ga("add", ".")
            ga("commit", "-qm", "second")
            ga("replace", first, ga("rev-parse", "HEAD"))
            self.assertEqual(client.release_digest(a, first), original)

    def test_release_digest_uses_canonical_provider_at_selected_commit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = pathlib.Path(directory)
            relative = pathlib.Path("platform/workstation/providers/cloudflare")
            provider = repository / relative
            subprocess.run(["git", "init", "-q", str(repository)], check=True)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(repository), *args], text=True).strip()
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            for name in client.WORKER_RELEASE_INPUTS:
                target = provider / name
                if name == "src":
                    target = target / "index.ts"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(name + "\\n")
            git("add", ".")
            git("commit", "-qm", "canonical provider")
            commit = git("rev-parse", "HEAD")
            listing = subprocess.check_output([
                "git", "-C", str(repository), "ls-tree", "-r", "--full-tree", commit, "--",
                *[f":(top){relative}/{name}" for name in client.WORKER_RELEASE_INPUTS]
            ])
            expected = hashlib.sha256(listing).hexdigest()
            self.assertEqual(client.release_digest(repository, commit), expected)
            self.assertEqual(client.release_digest(provider, commit), expected)
            # Working-tree deletion does not change the selected commit identity.
            (provider / "wrangler.jsonc").unlink()
            self.assertEqual(client.release_digest(repository, commit), expected)

    def test_artifact_hash_mismatch_preserves_existing_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = pathlib.Path(directory) / "artifact.bin"
            destination.write_bytes(b"existing")
            args = argparse.Namespace(key="fetch/v2/request/g1/body", output=str(destination), sha256=None)
            with mock.patch.object(
                client,
                "request",
                return_value=(200, {"X-Ordivon-Sha256": "0" * 64}, b"new"),
            ):
                with self.assertRaises(client.ClientError):
                    client.command_artifact_get(self.config, args)
            self.assertEqual(destination.read_bytes(), b"existing")

    def test_artifact_declared_length_must_match_before_replacing_destination(self) -> None:
        body = b"verified-artifact"
        digest = hashlib.sha256(body).hexdigest()
        for declared in (None, "", "0", "999", "-1", "1.0", " 17", "17, 17", "９"):
            with self.subTest(declared=declared), tempfile.TemporaryDirectory() as directory:
                destination = pathlib.Path(directory) / "artifact.bin"
                destination.write_bytes(b"existing")
                headers = {"X-Ordivon-Sha256": digest}
                if declared is not None:
                    headers["Content-Length"] = declared
                args = argparse.Namespace(key="fetch/v2/request/g1/body", output=str(destination), sha256=digest)
                with mock.patch.object(client, "request", return_value=(200, headers, body)):
                    with self.assertRaisesRegex(client.ClientError, "Content-Length|byte count"):
                        client.command_artifact_get(self.config, args)
                self.assertEqual(destination.read_bytes(), b"existing")
                self.assertEqual(list(pathlib.Path(directory).glob(".*.tmp")), [])

    def test_empty_artifact_is_valid_when_length_and_digest_match(self) -> None:
        body = b""
        digest = hashlib.sha256(body).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            destination = pathlib.Path(directory) / "empty.bin"
            args = argparse.Namespace(key="fetch/v2/request/g1/body", output=str(destination), sha256=digest)
            with (
                mock.patch.object(client, "request", return_value=(
                    200, {"Content-Length": "0", "X-Ordivon-Sha256": digest}, body,
                )),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(client.command_artifact_get(self.config, args), 0)
            self.assertEqual(destination.read_bytes(), body)

    def test_artifact_download_is_verified_atomic_and_private(self) -> None:
        body = b"verified-artifact"
        digest = hashlib.sha256(body).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            destination = pathlib.Path(directory) / "artifact.bin"
            args = argparse.Namespace(key="fetch/v2/request/g1/body", output=str(destination), sha256=digest)
            output = io.StringIO()
            with (
                mock.patch.object(
                    client,
                    "request",
                    return_value=(
                        200,
                        {
                            "X-Ordivon-Sha256": digest,
                            "Content-Length": str(len(body)),
                            "X-Ordivon-Media-Type": "text/plain",
                            "Content-Type": "application/octet-stream",
                        },
                        body,
                    ),
                ),
                redirect_stdout(output),
            ):
                result = client.command_artifact_get(self.config, args)
            self.assertEqual(result, 0)
            self.assertEqual(destination.read_bytes(), body)
            self.assertEqual(os.stat(destination).st_mode & 0o777, 0o600)
            self.assertIn('"verified": true', output.getvalue().lower())
            self.assertEqual(list(pathlib.Path(directory).glob(".*.tmp")), [])

    def test_release_digest_supports_monorepo_provider_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = pathlib.Path(directory)
            provider = repository / "providers" / "cloudflare"
            subprocess.run(["git", "init", "-q", str(repository)], check=True)
            subprocess.run(
                ["git", "-C", str(repository), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repository), "config", "user.name", "Test"],
                check=True,
            )
            for relative in client.WORKER_RELEASE_INPUTS:
                target = provider / relative
                if relative == "src":
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "index.ts").write_text("worker\n")
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(relative + "\n")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "worker"], check=True)
            commit = subprocess.check_output(
                ["git", "-C", str(repository), "rev-parse", "HEAD"],
                text=True,
            ).strip()
            from_root = client.release_digest(repository, commit)
            from_provider = client.release_digest(provider, commit)
            self.assertEqual(from_root, from_provider)
            self.assertEqual(len(from_root), 64)

    def test_status_reports_older_source_with_current_worker_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = pathlib.Path(directory)
            subprocess.run(["git", "init", "-q", str(repository)], check=True)
            subprocess.run(
                ["git", "-C", str(repository), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repository), "config", "user.name", "Test"],
                check=True,
            )
            (repository / "src").mkdir()
            (repository / "src" / "index.ts").write_text("worker\n")
            for relative in client.WORKER_RELEASE_INPUTS[1:]:
                target = repository / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(relative + "\n")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "worker"], check=True)
            deployed = subprocess.check_output(
                ["git", "-C", str(repository), "rev-parse", "HEAD"],
                text=True,
            ).strip()
            digest = client.release_digest(repository, deployed)
            (repository / "README.md").write_text("docs only\n")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repository), "commit", "-qm", "docs"], check=True)
            health = {
                "service": "ordivon-edge",
                "status": "ok",
                "policy_version": "p1.6.test",
                "worker_version": {
                    "id": "version-old",
                    "tag": f"git-{deployed[:12]}-src-{digest[:16]}-123",
                    "timestamp": "2026-07-28T00:00:00Z",
                },
                "deployment_identity": {
                    "source_commit": deployed[:12],
                    "worker_release_digest": digest[:16],
                },
            }
            output = io.StringIO()
            args = argparse.Namespace(repo=str(repository), expected_ref="HEAD")
            with (
                mock.patch.object(
                    client,
                    "request",
                    return_value=(200, {}, json.dumps(health).encode()),
                ),
                redirect_stdout(output),
            ):
                result = client.command_status(self.config, args)
            report = json.loads(output.getvalue())
            self.assertEqual(result, 0)
            self.assertEqual(report["deployment"]["source_relation"], "behind")
            self.assertEqual(report["deployment"]["worker_inputs"], "current")
            self.assertEqual(report["deployment"]["source_commit"], deployed)



if __name__ == "__main__":
    unittest.main()
