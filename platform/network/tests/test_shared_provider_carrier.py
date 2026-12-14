from __future__ import annotations

import json

import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BROWSERLESS = ROOT / "consumers" / "browserless"
SHARED_EGRESS = ROOT / "substrates" / "shared-egress"
FINANCE = ROOT / "consumers" / "finance"
SUPPLY = ROOT / "consumers" / "supply-chain"



def test_shared_substrate_source_has_one_native_owner_and_legacy_is_delegated() -> None:
    """Shared netns and carrier are not duplicated under Browserless recovery."""
    expected = (
        "systemd/network-v2-browserless-netns.service",
        "systemd/network-v2-browserless-forward.service",
        "systemd/network-v2-browserless.target",
        "carrier-ready.sh",
    )
    shared_tasks = (SHARED_EGRESS / "Taskfile.yml").read_text()
    legacy_tasks = (BROWSERLESS / "Taskfile.yml").read_text()
    root_tasks = (ROOT / "Taskfile.yml").read_text()
    assert "taskfile: ./substrates/shared-egress/Taskfile.yml" in root_tasks
    assert "substrate:shared-egress:materialize" in legacy_tasks
    assert "substrate:shared-egress:validate" in shared_tasks
    assert "substrate:shared-egress:verify" in shared_tasks
    for rel in expected:
        path = SHARED_EGRESS / rel
        assert path.is_file(), f"missing shared source: {path}"
        if rel.startswith("systemd/"):
            assert not (BROWSERLESS / rel).exists(), f"duplicated shared unit: {rel}"
            assert f"install -m 0644 substrates/shared-egress/{rel}" in shared_tasks
        else:
            assert not (BROWSERLESS / "provider-carrier-ready.sh").exists()
            assert "install -m 0755 substrates/shared-egress/carrier-ready.sh" in shared_tasks
    assert "install -m 0644 substrates/shared-egress/systemd/network-v2-browserless.target" not in legacy_tasks
    assert "install -m 0755 substrates/shared-egress/carrier-ready.sh" not in legacy_tasks
    assert "network-v2-browserless-wireguard.service" not in shared_tasks
    assert (BROWSERLESS / "systemd/network-v2-browserless-legacy-provider.target").is_file()


def test_browserless_owns_one_internal_provider_carrier():
    cfg = json.loads((BROWSERLESS / "config" / "provider-carrier.json").read_text())
    assert cfg["inbounds"] == [{
        "type": "http", "tag": "shared-provider-carrier", "listen": "10.252.246.2", "listen_port": 19680,
    }]
    assert cfg["dns"]["servers"] == [{
        "type": "udp", "tag": "namespace-dns", "server": "127.0.0.1", "server_port": 53,
    }]
    assert cfg["outbounds"] == [{"type": "direct", "tag": "provider-direct"}]
    assert {"ip_is_private": True, "action": "reject"} in cfg["route"]["rules"]
    assert {"ip_version": 6, "action": "reject"} in cfg["route"]["rules"]
    unit = (BROWSERLESS / "systemd" / "network-v2-browserless-provider-carrier.service").read_text()
    assert "NetworkNamespacePath=/run/netns/nv2-browserless-prod" in unit
    assert "Requires=network-v2-browserless-dns.service network-v2-browserless-forward.service" in unit
    assert "provider-endpoints.json" not in unit
    target = (SHARED_EGRESS / "systemd" / "network-v2-browserless.target").read_text()
    assert "Wants=network-v2-browserless-netns.service network-v2-browserless-forward.service" in target
    assert "network-v2-browserless-provider-carrier.service" not in target
    assert "network-v2-browserless-wireguard.service" not in target
    assert "network-v2-browserless-dns.service" not in target
    legacy = (BROWSERLESS / "systemd/network-v2-browserless-legacy-provider.target").read_text()
    assert "Requires=network-v2-shared-egress.target" in legacy
    assert "Wants=network-v2-browserless-wireguard.service network-v2-browserless-dns.service network-v2-browserless-provider-carrier.service" in legacy
    assert "ConditionPathExists=!/etc/network-v2/gluetun/m4-owned-mode.selected" in legacy


