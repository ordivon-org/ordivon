"""Scoped unsigned catalog HTTP transport. Only MARKET_DATA key headers are accepted."""

from __future__ import annotations

import json
import os
import runpy
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from pathlib import Path

from finance_catalog_model import ROUTES, Source, normalize_source
from finance_catalog_state import Admission, Problem

ROOT = Path(__file__).resolve().parents[1]


class FetchError(RuntimeError):
    def __init__(
        self,
        problem: Problem,
        admission: Admission | None = None,
        *,
        http_status: int | None = None,
        retry_after_seconds: int = 0,
    ):
        super().__init__(problem)
        self.problem = problem
        self.admission = admission or Admission()
        self.http_status = http_status
        self.retry_after_seconds = retry_after_seconds


def admit(source: Source, credential_dir: Path | None) -> tuple[Admission, str, str]:
    route = ROUTES[source]
    try:
        binding = runpy.run_path(str(ROOT / "scripts/check-network-v2-public-data"))
        cfg = json.loads(binding["CFG"].read_text())
        spec = cfg["authorities"].get(route.authority)
        if spec is None:
            raise FetchError("NO_ROUTE", Admission(route="MISSING"))
        if (
            spec["host"] != route.host
            or spec["port"] != 443
            or not spec["proxy"].startswith("http://127.0.0.1:")
        ):
            raise ValueError("unexpected catalog authority")
        binding["verify_authority"](
            route.authority, spec, cfg, binding["NETWORK"] / "consumers/finance/config"
        )
    except FetchError:
        raise
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        raise FetchError("AUTHORITY_MISMATCH", Admission(route="INVALID")) from exc
    if not route.api_key:
        return Admission(route="VERIFIED", credential="NOT_REQUIRED"), spec["proxy"], ""
    try:
        if credential_dir is None:
            raise ValueError("unbound read credential directory")
        key = (credential_dir / "binance-market-api-key").read_text().strip()
        if not key.isascii() or not key or any(c.isspace() for c in key):
            raise ValueError("invalid bound market-data key")
    except (OSError, ValueError) as exc:
        raise FetchError(
            "CREDENTIAL_UNAVAILABLE", Admission(route="VERIFIED", credential="UNBOUND")
        ) from exc
    return (
        Admission(route="VERIFIED", credential="KEY_HEADER_BOUND"),
        spec["proxy"],
        f"X-MBX-APIKEY: {key}\n",
    )


def retry_after_seconds(value: str, now: datetime) -> int:
    if not value:
        return 0
    try:
        if value.isascii() and value.isdecimal():
            return min(int(value), 30 * 86400)
        date = parsedate_to_datetime(value)
        return min(max(0, int((date - now).total_seconds())), 30 * 86400)
    except TypeError, ValueError, OverflowError:
        return 0


def fetch_source(source: Source):
    directory = os.getenv("CREDENTIALS_DIRECTORY")
    admission, proxy, header = admit(source, Path(directory) if directory else None)
    try:
        proc = subprocess.run(
            [
                "/usr/bin/curl",
                "-q",
                "--silent",
                "--show-error",
                "--fail",
                "--compressed",
                "--proto",
                "=https",
                "--noproxy",
                "",
                "--proxy",
                proxy,
                "--connect-timeout",
                "4",
                "--max-time",
                "12",
                "--max-filesize",
                "16000000",
                "--header",
                "@-",
                "--write-out",
                "\n%{response_code}\t%header{retry-after}",
                ROUTES[source].url,
            ],
            input=header,
            capture_output=True,
            text=True,
            timeout=14,
            env={},
        )
    except subprocess.TimeoutExpired as exc:
        raise FetchError("TIMEOUT", admission) from exc
    except (OSError, ValueError) as exc:
        raise FetchError("NETWORK", admission) from exc

    body, _, meta = proc.stdout.rpartition("\n")
    status, _, retry = meta.partition("\t")
    http = int(status) if status.isascii() and status.isdecimal() else 0
    now = datetime.now(UTC)
    if http in {418, 429}:
        raise FetchError(
            "RATE_LIMIT",
            admission,
            http_status=http,
            retry_after_seconds=retry_after_seconds(retry.strip(), now),
        )
    if http in {401, 403, 451}:
        raise FetchError("HTTP_AUTH_REJECTED", admission, http_status=http)
    if proc.returncode == 28:
        raise FetchError("TIMEOUT", admission, http_status=http or None)
    if http and http != 200:
        raise FetchError(
            "HTTP_ERROR",
            admission,
            http_status=http,
            retry_after_seconds=retry_after_seconds(retry.strip(), now),
        )
    if proc.returncode or http != 200:
        raise FetchError("NETWORK", admission, http_status=http or None)
    try:
        data = normalize_source(source, json.loads(body, parse_float=Decimal), now)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        raise FetchError("INVALID_PAYLOAD", admission, http_status=http) from exc
    return data, admission
