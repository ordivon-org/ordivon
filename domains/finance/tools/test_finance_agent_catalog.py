import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from finance_agent_catalog import finance_list_instruments, page
from finance_catalog_model import normalize_source
from finance_catalog_refresh import tick
from finance_catalog_source import FetchError, retry_after_seconds
from finance_catalog_state import (
    LEASE_SECONDS,
    REFRESH_SECONDS,
    TTL_SECONDS,
    Admission,
    Partition,
    Snapshot,
    begin,
    catalog_health,
    finish,
    source_status,
    source_statuses,
)
from finance_catalog_store import publish, read_snapshot

SPOT = {
    "symbols": [
        {
            "symbol": "ETHUSDT",
            "status": "TRADING",
            "baseAsset": "ETH",
            "quoteAsset": "USDT",
            "isSpotTradingAllowed": True,
            "filters": [
                {"filterType": "MIN_NOTIONAL", "minNotional": "5", "applyToMarket": True},
                {"filterType": "NOTIONAL", "minNotional": "3", "applyMinToMarket": False},
            ],
        },
        {"symbol": "KORUBUSDT", "status": "TRADING", "baseAsset": "KORUB", "quoteAsset": "USDT"},
    ],
}
USDM = {
    "symbols": [
        {
            "symbol": "ETHUSDT",
            "status": "TRADING",
            "baseAsset": "ETH",
            "contractType": "PERPETUAL",
            "underlyingType": "COIN",
            "deliveryDate": 4133404800000,
        },
        {
            "symbol": "SNDKUSDT",
            "status": "TRADING",
            "baseAsset": "SNDK",
            "contractType": "TRADIFI_PERPETUAL",
            "underlyingType": "EQUITY",
            "underlyingSubType": ["TradFi"],
        },
        {
            "symbol": "BTCUSDT_270326",
            "status": "TRADING",
            "contractType": "NEXT_QUARTER",
            "underlyingType": "COIN",
            "deliveryDate": 1806048000000,
        },
    ]
}
EQUITY = {
    "symbols": [
        {"symbol": "SNDK", "tradability": "BUY_SELL", "fractionable": True, "minNotional": "1.00"},
    ]
}
TOKENS = [
    {
        "assetCode": "KORUB",
        "underlyingEquitySymbol": "KORU",
        "multiplier": "0.125",
        "multiplierValid": True,
    }
]
PAYLOADS = {"spot": SPOT, "usd_m": USDM, "us_equity": EQUITY, "tokenized_assets": TOKENS}


def fixture(source):
    if source not in PAYLOADS:
        raise FetchError("NO_ROUTE")
    return normalize_source(source, PAYLOADS[source], datetime.now(UTC)), Admission(
        route="VERIFIED"
    )


