"""Canonical evidence for consecutive half-open UTC hour panels."""

from decimal import DecimalException
from typing import Literal, TypedDict

from ordivon_capital.research.perp_experiment import DAY, HISTORY, UNIVERSE, digest, validate_panel
from ordivon_capital.trading.usdm_protocol import require

SOURCE_FILE = "src/ordivon_capital/research/freeze_evidence.py"
PUBLIC = "BINANCE_UM_1H_AND_FUNDING"
Source = Literal["BINANCE_UM_1H_AND_FUNDING", "UNATTESTED"]


class PublicPanel(dict):
    """Application-local tag set by the public capture adapter and erased in JSON."""


class SeriesEvidence(TypedDict):
    bars: int
    funding: int
    digest: str


class DataEvidence(TypedDict):
    version: Literal[1]
    source: Source
    startMs: int
    endExclusiveMs: int
    capturedMs: int
    snapshotDigest: str
    symbols: dict[str, SeriesEvidence]
    digest: str


def _check_shapes(panel: dict) -> None:
    require(isinstance(panel, dict) and set(panel) == set(UNIVERSE), "UNIVERSE_MISMATCH")
    for rows in panel.values():
        require(isinstance(rows, list), "INVALID_BARS")
        for row in rows:
            require(
                isinstance(row, list)
                and len(row) == 4
                and type(row[0]) is int
                and isinstance(row[1], str)
                and isinstance(row[2], str),
                "MALFORMED_BAR",
            )
            funding = row[3]
            if funding is not None:
                require(
                    isinstance(funding, list)
                    and len(funding) == 3
                    and type(funding[0]) is int
                    and isinstance(funding[1], str)
                    and isinstance(funding[2], str),
                    "INVALID_FUNDING",
                )


def _bind(panel: dict, start: int, days: int, captured: int, source: Source) -> DataEvidence:
    require(
        type(start) is int
        and type(days) is int
        and type(captured) is int
        and start >= 0
        and start % DAY == 0
        and 0 < days <= HISTORY
        and start + days * DAY <= captured,
        "UNFINISHED_SAMPLE",
    )
    require(source in (PUBLIC, "UNATTESTED"), "INVALID_DATA_SOURCE")
    _check_shapes(panel)
    try:
        validate_panel(panel, start, days)
    except DecimalException as exc:
        raise ValueError("INVALID_PANEL_DECIMAL") from exc
    symbols = {
        s: SeriesEvidence(
            bars=len(rows),
            funding=sum(row[3] is not None for row in rows),
            digest=digest([source, s, start, rows]),
        )
        for s, rows in panel.items()
    }
    doc = dict(
        version=1,
        source=source,
        startMs=start,
        endExclusiveMs=start + days * DAY,
        capturedMs=captured,
        snapshotDigest=digest(panel),
        symbols=symbols,
    )
    return DataEvidence(**doc, digest=digest(doc))


def seal(panel: dict, start: int, days: int, captured: int) -> DataEvidence:
    return _bind(
        panel, start, days, captured, PUBLIC if isinstance(panel, PublicPanel) else "UNATTESTED"
    )


def verify(panel: dict, start: int, days: int, evidence: DataEvidence, recorded: int) -> None:
    require(
        isinstance(evidence, dict)
        and type(evidence.get("capturedMs")) is int
        and type(recorded) is int
        and evidence["capturedMs"] <= recorded,
        "INVALID_CAPTURE_TIME",
    )
    expected = _bind(panel, start, days, evidence["capturedMs"], evidence.get("source"))
    require(digest(expected) == digest(evidence), "EVIDENCE_MISMATCH")
