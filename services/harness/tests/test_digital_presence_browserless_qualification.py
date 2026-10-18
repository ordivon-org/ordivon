"""Real local-only Browserless CDP carrier against existing Harness ToolProgram.

The transient Podman container is on the host network only with HOST=127.0.0.1,
a random high loopback port, a one-run token and no personal browser profile.
No production Browserless service is started, stopped, renamed or contacted.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest
from playwright.sync_api import sync_playwright

from ordivon_harness.tool_program_recovery import (
    HarnessToolProgramActionExecutor,
    recover_tool_program_action,
)

from test_digital_presence_chromium_qualification import ChromiumAdapter
from test_digital_presence_simulated_slice import (
    TOOLS,
    next_observation,
    program,
)

pytestmark = pytest.mark.node_qualification

PODMAN = "/usr/bin/podman"
LOCAL_IMAGE = "f0df53bfb4bc"
TIMEOUT_SECONDS = 38


def _run(args: list[str], *, env: dict[str, str] | None = None, timeout: int = 30):
    return subprocess.run(
        args, capture_output=True, text=True, check=False, timeout=timeout, env=env
    )


@contextmanager
def _isolated_browserless():
    if not Path(PODMAN).is_file():
        pytest.skip("Podman carrier not present")
    image = _run([PODMAN, "image", "exists", LOCAL_IMAGE], timeout=10)
    if image.returncode:
        pytest.skip("Exact Browserless image not already cached locally")

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    token = secrets.token_hex(20)
    name = f"ordivon-dp-browserless-test-{os.getpid()}"
    env = dict(os.environ)
    env.update(
        HOST="127.0.0.1",
        PORT=str(port),
        TOKEN=token,
        CONCURRENT="1",
        QUEUED="0",
        TIMEOUT="60000",
    )
    try:
        start = _run(
            [
                PODMAN,
                "run",
                "--rm",
                "-d",
                "--pull=never",
                "--name",
                name,
                "--network=host",
                "--shm-size=256m",
                "-e",
                "HOST",
                "-e",
                "PORT",
                "-e",
                "TOKEN",
                "-e",
                "CONCURRENT",
                "-e",
                "QUEUED",
                "-e",
                "TIMEOUT",
                LOCAL_IMAGE,
            ],
            env=env,
            timeout=TIMEOUT_SECONDS,
        )
        assert start.returncode == 0, "isolated Browserless start failed"
        healthy_url = f"http://127.0.0.1:{port}/pressure?token={token}"

        for attempt in range(50):
            try:
                with urlopen(healthy_url, timeout=1.5) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.3)
        else:
            raise AssertionError("isolated Browserless HTTP readiness failed")

        # Prevent false "localhost only" claims if Browserless binds to 0.0.0.0.
        with socket.socket() as client:
            listening = client.connect_ex(("127.0.0.1", port)) == 0
        assert listening, "Browserless loopback listener missing"

        yield {
            "endpoint": f"ws://127.0.0.1:{port}/chromium?token={token}",
            "http_no_token": f"http://127.0.0.1:{port}/pressure",
        }
    finally:
        cleanup = _run([PODMAN, "rm", "-f", name], timeout=20)
        assert cleanup.returncode == 0, "isolated Browserless cleanup failed"


@pytest.fixture(scope="module")
def browserless():
    with _isolated_browserless() as endpoint:
        yield endpoint


@contextmanager
def _cdp(endpoint: str):
    with sync_playwright() as client:
        browser = client.chromium.connect_over_cdp(endpoint, timeout=15000)
        try:
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            yield context
        finally:
            browser.close()


def test_browserless_authentication_rejects_missing_test_token(browserless) -> None:
    with pytest.raises(HTTPError) as error:
        urlopen(browserless["http_no_token"], timeout=5)
    assert error.value.code in {401, 403}


def test_browserless_real_cdp_runs_existing_harness_action_program(
    browserless, tmp_path: Path
) -> None:
    with _cdp(browserless["endpoint"]) as context:
        adapter = ChromiumAdapter(tmp_path, context)
        outcome = HarnessToolProgramActionExecutor(adapter, TOOLS).execute(
            program(), remaining_tool_calls=5, step_prefix="browserless-real-cdp"
        )
        assert outcome.status == "completed"
        assert outcome.output["verified"] == "PASS"
        assert adapter.page.get_by_test_id("page").inner_text() == "library"
        assert adapter.page.evaluate("localStorage.getItem('clickCount')") == "1"
        assert outcome.observations[0].structured_content["visualEvidence"].startswith(
            "sha256:"
        )
        assert adapter._read(adapter.experience)["lastPage"] == "library"


def test_browserless_real_cdp_provider_false_success_is_not_verified(
    browserless, tmp_path: Path
) -> None:
    with _cdp(browserless["endpoint"]) as context:
        adapter = ChromiumAdapter(tmp_path, context, no_effect=True)
        result = HarnessToolProgramActionExecutor(adapter, TOOLS).execute(
            program(), remaining_tool_calls=5, step_prefix="browserless-false-success"
        )
        assert result.status == "unknown"
        assert result.observations[1].structured_content["providerExit"] == 0
        assert result.observations[-1].structured_content["verdict"] == "FAIL"
        assert not adapter.experience.exists()


def test_browserless_real_cdp_ambiguous_effect_is_not_auto_replayed(
    browserless, tmp_path: Path
) -> None:
    with _cdp(browserless["endpoint"]) as context:
        adapter = ChromiumAdapter(tmp_path, context, uncertain=True)
        action = program()
        prefix = (next_observation(action, (), adapter),)
        prefix += (next_observation(action, prefix, adapter),)
        result = recover_tool_program_action(action, prefix)
        assert result.terminal_result is not None
        assert result.terminal_result.status == "unknown"
        assert adapter.page.evaluate("localStorage.getItem('clickCount')") == "1"
        assert adapter.calls.count("sim.tap") == 1
        assert not adapter.experience.exists()


def test_browserless_real_cdp_changed_account_blocks_action(
    browserless, tmp_path: Path
) -> None:
    with _cdp(browserless["endpoint"]) as context:
        adapter = ChromiumAdapter(tmp_path, context)
        action = program()
        prefix = (next_observation(action, (), adapter),)
        changed = adapter._read(adapter.binding)
        changed["accountRef"] = "account:other-test"
        adapter._save(adapter.binding, changed)
        prefix += (next_observation(action, prefix, adapter),)
        result = recover_tool_program_action(action, prefix)
        assert result.terminal_result is not None
        assert result.terminal_result.status == "rejected"
        assert adapter.page.get_by_test_id("page").inner_text() == "home"
        assert adapter.page.evaluate("localStorage.getItem('clickCount')") is None


def test_browserless_reuses_existing_browser_use_facade(browserless, tmp_path: Path) -> None:
    """Run the production bounded Browser Use operations on a test-only substrate.

    Do not start a shared Browserless endpoint or forward real account credentials.
    A changed accessibility target must be rejected before a click.
    """
    import sys
    from urllib.parse import parse_qs, quote, urlsplit

    original = Path("/etc/ordivon/browser-use-browserless.json")
    if not original.is_file():
        pytest.skip("Node-local Browser Use facade config absent")
    raw = json.loads(original.read_text(encoding="utf-8"))
    assert Path(raw["browserUseExecutable"]).is_file()

    endpoint = urlsplit(browserless["endpoint"])
    token = parse_qs(endpoint.query)["token"][0]
    token_file = tmp_path / "test-token"
    token_file.write_text(token, encoding="utf-8")
    token_file.chmod(0o600)
    item = raw["browserSubstrate"]["endpoints"][0]
    item.update(
        id="browser-agent-digital-presence-test",
        websocketEndpoint=f"ws://127.0.0.1:{endpoint.port}/chromium",
        httpEndpoint=f"http://127.0.0.1:{endpoint.port}",
        operatorHttpEndpoint=f"http://127.0.0.1:{endpoint.port}",
        tokenFile=str(token_file),
        networkNamespace=None,
        activationUnit=None,
        serviceUnit=None,
        idleStopUnits=[],
        launchArgs=[],
        userDataDir=None,
    )
    raw["daemonOwnerUnitTemplate"] = None
    cfg = tmp_path / "browser-use-local-test-config.json"
    cfg.write_text(json.dumps(raw), encoding="utf-8")

    facade = Path(__file__).resolve().parents[1] / "scripts/browser_use_browserless.py"
    session_id = f"dp-browserless-test-{os.getpid()}-{tmp_path.name}"
    command = [
        sys.executable,
        str(facade),
        "--config",
        str(cfg),
        "--session-id",
        session_id,
        "--endpoint-id",
        "browser-agent-digital-presence-test",
    ]

    def execute(*args: str, expect_pass: bool = True) -> dict:
        result = _run([*command, *args], timeout=60)
        if not expect_pass:
            assert result.returncode != 0, "incorrect affordance unexpectedly accepted"
            return {}
        assert result.returncode == 0, (
            f"bounded Browser Use {args[0]} failed; rc={result.returncode}"
        )
        return json.loads(result.stdout.strip().splitlines()[-1])

    html = (
        "<h1>Reader</h1><button>Open library</button><p id='page'>home</p>"
        "<script>document.querySelector('button').onclick=()=>"
        "document.querySelector('#page').textContent='library'</script>"
    )
    url = "data:text/html," + quote(html)
    try:
        assert execute("open", "--url", url)["standing"] == "OPENED"
        before = execute("observe", "--include-text")
        assert before["standing"] == "OBSERVED"
        assert before["visibleText"].endswith("home")
        buttons = [
            entry
            for entry in before["affordances"]
            if entry["role"] == "button" and entry["name"] == "Open library"
        ]
        assert len(buttons) == 1
        index = str(buttons[0]["index"])

        # Existing facade checks the observed role/name, rather than trusting
        # a bare action index from an earlier observation.
        execute(
            "click",
            "--index",
            index,
            "--expect-role",
            "button",
            "--expect-name",
            "Wrong label",
            expect_pass=False,
        )
        unchanged = execute("observe", "--include-text")
        assert unchanged["visibleText"].endswith("home")

        clicked = execute(
            "click",
            "--index",
            index,
            "--expect-role",
            "button",
            "--expect-name",
            "Open library",
        )
        assert clicked["standing"] == "CLICKED"
        after = execute("observe", "--include-text")
        assert after["standing"] == "OBSERVED"
        assert after["visibleText"].endswith("library")
    finally:
        close = _run([*command, "close"], timeout=35)
        assert close.returncode == 0, "test Browser Use session did not close"