class CatalogTest(unittest.TestCase):
    def test_cross_market_collision_and_exact_exchange_filters(self):
        snap = Snapshot(
            partitions={
                s: Partition(data=normalize_source(s, p, datetime.now(UTC)))
                for s, p in PAYLOADS.items()
            }
        )
        assets = page(snap, symbol="ethusdt").instruments
        self.assertEqual(
            [(r.market, r.form) for r in assets], [("spot", "spot"), ("usd_m", "perpetual")]
        )
        self.assertEqual(assets[0].minimum_notionals[0].amount, Decimal("5"))
        self.assertFalse(assets[0].minimum_notionals[1].applies_to_market)
        self.assertIsNone(assets[0].underlying_type)
        self.assertIsNone(assets[1].expiry_ms)
        [stock] = page(snap, market="us_equity", tradable=True).instruments
        self.assertEqual(stock.tradability, "BUY_SELL")
        [future] = page(
            snap, market="usd_m", form="perpetual", underlying_type="EQUITY"
        ).instruments
        self.assertEqual(future.symbol, "SNDKUSDT")
        [token] = page(snap, market="spot", tokenized_only=True).instruments
        self.assertEqual(token.tokenized.multiplier, Decimal("0.125"))
        self.assertEqual(token.underlying, "KORU")

    def test_stale_mapping_never_becomes_a_fresh_classification(self):
        now = datetime.now(UTC)
        snap = Snapshot(
            partitions={
                "spot": Partition(data=normalize_source("spot", SPOT, now)),
                "tokenized_assets": Partition(
                    data=normalize_source(
                        "tokenized_assets", TOKENS, now - timedelta(seconds=TTL_SECONDS + 1)
                    )
                ),
            }
        )
        self.assertEqual(page(snap, tokenized_only=True).total, 0)
        self.assertEqual(page(snap, tokenized_only=True, include_stale=True).total, 1)

    def test_refresh_retains_last_good_and_retries_only_due_source(self):
        now = datetime.now(UTC)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "catalog.json"
            first = tick(path, fetch=fixture, clock=lambda: now)
            first_page = page(first, limit=1)
            self.assertEqual(
                page(first, offset=first_page.next_offset, revision=first_page.revision).state, "OK"
            )
            cached = tick(
                path,
                fetch=lambda source: self.fail(f"unexpected refresh {source}"),
                clock=lambda: now,
            )
            self.assertEqual(page(cached).revision, first_page.revision)

            def fail_one(source):
                if source == "spot":
                    raise FetchError("TIMEOUT", Admission(route="VERIFIED"), http_status=200)
                return fixture(source)

            next_tick = now + timedelta(seconds=REFRESH_SECONDS)
            second = tick(path, fetch=fail_one, clock=lambda: next_tick)
            spot = source_status("spot", second.partitions["spot"], next_tick)
            self.assertEqual(
                (spot.state, spot.refresh_phase, spot.last_problem), ("FRESH", "BACKOFF", "TIMEOUT")
            )
            self.assertEqual(second.partitions["spot"].data, first.partitions["spot"].data)
            self.assertEqual(catalog_health(source_statuses(second, next_tick)), "DEGRADED")
            self.assertEqual(page(second, revision=first_page.revision).state, "REVISION_CHANGED")

            def recover(source):
                self.assertEqual(source, "spot")
                return fixture(source)

            third = tick(path, fetch=recover, clock=lambda: spot.next_due_at)
            self.assertEqual(third.partitions["spot"].failures, 0)
            self.assertEqual(page(third, market="spot").total, 2)
            self.assertEqual(read_snapshot(path), (third, "AVAILABLE"))

    def test_missing_authority_recheck_preserves_absence_until_verified(self):
        now = datetime.now(UTC)
        empty = Partition()
        blocked = finish(begin(empty, now), now, Admission(route="MISSING"), problem="NO_ROUTE")
        self.assertEqual(
            source_status("options", blocked, now).refresh_phase, "WAITING_FOR_BINDING"
        )
        self.assertEqual(source_status("options", begin(blocked, now), now).state, "NO_ROUTE")

    def test_killed_attempt_clears_lease_and_replays_without_losing_good_data(self):
        now = datetime.now(UTC)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "catalog.json"
            good = tick(path, fetch=fixture, clock=lambda: now)
            resume = now + timedelta(seconds=REFRESH_SECONDS)
            good.partitions["spot"] = begin(good.partitions["spot"], resume)
            publish(path, good)
            crashed = read_snapshot(path)[0]
            self.assertEqual(
                source_status("spot", crashed.partitions["spot"], resume).refresh_phase, "IN_FLIGHT"
            )
            after_lease = resume + timedelta(seconds=LEASE_SECONDS)
            self.assertEqual(
                source_status("spot", crashed.partitions["spot"], after_lease).refresh_phase,
                "INTERRUPTED",
            )
            final = tick(path, fetch=fixture, clock=lambda: after_lease)
            self.assertEqual(final.partitions["spot"].interrupted, 1)
            self.assertEqual(final.partitions["spot"].failures, 0)
            self.assertEqual(page(final, market="spot").total, 2)

    def test_shared_rate_limit_is_persistent_and_honors_provider_time(self):
        now = datetime.now(UTC)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "catalog.json"

            def throttle(source):
                if source == "spot":
                    raise FetchError("RATE_LIMIT", http_status=429, retry_after_seconds=1200)
                return fixture(source)

            paused = tick(path, fetch=throttle, clock=lambda: now)
            self.assertEqual(paused.provider_gate_until, now + timedelta(seconds=1200))
            cached = tick(
                path,
                fetch=lambda _: self.fail("shared cooldown bypassed"),
                clock=lambda: now + timedelta(seconds=600),
            )
            self.assertEqual(cached, paused)
            self.assertEqual(retry_after_seconds("270", now), 270)
            self.assertEqual(retry_after_seconds("malformed", now), 0)

    def test_catalog_reader_cannot_create_or_rebuild_state(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "catalog.json"
            with patch.dict("os.environ", {"ORDIVON_FINANCE_CATALOG": str(path)}):
                result = finance_list_instruments()
                self.assertEqual(result.storage, "UNINITIALIZED")
                self.assertFalse(list(path.parent.iterdir()))
                path.write_text("damaged")
                self.assertEqual(finance_list_instruments().storage, "CORRUPT")
                self.assertEqual(path.read_text(), "damaged")
                snap = tick(path, fetch=fixture)
                self.assertEqual(page(snap, market="spot").total, 2)

    def test_optional_families_preserve_contract_identity_and_term_fields(self):
        now = datetime.now(UTC)
        option = normalize_source(
            "options",
            {
                "optionSymbols": [
                    {
                        "symbol": "BTC-281231-80000-C",
                        "status": "TRADING",
                        "side": "CALL",
                        "expiryDate": 1861833600000,
                        "strikePrice": "80000",
                        "underlying": "BTCUSDT",
                        "underlyingType": "CRYPTO",
                        "unit": 1,
                    }
                ]
            },
            now,
        )
        coin = normalize_source(
            "coin_m",
            {
                "symbols": [
                    {
                        "symbol": "BTCUSD_PERP",
                        "contractStatus": "TRADING",
                        "contractType": "PERPETUAL",
                        "marginAsset": "BTC",
                        "contractSize": "100",
                    }
                ]
            },
            now,
        )
        [opt] = option.instruments
        [perp] = coin.instruments
        self.assertEqual(
            (opt.form, opt.strike, opt.option_side, opt.expiry_ms),
            ("option", Decimal("80000"), "CALL", 1861833600000),
        )
        self.assertEqual(
            (perp.form, perp.margin, perp.contract_size), ("perpetual", "BTC", Decimal("100"))
        )


if __name__ == "__main__":
    unittest.main()
