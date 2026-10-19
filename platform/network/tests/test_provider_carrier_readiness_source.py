from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_provider_readiness_proves_consumer_namespace_has_no_default_routes():
    helper = (ROOT / "consumers/browserless/provider-carrier-ready.sh").read_text()

    assert 'ip netns exec "$NS" ip -4 route show default' in helper
    assert 'ip netns exec "$NS" ip -6 route show default' in helper
    assert '"ipv4DefaultRoute":"ABSENT"' in helper
    assert '"ipv6DefaultRoute":"ABSENT"' in helper
