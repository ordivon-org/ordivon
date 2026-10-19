from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COLD_START = ROOT / "acceptance" / "lifecycle" / "cold-start.sh"


def test_cold_start_guard_tracks_current_production_control_plane_only():
    text = COLD_START.read_text(encoding="utf-8")

    for unit in (
        "ordivon-runtime.service",
        "ordivon-cloudflare-production-a.service",
        "ordivon-cloudflare-production-b.service",
        "ordivon-cloudflare-direct-route.service",
    ):
        assert unit in text

    # The WSL canary ingress was deliberately retired after Windows Runtime
    # ingress acceptance. Network cold-start must not require or resurrect it.
    assert "ordivon-cloudflare-canary.service" not in text

    # Production A/B expose Cloudflared HA metrics on 20243/20244. The retired
    # canary's former 20245 endpoint is not part of the current control plane.
    assert "for p in 20243 20244; do" in text
    assert "20245" not in text
