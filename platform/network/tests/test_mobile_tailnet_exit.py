from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
MOBILE = ROOT / "consumers" / "mobile-tailnet-exit"

def test_mobile_tailnet_exit_is_thin_shared_provider_consumer():
    unit = (MOBILE / "systemd" / "network-v2-mobile-tailnet-exit.service").read_text()
    runner = (MOBILE / "mobile-tailnet-exit-run").read_text()
    ready = (MOBILE / "mobile-tailnet-exit-ready.py").read_text()
    readme = (MOBILE / "README.md").read_text()

    assert "ConditionPathExists=/etc/network-v2/gluetun/m4-owned-mode.selected" in unit
    assert "After=network-v2-gluetun-owned.service" in unit
    assert "ExecStart=/usr/local/libexec/network-v2/mobile-tailnet-exit-run" in unit
    assert "Restart=always" in unit
    assert "StateDirectory=ordivon-mobile-surfshark-tailnet-r1" in unit
    assert "RuntimeDirectory=ordivon-mobile-surfshark-tailnet-r1" in unit

    assert "podman inspect" in runner
    assert "network-v2-gluetun-owned-r1" in runner
    assert "nsenter -t" in runner
    assert "--tun=userspace-networking" in runner
    assert "set --advertise-exit-node --accept-dns=true" in runner
    assert "current_provider_pid" in runner
    assert "provider_pid" in runner
    assert "wg-quick" not in runner
    assert "PrivateKey" not in runner
    assert "surfshark" not in runner.lower()

    assert "ADVERTISED_PENDING_ADMIN_APPROVAL" in ready
    assert '"READY"' in ready
    assert "ExitNodeOption" in ready
    assert "AdvertiseRoutes" in ready
    assert "must not be" in readme.lower() and "`full-ip` capability" in readme.lower()
    assert "userspace" in readme.lower()

def test_mobile_tailnet_exit_does_not_claim_second_provider_identity():
    runner = (MOBILE / "mobile-tailnet-exit-run").read_text()
    assert "/etc/network-v2/providers" not in runner
    assert "wireguard" not in runner.lower()

def test_mobile_tailnet_exit_uses_gluetun_local_dns_view():
    unit = (MOBILE / "systemd" / "network-v2-mobile-tailnet-exit.service").read_text()
    resolv = (MOBILE / "config" / "resolv.conf").read_text()
    assert "BindReadOnlyPaths=/etc/network-v2/mobile-tailnet-exit/resolv.conf:/etc/resolv.conf" in unit
    assert resolv.strip().splitlines()[0] == "nameserver 127.0.0.1"