def test_shared_egress_and_legacy_provider_have_independent_stop_closures():
    """Source-bound systemd stop-propagation model; not a live-stop experiment."""
    sources = {
        "network-v2-browserless.target": SHARED_EGRESS / "systemd/network-v2-browserless.target",
        "network-v2-browserless-netns.service": SHARED_EGRESS / "systemd/network-v2-browserless-netns.service",
        "network-v2-browserless-forward.service": SHARED_EGRESS / "systemd/network-v2-browserless-forward.service",
        "network-v2-browserless-legacy-provider.target": BROWSERLESS / "systemd/network-v2-browserless-legacy-provider.target",
        "network-v2-browserless-wireguard.service": BROWSERLESS / "systemd/network-v2-browserless-wireguard.service",
        "network-v2-browserless-dns.service": BROWSERLESS / "systemd/network-v2-browserless-dns.service",
        "network-v2-browserless-provider-carrier.service": BROWSERLESS / "systemd/network-v2-browserless-provider-carrier.service",
        "network-v2-codex.target": ROOT / "consumers/codex/systemd/network-v2-codex.target",
    }
    legacy = "network-v2-browserless-legacy-provider.target"
    shared = "network-v2-browserless.target"
    neutral = "network-v2-shared-egress.target"
    # Alias canonicalization: systemd resolves both names to one loaded unit.
    def canonical(unit: str) -> str:
        return shared if unit == neutral else unit

    def stop_closure(contents: dict[str, str], start: str) -> set[str]:
        # systemd.unit(5): stopping a dependency propagates to dependents via
        # Requires/BindsTo; PartOf propagates stop/restart from target to member.
        reverse: dict[str, set[str]] = {}
        for name, content in contents.items():
            section = ""
            for raw in content.splitlines():
                line = raw.strip()
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1]
                elif section == "Unit" and "=" in line and not line.startswith("#"):
                    key, value = line.split("=", 1)
                    if key in {"PartOf", "Requires", "BindsTo"}:
                        for dependency in value.split():
                            reverse.setdefault(canonical(dependency), set()).add(name)
        closure = {start}
        pending = [start]
        while pending:
            for child in reverse.get(pending.pop(), ()):
                if child not in closure:
                    closure.add(child)
                    pending.append(child)
        return closure

    unit_text = {name: path.read_text() for name, path in sources.items()}
    stopped = stop_closure(unit_text, legacy)
    assert stopped == {
        legacy,
        "network-v2-browserless-wireguard.service",
        "network-v2-browserless-dns.service",
        "network-v2-browserless-provider-carrier.service",
    }
    assert shared not in stopped
    assert "network-v2-browserless-forward.service" not in stopped
    assert "network-v2-browserless-netns.service" not in stopped
    assert "network-v2-codex.target" not in stopped

    # Counterexample: accidentally making forwarding PartOf legacy must fail.
    bad = dict(unit_text)
    bad["network-v2-browserless-forward.service"] += (
        "\n[Unit]\nPartOf=network-v2-browserless-legacy-provider.target\n"
    )
    assert "network-v2-browserless-forward.service" in stop_closure(bad, legacy)


def test_production_provider_defaults_to_cross_consumer_qualified_site():
    cutover = (BROWSERLESS / "production-cutover.sh").read_text()
    assert "PROVIDER_SITE=${PROVIDER_SITE:-th-bkk}" in cutover
    assert "consumers/browserless/config/provider-carrier.json" in cutover
    assert "network-v2-browserless-provider-carrier.service" in cutover
    assert "systemctl start network-v2-browserless-legacy-provider.target" in cutover
    assert "if [[ -e /etc/network-v2/gluetun/m4-owned-mode.selected ]]; then" in cutover
    assert cutover.index("if [[ -e /etc/network-v2/gluetun/m4-owned-mode.selected ]]; then") < cutover.index("SCRIPT=$(readlink")


