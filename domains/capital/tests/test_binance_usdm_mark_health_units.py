"""Systemd read-only Binance market-health qualification. No order or Agent effects."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / "infra/systemd/ordivon-capital-soxl-mark-health.service"
TIMER = ROOT / "infra/systemd/ordivon-capital-soxl-mark-health.timer"


def test_service_reuses_bounded_registered_probe_without_credentials_or_trades():
    source = UNIT.read_text(encoding="utf-8")
    assert "Type=oneshot" in source
    assert "NoNewPrivileges=yes" in source
    assert "PrivateTmp=yes" in source
    assert "ExecStartPre=/usr/local/libexec/network-v2/finance-ready binance-usdm 30" in source
    assert "ordivon_capital.markets.binance_usdm_mark_watch --count 3 --max-connections 2" in source
    assert "PYTHONDONTWRITEBYTECODE=1" in source
    assert "TimeoutStartSec=60s" in source
    assert "PrivateNetwork=yes" not in source
    for unsafe in ("api_key", "api_secret", "SECRET", "ORDER", "withdraw", "temporal_agent"):
        assert unsafe not in source


def test_systemd_timer_is_periodic_and_only_runs_health_service():
    source = TIMER.read_text(encoding="utf-8")
    assert "OnBootSec=2min" in source
    assert "OnUnitInactiveSec=5min" in source
    assert "Persistent=true" not in source
    assert "Unit=ordivon-capital-soxl-mark-health.service" in source
    assert "WantedBy=timers.target" in source
