"""Nautilus simulated matching of a single strictly bounded frozen quote."""

from decimal import Decimal

from nautilus_trader.backtest import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common import LoggerConfig, LogLevel
from nautilus_trader.execution import MakerTakerFeeModel
from nautilus_trader.model import (
    AccountType,
    BookAction,
    BookOrder,
    BookType,
    CryptoPerpetual,
    Currency,
    InstrumentId,
    LiquiditySide,
    Money,
    OmsType,
    OrderBookDelta,
    OrderBookDeltas,
    OrderSide,
    Price,
    Quantity,
    QuoteTick,
    Symbol,
    TraderId,
    Venue,
)
from nautilus_trader.trading import Strategy

from ordivon_capital.applications.equity_perp_paper_product import (
    Plan,
    RunConfig,
    minor,
    number,
    require,
)


def match(config: RunConfig, plan: Plan) -> dict:
    expected = plan.expected_fill(config)
    rules, book = plan.rules, plan.book
    venue = Venue("PAPER")
    instrument_id = InstrumentId.from_str(f"{config.symbol}-PERP.PAPER")
    usd = Currency.from_str("USDT")
    p = max(0, -number(rules.price_tick).normalize().as_tuple().exponent)
    q = max(0, -number(rules.size_step).normalize().as_tuple().exponent)
    origin = book.ts * 1_000_000
    side = OrderSide.BUY if plan.side == 1 else OrderSide.SELL
    instrument = CryptoPerpetual(
        instrument_id,
        Symbol(config.symbol),
        Currency.from_str(rules.base),
        usd,
        usd,
        False,
        p,
        q,
        Price.from_str(format(number(rules.price_tick), f".{p}f")),
        Quantity.from_str(format(number(rules.size_step), f".{q}f")),
        0,
        0,
        multiplier=Quantity.from_str("1"),
        margin_init=Decimal("1"),
        margin_maint=Decimal(".01"),
    )
    bid, ask = (Price.from_str(format(number(value), f".{p}f")) for value in (book.bid, book.ask))
    bid_size, ask_size = (
        Quantity.from_str(format(number(value), f".{q}f")) for value in (book.bid_qty, book.ask_qty)
    )
    fills = []

    class SimulatedOrder(Strategy):
        sent = False

        def on_start(self):
            self.subscribe_quotes(instrument_id)

        def on_quote(self, quote):
            if not self.sent and quote.ts_event > origin:
                self.sent = True
                qty = Quantity.from_str(format(number(expected["quantity"]), f".{q}f"))
                self.submit_order(self.order_factory.market(instrument_id, side, qty))

        def on_order_filled(self, event):
            fills.append(event)

    engine = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId("PAPER-001"),
            run_analysis=False,
            logging=LoggerConfig(stdout_level=LogLevel.ERROR),
        )
    )
    fees = config.fee_schedule
    try:
        engine.add_venue(
            venue,
            OmsType.NETTING,
            AccountType.MARGIN,
            [Money.from_str("10000 USDT")],
            base_currency=usd,
            default_leverage=Decimal(1),
            book_type=BookType.L2_MBP,
            fee_model=MakerTakerFeeModel(number(fees.maker), number(fees.taker)),
        )
        engine.add_instrument(instrument)
        engine.add_strategy(SimulatedOrder())
        engine.add_data(
            [
                OrderBookDeltas(
                    instrument_id,
                    [
                        OrderBookDelta(
                            instrument_id,
                            BookAction.ADD,
                            BookOrder(OrderSide.BUY, bid, bid_size, 1),
                            0,
                            1,
                            origin,
                            origin,
                        ),
                        OrderBookDelta(
                            instrument_id,
                            BookAction.ADD,
                            BookOrder(OrderSide.SELL, ask, ask_size, 2),
                            128,
                            2,
                            origin,
                            origin,
                        ),
                    ],
                )
            ]
        )
        engine.add_data(
            [
                QuoteTick(instrument_id, bid, ask, bid_size, ask_size, ts, ts)
                for ts in (origin, origin + 1, origin + 2)
            ]
        )
        engine.run()
        require(len(fills) == 1, "Paper matching did not produce one full native fill")
        fill = fills[0]
        require(
            fill.instrument_id == instrument_id
            and fill.order_side == side
            and fill.liquidity_side == LiquiditySide.TAKER
            and Decimal(str(fill.last_qty)) == number(expected["quantity"])
            and Decimal(str(fill.last_px)) == number(expected["price"])
            and fill.commission.currency == usd
            and minor(fill.commission.as_decimal()) == expected["fee_minor"],
            "native fill differs from frozen Paper economics",
        )
        return expected
    finally:
        engine.dispose()
