from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
INSTALL = SCRIPTS / "discord-provider-install-token.sh"
BOOTSTRAP = SCRIPTS / "discord-provider-bootstrap.sh"
RUN = SCRIPTS / "discord-provider-run.sh"
SENTINEL = "SYNTHETIC_DISCORD_TOKEN_DO_NOT_PRINT"


def run_script(path: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(path), *args],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )


def make_fake_uv(tmp_path: Path) -> Path:
    path = tmp_path / "fake-uv"
    path.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "printf 'FAKE_UV_ARGS=%s\\n' \"$*\"\n"
        "printf 'DIRECT_TOKEN_PRESENT=%s\\n' \"${ORDIVON_DISCORD_USER_TOKEN:+yes}\"\n"
        "printf 'TOKEN_FILE=%s\\n' \"${ORDIVON_DISCORD_TOKEN_FILE:-}\"\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def clean_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["HOME"] = str(tmp_path / "home")
    env.pop("ORDIVON_DISCORD_USER_TOKEN", None)
    env.pop("ORDIVON_DISCORD_TOKEN_FILE", None)
    return env


def test_install_token_is_atomic_private_and_does_not_echo(tmp_path: Path) -> None:
    source = tmp_path / "source-token"
    source.write_text(SENTINEL + "\n", encoding="utf-8")
    env = clean_env(tmp_path)

    proc = run_script(INSTALL, "--from", str(source), env=env)

    assert proc.returncode == 0, proc.stderr
    assert SENTINEL not in proc.stdout
    assert SENTINEL not in proc.stderr
    payload = json.loads(proc.stdout)
    target = Path(payload["targetPath"])
    assert target.read_text(encoding="utf-8") == SENTINEL + "\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    assert payload["secretContentReturned"] is False


