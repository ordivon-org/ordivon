from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BROWSERLESS = ROOT / "consumers" / "browserless"
FINANCE = ROOT / "consumers" / "finance"
SUPPLY = ROOT / "consumers" / "supply-chain"
PROVIDER_PROFILE = ROOT / "providers" / "surfshark" / "config" / "provider-profile.json"


def test_browserless_owns_one_internal_provider_carrier():
    legacy = json.loads((BROWSERLESS / "config" / "provider-carrier.json").read_text())
    assert legacy["inbounds"] == [{
        "type": "http", "tag": "shared-provider-carrier", "listen": "10.252.246.2", "listen_port": 19680,
    }]
    assert legacy["outbounds"] == [{"type": "direct", "tag": "provider-direct"}]
    assert {"ip_is_private": True, "action": "reject"} in legacy["route"]["rules"]
    assert {"ip_version": 6, "action": "reject"} in legacy["route"]["rules"]
    assert legacy["route"]["final"] == "provider-direct"

    candidate = json.loads((BROWSERLESS / "config" / "provider-carrier-gluetun-candidate.json").read_text())
    assert candidate["inbounds"] == legacy["inbounds"]
    assert candidate["outbounds"] == [{
        "type": "http", "tag": "gluetun-upstream", "server": "10.252.246.1", "server_port": 19682,
    }]
    assert "dns" not in candidate
    assert candidate["route"]["final"] == "gluetun-upstream"

    unit = (BROWSERLESS / "systemd" / "network-v2-browserless-provider-carrier.service").read_text()
    assert "NetworkNamespacePath=/run/netns/nv2-browserless-prod" in unit
    assert "Requires=network-v2-browserless-dns.service network-v2-browserless-forward.service" in unit
    assert "provider-carrier.json" in unit
    assert "ConditionPathExists=!/etc/network-v2/gluetun/m4-owned-mode.selected" in unit
    assert "PartOf=network-v2-browserless-legacy-provider.target" in unit

    wg_unit = (BROWSERLESS / "systemd" / "network-v2-browserless-wireguard.service").read_text()
    assert "ConditionPathExists=!/etc/network-v2/gluetun/m4-owned-mode.selected" in wg_unit
    assert "ExecStartPre=/usr/local/libexec/network-v2/provider-identity-exclusive legacy" in wg_unit
    assert "PartOf=network-v2-browserless-legacy-provider.target" in wg_unit
    target = (BROWSERLESS / "systemd" / "network-v2-browserless.target").read_text()
    assert "Description=Network v2 Browserless compatibility substrate" in target
    assert "network-v2-browserless-provider-carrier.service" not in target
    assert "gluetun" not in target.lower()


def test_production_provider_defaults_to_cross_consumer_qualified_site():
    profile = json.loads(PROVIDER_PROFILE.read_text())
    assert profile["profileId"] == "surfshark:th-bkk"
    assert profile["site"] == "th-bkk"
    switch = (BROWSERLESS / "provider-switch.sh").read_text()
    ready = (BROWSERLESS / "provider-carrier-ready.sh").read_text()
    assert "SITE=${1:-th-bkk}" in switch
    assert 'MANIFEST=/etc/network-v2/providers/catalog-profiles/MANIFEST.tsv' in switch
    assert "mechanism=gluetun" in ready
    assert "mechanism=legacy-wireguard" in ready
    assert "--noproxy" in ready


def test_finance_provider_lanes_share_carrier_and_macro_lanes_remain_direct():
    egress = json.loads((FINANCE / "config" / "egress.json").read_text())
    assert egress["outbounds"] == [
        {"type": "http", "tag": "provider-carrier", "server": "10.252.246.2", "server_port": 19680},
        {"type": "direct", "tag": "public-direct"},
    ]
    assert "dns" not in egress
    assert "services" not in egress
    routes = {tuple(r.get("inbound", [])): r for r in egress["route"]["rules"] if r.get("inbound")}
    for tag in (
        "finance-okx", "finance-binance-spot-public", "finance-binance-spot-public-ws",
        "finance-binance-usdm", "finance-okx-ws", "finance-binance-usdm-ws", "finance-binance-wallet",
    ):
        assert routes[(tag,)]["outbound"] == "provider-carrier"
    assert routes[("finance-us-treasury-public",)]["outbound"] == "public-direct"
    assert routes[("finance-fred-public-csv",)]["outbound"] == "public-direct"
    unit = (FINANCE / "systemd" / "network-v2-finance-egress.service").read_text()
    assert "provider-endpoints.json" not in unit
    assert "Wants=network-v2-browserless-provider-carrier.service" not in unit
    assert "After=network-v2-browserless-provider-carrier.service" not in unit
    assert "Requires=network-v2-browserless-provider-carrier.service" not in unit


