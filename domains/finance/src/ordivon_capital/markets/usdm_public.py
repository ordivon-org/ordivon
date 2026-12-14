"""Public observation scope is independent of broker admission."""

import re
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from pathlib import Path

from ordivon_capital.markets.equity_perp_product import number, require

# Legacy research cohort. Never used to determine product eligibility.
SYMBOLS = frozenset({"QQQUSDT", "SPYUSDT", "UVXYUSDT"})
BINDING = Path("/etc/ordivon-capital-paper/public-binding.json")
DISK_RESERVE = 16 << 30
SYMBOL_PATTERN = r"^[A-Z0-9\u3400-\u9fff]{1,32}USDT$"


def valid_symbol(symbol: str) -> bool:
    return isinstance(symbol, str) and re.fullmatch(SYMBOL_PATTERN, symbol) is not None


@dataclass(frozen=True)
class Product:
    symbol: str
    kind: str
    tick: Decimal
    min_price: Decimal
    max_price: Decimal
    step: Decimal
    min_qty: Decimal
    max_qty: Decimal
    min_notional: Decimal


def parse_product(row: dict) -> Product:
    try:
        s = row["symbol"]
        require(row["status"] == "TRADING", "NOT_TRADING")
        require(row["contractType"] in ("PERPETUAL", "TRADIFI_PERPETUAL"), "NOT_PERPETUAL")
        require(row["marginAsset"] == row["quoteAsset"] == "USDT", "NOT_USDT_LINEAR")
        require(valid_symbol(s) and row.get("baseAsset", s[:-4]) + "USDT" == s, "INVALID_SYMBOL")
        require(
            isinstance(row["timeInForce"], (list, tuple))
            and isinstance(row["orderTypes"], (list, tuple))
            and "IOC" in row["timeInForce"]
            and "LIMIT" in row["orderTypes"],
            "LIMIT_IOC_UNAVAILABLE",
        )
        filters = {f["filterType"]: f for f in row["filters"]}
        require(len(filters) == len(row["filters"]), "DUPLICATE_FILTER")
        if "POSITION_RISK_CONTROL" in filters:
            require(
                filters["POSITION_RISK_CONTROL"]["positionControlSide"] == "NONE",
                "POSITION_RESTRICTED",
            )
        price, lot = filters["PRICE_FILTER"], filters["LOT_SIZE"]
        product = Product(
            s,
            row["underlyingType"],
            number(price["tickSize"]),
            number(price["minPrice"]),
            number(price["maxPrice"]),
            number(lot["stepSize"]),
            number(lot["minQty"]),
            number(lot["maxQty"]),
            number(filters["MIN_NOTIONAL"]["notional"]),
        )
        require(
            isinstance(product.kind, str)
            and product.kind
            and 0 < product.min_price <= product.max_price
            and 0 < product.min_qty <= product.max_qty
            and product.step > 0
            and product.tick > 0
            and product.min_notional >= 0
            and not product.min_price % product.tick
            and not product.min_qty % product.step,
            "INVALID_PRODUCT_GRID",
        )
        return product
    except (KeyError, TypeError, DecimalException) as exc:
        raise ValueError("BAD_PRODUCT") from exc