def test_bootstrap_works_without_real_token_and_reports_metadata(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake_uv = make_fake_uv(tmp_path)
    env["ORDIVON_UV_BIN"] = str(fake_uv)
    env["ORDIVON_DISCORD_SKIP_SYNC"] = "1"

    proc = run_script(BOOTSTRAP, env=env)

    assert proc.returncode == 0, proc.stderr
    assert SENTINEL not in proc.stdout
    lines = proc.stdout.splitlines()
    payload = json.loads(lines[-1])
    assert payload["tokenConfigured"] is False
    assert payload["secretContentReturned"] is False
    assert "FAKE_UV_ARGS=" in proc.stdout


def test_launcher_prefers_file_and_drops_stale_direct_env(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake_uv = make_fake_uv(tmp_path)
    env["ORDIVON_UV_BIN"] = str(fake_uv)
    source = tmp_path / "token-source"
    source.write_text(SENTINEL, encoding="utf-8")

    installed = run_script(INSTALL, "--from", str(source), env=env)
    assert installed.returncode == 0
    target = json.loads(installed.stdout)["targetPath"]

    env["ORDIVON_DISCORD_USER_TOKEN"] = SENTINEL + "-stale"
    proc = run_script(RUN, "status", env=env)

    assert proc.returncode == 0, proc.stderr
    assert SENTINEL not in proc.stdout
    assert "DIRECT_TOKEN_PRESENT=yes" not in proc.stdout
    assert f"TOKEN_FILE={target}" in proc.stdout
    assert "--token-file" in proc.stdout
    assert "--proxy http://127.0.0.1:19981" in proc.stdout
    assert "workstation.discord_user_provider" in proc.stdout


def test_launcher_supports_direct_env_fallback_without_echo(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake_uv = make_fake_uv(tmp_path)
    env["ORDIVON_UV_BIN"] = str(fake_uv)
    env["ORDIVON_DISCORD_USER_TOKEN"] = SENTINEL

    proc = run_script(RUN, "guilds", env=env)

    assert proc.returncode == 0, proc.stderr
    assert SENTINEL not in proc.stdout
    assert SENTINEL not in proc.stderr
    assert "DIRECT_TOKEN_PRESENT=yes" in proc.stdout
    assert "workstation.discord_user_provider" in proc.stdout


def test_launcher_fails_without_any_credential_source(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake_uv = make_fake_uv(tmp_path)
    env["ORDIVON_UV_BIN"] = str(fake_uv)

    proc = run_script(RUN, "status", env=env)

    assert proc.returncode == 5
    assert "credential is not configured" in proc.stderr.lower()
    assert SENTINEL not in proc.stderr


def test_configured_file_supports_repeated_agent_launches_without_reprompt(
    tmp_path: Path,
) -> None:
    env = clean_env(tmp_path)
    fake_uv = make_fake_uv(tmp_path)
    env["ORDIVON_UV_BIN"] = str(fake_uv)
    source = tmp_path / "token-source"
    source.write_text(SENTINEL, encoding="utf-8")

    installed = run_script(INSTALL, "--from", str(source), env=env)
    assert installed.returncode == 0

    first = run_script(RUN, "status", env=env)
    second = run_script(RUN, "guilds", env=env)

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    combined = first.stdout + first.stderr + second.stdout + second.stderr
    assert SENTINEL not in combined
    assert "workstation.discord_user_provider" in first.stdout
    assert "workstation.discord_user_provider" in second.stdout


DCE_BOOTSTRAP = SCRIPTS / "discord-dce-bootstrap.sh"
DCE_RUN = SCRIPTS / "discord-dce-run.sh"


def make_fake_dce(tmp_path: Path) -> Path:
    path = tmp_path / "DiscordChatExporter.Cli"
    path.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "if [[ \"${1:-}\" == \"--version\" ]]; then printf 'v2.48.0\\n'; exit 0; fi\n"
        "printf 'DISCORD_TOKEN_PRESENT=%s\\n' \"${DISCORD_TOKEN:+yes}\"\n"
        "printf 'HTTPS_PROXY=%s\\n' \"${HTTPS_PROXY:-}\"\n"
        "printf 'https_proxy=%s\\n' \"${https_proxy:-}\"\n"
        "printf 'DCE_ARGS=%s\\n' \"$*\"\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def test_dce_bootstrap_plan_is_pinned_and_arch_qualified(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    proc = run_script(DCE_BOOTSTRAP, "--print-plan", env=env)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["version"] == "2.48"
    assert payload["asset"] in {
        "DiscordChatExporter.Cli.linux-x64.zip",
        "DiscordChatExporter.Cli.linux-arm64.zip",
    }
    assert len(payload["sha256"]) == 64
    assert payload["url"].endswith(payload["asset"])


def test_dce_runner_uses_shared_file_without_echoing_token(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake_dce = make_fake_dce(tmp_path)
    env["ORDIVON_DCE_CLI"] = str(fake_dce)

    source = tmp_path / "token-source"
    source.write_text(SENTINEL, encoding="utf-8")
    installed = run_script(INSTALL, "--from", str(source), env=env)
    assert installed.returncode == 0, installed.stderr

    proc = run_script(DCE_RUN, "export", "--channel", "123", env=env)
    assert proc.returncode == 0, proc.stderr
    assert SENTINEL not in proc.stdout
    assert SENTINEL not in proc.stderr
    assert "DISCORD_TOKEN_PRESENT=yes" in proc.stdout
    assert "HTTPS_PROXY=http://127.0.0.1:19981" in proc.stdout
    assert "https_proxy=http://127.0.0.1:19981" in proc.stdout
    assert "DCE_ARGS=export --channel 123" in proc.stdout


def test_dce_runner_supports_ordivon_env_fallback_without_argv_secret(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake_dce = make_fake_dce(tmp_path)
    env["ORDIVON_DCE_CLI"] = str(fake_dce)
    env["ORDIVON_DISCORD_USER_TOKEN"] = SENTINEL

    proc = run_script(DCE_RUN, "export", "--guild", "456", env=env)
    assert proc.returncode == 0, proc.stderr
    assert SENTINEL not in proc.stdout
    assert SENTINEL not in proc.stderr
    assert "DISCORD_TOKEN_PRESENT=yes" in proc.stdout
    assert "DCE_ARGS=export --guild 456" in proc.stdout


SMOKE = SCRIPTS / "discord-provider-live-smoke.sh"


def make_fake_provider_runner(tmp_path: Path, *, empty_history: bool = False, fail_threads: bool = False) -> Path:
    path = tmp_path / "fake-provider-runner"
    history = "[]" if empty_history else (
        '[{"id":"9001","channelId":"1505183172474699827",'
        '"guildId":"1134557553011998840","content":"synthetic"}]'
    )
    threads_exit = "exit 31" if fail_threads else "printf '[]\\n'; exit 0"
    path.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "cmd=\"$1\"; shift\n"
        "case \"$cmd\" in\n"
        "  current-user) printf '{\"id\":\"42\",\"name\":\"synthetic\"}\\n' ;;\n"
        "  guilds) printf '[{\"id\":\"1134557553011998840\",\"name\":\"g\"}]\\n' ;;\n"
        "  channel) printf '{\"id\":\"1505183172474699827\",\"guildId\":\"1134557553011998840\"}\\n' ;;\n"
        f"  messages) printf '%s\\n' '{history}' ;;\n"
        "  message) printf '{\"id\":\"9001\",\"channelId\":\"1505183172474699827\"}\\n' ;;\n"
        f"  threads) {threads_exit} ;;\n"
        "  channel-threads) printf '[]\\n'; exit 0 ;;\n"
        "  members) printf '[{\"id\":\"77\"}]\\n' ;;\n"
        "  *) exit 32 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def test_live_smoke_reports_pending_credential_without_provider_call(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake = make_fake_provider_runner(tmp_path)
    env["ORDIVON_DISCORD_RUNNER"] = str(fake)

    proc = run_script(SMOKE, env=env)

    assert proc.returncode == 20
    payload = json.loads(proc.stdout)
    assert payload["status"] == "PENDING_CREDENTIAL"
    assert payload["providerCallsExecuted"] == 0


def test_live_smoke_runs_full_unattended_contract_with_synthetic_runner(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake = make_fake_provider_runner(tmp_path)
    env["ORDIVON_DISCORD_RUNNER"] = str(fake)
    token = tmp_path / "token"
    token.write_text(SENTINEL, encoding="utf-8")
    env["ORDIVON_DISCORD_TOKEN_FILE"] = str(token)

    proc = run_script(SMOKE, env=env)

    assert proc.returncode == 0, proc.stderr
    assert SENTINEL not in proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["status"] == "PASS_AUTHENTICATED_SMOKE"
    assert payload["recentMessageCount"] == 1
    assert payload["selectedMessageId"] == "9001"
    assert payload["exactMessageRoundTrip"] is True
    assert payload["gatewayOperation"] == "threads"
    assert payload["providerCallsExecuted"] == 6


def test_live_smoke_fails_when_guild_threads_gateway_witness_fails(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake = make_fake_provider_runner(tmp_path, fail_threads=True)
    env["ORDIVON_DISCORD_RUNNER"] = str(fake)
    token = tmp_path / "token"
    token.write_text(SENTINEL, encoding="utf-8")
    env["ORDIVON_DISCORD_TOKEN_FILE"] = str(token)

    proc = run_script(SMOKE, env=env)

    assert proc.returncode == 25, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "GATEWAY_FAILED"
    assert payload["failedStep"] == "gateway-required-operation"
    assert payload["providerCallsExecuted"] == 6


def test_live_smoke_empty_history_is_partial_not_false_pass(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake = make_fake_provider_runner(tmp_path, empty_history=True)
    env["ORDIVON_DISCORD_RUNNER"] = str(fake)
    token = tmp_path / "token"
    token.write_text(SENTINEL, encoding="utf-8")
    env["ORDIVON_DISCORD_TOKEN_FILE"] = str(token)

    proc = run_script(SMOKE, env=env)

    assert proc.returncode == 24, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "PARTIAL_NO_MESSAGE_FOR_ROUNDTRIP"
    assert payload["recentMessageCount"] == 0
    assert payload["selectedMessageId"] is None
    assert payload["exactMessageRoundTrip"] is False
    assert payload["gatewayOperation"] == "threads"


def make_fake_provider_runner_with_channel_guild(
    tmp_path: Path,
    guild_id: str | None,
) -> Path:
    path = make_fake_provider_runner(tmp_path)
    text = path.read_text(encoding="utf-8")
    original = '{"id":"1505183172474699827","guildId":"1134557553011998840"}'
    replacement = json.dumps(
        {
            "id": "1505183172474699827",
            "guildId": guild_id,
        },
        separators=(",", ":"),
    )
    assert original in text
    path.write_text(text.replace(original, replacement, 1), encoding="utf-8")
    return path


def test_live_smoke_rejects_null_target_channel_guild_binding(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake = make_fake_provider_runner_with_channel_guild(tmp_path, None)
    env["ORDIVON_DISCORD_RUNNER"] = str(fake)
    token = tmp_path / "token"
    token.write_text(SENTINEL, encoding="utf-8")
    env["ORDIVON_DISCORD_TOKEN_FILE"] = str(token)

    proc = run_script(SMOKE, env=env)

    assert proc.returncode == 22, proc.stderr
    assert SENTINEL not in proc.stdout
    assert SENTINEL not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "ACCESS_FAILED"
    assert payload["failedStep"] == "target-channel"
    assert payload["providerCallsExecuted"] == 3


def test_live_smoke_rejects_wrong_target_channel_guild_binding(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake = make_fake_provider_runner_with_channel_guild(
        tmp_path,
        "999999999999999999",
    )
    env["ORDIVON_DISCORD_RUNNER"] = str(fake)
    token = tmp_path / "token"
    token.write_text(SENTINEL, encoding="utf-8")
    env["ORDIVON_DISCORD_TOKEN_FILE"] = str(token)

    proc = run_script(SMOKE, env=env)

    assert proc.returncode == 22, proc.stderr
    assert SENTINEL not in proc.stdout
    assert SENTINEL not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "ACCESS_FAILED"
    assert payload["failedStep"] == "target-channel"
    assert payload["providerCallsExecuted"] == 3


def test_launcher_allows_explicit_scoped_proxy_override(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake_uv = make_fake_uv(tmp_path)
    env["ORDIVON_UV_BIN"] = str(fake_uv)
    env["ORDIVON_DISCORD_USER_TOKEN"] = SENTINEL
    env["ORDIVON_DISCORD_PROXY"] = "http://127.0.0.1:29981"

    proc = run_script(RUN, "guilds", env=env)

    assert proc.returncode == 0, proc.stderr
    assert "--proxy http://127.0.0.1:29981" in proc.stdout
    assert SENTINEL not in proc.stdout + proc.stderr


def test_dce_runner_allows_explicit_scoped_proxy_override(tmp_path: Path) -> None:
    env = clean_env(tmp_path)
    fake_dce = make_fake_dce(tmp_path)
    env["ORDIVON_DCE_CLI"] = str(fake_dce)
    env["ORDIVON_DISCORD_USER_TOKEN"] = SENTINEL
    env["ORDIVON_DCE_PROXY"] = "http://127.0.0.1:29981"

    proc = run_script(DCE_RUN, "export", "--channel", "123", env=env)

    assert proc.returncode == 0, proc.stderr
    assert "HTTPS_PROXY=http://127.0.0.1:29981" in proc.stdout
    assert "https_proxy=http://127.0.0.1:29981" in proc.stdout
    assert SENTINEL not in proc.stdout + proc.stderr