def test_cold_legacy_materialization_installs_complete_owner_stack_without_starting():
    tasks = (BROWSERLESS / "Taskfile.yml").read_text()
    materialize = tasks.split("  consumer:browserless:provider-carrier:materialize:", 1)[1]
    materialize = materialize.split("\n  consumer:browserless:provider-carrier:ready:", 1)[0]
    selected, legacy = materialize.split(
        "if test -e /etc/network-v2/gluetun/m4-owned-mode.selected; then", 1
    )[1].split("\n        else", 1)
    for unit in ("wireguard", "dns", "provider-carrier"):
        line = (f"install -m 0644 consumers/browserless/systemd/network-v2-browserless-{unit}.service "
                f"/etc/systemd/system/network-v2-browserless-{unit}.service")
        assert line in legacy
        assert line in selected
        # Before editing inactive cold-provider Units, fail if any may be live.
        inactive = f"! systemctl is-active --quiet network-v2-browserless-{unit}.service"
        assert inactive in selected
        assert selected.index(inactive) < selected.index(line)
    assert "! systemctl is-active --quiet network-v2-browserless-legacy-provider.target" in selected
    assert "systemctl restart" not in materialize
    verify_selected = tasks.split("  consumer:browserless:provider-carrier:verify:", 1)[1].split(
        "  consumer:browserless:validate:", 1
    )[0]
    assert 'cmp -s "consumers/browserless/systemd/$unit" "/etc/systemd/system/$unit"' in verify_selected
    assert '--property=PartOf --value' in verify_selected
    assert 'network-v2-browserless-legacy-provider.target' in verify_selected
    assert '--property=NeedDaemonReload --value' in verify_selected
    verify = tasks.split("  consumer:browserless:provider-carrier:verify:", 1)[1]
    for unit in ("wireguard", "dns"):
        assert (f"cmp -s consumers/browserless/systemd/network-v2-browserless-{unit}.service "
                f"/etc/systemd/system/network-v2-browserless-{unit}.service") in verify


def test_legacy_rollback_only_tears_down_browserless_provider():
    """A failed cold cutover must never disable the multi-consumer substrate."""
    script = (BROWSERLESS / "production-cutover.sh").read_text()
    rollback = script.split("rollback_after_lease() {", 1)[1].split("\n}\n", 1)[0]
    assert "systemctl disable --now network-v2-browserless-legacy-provider.target" in rollback
    assert "systemctl stop network-v2-browserless-provider-carrier.service" in rollback
    assert "network-v2-browserless-dns.service network-v2-browserless-wireguard.service" in rollback
    assert "systemctl disable --now network-v2-browserless.target" not in rollback
    assert "systemctl stop network-v2-browserless.target" not in rollback
    assert "systemctl stop network-v2-shared-egress.target" not in rollback


def test_semantic_consumers_survive_physical_carrier_loss():
    for directory, name, carrier in (
        (FINANCE, "finance", "network-v2-gluetun-owned-adapter.service"),
        (SUPPLY, "supply-chain", "network-v2-gluetun-owned-adapter.service"),
    ):
        unit = (directory / "systemd" / f"network-v2-{name}-egress.service").read_text()
        assert f"Wants={carrier}" in unit
        assert f"Requires={carrier}" not in unit
        assert f"After={carrier}" in unit
    # Migrated Supply Chain must never implicitly start the legacy physical
    # provider. Finance is a separate Owner migration obligation.
    supply = (SUPPLY / "systemd/network-v2-supply-chain-egress.service").read_text()
    assert "network-v2-browserless-provider-carrier.service" not in supply


def test_no_current_consumer_materializes_duplicate_provider_identity():
    finance = (FINANCE / "Taskfile.yml").read_text()
    supply = (SUPPLY / "Taskfile.yml").read_text()
    assert "rm -f /etc/network-v2/finance/provider-endpoints.json" in finance
    assert "rm -f /etc/network-v2/supply-chain/provider-endpoints.json" in supply
    assert "provider-endpoints.json -c /etc/network-v2/finance" not in finance
    assert "provider-endpoints.json -c /etc/network-v2/supply-chain" not in supply
    for directory in (FINANCE / "config", SUPPLY / "config"):
        for path in directory.glob("*.json"):
            assert "provider-auto" not in path.read_text()

