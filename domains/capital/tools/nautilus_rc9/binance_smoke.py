"""Bounded Binance canary driven through NautilusTrader rc9 (tool-side runtime).

Lives outside the Capital core source tree: the domain may not import the trading
engine. This tool builds one post-only intent, lets the engine own the lifecycle,
and stops. The wrapper runs an independent SDK verification afterwards.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from ordivon_capital.trading.nautilus_binance_plan import (
    QualificationError,
    _instrument_min_notional,
    client_plan,
    load_canary_policy,
    order_terms,
    standing_from_events,
)


def _strategy_class(
    *,
    instrument_id: str,
    price_distance_fraction: Any,
    max_notional: Any,
    fallback_min_notional: Any,
    events: list[str],
) -> type:
    """Build the probe strategy; imported lazily so the repo env needs no engine.

    Values arrive by closure because the Cython Strategy base rejects extra
    constructor keyword arguments.
    """
    from nautilus_trader.model import InstrumentId, OrderSide, Price, Quantity, TimeInForce
    from nautilus_trader.trading import Strategy

    target = InstrumentId.from_str(instrument_id)
    submitted = {"value": False}

    class LiveOrderProbe(Strategy):  # type: ignore[misc, valid-type]
        def on_start(self):
            instrument = self.cache.instrument(target)
            events.append(f"instrument_loaded={instrument is not None}")
            if instrument is not None:
                self.subscribe_mark_prices(target)

        def on_mark_price(self, event):
            if submitted["value"]:
                return
            instrument = self.cache.instrument(target)
            if instrument is None:
                return
            mark = getattr(event, "value", None)
            if mark is None:
                return
            minimum, source = _instrument_min_notional(instrument, fallback_min_notional)
            terms = order_terms(
                mark_price=mark,
                max_notional=max_notional,
                price_distance_fraction=price_distance_fraction,
                tick_size=instrument.price_increment,
                step_size=instrument.size_increment,
                min_notional=minimum,
            )
            submitted["value"] = True
            events.append(
                f"terms mark={mark} price={terms['price']} qty={terms['quantity']} "
                f"notional={terms['notional']} minSource={source}"
            )
            try:
                order = self.order_factory.limit(
                    instrument_id=target,
                    order_side=OrderSide.BUY,
                    quantity=Quantity.from_str(terms["quantity"]),
                    price=Price.from_str(terms["price"]),
                    time_in_force=TimeInForce.GTC,
                    post_only=True,
                )
                events.append(f"client_order_id={order.client_order_id}")
                self.submit_order(order)
            except Exception as exc:  # noqa: BLE001 - surface the engine refusal
                events.append(f"submit_error={type(exc).__name__}:{exc}")

        def on_order_event(self, event):
            name = type(event).__name__
            events.append(f"event={name}")
            if name == "OrderAccepted":
                events.append(f"venue_order_id={event.venue_order_id}")
                self.cancel_order(event.client_order_id)
                events.append("cancel_requested")
            if name in {"OrderCanceled", "OrderRejected", "OrderFilled"}:
                events.append("terminal")

    return LiveOrderProbe


def run(
    *,
    symbol: str,
    max_notional: Any,
    price_distance_fraction: Any,
    fallback_min_notional: Any,
    credential_dir: Path,
    proxy_url: str,
    timeout_seconds: int = 30,
) -> dict[str, Any]:
    from nautilus_trader.adapters.binance import (
        BinanceDataClientConfig,
        BinanceDataClientFactory,
        BinanceEnvironment,
        BinanceExecutionClientConfig,
        BinanceExecutionClientFactory,
        BinanceInstrumentProviderConfig,
        BinanceProductType,
    )
    from nautilus_trader.common import Environment, LoggerConfig, LogLevel
    from nautilus_trader.live import LiveNode
    from nautilus_trader.model import AccountId, OmsType, StrategyId, TraderId
    from nautilus_trader.trading import StrategyConfig

    api_key = (credential_dir / "api_key").read_text().strip()
    private_key = (credential_dir / "private.pem").read_text()
    if not api_key or "PRIVATE KEY" not in private_key:
        raise QualificationError("bound observer material is incomplete")

    plan = client_plan(symbol=symbol, proxy_url=proxy_url)
    instrument_id = plan["instrumentId"]
    provider = plan["data"]["instrumentProvider"]
    data_cfg = BinanceDataClientConfig(
        product_type=BinanceProductType.USD_M,
        environment=BinanceEnvironment.LIVE,
        proxy_url=proxy_url,
        instrument_provider=BinanceInstrumentProviderConfig(**provider),
    )
    exec_cfg = BinanceExecutionClientConfig(
        account_id=AccountId(plan["exec"]["accountId"]),
        product_type=BinanceProductType.USD_M,
        environment=BinanceEnvironment.LIVE,
        api_key=api_key,
        api_secret=private_key,
        proxy_url=proxy_url,
        use_ws_trading=False,
        max_retries=0,
        oms_type=OmsType.HEDGING,
        use_position_ids=True,
        instrument_provider=BinanceInstrumentProviderConfig(**provider),
    )

    events: list[str] = []
    probe = _strategy_class(
        instrument_id=instrument_id,
        price_distance_fraction=price_distance_fraction,
        max_notional=max_notional,
        fallback_min_notional=fallback_min_notional,
        events=events,
    )(
        config=StrategyConfig(strategy_id=StrategyId("PROBE-001"), oms_type=OmsType.HEDGING)
    )
    node = (
        LiveNode.builder("ORDIVON-CAPITAL-SMOKE", TraderId("ORDIVON-001"), Environment.LIVE)
        .with_logging(LoggerConfig(stdout_level=LogLevel.WARNING))
        .add_data_client("BINANCE", BinanceDataClientFactory(), data_cfg)
        .add_exec_client("BINANCE", BinanceExecutionClientFactory(), exec_cfg)
        .build()
    )
    node.add_strategy(probe)
    handle = node.handle()

    async def supervise() -> None:
        task = asyncio.create_task(node.run_async())
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while asyncio.get_running_loop().time() < deadline:
            if "terminal" in events:
                break
            await asyncio.sleep(0.5)
        handle.stop()
        try:
            await asyncio.wait_for(task, timeout=20)
        except Exception as exc:  # noqa: BLE001 - shutdown is best effort
            events.append(f"shutdown={type(exc).__name__}")

    asyncio.run(supervise())

    receipt: dict[str, Any] = {
        "kind": "ordivon.capital.trading.binance-nautilus-smoke",
        "engine": "nautilus_trader==2.0.0rc9",
        "venue": "BINANCE",
        "symbol": symbol,
        "instrumentId": instrument_id,
        "standing": standing_from_events(events),
        "events": events,
        "credentialFundSafetyAttested": False,
        "externalFinancialWriteAttempted": True,
        "orderSubmissionAttempted": "client_order_id=" in "|".join(events),
    }

    for entry in events:
        if entry.startswith("venue_order_id="):
            receipt["venueOrderId"] = entry.split("=", 1)[1]
        if entry.startswith("client_order_id="):
            receipt["clientOrderId"] = entry.split("=", 1)[1]
        if entry.startswith("terms "):
            receipt["terms"] = entry
    return receipt


def _policy_root() -> Path:
    return Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="One NautilusTrader Binance order, then cancel")
    parser.add_argument("--symbol", default="DOGEUSDT")
    parser.add_argument("--max-notional", default=None)
    parser.add_argument("--credential-dir", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--proxy-url", default="http://127.0.0.1:19287")
    parser.add_argument("--confirm-live", action="store_true")
    parser.add_argument("--accept-mixed-credential-risk", action="store_true",
                        help="this engine path cannot attest the key grants; accept the risk")
    args = parser.parse_args(argv)

    policy_path = _policy_root() / "config/live_test_account_policy.json"
    canary = load_canary_policy(policy_path)
    if not args.confirm_live:
        raise SystemExit("refusing to write without --confirm-live")
    if not args.accept_mixed_credential_risk:
        raise SystemExit(
            "the engine path cannot attest key grants; pass --accept-mixed-credential-risk"
        )

    if args.symbol not in set(canary.get("allowedSymbols") or []):
        raise SystemExit(f"symbol not authorized for the smoke test: {args.symbol}")
    recorded = (
        (json.loads(policy_path.read_text()).get("knownPublicConstraints") or {})
        .get("BINANCE", {})
        .get(args.symbol, {})
        .get("minNotional")
    )
    if recorded is None:
        raise SystemExit(f"no recorded venue minimum for {args.symbol}")
    bound = args.credential_dir or Path(
        os.environ.get("CREDENTIALS_DIRECTORY", "/run/ordivon/inputs/binance-observer")
    )
    receipt = run(
        symbol=args.symbol,
        max_notional=args.max_notional or canary.get("maxNotionalQuote") or "6",
        price_distance_fraction=canary.get("priceDistanceFraction") or "0.02",
        fallback_min_notional=recorded,
        credential_dir=bound,
        proxy_url=args.proxy_url,
        timeout_seconds=int(canary.get("settleSeconds") or 1) + 30,
    )
    rendered = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered)
    print(rendered, end="")
    return 0 if receipt["standing"] in {
        "SUBMITTED_AND_CANCELED", "REJECTED_BY_VENUE", "FILLED_DURING_SMOKE", "NOT_SUBMITTED"
    } else 3


if __name__ == "__main__":
    raise SystemExit(main())
