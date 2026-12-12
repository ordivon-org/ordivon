"""Finance MCP catalog read model. Queries have no network or refresh effects."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Annotated, Literal

from finance_catalog_model import Form, Instrument, Market
from finance_catalog_state import Snapshot, SourceStatus, source_statuses
from finance_catalog_store import StorageState, catalog_path, read_snapshot
from pydantic import BaseModel, Field


class CatalogPage(BaseModel):
    revision: str
    state: Literal["OK", "REVISION_CHANGED"]
    storage: StorageState
    sources: list[SourceStatus]
    total: int
    next_offset: int | None = None
    instruments: list[Instrument] = Field(default_factory=list)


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
    storage: StorageState = "AVAILABLE",
) -> CatalogPage:
    sources = source_statuses(snapshot, datetime.now(UTC))
    versioned = [
        snapshot.model_dump(mode="json"),
        {status.source: status.state for status in sources},
    ]
    current = hashlib.sha256(json.dumps(versioned, sort_keys=True).encode()).hexdigest()
    if revision is not None and revision != current:
        return CatalogPage(
            revision=current, state="REVISION_CHANGED", storage=storage, sources=sources, total=0
        )
    mapping = snapshot.partitions.get("tokenized_assets")
    states = {status.source: status.state for status in sources}
    token_index = (
        {t.asset: t for t in mapping.data.tokens}
        if mapping is not None
        and mapping.data is not None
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
        if part.data is None:
            continue
        for row in part.data.instruments:
            token = token_index.get(row.base) if row.market == "spot" else None
            if token:
                row = row.model_copy(
                    update={
                        "tokenized": token,
                        "underlying": token.underlying,
                        "underlying_type": "EQUITY",
                        "token_mapping_observed_at": mapping.data.observed_at,
                    }
                )
            if matches(row):
                records.append(row)
    records.sort(key=lambda row: (row.market, row.symbol))
    end = offset + limit
    return CatalogPage(
        revision=current,
        state="OK",
        storage=storage,
        sources=sources,
        total=len(records),
        next_offset=end if end < len(records) else None,
        instruments=records[offset:end],
    )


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
    snapshot, storage = read_snapshot(catalog_path())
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
        storage=storage,
    )
