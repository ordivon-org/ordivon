"""Current host and Binance clock evidence. Never adjust signing timestamps."""

import http.client
import json
import re
import runpy
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class Sample:
    source: str
    start: int
    end: int
    remote: int


def now():
    return time.time_ns() // 1_000_000


def qualify(samples, at, host):
    cfg = json.loads((ROOT / "config/clock_quality_gate.json").read_text())
    limit = min(1000, cfg["privateExecutionMaxAbsOffsetMs"])
    ttl = min(60, cfg["maxClockEvidenceAgeSeconds"]) * 1000
    checks = {
        s.source: {
            "rttMs": s.end - s.start,
            "offsetMinMs": s.remote - s.end,
            "offsetMaxMs": s.remote - s.start,
            "ageMs": at - s.end,
        }
        for s in samples
    }
    ok = (
        host is True
        and len(samples) == 2
        and set(checks) == {"spot", "usdm"}
        and all(
            0 <= at - s.end <= ttl
            and 0 <= s.end - s.start <= limit
            and max(abs(s.remote - s.end), abs(s.remote - s.start)) <= limit
            for s in samples
        )
        and max(s.remote - s.end for s in samples) <= min(s.remote - s.start for s in samples) + 100
    )
    return dict(
        standing="FRESH" if ok else "RECHECK_REQUIRED",
        observedAtMs=at,
        hostHealthy=host,
        sources=checks,
        privateExecutionTimingAllowed=ok,
        overallPrivateExecutionAllowed=False,
    )


def routes(*names):
    mod = runpy.run_path(str(ROOT / "scripts/check-network-v2-public-data"))
    cfg = json.loads(mod["CFG"].read_text())
    data = {}
    for name in names:
        spec = cfg["authorities"][name]
        mod["verify_authority"](name, spec, cfg, mod["NETWORK"] / "consumers/finance/config")
        data[name] = spec
    return data


def _host():
    result = subprocess.run(
        ["systemctl", "is-active", "--quiet", "ordivon-wsl-host-clock-sync.service"], timeout=3
    )
    if result.returncode:
        return False
    raw = subprocess.check_output(
        ["/mnt/c/Windows/System32/w32tm.exe", "/query", "/status"],
        timeout=4,
        stderr=subprocess.DEVNULL,
    )
    fields = [line.split(b":", 1)[1].strip() for line in raw.splitlines() if b":" in line]
    return (
        len(fields) >= 8
        and fields[0].startswith(b"0")
        and 1 <= int(re.match(rb"\d+", fields[1])[0]) <= 15
        and bool(fields[7])
        and b"local cmos" not in fields[7].lower()
    )


def _sample(source, spec, path):
    proxy = urlsplit(spec["proxy"])
    connection = http.client.HTTPSConnection(proxy.hostname, proxy.port, timeout=4)
    connection.set_tunnel(spec["host"])

    def one():
        t = now()
        mono = time.monotonic_ns()
        connection.request("GET", path, headers={"Cache-Control": "no-cache"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("clock unavailable")
        raw = response.read(4096)
        end = now()
        if abs((end - t) - (time.monotonic_ns() - mono) // 1000000) > 50:
            raise ValueError("host clock jump")
        return Sample(source, t, end, int(json.loads(raw)["serverTime"]))

    try:
        return min((one() for _ in range(3)), key=lambda s: s.end - s.start)
    finally:
        connection.close()


def measure():
    try:
        specs = routes("binanceUsdmRest", "binanceSpotRest")
        with ThreadPoolExecutor(max_workers=3) as pool:
            host = pool.submit(_host)
            usdm = pool.submit(_sample, "usdm", specs["binanceUsdmRest"], "/fapi/v1/time")
            spot = pool.submit(_sample, "spot", specs["binanceSpotRest"], "/api/v3/time")
            samples = [spot.result(), usdm.result()]
            return qualify(samples, now(), host.result())
    except (
        http.client.HTTPException,
        AttributeError,
        ValueError,
        KeyError,
        IndexError,
        OSError,
        TypeError,
        RuntimeError,
        subprocess.SubprocessError,
    ):
        return qualify([], now(), False)


class SessionClock:
    def __init__(self):
        self.evidence = None

    def refresh(self):
        self.evidence = measure()
        self.mono = time.monotonic_ns()
        return self.valid()

    def valid(self, *, reserve_ms=0):
        if not self.evidence or not self.evidence["privateExecutionTimingAllowed"]:
            return False
        age = now() - self.evidence["observedAtMs"]
        return (
            0 <= age
            and reserve_ms >= 0
            and abs(age - (time.monotonic_ns() - self.mono) // 1000000) <= 100
            and all(
                age + r["ageMs"] + reserve_ms <= 60000 for r in self.evidence["sources"].values()
            )
        )


if __name__ == "__main__":
    print(json.dumps(measure(), sort_keys=True))
