"""Read-only operational view for the Finance catalog scheduler and sources."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime

from finance_catalog_state import (
    REFRESH_SECONDS,
    RETRY_MIN_SECONDS,
    TTL_SECONDS,
    CatalogHealth,
    SourceStatus,
    catalog_health,
    source_statuses,
)
from finance_catalog_store import StorageState, catalog_path, read_snapshot
from pydantic import AwareDatetime, BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

UNIT = "ordivon-capital-binance-catalog"


class JobStatus(BaseModel):
    unit: str
    load: str | None = None
    active: str | None = None
    substate: str | None = None
    enabled: str | None = None
    result: str | None = None
    next_elapse: str | None = None
    # Local systemctl exit, not the unit Result or part of the catalog MCP contract.
    exit_code: SkipJsonSchema[int | None] = Field(default=None, exclude=True)

    @property
    def is_active(self) -> bool | None:
        if self.exit_code != 0 or self.load != "loaded":
            return None
        return {"active": True, "inactive": False, "failed": False}.get(self.active)


def unit_status(unit: str) -> JobStatus:
    try:
        proc = subprocess.run(
            [
                "systemctl",
                "show",
                unit,
                "--no-pager",
                "--property=Id,LoadState,ActiveState,SubState,UnitFileState,Result,"
                "NextElapseUSecRealtime",
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=3,
        )
    except OSError, subprocess.SubprocessError, UnicodeError:
        return JobStatus(unit=unit)
    if proc.returncode:
        return JobStatus(unit=unit, exit_code=proc.returncode)
    lines = proc.stdout.splitlines()
    props = dict(line.split("=", 1) for line in lines if "=" in line)
    if len(props) != len(lines) or props.get("Id") != unit:
        return JobStatus(unit=unit, exit_code=0)
    return JobStatus(
        unit=unit,
        exit_code=0,
        load=props.get("LoadState"),
        active=props.get("ActiveState"),
        substate=props.get("SubState"),
        enabled=props.get("UnitFileState"),
        result=props.get("Result"),
        next_elapse=props.get("NextElapseUSecRealtime"),
    )


class CatalogOps(BaseModel):
    timer: JobStatus
    worker: JobStatus
    storage: StorageState
    health: CatalogHealth
    refresh_seconds: int
    freshness_seconds: int
    first_retry_seconds: int
    provider_gate_until: AwareDatetime | None
    sources: list[SourceStatus]


def finance_catalog_status() -> CatalogOps:
    """Read systemd's automatic catalog job, storage and per-source state. Has no refresh effect."""
    snapshot, storage = read_snapshot(catalog_path())
    sources = source_statuses(snapshot, datetime.now(UTC))
    return CatalogOps(
        timer=unit_status(f"{UNIT}.timer"),
        worker=unit_status(f"{UNIT}.service"),
        storage=storage,
        health=catalog_health(sources),
        refresh_seconds=REFRESH_SECONDS,
        freshness_seconds=TTL_SECONDS,
        first_retry_seconds=RETRY_MIN_SECONDS,
        provider_gate_until=snapshot.provider_gate_until,
        sources=sources,
    )
