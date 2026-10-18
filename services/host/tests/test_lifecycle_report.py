from datetime import UTC, datetime, timedelta

from ordivon_host_v2.lifecycle_report import (
    EXTENSION_REASON_PREFIX,
    EXTENSION_UNTIL_PREFIX,
    TRUTH_BOUNDARY,
    build_report,
)


def _row(
    ref: str,
    kind: str,
    age_days: float,
    *,
    constraints: list[str] | None = None,
) -> dict:
    now = datetime(2026, 10, 3, 4, 0, tzinfo=UTC)
    created_at = now - timedelta(days=age_days)
    return {
        "work_ref": ref,
        "kind": kind,
        "current_revision": 3,
        "current_snapshot_digest": "sha256:" + "0" * 64,
        "created_at": created_at,
        "updated_at": now,
        "payload": {
            "unresolved": ["x"],
            "nextActions": ["y"],
            "constraints": list(constraints or []),
        },
    }


def test_lifecycle_report_archives_after_one_day_from_creation() -> None:
    observed = datetime(2026, 10, 3, 4, 0, tzinfo=UTC)
    report = build_report(
        [
            _row("work:recent", "research", 0.5),
            _row("work:expired", "research", 2),
            _row("work:legacy-task:a", "legacy-task", 20),
        ],
        observed_at=observed,
        lifetime_days=1,
    )

    by_ref = {item["workRef"]: item for item in report["items"]}
    assert report["lifetimeDays"] == 1
    assert report["classes"] == {"recent-open": 1, "expired-archive": 2}
    assert by_ref["work:recent"]["recommendedDisposition"] == "continue"
    assert by_ref["work:expired"]["recommendedDisposition"] == "abandon"
    assert by_ref["work:legacy-task:a"]["recommendedDisposition"] == "abandon"
    assert by_ref["work:expired"]["defaultExpiresAt"] == (
        observed - timedelta(days=1)
    ).isoformat()
    assert "does not establish semantic completion" in TRUTH_BOUNDARY


def test_lifecycle_report_accepts_only_explicit_bounded_unfinished_extension() -> None:
    observed = datetime(2026, 10, 3, 4, 0, tzinfo=UTC)
    active_until = observed + timedelta(days=2)
    expired_until = observed - timedelta(hours=1)
    report = build_report(
        [
            _row(
                "work:extended",
                "research",
                9,
                constraints=[
                    EXTENSION_UNTIL_PREFIX + active_until.isoformat(),
                    EXTENSION_REASON_PREFIX + "unfinished: reviewer evidence still pending",
                ],
            ),
            _row(
                "work:missing-reason",
                "research",
                9,
                constraints=[EXTENSION_UNTIL_PREFIX + active_until.isoformat()],
            ),
            _row(
                "work:expired-extension",
                "research",
                9,
                constraints=[
                    EXTENSION_UNTIL_PREFIX + expired_until.isoformat(),
                    EXTENSION_REASON_PREFIX + "unfinished: experiment still running",
                ],
            ),
        ],
        observed_at=observed,
        lifetime_days=1,
    )

    by_ref = {item["workRef"]: item for item in report["items"]}
    assert report["classes"] == {
        "extended-open": 1,
        "expired-archive": 2,
    }
    assert by_ref["work:extended"]["recommendedDisposition"] == "continue"
    assert by_ref["work:extended"]["extensionUntil"] == active_until.isoformat()
    assert by_ref["work:missing-reason"]["recommendedDisposition"] == "abandon"
    assert by_ref["work:expired-extension"]["recommendedDisposition"] == "abandon"
