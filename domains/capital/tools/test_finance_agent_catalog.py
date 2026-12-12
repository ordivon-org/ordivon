import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from finance_agent_catalog import (
    TTL_SECONDS,
    FetchError,
    Snapshot,
    normalize_source,
    page,
    refresh,
)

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
    return PAYLOADS[source]


class CatalogTest(unittest.TestCase):
    def test_cross_market_collision_and_exact_exchange_filters(self):
        snap = Snapshot(
            partitions={s: normalize_source(s, p, datetime.now(UTC)) for s, p in PAYLOADS.items()}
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
                "spot": normalize_source("spot", SPOT, now),
                "tokenized_assets": normalize_source(
                    "tokenized_assets", TOKENS, now - timedelta(seconds=TTL_SECONDS + 1)
                ),
            }
        )
        self.assertEqual(page(snap, tokenized_only=True).total, 0)
        self.assertEqual(page(snap, tokenized_only=True, include_stale=True).total, 1)

    def test_refresh_recovers_from_source_failure_and_preserves_last_known_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "catalog.json"
            first = refresh(path, fetch=fixture)
            first_page = page(first, limit=1)
            self.assertEqual(
                page(first, offset=first_page.next_offset, revision=first_page.revision).state, "OK"
            )
            cached = refresh(path, fetch=lambda source: self.fail(f"unexpected refresh {source}"))
            self.assertEqual(page(cached).revision, first_page.revision)

            def fail_one(source):
                if source == "spot":
                    return {"symbols": []}
                return fixture(source)

            second = refresh(path, force=True, fetch=fail_one)
            states = {s.source: s for s in page(second).sources}
            self.assertEqual(states["spot"].state, "STALE")
            self.assertEqual(states["spot"].problem, "INVALID_PAYLOAD")
            self.assertEqual(states["usd_m"].state, "FRESH")
            self.assertEqual(states["options"].state, "NO_ROUTE")
            self.assertEqual(page(second, market="spot").total, 0)
            self.assertEqual(page(second, market="spot", include_stale=True).total, 2)
            self.assertEqual(page(second, revision=first_page.revision).state, "REVISION_CHANGED")
            third = refresh(path, force=True, fetch=fixture)
            self.assertEqual(page(third, market="spot").total, 2)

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