def test_provider_switch_uses_wg_quick_compatible_temp_profile_and_restores_target():
    switch = (BROWSERLESS / "provider-switch.sh").read_text()
    assert 'TARGET=network-v2-browserless-legacy-provider.target' in switch
    assert 'mktemp --suffix=.conf "$STATE_DIR/nv2blwg.XXXXXX"' in switch
    assert switch.count('systemctl start "$TARGET"') >= 2
    assert 'wg-quick strip "$tmp_profile"' in switch
    assert 'systemctl restart "$WG"' in switch
    assert 'before_inode=$(stat -Lc' in switch
    assert 'test "$before_inode" = "$after_inode"' in switch
    assert 'standing:"RECOVERED_SESSION"' in switch

def test_legacy_provider_switch_rejects_m4_before_any_mutation(tmp_path: Path) -> None:
    """M4-selected state must make old WireGuard control unreachable."""
    import os
    import subprocess

    source = (BROWSERLESS / "provider-switch.sh").read_text()
    mode = tmp_path / "m4-owned-mode.selected"
    mode.touch()
    state = tmp_path / "retired-provider-state"
    script = source.replace(
        "/etc/network-v2/gluetun/m4-owned-mode.selected", str(mode)
    ).replace(
        "/var/lib/network-v2/browserless-provider-switch", str(state)
    )
    assert str(mode) in script, "old provider switch has no M4 ownership fence"
    candidate = tmp_path / "provider-switch.sh"
    candidate.write_text(script)
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    calls = tmp_path / "foreign-legacy-effects.txt"
    for executable in ("systemctl", "ip", "install", "wg-quick"):
        stub = stub_bin / executable
        stub.write_text(
            "#!/usr/bin/env bash\n"
            "printf '%s\\n' \"$0 $*\" >> \"$LEGACY_EFFECT_LOG\"\n"
            "exit 0\n"
        )
        stub.chmod(0o755)
    result = subprocess.run(
        ["/usr/bin/bash", str(candidate), "th-bkk"],
        env={
            **os.environ,
            "PATH": f"{stub_bin}:{os.environ.get('PATH', '')}",
            "LEGACY_EFFECT_LOG": str(calls),
        },
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode != 0, result.stdout
    assert "M4" in result.stderr
    assert not calls.exists(), "legacy provider operation escaped to the host"
    assert not state.exists(), "legacy switch created state before checking M4"



@pytest.mark.parametrize(("first_rc", "initially_running", "expected"), [
    (45, True, "hold"), (45, False, "hold"),
    (1, True, "recover"), (0, True, "already"),
    (41, False, "cold"),
])
def test_same_legacy_site_does_not_repair_an_unobserved_identity(
    tmp_path: Path, first_rc, initially_running, expected,
):
    import hashlib
    import os
    import subprocess

    # Use a single harmless same-site catalog row; only the service manager,
    # readiness and production-path commands are replaced.
    script = (BROWSERLESS / "provider-switch.sh").read_text()
    for prefix in ("/etc/network-v2", "/run/netns", "/var/lib/network-v2"):
        script = script.replace(prefix, str(tmp_path / prefix[1:]))
    ns = tmp_path / "run/netns/nv2-browserless-prod"
    ns.mkdir(parents=True)
    etc = tmp_path / "etc/network-v2"
    (etc / "browserless").mkdir(parents=True)
    (etc / "browserless/provider.env").write_text("PROVIDER_SITE=test\nENDPOINT=192.0.2.7\n")
    (etc / "providers/catalog-profiles").mkdir(parents=True)
    profile = tmp_path / "sample"
    profile.write_bytes(b"fixture")
    (etc / "providers/catalog-profiles/MANIFEST.tsv").write_text(
        f"test\t192.0.2.7\tunused\t{profile}\tsha256:{hashlib.sha256(b'fixture').hexdigest()}\n"
    )
    select = tmp_path / "select.sh"
    select.write_text(script)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    effects = tmp_path / "effects"
    for name, body in {
        "systemctl": (
            'case "$1" in\n'
            '  is-active) case "$3" in *-netns.service|*-forward.service) exit 0;; esac; '
            'test "$RUNNING" = yes || test -f "$EFFECTS";;\n'
            '  start|restart) echo "$1" >> "$EFFECTS";;\n'
            '  *) exit 90;; esac'
        ),
        "ready": ('if test -e "$EFFECTS" && '
                  '{ grep -qx restart "$EFFECTS" || test "$RUNNING" = no; }; then exit 0; fi; '
                  'exit "$FIRST_RC"'),
    }.items():
        path = bindir / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
    result = subprocess.run(
        ["/usr/bin/bash", str(select), "test"], capture_output=True, text=True, timeout=5,
        env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}",
             "RUNNING": "yes" if initially_running else "no", "FIRST_RC": str(first_rc),
             "EFFECTS": str(effects), "TEMPORAL": str(tmp_path / "absent"),
             "NETWORK_V2_PROVIDER_READY": str(bindir / "ready"),
             "NETWORK_V2_BROWSERLESS_PRODUCTION_PATH": "/usr/bin/true"},
    )
    calls = effects.read_text().splitlines() if effects.exists() else []
    if expected == "hold":
        assert result.returncode == 45 and not calls
    else:
        assert result.returncode == 0, result.stderr
        assert calls.count("restart") == (expected == "recover")
        assert json.loads(result.stdout.splitlines()[-1])["standing"] == (
            "RECOVERED_SESSION" if expected == "recover" else "ALREADY_SELECTED"
        )


