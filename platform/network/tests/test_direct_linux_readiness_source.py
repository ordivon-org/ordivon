from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_direct_readiness_helper_is_owned_by_core_install_and_verify():
    taskfile = (ROOT / "Taskfile.yml").read_text()
    helper = ROOT / "scripts" / "direct-linux-ready.sh"

    assert helper.is_file()
    text = helper.read_text()
    assert "ordivon.network-v2.direct-linux-readiness" in text
    assert "network-v2-singbox.service" in text
    assert "127.0.0.1:28080" in text
    assert "DNS_HOST=127.0.0.1" in text
    assert "DNS_PORT=25353" in text
    assert 'module=http_2xx_ipv4' in text
    assert 'module=http_2xx_ipv6' in text

    assert "install -m 0755 scripts/direct-linux-ready.sh /usr/local/libexec/network-v2/direct-linux-ready" in taskfile
    assert "cmp -s scripts/direct-linux-ready.sh /usr/local/libexec/network-v2/direct-linux-ready" in taskfile
