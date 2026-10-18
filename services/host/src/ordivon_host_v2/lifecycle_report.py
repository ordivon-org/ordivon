from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row

DEFAULT_LIFETIME_DAYS = 1
EXTENSION_UNTIL_PREFIX = "work-lifecycle-extension-until:"
EXTENSION_REASON_PREFIX = "work-lifecycle-extension-reason:"

TRUTH_BOUNDARY = (
    "Host lifecycle policy sets a default one-day continuity window from Work creation. "
    "Expiry without a current explicit unfinished extension establishes only that the Work "
    "should be archived through continuityDisposition=abandon; it does not establish semantic "
    "completion. Runtime execution, Git state, inactivity, unresolved items, and updatedAt do "
    "not renew or prove Work continuity."
)


def _require_aware(value: datetime, field: str) -> None:
    if value.tzinfo is None:
        raise ValueError(f"{field} must be timezone-aware")


def _read_extension(payload: dict[str, Any]) -> tuple[datetime | None, str | None, str | None]:
    constraints = payload.get("constraints", [])
    if not isinstance(constraints, list):
        return None, None, "constraints-not-list"
    until_values = [
        value[len(EXTENSION_UNTIL_PREFIX) :]
        for value in constraints
        if isinstance(value, str) and value.startswith(EXTENSION_UNTIL_PREFIX)
    ]
    reason_values = [
        value[len(EXTENSION_REASON_PREFIX) :]
        for value in constraints
        if isinstance(value, str) and value.startswith(EXTENSION_REASON_PREFIX)
    ]
    if not until_values and not reason_values:
        return None, None, None
    if len(until_values) != 1 or len(reason_values) != 1:
        return None, None, "extension-markers-must-be-singletons"
    reason = reason_values[0].strip()
    if not reason.lower().startswith("unfinished:") or not reason.split(":", 1)[1].strip():
        return None, None, "extension-reason-must-explicitly-say-unfinished"
    try:
        until = datetime.fromisoformat(until_values[0])
    except ValueError:
        return None, None, "extension-until-invalid-rfc3339"
    if until.tzinfo is None:
        return None, None, "extension-until-must-be-timezone-aware"
    return until, reason, None


def classify_open_work(
    row: dict[str, Any],
    *,
    observed_at: datetime,
    lifetime_days: int,
) -> dict[str, Any]:
    _require_aware(observed_at, "observed_at")
    created_at = row["created_at"]
    updated_at = row["updated_at"]
    _require_aware(created_at, "created_at")
    _require_aware(updated_at, "updated_at")
    if lifetime_days < 1:
        raise ValueError("lifetime_days must be >= 1")

    age_seconds = max(0.0, (observed_at - created_at).total_seconds())
    age_days = age_seconds / 86_400.0
    default_expires_at = created_at + timedelta(days=lifetime_days)
    payload = row["payload"]
    unresolved = payload.get("unresolved", [])
    next_actions = payload.get("nextActions", [])
    extension_until, extension_reason, extension_error = _read_extension(payload)

    default_expired = observed_at >= default_expires_at
    extension_active = (
        extension_error is None
        and extension_until is not None
        and extension_until > observed_at
        and extension_until > default_expires_at
    )
    if default_expired and extension_active:
        review_class = "extended-open"
        recommended_disposition = "continue"
    elif default_expired:
        review_class = "expired-archive"
        recommended_disposition = "abandon"
    else:
        review_class = "recent-open"
        recommended_disposition = "continue"

    return {
        "workRef": row["work_ref"],
        "workKind": row["kind"],
        "revision": int(row["current_revision"]),
        "createdAt": created_at.isoformat(),
        "updatedAt": updated_at.isoformat(),
        "ageDays": round(age_days, 3),
        "defaultExpiresAt": default_expires_at.isoformat(),
        "reviewClass": review_class,
        "recommendedDisposition": recommended_disposition,
        "extensionUntil": extension_until.isoformat() if extension_until is not None else None,
        "extensionReason": extension_reason,
        "extensionError": extension_error,
        "unresolvedCount": len(unresolved),
        "nextActionsCount": len(next_actions),
        "snapshotDigest": row["current_snapshot_digest"],
    }


def build_report(
    rows: list[dict[str, Any]],
    *,
    observed_at: datetime,
    lifetime_days: int = DEFAULT_LIFETIME_DAYS,
) -> dict[str, Any]:
    items = [
        classify_open_work(row, observed_at=observed_at, lifetime_days=lifetime_days)
        for row in rows
    ]
    classes: dict[str, int] = {}
    for item in items:
        classes[item["reviewClass"]] = classes.get(item["reviewClass"], 0) + 1
    items.sort(key=lambda item: (-item["ageDays"], item["workRef"]))
    return {
        "schemaVersion": 2,
        "kind": "ordivon.host-work-lifecycle-report",
        "observedAt": observed_at.isoformat(),
        "lifetimeDays": lifetime_days,
        "openCount": len(items),
        "classes": classes,
        "items": items,
        "truthBoundary": TRUTH_BOUNDARY,
    }


def read_report(dsn: str, *, lifetime_days: int = DEFAULT_LIFETIME_DAYS) -> dict[str, Any]:
    with psycopg.connect(dsn, row_factory=dict_row) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        observed_at = conn.execute("SELECT now() AS observed_at").fetchone()["observed_at"]
        rows = conn.execute(
            "SELECT w.work_ref,w.kind,w.current_revision,w.current_snapshot_digest,"
            "w.created_at,w.updated_at,s.payload "
            "FROM works w JOIN work_snapshots s "
            "ON s.work_ref=w.work_ref AND s.revision=w.current_revision "
            "WHERE w.state='open' ORDER BY w.created_at,w.work_ref"
        ).fetchall()
    return build_report(rows, observed_at=observed_at, lifetime_days=lifetime_days)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Report Host open-Work lifecycle policy and archival disposition."
    )
    parser.add_argument(
        "--lifetime-days",
        "--stale-days",
        dest="lifetime_days",
        type=int,
        default=DEFAULT_LIFETIME_DAYS,
        help=(
            "Default Work continuity lifetime in days from createdAt. "
            "The legacy --stale-days spelling is retained as an alias."
        ),
    )
    args = parser.parse_args()
    if args.lifetime_days < 1:
        parser.error("--lifetime-days must be >= 1")
    dsn = os.environ["ORDIVON_HOST_V2_DSN"]
    report = read_report(dsn, lifetime_days=args.lifetime_days)
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