def test_selected_gluetun_materialization_only_installs_compat_targets_and_readiness():
    """The selected physical Provider must not be replaced by inactive legacy units."""
    taskfile = (BROWSERLESS / "Taskfile.yml").read_text()
    block = taskfile.split(
        "  consumer:browserless:provider-carrier:materialize:", 1
    )[1].split("\n  consumer:browserless:provider-carrier:ready:", 1)[0]
    selected = block.split(
        "if test -e /etc/network-v2/gluetun/m4-owned-mode.selected; then", 1
    )[1].split("\n        else", 1)[0]
    assert "network-v2-gluetun-owned.service" in selected
    assert "network-v2-gluetun-owned-adapter.service" in selected
    assert "substrate:shared-egress:materialize" in block
    assert "systemctl daemon-reload" in selected
    assert "install -m 0644 substrates/shared-egress/systemd/network-v2-browserless.target" in (ROOT / "substrates/shared-egress/Taskfile.yml").read_text()
    assert "install -m 0644 consumers/browserless/systemd/network-v2-browserless-legacy-provider.target" in selected
    for unit in ("wireguard", "dns", "provider-carrier"):
        name = f"network-v2-browserless-{unit}.service"
        assert f"! systemctl is-active --quiet {name}" in selected
        assert f"install -m 0644 consumers/browserless/systemd/{name}" in selected
        assert f"systemctl start {name}" not in selected
    assert "systemctl restart" not in selected
    assert "provider-switch.sh" not in selected

def test_production_path_uses_application_consequence_not_30s_handshake_age():
    script = (BROWSERLESS / "acceptance" / "production-path.sh").read_text()
    assert 'test "$handshake_age" -le 30' not in script
    assert 'test "${hs:-0}" -gt 0' in script
    assert 'openai_http' in script and 'chatgpt_http' in script
    assert 'Current liveness is proven' in script


def test_retired_network_capability_router_stays_retired():
    """The current provider and consumer policies replace the old custom routing layer."""
    for relative in (
        "scripts/network_capability_router.py",
        "config/network-capability-routes.json",
        "tests/test_network_capability_router.py",
    ):
        assert not (ROOT / relative).exists(), f"retired Network Router returned: {relative}"
    for consumer in ("x-reality", "supply-chain"):
        assert (ROOT / "consumers" / consumer / "config" / "egress.json").is_file()


