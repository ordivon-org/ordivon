"""Run a bounded Binance private stream observation and reconcile local PG receipts."""

import argparse
import json
import logging
import os
import time

from ordivon_capital.applications.usdm_session import Session, session_status


def monitor(dsn, duration, attempts=3):
    from ordivon_capital.applications.binance_usdm_gateway import BinanceGateway

    # Transport exceptions can contain private URLs. Only emit typed states.
    logging.getLogger("websockets").setLevel(logging.CRITICAL)
    for attempt in range(attempts):
        phase = "BINDING"
        try:
            venue = BinanceGateway()
            with Session(dsn, "binance-primary", venue, limit="100") as book:
                phase = "PRIVATE_STREAM"
                with venue.stream():
                    phase = "SNAPSHOT"
                    view = book.recover()
                    until = time.monotonic() + duration
                    received = 0
                    while time.monotonic() < until:
                        phase = "PRIVATE_STREAM"
                        event = venue.receive(min(15, max(0, until - time.monotonic())))
                        # Coalesce queued events before fetching an account-wide snapshot.
                        for n in range(128):
                            if event is None:
                                break
                            received += 1
                            book.observe(event)
                            if n < 127:
                                event = venue.receive(0)
                        phase = "RECOVERY"
                        view = book.recover(idle_refresh=True)
                    return {
                        "connected": True,
                        "phase": view["phase"],
                        "reasons": view["reasons"],
                        "clock": venue.clock.evidence,
                        "cursorMs": view["cursor_ms"],
                        "events": received,
                        "reconnects": attempt,
                        "financialWrites": False,
                    }
        except Exception as err:
            result = {
                "connected": False,
                "failedAt": phase,
                "error": type(err).__name__,
                "reason": {
                    "stream or clock unavailable": "STREAM_OR_CLOCK_UNAVAILABLE",
                    "session clock expired": "CLOCK_REFRESH_FAILED",
                    "clock gate failed": "CLOCK_GATE_FAILED",
                    "rotate stream": "SCHEDULED_ROTATION",
                    "expired stream": "STREAM_EXPIRED",
                    "conditional orders require review": "OPEN_CONDITIONAL_ORDERS",
                    "hedge mode required": "HEDGE_MODE_REQUIRED",
                    "session already owned": "SESSION_ALREADY_OWNED",
                    "venue clock regression": "VENUE_CLOCK_REGRESSION",
                }.get(str(err), "EVIDENCE_UNAVAILABLE"),
                "financialWrites": False,
            }
            if attempt + 1 < attempts:
                logging.warning("%s", json.dumps(result))
                time.sleep(2**attempt)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=15)
    parser.add_argument(
        "--status",
        action="store_true",
        help="Read local PG only. Exit 0: phase observed (not trading readiness), "
        "2: DSN missing, 3: read unavailable.",
    )
    args = parser.parse_args()
    if args.status:
        dsn = os.getenv("ORDIVON_CAPITAL_USDM_PG_DSN", "")
        if not dsn.strip():
            print(json.dumps({"phase": "UNCONFIGURED"}))
            raise SystemExit(2)
        try:
            print(json.dumps(session_status(dsn)))
        except Exception:
            print(json.dumps({"phase": "UNAVAILABLE"}))
            raise SystemExit(3) from None
        raise SystemExit(0)
    if args.seconds < 1:
        parser.error("positive duration required")
    result = monitor(os.environ["ORDIVON_CAPITAL_USDM_PG_DSN"], args.seconds)
    print(json.dumps(result))
    raise SystemExit(0 if result.get("phase") in ("READY", "OPEN") else 3)