def test_semantic_consumers_survive_physical_carrier_loss():
    for directory, name in ((FINANCE, "finance"), (SUPPLY, "supply-chain")):
        unit = (directory / "systemd" / f"network-v2-{name}-egress.service").read_text()
        assert "Wants=network-v2-browserless-provider-carrier.service" not in unit
        assert "Requires=network-v2-browserless-provider-carrier.service" not in unit
        assert "After=network-v2-browserless-provider-carrier.service" not in unit


def test_no_current_consumer_materializes_duplicate_provider_identity():
    taskfile = (ROOT / "Taskfile.yml").read_text()
    assert "rm -f /etc/network-v2/finance/provider-endpoints.json" in taskfile
    assert "rm -f /etc/network-v2/supply-chain/provider-endpoints.json" in taskfile
    assert "provider-endpoints.json -c /etc/network-v2/finance" not in taskfile
    assert "provider-endpoints.json -c /etc/network-v2/supply-chain" not in taskfile
    for directory in (FINANCE / "config", SUPPLY / "config"):
        for path in directory.glob("*.json"):
            assert "provider-auto" not in path.read_text()

def test_provider_switch_uses_wg_quick_compatible_temp_profile_and_restores_target():
    switch = (BROWSERLESS / "provider-switch.sh").read_text()
    assert 'TARGET=network-v2-browserless.target' in switch
    assert 'mktemp --suffix=.conf "$STATE_DIR/nv2blwg.XXXXXX"' in switch
    assert switch.count('systemctl start "$TARGET"') >= 2
    assert 'wg-quick strip "$tmp_profile"' in switch
    assert 'systemctl restart "$WG"' in switch
    assert 'before_inode=$(stat -Lc' in switch
    assert 'test "$before_inode" = "$after_inode"' in switch
    assert 'standing:"RECOVERED_SESSION"' in switch

def test_production_path_uses_application_consequence_not_30s_handshake_age():
    script = (BROWSERLESS / "acceptance" / "production-path.sh").read_text()
    assert 'test "$handshake_age" -le 30' not in script
    assert 'test "${hs:-0}" -gt 0' in script
    assert 'openai_http' in script and 'chatgpt_http' in script
    assert 'Current liveness is proven' in script


def _task_block(taskfile: str, name: str) -> str:
    marker = f"  {name}:\n"
    start = taskfile.index(marker)
    lines = taskfile[start:].splitlines()
    block = [lines[0]]
    for line in lines[1:]:
        if line.startswith("  ") and not line.startswith("    ") and line.endswith(":"):
            break
        block.append(line)
    return "\n".join(block)


def test_legacy_provider_mutation_entrypoints_fail_closed_under_owned_mode():
    taskfile = (ROOT / "Taskfile.yml").read_text()
    materialize = _task_block(taskfile, "consumer:browserless:provider-carrier:materialize")
    assert "capabilities/gluetun/m4-source/network-v2-browserless.target" in materialize
    assert "consumers/browserless/systemd/network-v2-browserless.target /etc/systemd/system/network-v2-browserless.target" not in materialize

    for name in (
        "consumer:browserless:provider-carrier:converge",
        "consumer:browserless:provider-carrier:select",
    ):
        block = _task_block(taskfile, name)
        assert "/etc/network-v2/gluetun/m4-owned-mode.selected" in block
        assert "exit 42" in block

    switch = (BROWSERLESS / "provider-switch.sh").read_text()
    assert 'MODE_MARKER=${NETWORK_V2_PROVIDER_MODE_MARKER:-/etc/network-v2/gluetun/m4-owned-mode.selected}' in switch
    assert 'test ! -e "$MODE_MARKER"' in switch