def run_shared_carrier(tmp_path: Path, *, args=(), ipv4="empty", ipv6="empty",
                       openai="401 200", registry="401 200", anthropic="401 200",
                       okx="200 200", hang=False, unit_states=("active", "active", "inactive", "inactive")):
    """Exercise the physical Bash witness with no systemd, DNS or network effects."""
    import os
    import re
    import subprocess

    script = (SHARED_EGRESS / "carrier-ready.sh").read_text()
    proxy = "192.0.2.70:40143"
    script, replaced = re.subn(r"^PROXY=\S+$", f"PROXY=http://{proxy}", script, flags=re.M)
    assert replaced == 1
    for role in ("openai", "registry", "anthropic", "okx"):
        name = f"{role.upper()}_ORIGIN"
        script, replaced = re.subn(
            rf"^{name}=\S+$", f"{name}=https://{role}.test/", script, flags=re.M,
        )
        assert replaced == 1
    namespace = tmp_path / "network-namespace"
    namespace.touch()
    script = script.replace("/run/netns/$NS", str(namespace))
    selected = tmp_path / "ready.sh"
    selected.write_text(script)
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in {
        "systemctl": (
            "#!/bin/sh\n"
            "for unit do :; done\n"
            'case "$unit" in\n'
            '  network-v2-shared-egress.target) state=active;;\n'
            '  network-v2-gluetun-owned.service) state=$PROVIDER_OWNED;;\n'
            '  network-v2-gluetun-owned-adapter.service) state=$PROVIDER_ADAPTER;;\n'
            '  network-v2-browserless-wireguard.service) state=$PROVIDER_WG;;\n'
            '  network-v2-browserless-provider-carrier.service) state=$PROVIDER_LEGACY;;\n'
            '  *) exit 90;; esac\n'
            'case "$1" in\n'
            '  is-active) test "$state" = active;;\n'
            '  show) test "$state" != query_error || exit 1; echo "$state";;\n'
            '  *) exit 91;; esac\n'
        ),
        "ip": (
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            f"  *'ss -ltn'*) echo 'LISTEN {proxy}'; exit 0;;\n"
            "  *'ip -4 route show default'*) route=$PROVIDER_IPV4;;\n"
            "  *'ip -6 route show default'*) route=$PROVIDER_IPV6;;\n"
            "  *) exit 89;;\n"
            "esac\n"
            "case \"$route\" in\n"
            "  full) echo 'default dev unexpected';;\n"
            "  error) exit 71;;\n"
            "  partial_error) echo 'default dev stale'; exit 71;;\n"
            "  empty) :;;\n"
            "  *) exit 90;;\n"
            "esac\n"
        ),
        "sleep": "#!/bin/sh\nexit 0\n",
        "timeout": (
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> \"$PROVIDER_TIMEOUT_LOG\"\n"
            "if [ \"$PROVIDER_HANG\" = 1 ]; then\n"
            "  shift 2\n"
            "  exec /usr/bin/timeout --kill-after=1s 1s \"$@\"\n"
            "fi\n"
            "exec /usr/bin/timeout \"$@\"\n"
        ),
        "curl": (
            "#!/usr/bin/env python3\n"
            "import json, os, sys, time\n"
            "args = sys.argv[1:]\n"
            "with open(os.environ['PROVIDER_CURL_LOG'], 'a') as stream:\n"
            "    print(json.dumps(args), file=stream)\n"
            "if os.environ['PROVIDER_HANG'] == '1':\n"
            "    time.sleep(8)\n"
            "for origin in ('openai', 'registry', 'anthropic', 'okx'):\n"
            "    if args[-1] != f'https://{origin}.test/':\n"
            "        continue\n"
            "    if origin == 'okx':\n"
            "        with open(args[args.index('-o')+1], 'w') as dest:\n"
            "            dest.write('{\"code\":\"0\",\"data\":[{}]}')\n"
            "    print(os.environ[f'PROVIDER_{origin.upper()}'], end='')\n"
            "    break\n"
            "else:\n"
            "    sys.exit(93)\n"
        ),
    }.items():
        path = tools / name
        path.write_text(body)
        path.chmod(0o755)
    curl_log = tmp_path / "curl.log"
    timeout_log = tmp_path / "timeout.log"
    process = subprocess.run(
        ["/usr/bin/bash", str(selected), *args],
        env={
            **os.environ,
            "PATH": f"{tools}:{os.environ.get('PATH','')}",
            **dict(zip(("PROVIDER_OWNED", "PROVIDER_ADAPTER", "PROVIDER_WG", "PROVIDER_LEGACY"),
                       unit_states, strict=True)),
            "PROVIDER_IPV4": ipv4,
            "PROVIDER_IPV6": ipv6,
            "PROVIDER_OPENAI": openai,
            "PROVIDER_REGISTRY": registry,
            "PROVIDER_ANTHROPIC": anthropic,
            "PROVIDER_OKX": okx,
            "PROVIDER_HANG": "1" if hang else "0",
            "PROVIDER_CURL_LOG": str(curl_log),
            "PROVIDER_TIMEOUT_LOG": str(timeout_log),
        },
        capture_output=True,
        text=True,
        timeout=4 if hang else 9,
    )
    return (
        process,
        [json.loads(line) for line in curl_log.read_text().splitlines()] if curl_log.exists() else [],
        timeout_log.read_text().splitlines() if timeout_log.exists() else [],
    )


