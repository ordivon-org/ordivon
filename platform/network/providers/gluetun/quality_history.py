#!/usr/bin/env python3
"""On-demand VPN country quality evidence from native Gluetun + Prometheus.

This is NOT a watch loop or an endpoint registry.  Observations are
historical; one WireGuard session cannot prove an unconnected standby.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import statistics
import stat
import subprocess
import sys
import time
from urllib.parse import urlencode
from urllib.request import urlopen

import native_profile as native

from historical_observation import (
    JOBS, PairedSeries, parse_matrix, paired_matrix,
    path_compliance, summarize_samples, window_coverage,
)

PROMETHEUS_PORT_ENV = "ORDIVON_NETWORK_PROMETHEUS_PORT"
PROMETHEUS_PORT_FILE = Path("/etc/network-v2/gluetun-native-observer.env")


def read_prometheus_port_file(path: Path | None = None, *, owner_uid: int = 0) -> str | None:
    """One optional native systemd EnvironmentFile, strictly one nonsecret key."""
    path = PROMETHEUS_PORT_FILE if path is None else path
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != owner_uid or st.st_mode & 0o022:
            raise ValueError("Unsafe native Prometheus observer environment file")
        raw = stream.read(128)
    for port in ("29090", "39090"):
        line = (PROMETHEUS_PORT_ENV + "=" + port).encode("ascii")
        if raw in (line, line + b"\n"):
            return port
    raise ValueError("Invalid native Prometheus observer environment file")


def prometheus_endpoint() -> str:
    """Select one native loopback source, never an arbitrary URL."""
    configured = read_prometheus_port_file()
    explicit = os.environ.get(PROMETHEUS_PORT_ENV)
    if configured is not None and explicit is not None and configured != explicit:
        raise ValueError("Loaded native Prometheus observer environment differs from file")
    port = configured if configured is not None else explicit if explicit is not None else "29090"
    if port not in {"29090", "39090"}:
        raise ValueError("Unsupported native Prometheus source port")
    return f"http://127.0.0.1:{port}"

# Three native Prometheus Blackbox jobs scrape every 30 seconds.
# Keep this one-shot admission bound to genuinely fresh, contiguous raw data.
# These thresholds fail closed on missed or stale scrapes; they are not a
# monitoring-retention or user-facing recovery-time SLA.
FAILURE_SCRAPE_SECONDS = 30
RAW_SAMPLE_TIMEOUT = 11
FAILURE_LAST_SAMPLE_AGE_SECONDS = 75
FAILURE_MAX_SAMPLE_GAP_SECONDS = 45
FAILURE_MAX_WINDOW_AGE_SECONDS = 165
FAILURE_CROSS_LANE_SKEW_SECONDS = 45
CONNECT = re.compile(
    r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z).*"
    r"\[wireguard\] Connecting to ((?:\d{1,3}\.){3}\d{1,3}):\d+"
)
MIN_SESSION = timedelta(minutes=18)
WARMUP = timedelta(minutes=3)
WITNESS_MIN = 12
# Historical coverage is a separate evidence policy from live failure admission.
# Its initial tolerance is 1.5 times the declared 30s source cadence.
HISTORICAL_MAX_SAMPLE_GAP_SECONDS = 45
SUCCESS_FLOOR = 0.97
HISTORICAL_TTL = timedelta(hours=24)
SOURCE_TRIAL_HINTS = Path(__file__).resolve().parent / "config/recovery-hints.json"
SOURCE_HINT_MAX_AGE = timedelta(days=7)
# Milliseconds for the median of the three business probe p90s, including
# DNS/CONNECT/TLS/HTTP. This is an admission budget, not an RTT estimate.
RECOVERY_P90_BUDGET_MS = 1500

def source_trial_hints(now: datetime, allowed: set[str],
                       path: Path = SOURCE_TRIAL_HINTS) -> list[dict[str, object]]:
    """A finite, *stale-able* source preference, not current node liveness.

    Existing Gluetun journald is bounded and a 3178-restart shared-underlay
    incident can discard past successful-country journal segments. When that
    happens two actually observed historic candidates must not disappear from
    the only fallback plan. Only a real fresh 3-lane consumer outage, healthy
    independent underlay and official authenticated post-trial receipt can
    authorize any effect. This file NEVER grants those conditions.
    """
    raw = native._strict_json_mapping(path.read_text(encoding="utf-8"),
                                      "VPN recovery trial hints")
    required = {"kind", "observedAtUtc", "expiresAtUtc", "candidates"}
    if set(raw) not in (required, required | {"coldTrialCountries"}) or (
        raw["kind"] != "ordivon.network.historical-consumer-trial-hints"
    ):
        raise ValueError("Unexpected VPN recovery trial hint schema")
    # Unlike time-bounded quality evidence, this optional order is merely a
    # policy preference for last-resort COLD TRIALS of Gluetun's own catalog.
    # It never claims the old measured quality survives hint expiration.
    cold = raw.get("coldTrialCountries", [])
    if (not isinstance(cold, list) or len(cold) > 3 or
        len(cold) != len(set(str(v) for v in cold)) or
        any(not isinstance(country, str) or country not in allowed
            or country == "Hong Kong" for country in cold)):
        raise ValueError("Invalid or forbidden cold-trial country preference")
    observed = datetime.fromisoformat(str(raw["observedAtUtc"]).replace("Z", "+00:00"))
    expires = datetime.fromisoformat(str(raw["expiresAtUtc"]).replace("Z", "+00:00"))
    if observed.tzinfo is None or expires.tzinfo is None or (
        expires <= observed or expires - observed > SOURCE_HINT_MAX_AGE
    ):
        raise ValueError("Invalid historic trial hint time boundary")
    if not isinstance(raw["candidates"], list) or (len(raw["candidates"]) > 2 or not (raw["candidates"] or cold)):
        raise ValueError("Expected up to two historical hints or a nonempty cold pool")
    seen: set[str] = set()
    results: list[dict[str, object]] = []
    for row in raw["candidates"]:
        if not isinstance(row, dict) or set(row) != {
            "country", "worstConsumerSuccessRatio", "medianOfConsumerP90Ms"
        }:
            raise ValueError("Invalid historic candidate evidence")
        country = row["country"]
        if (not isinstance(country, str) or country not in allowed or
            country == "Hong Kong" or country in seen):
            raise ValueError("Unknown, forbidden or duplicate source trial candidate")
        seen.add(country)
        ratio = row["worstConsumerSuccessRatio"]
        ms = row["medianOfConsumerP90Ms"]
        if (isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or
            not 0.97 <= ratio <= 1 or isinstance(ms, bool) or
            not isinstance(ms, int) or not 1 <= ms <= 60_000):
            raise ValueError("No bounded consumer quality evidence for source trial hint")
        results.append({
            "catalogCountry": country,
            "standing": "SOURCE_TIME_BOUNDED_CONSUMER_TRIAL_HINT",
            "lastObservedHoursAgo": round(max(0,(now-observed).total_seconds())/3600,2),
            "medianOfConsumerP90Ms": ms,
            "worstConsumerSuccessRatio": ratio,
            "qualifiedNowStandby": False,
            "evidenceBasis": "prior verified real Gluetun journal + three-lane Prometheus",
            "expiresAtUtc": expires.isoformat(),
        })
    if not observed <= now < expires:
        return []  # Expired or future evidence must never authorize trials.
    return results




def catalog_trial_countries(catalog_raw: str) -> set[str]:
    """Stored native WireGuard availability, not evidence of liveness."""
    catalog = json.loads(catalog_raw)
    provider = catalog.get("surfshark") if isinstance(catalog, dict) else None
    servers = provider.get("servers") if isinstance(provider, dict) else None
    if not isinstance(servers, list):
        raise ValueError("Official Gluetun catalog format unknown")
    return {
        row["country"]
        for row in servers
        if isinstance(row, dict) and isinstance(row.get("country"), str)
        and row.get("vpn") == "wireguard"
        and isinstance(row.get("ips"), list) and row["ips"]
    }


def catalog_cold_trials(
    catalog_raw: str, allowed: set[str], path: Path = SOURCE_TRIAL_HINTS,
) -> list[dict[str, object]]:
    """Last-resort policy preferences present in Gluetun's OWN server catalog.

    These are *not* quality measurements, live endpoints or hot standbys.
    Used only inside observe() after independently proven physical Internet
    and a fresh three-lane VPN-only consumer failure. Existing official
    authenticated Gluetun PUT and post-switch HTTPS receipts remain mandatory.
    """
    # Use the exact existing source validator, even after quality TTL expires.
    # The 7-day successful-session quality hints still expire normally.
    source_trial_hints(datetime.now(timezone.utc), allowed, path)
    source = native._strict_json_mapping(path.read_text(encoding="utf-8"),
                                         "VPN recovery trial hints")
    preference = source.get("coldTrialCountries", [])
    if not preference:
        return []
    available = catalog_trial_countries(catalog_raw)
    return [{
        "catalogCountry": country,
        "standing": "SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED",
        "coldTrialRank": i,
        "qualifiedNowStandby": False,
        "evidenceBasis": "source policy + stored native Gluetun catalog only",
    } for i, country in enumerate(preference) if country in available]




@dataclass(frozen=True)
class Segment:
    start: datetime
    end: datetime
    country: str | None
    endpoint: str
    hostname: str | None = None
    @property
    def minutes(self) -> float:
        return (self.end - self.start).total_seconds() / 60


def endpoint_identities(raw: str) -> tuple[dict[str, str | None], dict[str, str | None]]:
    """Return catalog country and hostname independently; neither proves reachability."""
    countries: dict[str, set[str]] = {}
    hostnames: dict[str, set[str]] = {}
    for item in json.loads(raw)["surfshark"]["servers"]:
        if not isinstance(item, dict) or item.get("vpn") != "wireguard":
            continue
        for ip in item.get("ips", []):
            countries.setdefault(ip, set()).add(item.get("country", ""))
            hostnames.setdefault(ip, set()).add(item.get("hostname", ""))
    return (
        {ip: next(iter(values)) if len(values) == 1 else None for ip, values in countries.items()},
        {ip: next(iter(values)) if len(values) == 1 else None for ip, values in hostnames.items()},
    )


def segments(
    lines: str, names: dict[str, str | None], now: datetime,
    hostnames: dict[str, str | None] | None = None,
) -> list[Segment]:
    events: list[tuple[datetime, str]] = []
    for line in lines.splitlines():
        m = CONNECT.search(line)
        if m:
            ts = datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
            if ts <= now:
                events.append((ts, m.group(2)))
    events.sort()
    result: list[Segment] = []
    for index, (start, ip) in enumerate(events):
        end = events[index + 1][0] if index + 1 < len(events) else now
        if end - start >= MIN_SESSION:
            result.append(Segment(start, end, names.get(ip), ip,
                                  (hostnames or {}).get(ip)))
    return result


def qualify(
    segment: Segment, observations: dict[str, PairedSeries],
    now: datetime, allowed: set[str],
) -> dict[str, object]:
    base: dict[str, object] = {
        "catalogCountry": segment.country,
        "catalogHostname": segment.hostname,
        "segmentStartUtc": segment.start.isoformat(),
        "segmentEndUtc": segment.end.isoformat(),
        "sessionMinutes": round(segment.minutes, 1),
        "lastObservedHoursAgo": round((now - segment.end).total_seconds()/3600, 2),
        "basis": "endpoint dwell plus correlated Prometheus consumer observations",
    }
    if segment.country is None:
        return base | {"standing": "UNKNOWN_CATALOG_IDENTITY"}
    if segment.country not in allowed:
        return base | {"standing": "REJECTED_NOT_ALLOWED"}
    checks: list[dict[str, object]] = []
    start = segment.start + WARMUP
    end = segment.end - timedelta(minutes=1)
    for job in JOBS:
        series = observations.get(job)
        samples = series.samples if series is not None else ()
        if len(samples) < WITNESS_MIN:
            return base | {"standing": "UNKNOWN_INSUFFICIENT_CONSUMER_EVIDENCE",
                           "samples": {job: {"paired": len(samples)}}}
        coverage = window_coverage(samples, start, end, minimum=WITNESS_MIN,
                                   max_gap=HISTORICAL_MAX_SAMPLE_GAP_SECONDS)
        if not coverage.complete:
            return base | {"standing": "UNKNOWN_INSUFFICIENT_TEMPORAL_COVERAGE",
                           "coverage": {job: coverage.report()}}
        checks.append({"job": job, **summarize_samples(samples),
                       "coverage": coverage.report()})
    if any(float(c["successRatio"]) < SUCCESS_FLOOR for c in checks):
        status = "OBSERVED_CONSUMER_DEGRADED"
    elif now - segment.end > HISTORICAL_TTL:
        status = "STALE_HISTORICAL_SUCCESS"
    else:
        status = "RECENT_HISTORICAL_CONSUMER_SUCCESS"
    # Rank only within the evidence-compatible set. A historical sample
    # cannot be promoted to QUALIFIED_NOW_STANDBY without a live tunnel.
    # Preserve legacy aggregate latency ranking; stratified latency is diagnostic.
    p90s = [int(c["p90Ms"]) for c in checks]
    success_floor = min(float(c["successRatio"]) for c in checks)
    return base | {
        "standing": status,
        "consumers": checks,
        "worstConsumerSuccessRatio": round(success_floor, 5),
        "medianOfConsumerP90Ms": round(statistics.median(p90s)),
        "qualifiedNowStandby": False,
    }


def decision(
    *, active_healthy: bool | None, underlay_reachable: bool | None,
    evidence: list[dict[str, object]], now: datetime,
    last_switch: datetime | None = None, cooldown: timedelta = timedelta(minutes=10),
    current_country: str | None = None, performance_ok: bool | None = None,
) -> dict[str, object]:
    """A bounded one-shot recommendation, never a switch authorization."""
    if active_healthy is True:
        return {
            "decision": "HOLD_DEGRADED" if performance_ok is False else "HOLD_WORKING_ACTIVE",
            "trialCountry": None,
            "performanceCompliant": performance_ok,
        }
    if active_healthy is None:
        return {"decision": "HOLD_ACTIVE_HEALTH_UNKNOWN", "trialCountry": None}
    if underlay_reachable is not True:
        return {"decision": "HOLD_SHARED_UNDERLAY_OR_UNKNOWN", "trialCountry": None}
    if last_switch is not None and now - last_switch < cooldown:
        return {"decision": "HOLD_COOLDOWN", "trialCountry": None}
    candidates = [row for row in evidence
                  if row.get("standing") in (
                      "RECENT_HISTORICAL_CONSUMER_SUCCESS",
                      "SOURCE_TIME_BOUNDED_CONSUMER_TRIAL_HINT",
                      "SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED")
                  and row.get("catalogCountry") is not None
                  and row.get("catalogCountry") != current_country]
    if not candidates:
        return {"decision": "HOLD_NO_RECENT_EVIDENCE", "trialCountry": None}
    priority = {
        "RECENT_HISTORICAL_CONSUMER_SUCCESS": 0,
        "SOURCE_TIME_BOUNDED_CONSUMER_TRIAL_HINT": 1,
        "SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED": 2,
    }
    candidates.sort(key=lambda row: (
        priority[row["standing"]],
        int(row.get("coldTrialRank", 1000000)) if (
            row["standing"] == "SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED"
        ) else int(row.get("medianOfConsumerP90Ms", 1000000)),
        -float(row.get("worstConsumerSuccessRatio", 0)),
        float(row.get("lastObservedHoursAgo", 1000000)),
    ))
    # Only unique countries: multiple segments for one failed country must not
    # consume all recovery attempts and starve a distinct successful country.
    distinct = []
    for row in candidates:
        if row["catalogCountry"] not in {x["country"] for x in distinct}:
            distinct.append({"country": row["catalogCountry"],
                             "historicalHostname": row.get("catalogHostname"),
                             "evidenceStanding": row["standing"]})
        if len(distinct) == 2:
            break
    return {
        "decision": "TRIAL_ONLY_REQUIRES_NATIVE_AUTH_AND_POST_SWITCH_CONSUMER_PROOF",
        "trialCountry": distinct[0]["country"],
        "trialCountries": [row["country"] for row in distinct],
        "historicalCatalogHostname": distinct[0]["historicalHostname"],
        "trialEvidenceStandings": [row["evidenceStanding"] for row in distinct],
        "certifiedHotStandbyCount": 0,
    }


def _http_range_vector(metric: str, end: datetime, window: str, timeout: int) -> list[dict]:
    """Read exact job range vectors; scoped native remote-read uses equality matchers.

    One shared deadline prevents three lane reads from multiplying the
    caller's evidence budget. Missing/malformed lanes fail closed downstream.
    The successful result retains original timestamps and complete labels.
    """
    endpoint = prometheus_endpoint()
    deadline = time.monotonic() + timeout
    rows: list[dict] = []
    for job in JOBS:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Raw Prometheus evidence deadline expired")
        expr = metric+'{job="'+ job +'"}['+window+']'
        url = endpoint + "/api/v1/query?" + urlencode({
            "query": expr, "time": end.timestamp(),
        })
        with urlopen(url, timeout=remaining) as response:
            data = json.load(response)
        envelope = data.get("data") if isinstance(data, dict) else None
        if (not isinstance(envelope, dict) or data.get("status") != "success"
                or data.get("warnings") or envelope.get("resultType") != "matrix"
                or not isinstance(envelope.get("result"), list)):
            raise ValueError("Raw Prometheus range-vector observation invalid")
        for row in envelope["result"]:
            if (not isinstance(row, dict) or not isinstance(row.get("metric"), dict)
                    or row["metric"].get("job") != job):
                raise ValueError("Raw Prometheus range-vector source differs from exact job")
            rows.append(row)
    return rows

def http_query(metric: str, start: datetime, end: datetime) -> list[dict]:
    """Read the original historical scrape series, not lookback-replayed steps."""
    if metric not in ("probe_success", "probe_duration_seconds"):
        raise ValueError("Unsupported historical metric")
    seconds = (end - start).total_seconds()
    if not 0 <= seconds <= 168 * 3600:
        raise ValueError("Historical range outside bounded observation window")
    # Native range selectors are left-open/right-closed. Include the start
    # boundary, then filter exactly to the caller's window in parse_matrix.
    return _http_range_vector(metric, end, f"{math.ceil(seconds)+1}s", 14)


def http_raw_samples(metric: str, now: datetime) -> list[dict]:
    """Return actual Prometheus scrape timestamps, NEVER query_range steps."""
    if metric != "probe_success":
        raise ValueError("Native failure admission accepts only probe_success")
    return _http_range_vector(metric, now, "7m", RAW_SAMPLE_TIMEOUT)


def recent_failure_witness(now: datetime) -> bool | None:
    """Require three actually sampled consecutive failures in all three lanes.

    Missing or stale time-series evidence is UNKNOWN, not FALSE.
    """
    start = now - timedelta(minutes=7)
    rows = http_raw_samples("probe_success", now)
    by_job: dict[str, list[tuple[float, int]]] = {}
    for row in rows:
        job = row.get("metric", {}).get("job", "")
        if job not in JOBS:
            continue
        # More than one distinct instance for a single lane means our
        # source identity is ambiguous; do not arbitrarily pick a series.
        if job in by_job:
            return None
        samples: list[tuple[float, int]] = []
        for ts, raw in row.get("values", []):
            try:
                stamp = float(ts)
                val = float(raw)
            except (TypeError, ValueError):
                continue
            if val in (0.0, 1.0) and start.timestamp() <= stamp <= now.timestamp():
                samples.append((stamp, int(val)))
        by_job[job] = sorted(samples)
    if any(len(by_job.get(job, [])) < 3 for job in JOBS):
        return None
    windows = [by_job[job][-3:] for job in JOBS]
    for values in windows:
        times = [row[0] for row in values]
        # Monitor silence must never become a fresh VPN failure; require
        # three distinct scrape evaluations and a recent last measurement.
        if (len(set(times)) != 3 or
            now.timestamp() - times[-1] > FAILURE_LAST_SAMPLE_AGE_SECONDS or
            now.timestamp() - times[0] > FAILURE_MAX_WINDOW_AGE_SECONDS or
            any(right - left > FAILURE_MAX_SAMPLE_GAP_SECONDS
                for left, right in zip(times, times[1:]))):
            return None
    # The 30s consumer jobs must give three consecutive, recent original
    # measurements; a retained failed value from a dead exporter/Prometheus
    # is not evidence of a failure NOW. Cross-lane epochs also must overlap.
    if (max(x[-1][0] for x in windows) - min(x[-1][0] for x in windows)
        > FAILURE_CROSS_LANE_SKEW_SECONDS):
        return None
    return all(all(v == 0 for _, v in values) for values in windows)


def recovery_lane_sample(after: datetime, now: datetime) -> str:
    """Classify one fresh post-effect sample per original outage lane.

    This is the same synthetic business scope, not evidence of real Agent
    sessions or causation. The native trial owns its endpoint check.
    """
    try:
        series = parse_matrix(http_raw_samples("probe_success", now), "probe_success", after, now)
    except (OSError, ValueError):
        return "UNKNOWN"
    latest = {}
    for job in JOBS:
        if job not in series:
            continue
        samples = series[job].samples
        stamps = [stamp for stamp in samples if stamp > after.timestamp()]
        if stamps:
            stamp = max(stamps)
            if now.timestamp() - stamp <= FAILURE_LAST_SAMPLE_AGE_SECONDS:
                latest[job] = (stamp, samples[stamp])
    # At least one fresh negative sample is a counterexample to "all recovered";
    # simultaneous failure of the remaining lanes is not inferred.
    if any(value == 0 for _, value in latest.values()):
        return "FAIL"
    if len(latest) != len(JOBS):
        return "UNKNOWN"
    stamps = [stamp for stamp, _ in latest.values()]
    return "PASS" if max(stamps) - min(stamps) <= FAILURE_CROSS_LANE_SKEW_SECONDS else "UNKNOWN"


def current_catalog_country(catalog: str) -> str | None:
    """Current kernel WG identity, independent of public HTTPS availability."""
    import observe_active
    pid = subprocess.run(
        ["/usr/bin/podman", "inspect", "network-v2-gluetun-owned-r1",
         "--format", "{{.State.Pid}}"],
        check=True, capture_output=True, text=True, timeout=8,
    ).stdout.strip()
    if not pid.isdecimal() or int(pid) <= 1:
        return None
    raw = subprocess.run(
        ["/usr/bin/nsenter", "-t", pid, "-n", "/usr/bin/wg", "show", "all", "endpoints"],
        check=True, capture_output=True, text=True, timeout=8,
    ).stdout
    return observe_active.catalog_country(catalog, observe_active.endpoint_ip(raw))


DIRECT_UNDERLAY_COMMAND_TIMEOUT = 9
DIRECT_UNDERLAY_HTTPS = (
    "https://example.com/",
    "https://www.apple.com/library/test/success.html",
)


DIRECT_UNDERLAY_BUDGET = len(DIRECT_UNDERLAY_HTTPS) * DIRECT_UNDERLAY_COMMAND_TIMEOUT


def direct_underlay_evidence(observations: tuple[bool | None, bool | None]) -> bool | None:
    """Two known-good direct origins imply reachability; mixed => UNKNOWN.

    Neither origin is a separate WAN; do not infer modem/ISP root cause.
    """
    if observations == (True, True):
        return True
    if observations == (False, False):
        return False
    return None


def direct_underlay_witness() -> bool | None:
    """Run two current host-direct HTTPS observations only during an outage."""
    observations: list[bool | None] = []
    for origin in DIRECT_UNDERLAY_HTTPS:
        try:
            result = subprocess.run([
                "/usr/bin/curl", "-q", "--noproxy", "*", "-4",
                "--silent", "--show-error", "--connect-timeout", "3",
                "--max-time", "7", "-o", "/dev/null", "-w", "%{http_code}",
                origin,
            ], capture_output=True, text=True, timeout=DIRECT_UNDERLAY_COMMAND_TIMEOUT)
            observations.append(result.returncode == 0 and result.stdout == "200")
        except (OSError, subprocess.SubprocessError):
            observations.append(None)
    return direct_underlay_evidence((observations[0], observations[1]))


def recovery_evidence(
    history: list[dict[str, object]], hints: list[dict[str, object]],
    cold: list[dict[str, object]], selected: set[str],
) -> list[dict[str, object]]:
    """Apply the active country pool and latest fresh, comparable latency evidence."""
    latest: dict[str, dict[str, object]] = {}
    # observe() appends intervals oldest first; incomplete or stale samples
    # cannot displace a measured fresh session.
    for row in history:
        if row["standing"] == "RECENT_HISTORICAL_CONSUMER_SUCCESS":
            latest[str(row["catalogCountry"])] = row
    slow = {country for country, row in latest.items()
            if int(row["medianOfConsumerP90Ms"]) > RECOVERY_P90_BUDGET_MS}
    return [
        row for row in [*latest.values(), *hints, *cold]
        if row["catalogCountry"] in selected - slow
        and (row["standing"] == "SOURCE_CATALOG_COLD_TRIAL_UNVERIFIED"
             or int(row["medianOfConsumerP90Ms"]) <= RECOVERY_P90_BUDGET_MS)
    ]


def observe(*, hours: int) -> dict[str, object]:
    now = datetime.now(timezone.utc)
    allowed = set(native.parse_allowed_policy(native.ALLOW_POLICY.read_text())["allowedCountries"])
    catalog = subprocess.run(
        ["/usr/bin/podman", "exec", "network-v2-gluetun-owned-r1",
         "cat", "/gluetun/servers.json"],
        check=True, capture_output=True, text=True, timeout=18,
    ).stdout
    available = catalog_trial_countries(catalog)
    relevant = []
    results: list[dict[str, object]] = []
    history_standing = "AVAILABLE"
    try:
        log = subprocess.run(
            ["/usr/bin/journalctl", "-u", "network-v2-gluetun-owned.service",
             "--since", (now-timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S UTC"),
             "--output=cat", "--no-pager"],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout
        countries, hostnames = endpoint_identities(catalog)
        relevant = [s for s in segments(log, countries, now, hostnames)
                    if s.country in allowed and s.minutes >= 18][-8:]
        if relevant:
            # Query the monitoring service just twice, rather than 2*8
            # individual range requests when several historical nodes exist.
            # This keeps the outage-time decision path bounded under latency.
            earliest = min(segment.start + WARMUP for segment in relevant)
            latest = max(segment.end - timedelta(minutes=1) for segment in relevant)
            successes = http_query("probe_success", earliest, latest)
            durations = http_query("probe_duration_seconds", earliest, latest)
            for segment in relevant:
                start = segment.start + WARMUP
                end = segment.end - timedelta(minutes=1)
                observations = paired_matrix(successes, durations, start, end)
                results.append(qualify(segment, observations, now, allowed))
    except (OSError, ValueError, subprocess.SubprocessError):
        # Journal/long-window telemetry ranks proposals only. Keep the official
        # catalog and bounded live admission independent of this optional data.
        relevant, results = [], []
        history_standing = "UNAVAILABLE"
    # Live evidence is distinct from the historical trend. Do not infer
    # active failure from a missing metric or merely an older journal session.
    import observe_active
    failed_sample = recent_failure_witness(datetime.now(timezone.utc))
    if failed_sample is True:
        # When the 3-lane fresh failure is already proved, 3 more sequential
        # external HTTPS timeouts cannot add useful evidence to triage.
        # The switcher independently rechecks consumers at the action edge.
        live = {"standing": "OBSERVED_CORRELATED_CONSUMER_FAILURE"}
        active_ok: bool | None = False
    else:
        try:
            live = observe_active.observe()
        except (OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError):
            live = {"standing": "UNKNOWN_CONSUMER_PROBE_INCOMPLETE"}
        active_ok = True if live.get("standing") == "QUALIFIED_ACTIVE_SAMPLE" else None
    observed = live.get("standing")
    catalog_identity = live.get("currentCatalogCountry")
    if catalog_identity is None:
        try:
            catalog_identity = current_catalog_country(catalog)
        except (OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError):
            catalog_identity = None
    # These two distinct *host-direct* HTTPS origins are the same source-owned
    # physical-path controls consumed by the existing Blackbox jobs. They
    # cannot prove which modem/ISP component failed, but a lone healthy origin
    # must not be promoted to evidence that the shared physical Internet is
    # reliably available for a provider-wide VPN selection mutation.
    underlay_ok = direct_underlay_witness() if active_ok is False else None
    selected = set(native.read_selector_policy()["selectedCountries"])
    # Preference-only evidence is read ONLY at a witnessed outage boundary.
    # It cannot change a healthy VPN, or defeat missing/failed underlay.
    hints = source_trial_hints(now, selected) if (
        active_ok is False and underlay_ok is True) else []
    # Preserve liveness after quality hints expire: trial *only* two explicit
    # source-preferred countries which still occur in Gluetun's own catalog.
    # Catalog existence NEVER becomes live success or an automatic hot spare.
    cold = catalog_cold_trials(catalog, selected) if (
        active_ok is False and underlay_ok is True) else []
    performance_ok = None
    start = now - timedelta(minutes=10)
    if (active_ok is True and relevant and relevant[-1].end == now
            and relevant[-1].country == catalog_identity
            and relevant[-1].start + WARMUP <= start):
        try:
            recent = paired_matrix(
                http_query("probe_success", start, now),
                http_query("probe_duration_seconds", start, now),
                start, now, allow_untimed_failures=True,
            )
            performance_ok = path_compliance(recent, start, now, RECOVERY_P90_BUDGET_MS)
        except (OSError, ValueError):
            pass  # Optional performance telemetry cannot veto availability evidence.
    plan = decision(
        active_healthy=active_ok, underlay_reachable=underlay_ok,
        evidence=recovery_evidence(results, hints, cold, selected & available), now=now,
        current_country=catalog_identity, performance_ok=performance_ok,
    )
    # A lost kernel WG endpoint is an expected symptom of a genuine outage.
    # Safe action still requires authorized native API readback of the prior
    # settings, a fresh three-lane failure, and independent healthy underlay.
    return {
        "kind": "ordivon.network.gluetun-country-history",
        "observationUtc": now.isoformat(),
        "scope": "correlated historical endpoint dwell and VPN consumer probe quality",
        "history": results,
        "historyStanding": history_standing,
        "sourceTrialHints": hints,
        "sourceCatalogColdTrials": cold,
        "active": {
            "standing": observed,
            "catalogCountry": catalog_identity,
            "publicExitCountryCode": live.get("currentPublicExitCountryCode"),
            "threeLaneConsecutiveFailure": failed_sample,
        },
        "recommended": plan,
        "certifiedHotStandbyCount": 0,
        "limits": ["historical correlation is not proof of causal endpoint performance",
                   "same country may have different Surfshark endpoint IPs",
                   "no standby is verified without its own actual WireGuard tunnel",
                   "recommended is advisory only: no automatic switching or credentials"],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hours", type=int, default=48)
    args = parser.parse_args()
    if not (1 <= args.hours <= 168):
        parser.error("hours must be 1..168")
    try:
        result = observe(hours=args.hours)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        print(json.dumps({
            "kind": "ordivon.network.gluetun-country-history",
            "standing": "UNKNOWN",
            "reasonClass": type(exc).__name__,
        }))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
