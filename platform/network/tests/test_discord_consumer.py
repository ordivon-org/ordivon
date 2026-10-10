from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONSUMER = ROOT / "consumers" / "discord"
DOMAINS = [
    "discord.com",
    "gateway.discord.gg",
    "cdn.discordapp.com",
    "media.discordapp.net",
]


def test_discord_authority_is_transport_only_and_fail_closed() -> None:
    authority = json.loads((CONSUMER / "config" / "authority.json").read_text())
    assert authority["kind"] == "ordivon.network-v2.discord-egress"
    assert authority["listen"] == {
        "host": "127.0.0.1",
        "port": 19981,
        "protocol": "http",
    }
    assert authority["allowedHttpsDomains"] == DOMAINS
    assert authority["directFallback"] is False
    assert authority["networkAuthority"]["name"] == "provider-egress"
    assert authority["networkAuthority"]["carrierService"] == (
        "network-v2-browserless-provider-carrier.service"
    )
    assert authority["networkAuthority"]["providerSite"] == "th-bkk"
    assert authority["authenticationAuthority"] == {
        "separate": True,
        "transportConsumerOwnsCredential": False,
    }


def test_discord_reuses_shared_carrier_and_rejects_unknown_destinations() -> None:
    egress = json.loads((CONSUMER / "config" / "egress.json").read_text())
    assert egress["inbounds"] == [
        {
            "type": "http",
            "tag": "discord-api",
            "listen": "127.0.0.1",
            "listen_port": 19981,
        }
    ]
    assert egress["outbounds"] == [
        {
            "type": "http",
            "tag": "provider-carrier",
            "server": "10.252.246.2",
            "server_port": 19680,
        }
    ]
    route = egress["route"]["rules"][0]
    assert route["inbound"] == ["discord-api"]
    assert route["domain"] == DOMAINS
    assert route["port"] == 443
    assert route["network"] == ["tcp"]
    assert route["outbound"] == "provider-carrier"
    assert egress["route"]["rules"][-1] == {"action": "reject"}


def test_discord_has_no_duplicate_vpn_or_provider_identity() -> None:
    unit = (
        CONSUMER
        / "systemd"
        / "network-v2-discord-egress.service"
    ).read_text()
    assert "Wants=network-v2-browserless-provider-carrier.service" in unit
    assert "Requires=network-v2-browserless-provider-carrier.service" not in unit
    assert "NetworkNamespacePath=" not in unit
    assert "wireguard" not in unit.lower()
    readme = (CONSUMER / "README.md").read_text().lower()
    assert "does not own" in readme
    assert "credential" in readme
    assert "windows" in readme


def test_discord_readiness_proves_gateway_discovery_and_unknown_rejection() -> None:
    ready = (CONSUMER / "ready.sh").read_text()
    assert "https://discord.com/api/v10/gateway" in ready
    assert "gateway.discord.gg" in ready
    assert "https://example.com/" in ready
    assert 'unknownDestination":"REJECTED' in ready
    assert 'directFallback":false' in ready
    assert 'credentialMaterialized":false' in ready


def test_discord_has_standard_network_v2_lifecycle_tasks() -> None:
    taskfile = (ROOT / "Taskfile.yml").read_text()
    for task in (
        "consumer:discord:validate:",
        "consumer:discord:materialize:",
        "consumer:discord:start:",
        "consumer:discord:ready:",
        "consumer:discord:converge:",
        "consumer:discord:verify:",
        "consumer:discord:stop:",
    ):
        assert task in taskfile


def test_discord_validation_is_part_of_network_all_validate() -> None:
    taskfile = (ROOT / "Taskfile.yml").read_text()
    start = taskfile.index("  all:validate:")
    end = taskfile.index("\n  core:install:", start)
    block = taskfile[start:end]
    assert "consumer:discord:validate" in block


def test_discord_materialize_does_not_mutate_shared_provider_carrier() -> None:
    taskfile = (ROOT / "Taskfile.yml").read_text()
    start = taskfile.index("  consumer:discord:materialize:")
    end = taskfile.index("\n  consumer:discord:start:", start)
    block = taskfile[start:end]
    assert "consumer:browserless:provider-carrier:materialize" not in block
    assert "consumer:browserless:provider-carrier:validate" in block