@pytest.mark.parametrize(("states", "expected"), [
    (("active", "active", "inactive", "inactive"), "gluetun"),
    (("inactive", "inactive", "active", "active"), "legacy-wireguard"),
    (("active", "active", "active", "active"), None),
    (("active", "active", "inactive", "active"), None),
    (("activating", "inactive", "active", "active"), None),
    (("inactive", "inactive", "inactive", "inactive"), 41),
    (("active", "active", "inactive", "query_error"), None),
])
def test_transport_attributes_only_one_complete_realization(tmp_path, states, expected):
    process, calls, _ = run_shared_carrier(tmp_path, args=("--transport",), unit_states=states)
    if not isinstance(expected, str):
        assert process.returncode == (45 if expected is None else expected)
        assert "READY" not in process.stdout and not calls
    else:
        assert process.returncode == 0, process.stderr
        assert json.loads(process.stdout)["mechanism"] == expected


@pytest.mark.parametrize(
    ("receipt", "okx_receipt", "expected_ready", "attempts"),
    [
        ("407", "200 200", False, 3),
        ("401 407", "200 200", False, 3),
        ("502 200", "200 200", False, 3),
        ("401 200", "200 407", False, 6),
        ("401 200", "200 000", False, 6),
        ("401 200", "200 200", True, 4),
    ],
)
def test_browserless_shared_provider_requires_real_tunnel_and_origin_evidence(
    tmp_path: Path, receipt: str, okx_receipt: str, expected_ready: bool, attempts: int,
) -> None:
    process, calls, deadlines = run_shared_carrier(
        tmp_path, openai=receipt, registry=receipt, anthropic=receipt, okx=okx_receipt,
    )
    assert (process.returncode == 0) is expected_ready, (
        receipt, process.stdout, process.stderr
    )
    if expected_ready:
        result = json.loads(process.stdout)
        assert result["standing"] == "READY"
        assert result["mechanism"] == "gluetun"
        assert result["ipv4DefaultRoute"] == "ABSENT"
        assert result["ipv6DefaultRoute"] == "ABSENT"
        assert result["okx"] == "PASS"
        assert result["kind"] == "ordivon.network-v2.shared-provider-readiness"
    else:
        assert '"standing":"READY"' not in process.stdout
    if expected_ready:
        origins = ["openai", "registry", "anthropic", "okx"]
    elif attempts == 6:
        origins = ["openai", "registry", "anthropic", "okx", "okx", "okx"]
    else:
        origins = ["openai", "openai", "openai"]
    assert [call[-1] for call in calls] == [f"https://{origin}.test/" for origin in origins]
    assert all(call[:4] == ["-q", "-4", "--noproxy", ""] for call in calls)
    assert all(call[call.index("-w") + 1] == "%{http_code} %{http_connect}" for call in calls)
    assert len(deadlines) == 1 and deadlines[0].startswith("--kill-after=1s 195s ")


@pytest.mark.parametrize(("family", "present_exit"), [(4, 42), (6, 43)])
@pytest.mark.parametrize("route", ["full", "error", "partial_error"])
def test_shared_carrier_does_not_confuse_a_route_query_error_with_absence(
    tmp_path: Path, family: int, present_exit: int, route: str,
) -> None:
    process, calls, _ = run_shared_carrier(tmp_path, **{f"ipv{family}": route})
    assert "READY" not in process.stdout
    assert not calls
    if route == "full":
        assert process.returncode == present_exit
    else:
        assert process.returncode == 44
        assert f"IPv{family} default route UNKNOWN" in process.stderr


