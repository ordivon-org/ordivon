"""Binance catalog contracts and normalization, without network or storage effects."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

Source = Literal["spot", "usd_m", "us_equity", "tokenized_assets", "coin_m", "options"]
Market = Literal["spot", "usd_m", "us_equity", "coin_m", "options"]
Form = Literal["spot", "perpetual", "delivery", "equity", "option", "unknown"]


@dataclass(frozen=True)
class Route:
    authority: str
    host: str
    path: str
    rows_key: str | None = "symbols"
    api_key: bool = False
    required: bool = True

    @property
    def url(self) -> str:
        return f"https://{self.host}{self.path}"


ROUTES: dict[Source, Route] = {
    "spot": Route(
        "binanceSpotRest",
        "data-api.binance.vision",
        "/api/v3/exchangeInfo?showPermissionSets=false",
    ),
    "usd_m": Route("binanceUsdmRest", "fapi.binance.com", "/fapi/v1/exchangeInfo"),
    "us_equity": Route(
        "binanceWalletRest", "api.binance.com", "/sapi/v1/equity/market/exchangeInfo", api_key=True
    ),
    "tokenized_assets": Route(
        "binanceWalletRest",
        "api.binance.com",
        "/sapi/v1/equity/market/tokenized-assets",
        None,
        True,
    ),
    "coin_m": Route(
        "binanceCoinmRest", "dapi.binance.com", "/dapi/v1/exchangeInfo", required=False
    ),
    "options": Route(
        "binanceOptionsRest",
        "eapi.binance.com",
        "/eapi/v1/exchangeInfo",
        "optionSymbols",
        required=False,
    ),
}


class TokenizedAsset(BaseModel):
    asset: str
    underlying: str
    multiplier: Decimal
    multiplier_valid: bool


class MinimumNotional(BaseModel):
    filter: Literal["MIN_NOTIONAL", "NOTIONAL", "NATIVE_EQUITY"]
    amount: Decimal
    applies_to_market: bool | None = None


class Instrument(BaseModel):
    venue: Literal["BINANCE"] = "BINANCE"
    market: Market
    symbol: str
    form: Form
    venue_status: str | None = None
    observed_at: AwareDatetime
    base: str | None = None
    quote: str | None = None
    margin: str | None = None
    underlying: str | None = None
    underlying_type: str | None = None
    underlying_subtypes: list[str] = Field(default_factory=list)
    venue_contract_type: str | None = None
    tokenized: TokenizedAsset | None = None
    token_mapping_observed_at: AwareDatetime | None = None
    tradability: str | None = None
    fractionable: bool | None = None
    spot_allowed: bool | None = None
    margin_allowed: bool | None = None
    expiry_ms: int | None = None
    strike: Decimal | None = None
    option_side: Literal["CALL", "PUT"] | None = None
    contract_size: Decimal | None = None
    price_tick: Decimal | None = None
    quantity_step: Decimal | None = None
    minimum_quantity: Decimal | None = None
    market_quantity_step: Decimal | None = None
    minimum_notionals: list[MinimumNotional] = Field(default_factory=list)


class CatalogData(BaseModel):
    observed_at: AwareDatetime
    instruments: list[Instrument] = Field(default_factory=list)
    tokens: list[TokenizedAsset] = Field(default_factory=list)


def _number(value) -> Decimal | None:
    if value is None:
        return None
    number = Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise ValueError("invalid Binance numeric filter")
    return number


def _required_string(row: dict, name: str) -> str:
    value = row[name]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing {name}")
    return value


def _form(market: Market, contract_type: str | None) -> Form:
    if market == "spot":
        return "spot"
    if market == "us_equity":
        return "equity"
    if market == "options":
        return "option"
    if contract_type in {"PERPETUAL", "TRADIFI_PERPETUAL"}:
        return "perpetual"
    if contract_type in {
        "CURRENT_WEEK",
        "NEXT_WEEK",
        "CURRENT_MONTH",
        "NEXT_MONTH",
        "CURRENT_QUARTER",
        "NEXT_QUARTER",
        "CURRENT_QUARTER_DELIVERING",
        "NEXT_QUARTER_DELIVERING",
    }:
        return "delivery"
    return "unknown"


def _normalize(market: Market, row: dict, observed: datetime) -> Instrument:
    symbol = _required_string(row, "symbol")
    filters = {_required_string(f, "filterType"): f for f in row.get("filters", [])}
    lot = filters.get("LOT_SIZE", {})
    market_lot = filters.get("MARKET_LOT_SIZE", {})
    minimums = []
    for kind, rule in filters.items():
        if kind in {"MIN_NOTIONAL", "NOTIONAL"}:
            amount = _number(rule.get("minNotional", rule.get("notional")))
            if amount is None:
                raise ValueError("missing minimum notional")
            minimums.append(
                MinimumNotional(
                    filter=kind,
                    amount=amount,
                    applies_to_market=rule.get("applyMinToMarket", rule.get("applyToMarket")),
                )
            )
    form = _form(market, row.get("contractType"))
    if market == "us_equity":
        amount = _number(row.get("minNotional"))
        if amount is not None:
            minimums.append(MinimumNotional(filter="NATIVE_EQUITY", amount=amount))
    return Instrument(
        market=market,
        symbol=symbol,
        form=form,
        observed_at=observed,
        venue_status=row.get("status", row.get("contractStatus")),
        base=row.get("baseAsset"),
        quote=row.get("quoteAsset"),
        margin=row.get("marginAsset"),
        underlying=symbol if market == "us_equity" else row.get("underlying"),
        underlying_type="EQUITY" if market == "us_equity" else row.get("underlyingType"),
        underlying_subtypes=row.get("underlyingSubType") or [],
        venue_contract_type=row.get("contractType"),
        tradability=row.get("tradability"),
        fractionable=row.get("fractionable"),
        spot_allowed=row.get("isSpotTradingAllowed"),
        margin_allowed=row.get("isMarginTradingAllowed"),
        expiry_ms=row.get("expiryDate")
        if form == "option"
        else row.get("deliveryDate")
        if form == "delivery"
        else None,
        strike=_number(row.get("strikePrice")),
        option_side=row.get("side") if market == "options" else None,
        contract_size=_number(row.get("contractSize", row.get("unit"))),
        price_tick=_number(filters.get("PRICE_FILTER", {}).get("tickSize")),
        quantity_step=_number(lot.get("stepSize", row.get("stepSize"))),
        minimum_quantity=_number(lot.get("minQty", row.get("minQty"))),
        market_quantity_step=_number(market_lot.get("stepSize")),
        minimum_notionals=minimums,
    )


def normalize_source(source: Source, payload, observed: datetime) -> CatalogData:
    key = ROUTES[source].rows_key
    rows = payload[key] if key else payload
    if not isinstance(rows, list) or not rows:
        raise ValueError("Binance catalog response is not a nonempty list")
    if source == "tokenized_assets":
        tokens = [
            TokenizedAsset(
                asset=_required_string(row, "assetCode"),
                underlying=_required_string(row, "underlyingEquitySymbol"),
                multiplier=_number(row["multiplier"]),
                multiplier_valid=row["multiplierValid"],
            )
            for row in rows
        ]
        if len({row.asset for row in tokens}) != len(tokens):
            raise ValueError("duplicate token asset")
        return CatalogData(observed_at=observed, tokens=tokens)
    instruments = [_normalize(source, row, observed) for row in rows]
    if len({row.symbol for row in instruments}) != len(instruments):
        raise ValueError("duplicate native symbol")
    return CatalogData(observed_at=observed, instruments=instruments)
