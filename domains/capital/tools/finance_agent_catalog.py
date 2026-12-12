"""Binance instrument directory, built from scoped, read-only exchange snapshots."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import runpy
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
TTL_SECONDS = 900
RETRY_SECONDS = 60

Source = Literal["spot", "usd_m", "us_equity", "tokenized_assets", "coin_m", "options"]
Market = Literal["spot", "usd_m", "us_equity", "coin_m", "options"]
Form = Literal["spot", "perpetual", "delivery", "equity", "option", "unknown"]
Problem = Literal[
    "NO_ROUTE", "AUTHORITY_UNAVAILABLE", "CREDENTIAL_UNAVAILABLE", "FETCH_FAILED", "INVALID_PAYLOAD"
]


@dataclass(frozen=True)
class Route:
    authority: str
    host: str
    path: str
    rows_key: str | None = "symbols"
    api_key: bool = False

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
    "coin_m": Route("binanceCoinmRest", "dapi.binance.com", "/dapi/v1/exchangeInfo"),
    "options": Route(
        "binanceOptionsRest", "eapi.binance.com", "/eapi/v1/exchangeInfo", "optionSymbols"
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
    observed_at: datetime
    base: str | None = None
    quote: str | None = None
    margin: str | None = None
    underlying: str | None = None
    underlying_type: str | None = None
    underlying_subtypes: list[str] = Field(default_factory=list)
    venue_contract_type: str | None = None
    tokenized: TokenizedAsset | None = None
    token_mapping_observed_at: datetime | None = None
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


class Partition(BaseModel):
    attempted_at: datetime
    observed_at: datetime | None = None
    problem: Problem | None = None
    instruments: list[Instrument] = Field(default_factory=list)
    tokens: list[TokenizedAsset] = Field(default_factory=list)


class Snapshot(BaseModel):
    version: Literal[1] = 1
    partitions: dict[Source, Partition] = Field(default_factory=dict)


class SourceStatus(BaseModel):
    source: Source
    endpoint: str
    state: Literal["FRESH", "STALE", "UNAVAILABLE", "NO_ROUTE"]
    observed_at: datetime | None = None
    attempted_at: datetime | None = None
    entries: int = 0
    problem: Problem | None = None


class CatalogPage(BaseModel):
    revision: str
    state: Literal["OK", "REVISION_CHANGED"]
    sources: list[SourceStatus]
    total: int
    next_offset: int | None = None
    instruments: list[Instrument] = Field(default_factory=list)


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


def normalize_source(source: Source, payload, observed: datetime) -> Partition:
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
        return Partition(attempted_at=observed, observed_at=observed, tokens=tokens)
    instruments = [_normalize(source, row, observed) for row in rows]
    if len({row.symbol for row in instruments}) != len(instruments):
        raise ValueError("duplicate native symbol")
    return Partition(attempted_at=observed, observed_at=observed, instruments=instruments)


class FetchError(RuntimeError):
    def __init__(self, problem: Problem):
        super().__init__(problem)
        self.problem = problem


def fetch_source(source: Source):
    route = ROUTES[source]
    try:
        binding = runpy.run_path(str(ROOT / "scripts/check-network-v2-public-data"))
        cfg = json.loads(binding["CFG"].read_text())
        spec = cfg["authorities"].get(route.authority)
        if spec is None:
            raise FetchError("NO_ROUTE")
        if (
            spec["host"] != route.host
            or spec["port"] != 443
            or not spec["proxy"].startswith("http://127.0.0.1:")
        ):
            raise ValueError("unexpected catalog authority")
        binding["verify_authority"](
            route.authority, spec, cfg, binding["NETWORK"] / "consumers/finance/config"
        )
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        if isinstance(exc, FetchError):
            raise
        raise FetchError("AUTHORITY_UNAVAILABLE") from exc

    header = ""
    if route.api_key:
        try:
            policy = json.loads((ROOT / "config/live_test_account_policy.json").read_text())
            bound = Path(policy["venues"]["BINANCE"]["observerCredential"])
            key = (bound / "api_key").read_text().strip()
            if not key or not key.isascii() or any(c.isspace() for c in key):
                raise ValueError("invalid bound observer")
            header = f"X-MBX-APIKEY: {key}\n"
        except (OSError, ValueError, KeyError) as exc:
            raise FetchError("CREDENTIAL_UNAVAILABLE") from exc
    try:
        proc = subprocess.run(
            [
                "/usr/bin/curl",
                "-q",
                "-fsS",
                "--compressed",
                "--proto",
                "=https",
                "--noproxy",
                "",
                "--proxy",
                spec["proxy"],
                "--connect-timeout",
                "4",
                "--max-time",
                "12",
                "--max-filesize",
                "16000000",
                "--header",
                "@-",
                route.url,
            ],
            input=header,
            capture_output=True,
            text=True,
            check=True,
            timeout=14,
            env={},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FetchError("FETCH_FAILED") from exc
    return json.loads(proc.stdout, parse_float=Decimal)


def catalog_path() -> Path:
    return Path(
        os.getenv("ORDIVON_FINANCE_CATALOG", "/var/lib/ordivon-finance-agent/binance-catalog.json")
    )


def _read(path: Path) -> Snapshot:
    try:
        return Snapshot.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return Snapshot()


def _publish(path: Path, snapshot: Snapshot) -> None:
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".binance-catalog-", delete=False
    ) as f:
        temp = Path(f.name)
        try:
            f.write(snapshot.model_dump_json().encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _due(previous: Partition | None, now: datetime) -> bool:
    if previous is None:
        return True
    elapsed = (now - previous.attempted_at).total_seconds()
    limit = RETRY_SECONDS if previous.problem and previous.problem != "NO_ROUTE" else TTL_SECONDS
    return not 0 <= elapsed < limit


def refresh(path: Path, *, force: bool = False, fetch=fetch_source) -> Snapshot:
    snapshot = _read(path)
    if not force and not any(_due(snapshot.partitions.get(s), datetime.now(UTC)) for s in ROUTES):
        return snapshot
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        snapshot = _read(path)
        now = datetime.now(UTC)
        due = [s for s in ROUTES if force or _due(snapshot.partitions.get(s), now)]
        if not due:
            return snapshot

        def load(source: Source) -> Partition:
            try:
                payload = fetch(source)
                return normalize_source(source, payload, datetime.now(UTC))
            except FetchError as exc:
                problem = exc.problem
            except ValueError, KeyError, TypeError, AttributeError, ArithmeticError:
                problem = "INVALID_PAYLOAD"
            previous = snapshot.partitions.get(source, Partition(attempted_at=now))
            return previous.model_copy(
                update={"attempted_at": datetime.now(UTC), "problem": problem}
            )

        with ThreadPoolExecutor(max_workers=len(due)) as executor:
            snapshot.partitions.update(zip(due, executor.map(load, due), strict=True))
        _publish(path, snapshot)
        return snapshot


def _source_status(source: Source, snapshot: Snapshot, now: datetime) -> SourceStatus:
    part = snapshot.partitions.get(source)
    if part is None:
        return SourceStatus(source=source, endpoint=ROUTES[source].url, state="UNAVAILABLE")
    if part.problem == "NO_ROUTE":
        state = "NO_ROUTE"
    elif part.observed_at is None:
        state = "UNAVAILABLE"
    elif part.problem or not 0 <= (now - part.observed_at).total_seconds() < TTL_SECONDS:
        state = "STALE"
    else:
        state = "FRESH"
    return SourceStatus(
        source=source,
        endpoint=ROUTES[source].url,
        state=state,
        observed_at=part.observed_at,
        attempted_at=part.attempted_at,
        problem=part.problem,
        entries=len(part.instruments) + len(part.tokens),
    )


def page(
    snapshot: Snapshot,
    *,
    market: Market | None = None,
    form: Form | None = None,
    underlying_type: str | None = None,
    symbol: str | None = None,
    tokenized_only: bool = False,
    tradable: bool | None = None,
    base: str | None = None,
    include_stale: bool = False,
    offset: int = 0,
    limit: int = 20,
    revision: str | None = None,
) -> CatalogPage:
    now = datetime.now(UTC)
    sources = [_source_status(s, snapshot, now) for s in get_args(Source)]
    versioned = [
        snapshot.model_dump(mode="json"),
        {status.source: status.state for status in sources},
    ]
    current = hashlib.sha256(json.dumps(versioned, sort_keys=True).encode()).hexdigest()
    if revision is not None and revision != current:
        return CatalogPage(revision=current, state="REVISION_CHANGED", sources=sources, total=0)
    mapping = snapshot.partitions.get("tokenized_assets")
    states = {status.source: status.state for status in sources}
    token_index = (
        {t.asset: t for t in mapping.tokens}
        if mapping is not None
        and (
            states["tokenized_assets"] == "FRESH"
            or include_stale
            and states["tokenized_assets"] == "STALE"
        )
        else {}
    )

    def matches(row: Instrument) -> bool:
        if market and row.market != market or form and row.form != form:
            return False
        if symbol and row.symbol.casefold() != symbol.casefold():
            return False
        if underlying_type and (row.underlying_type or "").casefold() != underlying_type.casefold():
            return False
        if base and (row.base or "").casefold() != base.casefold():
            return False
        if tokenized_only and row.tokenized is None:
            return False
        if tradable is not None:
            if row.form == "equity":
                active = {"BUY_SELL": True, "BUY": True, "SELL": True, "NONE": False}.get(
                    row.tradability
                )
            elif row.spot_allowed is False:
                active = False
            else:
                active = row.venue_status == "TRADING" if row.venue_status else None
            if active is not tradable:
                return False
        return True

    records = []
    for source, part in snapshot.partitions.items():
        state = states[source]
        if state != "FRESH" and not (include_stale and state == "STALE"):
            continue
        for row in part.instruments:
            token = token_index.get(row.base) if row.market == "spot" else None
            if token:
                row = row.model_copy(
                    update={
                        "tokenized": token,
                        "underlying": token.underlying,
                        "underlying_type": "EQUITY",
                        "token_mapping_observed_at": mapping.observed_at,
                    }
                )
            if matches(row):
                records.append(row)
    records.sort(key=lambda row: (row.market, row.symbol))
    end = offset + limit
    return CatalogPage(
        revision=current,
        state="OK",
        sources=sources,
        total=len(records),
        next_offset=end if end < len(records) else None,
        instruments=records[offset:end],
    )


class CatalogRefresh(BaseModel):
    revision: str
    sources: list[SourceStatus]


def finance_refresh_catalog() -> CatalogRefresh:
    """Refresh Binance market metadata via read-only GETs and report each source's state."""
    result = page(refresh(catalog_path(), force=True), limit=0)
    return CatalogRefresh(revision=result.revision, sources=result.sources)


def finance_list_instruments(
    market: Market | None = None,
    form: Form | None = None,
    underlying_type: Annotated[str | None, Field(max_length=80)] = None,
    symbol: Annotated[str | None, Field(max_length=100)] = None,
    base: Annotated[str | None, Field(max_length=100)] = None,
    tokenized_only: bool = False,
    tradable: bool | None = None,
    include_stale: bool = False,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    revision: Annotated[str | None, Field(pattern="^[a-f0-9]{64}$")] = None,
) -> CatalogPage:
    """Search fresh Binance listings. Tradable refers to venue metadata. Set include_stale for last known data.
    Pass next_offset and revision together when paging. No account or order access.
    """
    path = catalog_path()
    snapshot = _read(path) if revision is not None else refresh(path)
    return page(
        snapshot,
        market=market,
        form=form,
        underlying_type=underlying_type,
        symbol=symbol,
        base=base,
        tokenized_only=tokenized_only,
        tradable=tradable,
        include_stale=include_stale,
        offset=offset,
        limit=limit,
        revision=revision,
    )


if __name__ == "__main__":
    print(finance_refresh_catalog().model_dump_json(indent=2))