def test_transport_readiness_preserves_origin_scope_and_skips_finance(
    tmp_path: Path,
) -> None:
    process, calls, deadlines = run_shared_carrier(
        tmp_path, args=("--transport",), openai="401 407", okx="502 200",
    )
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)
    assert result["kind"] == "ordivon.network-v2.shared-provider-transport-readiness"
    assert result["standing"] == "READY"
    assert result["witness"] == "registry"
    assert result["originHttp"] == 401
    assert [call[-1] for call in calls] == ["https://openai.test/", "https://registry.test/"]
    assert len(deadlines) == 1 and deadlines[0].startswith("--kill-after=1s 50s ")


def test_transport_keeps_unknown_if_no_genuine_origin_receipt(tmp_path: Path) -> None:
    process, calls, _ = run_shared_carrier(
        tmp_path, args=("--transport",), openai="401 407", registry="502 200",
        anthropic="401 000",
    )
    assert process.returncode != 0
    assert json.loads(process.stdout)["standing"] == "UNKNOWN"
    assert [call[-1] for call in calls] == [
        "https://openai.test/", "https://registry.test/", "https://anthropic.test/",
    ]


@pytest.mark.parametrize("args", [(), ("--transport",)])
def test_shared_carrier_deadline_terminates_blocked_transport(
    tmp_path: Path, args: tuple[str, ...],
) -> None:
    process, calls, deadlines = run_shared_carrier(tmp_path, args=args, hang=True)
    assert process.returncode == 124
    assert "UNKNOWN" in process.stderr
    assert "READY" not in process.stdout
    assert len(calls) == len(deadlines) == 1


def test_dns_and_tunnel_carriers_have_exact_native_consumer_bindings():
    plan = json.loads((ROOT / "planning" / "lego-plan-r1.json").read_text())
    nodes = {node["id"]: node for node in plan["nodes"]}
    dns, tunnel = nodes["N09"], nodes["N10"]
    assert dns["state"] == tunnel["state"] == "IMPLEMENTED"
    assert dns["behavioralContract"] and tunnel["behavioralContract"]
    assert dns["consumerEvidence"] == [
        "Taskfile.yml",
        "systemd/network-v2-singbox.service",
        "acceptance/dns/upstream-resilience.sh",
    ]
    assert tunnel["consumerEvidence"] == [
        "Taskfile.yml",
        "systemd/network-v2-r0.target",
        "acceptance/full-ip/tun-quic.sh",
    ]

    # Check real source consumers, not merely field presence in a declaration.
    for node in (dns, tunnel):
        for relative in node["consumerEvidence"]:
            assert (ROOT / relative).is_file(), relative
    task = (ROOT / "Taskfile.yml").read_text()
    dns_unit = (ROOT / "systemd" / "network-v2-dnsproxy.service").read_text()
    tunnel_unit = (ROOT / "systemd" / "network-v2-singbox.service").read_text()
    target = (ROOT / "systemd" / "network-v2-r0.target").read_text()
    assert "Requires=network-v2-dnsproxy.service" in tunnel_unit
    assert "After=network-v2-dnsproxy.service" in tunnel_unit
    assert "ExecStart=/usr/bin/dnsproxy " in dns_unit
    assert "ExecStart=/usr/bin/sing-box run " in tunnel_unit
    assert "Wants=network-v2-dnsproxy.service network-v2-singbox.service" in target
    assert "systemd-analyze verify systemd/network-v2-r0.target systemd/network-v2-dnsproxy.service systemd/network-v2-singbox.service" in task
    assert "accept:dns-resilience:" in task
    assert "- ./acceptance/dns/upstream-resilience.sh" in task
    assert "accept:full-ip:" in task
    assert "- ./acceptance/full-ip/tun-quic.sh" in task

    # Source declaration is not an installed/provider/runtime witness.
    assert "UNKNOWN" in str(dns.get("environment"))
    assert "UNKNOWN" in str(tunnel.get("environment"))
