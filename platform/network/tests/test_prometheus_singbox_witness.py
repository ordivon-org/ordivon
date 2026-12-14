"""A sampled Prometheus value is not necessarily a current, owner-scoped witness."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

import pytest

ROOT = Path(__file__).resolve().parents[1]
READY = ROOT / "acceptance/observability/live-prometheus-ready.sh"


def response(*, status: str = "success", job: str = "blackbox-singbox",
             instance: str = "127.0.0.1:28080",
             sample_ms: int | None = None, value: str | None = None) -> dict:
    now_ms = time.time_ns() // 1_000_000
    return {
        "status": status,
        "data": {
            "resultType": "vector",
            "result": [{
                "metric": {"job": job, "instance": instance},
                "value": [now_ms / 1000, value if value is not None else
                          str((now_ms - 500 if sample_ms is None else sample_ms) / 1000)],
            }],
        },
    }


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ("valid", True),
        ("stale", False),
        ("wrong_job", False),
        ("wrong_metric", False),
        ("wrong_target", False),
        ("api_error", False),
        ("zero", False),
        ("malformed", False),
        ("non-json", False),
        ("multi-document", False),
        ("duplicate", False),
        ("absent", False),
        ("future", False),
        ("nonfinite", False),
    ],
)
def test_live_prometheus_readiness_requires_current_matching_sample(
    tmp_path: Path, mutation: str, expected: bool
) -> None:
    payload = response()
    item = payload["data"]["result"][0]
    if mutation == "stale":
        item["value"][1] = str(time.time() - 60)
    elif mutation == "wrong_job":
        item["metric"]["job"] = "unrelated-job"
    elif mutation == "wrong_metric":
        item["metric"]["__name__"] = "up"
    elif mutation == "wrong_target":
        item["metric"]["instance"] = "127.0.0.1:9999"
    elif mutation == "api_error":
        payload["status"] = "error"
    elif mutation == "zero":
        item["value"][1] = "0"
    elif mutation == "malformed":
        item["value"] = ["1"]  # no timestamp or valid sample shape
    elif mutation == "duplicate":
        payload["data"]["result"].append({
            "metric": {**item["metric"], "replica": "other"},
            "value": [item["value"][0], "0"],
        })
    elif mutation == "absent":
        payload["data"]["result"] = []
    elif mutation == "future":
        item["value"][1] = str(time.time() + 60)
    elif mutation == "nonfinite":
        item["value"][1] = "+Inf"
    response_file = tmp_path / "prometheus.json"
    encoded = json.dumps(payload)
    if mutation == "non-json":
        encoded = "not-json"
    elif mutation == "multi-document":
        encoded += "\n" + encoded
    response_file.write_text(encoded, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_curl = bin_dir / "curl"
    fake_curl.write_text('#!/bin/sh\ncat "$PROMETHEUS_TEST_RESPONSE"\n', encoding="utf-8")
    fake_curl.chmod(0o755)
    fake_sleep = bin_dir / "sleep"
    fake_sleep.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_sleep.chmod(0o755)
    result = subprocess.run(
        ["/usr/bin/bash", str(READY)],
        env={**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
             "PROMETHEUS_TEST_RESPONSE": str(response_file)},
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert (result.returncode == 0) is expected, (
        mutation, result.returncode, result.stdout, result.stderr[-300:]
    )


@pytest.mark.parametrize(("kind", "expected"), (("new", True), ("before_recovery", False)))
def test_recovered_singbox_needs_post_recovery_prometheus_witness(
    tmp_path: Path, kind: str, expected: bool
) -> None:
    now_ms = time.time_ns() // 1_000_000
    recovery_ms = now_ms - 5000
    sample_ms = now_ms - (1000 if kind == "new" else 60000)
    result = run_recovery(tmp_path, now_ms, recovery_ms, payload=response(sample_ms=sample_ms))
    assert (result.returncode == 0) is expected, (
        kind, result.returncode, result.stdout, result.stderr[-380:]
    )


def run_recovery(
    tmp_path: Path, now_ms: int, recovery_ms: int, *,
    payload: dict | None = None, api_url: str = "", evaluation: float = 0,
) -> subprocess.CompletedProcess[str]:
    """Run the actual consumer, replacing service/proxy effects with fixtures."""
    tmp_path.mkdir(exist_ok=True)
    response_file = tmp_path / "prom.json"
    response_file.write_text(json.dumps(payload), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    paths = {
        "systemctl": """#!/bin/sh
case "$*" in
  *NRestarts*)
    if [ ! -f "$FAKE_RESTARTS" ]; then
      touch "$FAKE_RESTARTS"
      echo 3
    else
      echo 4
    fi;;
  *MainPID*)
    if [ ! -f "$FAKE_PID" ]; then
      touch "$FAKE_PID"
      echo 4544
    else
      echo 4545
    fi;;
  *"is-active --quiet"*) exit 0;;
  *"is-active"*) echo active;;
  *) exit 65;;
esac
""",
        "kill": "#!/bin/sh\nexit 0\n",
        "sleep": "#!/bin/sh\nexit 0\n",
        "curl": """#!/bin/sh
case "$*" in
  *"/api/v1/query"*)
    if [ -z "$PROMETHEUS_TEST_URL" ]; then
      cat "$PROMETHEUS_TEST_RESPONSE"
    else
      # Replace only the last argument (original API URL), preserving the real query.
      remaining=$#
      while [ "$remaining" -gt 1 ]; do
        first=$1; shift; set -- "$@" "$first"; remaining=$((remaining - 1))
      done
      shift
      exec /usr/bin/curl --noproxy "*" "$@" --data-urlencode "time=$PROMETHEUS_TEST_EVAL" "$PROMETHEUS_TEST_URL"
    fi;;
  *"/probe?"*) printf 'probe_success 1\\n';;
  *"--proxy"*)
    case "$*" in
      *"--connect-timeout 1"*) exit 7;;
    esac
    exit 0;;
  *) exit 65;;
esac
""",
        "date": """#!/bin/sh
if [ "$*" = "+%s%3N" ]; then
  c=0
  if [ -f "$FAKE_DATE_CALLS" ]; then c=$(cat "$FAKE_DATE_CALLS"); fi
  c=$((c+1))
  echo "$c" > "$FAKE_DATE_CALLS"
  if [ "$c" = 1 ]; then echo "$((RECOVERY_FAKE_MS - 2000))"
  elif [ "$c" = 2 ]; then echo "$RECOVERY_FAKE_MS"
  else echo "$REAL_TEST_NOW_MS"
  fi
else
  /usr/bin/date "$@"
fi
""",
    }
    for name, source in paths.items():
        exe = bin_dir / name
        exe.write_text(source, encoding="utf-8")
        exe.chmod(0o755)
    bash_env = tmp_path / "functions.sh"
    # Bash kill is a builtin; use a sourced function, never signal a real PID.
    bash_env.write_text("kill() { :; }\n", encoding="utf-8")
    result = subprocess.run(
        ["/usr/bin/bash", str(ROOT / "acceptance/lifecycle/process-recovery.sh")],
        env={
            **os.environ,
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "PROMETHEUS_TEST_RESPONSE": str(response_file),
            "RECOVERY_FAKE_MS": str(recovery_ms),
            "PROMETHEUS_TEST_URL": api_url,
            "PROMETHEUS_TEST_EVAL": str(evaluation),
            "REAL_TEST_NOW_MS": str(now_ms),
            "FAKE_DATE_CALLS": str(tmp_path / "date_calls"),
            "FAKE_RESTARTS": str(tmp_path / "restarts"),
            "FAKE_PID": str(tmp_path / "pids"),
            "BASH_ENV": str(bash_env),
        },
        capture_output=True, text=True, timeout=15, check=False,
    )
    return result


@pytest.mark.skipif(not (shutil.which("prometheus") and shutil.which("promtool")),
                    reason="requires installed Prometheus and promtool")
def test_native_prometheus_instant_query_does_not_witness_an_old_scrape(tmp_path: Path) -> None:
    """Use a private TSDB and an ephemeral loopback API, without live scrape targets."""
    base = int(time.time()) - 30
    metric = 'probe_success{job="blackbox-singbox",instance="127.0.0.1:28080"}'
    duplicate = 'probe_success{job="blackbox-singbox",instance="127.0.0.1:28080",replica="other"}'
    observations = tmp_path / "samples.om"
    observations.write_text(
        f"# TYPE probe_success gauge\n{metric} 1 {base}\n"
        f"{metric} 1 {base + 5}\n{metric} 0 {base + 8}\n"
        f"{duplicate} 0 {base + 10}\n{metric} 1 {base + 10}\n# EOF\n",
        encoding="utf-8",
    )
    data = tmp_path / "tsdb"
    subprocess.run(["promtool", "tsdb", "create-blocks-from", "openmetrics",
                    str(observations), str(data)], capture_output=True, text=True,
                   check=True, timeout=10)
    config = tmp_path / "empty.yml"
    config.write_text("scrape_configs: []\n", encoding="utf-8")
    log = tmp_path / "prometheus.log"
    with log.open("w", encoding="utf-8") as output, subprocess.Popen(
        ["prometheus", f"--config.file={config}", f"--storage.tsdb.path={data}",
         "--web.listen-address=127.0.0.1:0"],
        stdout=output, stderr=subprocess.STDOUT,
    ) as process:
        try:
            for _ in range(100):
                logs = log.read_text(encoding="utf-8")
                listening = re.search(r'msg="Listening on".*address=127\.0\.0\.1:([1-9]\d*)', logs)
                if listening and "Server is ready" in logs:
                    break
                if process.poll() is not None:
                    pytest.fail(logs)
                time.sleep(0.05)
            else:
                pytest.fail(log.read_text(encoding="utf-8"))
            api = f"http://127.0.0.1:{listening[1]}/api/v1/query"
            recovery_ms = (base + 2) * 1000
            evaluation = base + 3
            params = urlencode({"query": 'probe_success{job="blackbox-singbox"}', "time": evaluation})
            with build_opener(ProxyHandler({})).open(f"{api}?{params}", timeout=3) as raw:
                legacy_sample, = json.load(raw)["data"]["result"]
            # Prometheus really puts the evaluation time next to the old success.
            assert legacy_sample["value"] == [evaluation, "1"]
            for case, when, expected in (("lookback", evaluation, False),
                                         ("exact-boundary", base + 6, False),
                                         ("new", base + 6, True),
                                         ("new-failure", base + 9, False),
                                         ("new-ambiguous", base + 11, False)):
                cutoff = (base + 5) * 1000 if case == "exact-boundary" else recovery_ms
                result = run_recovery(tmp_path / case, when * 1000, cutoff,
                                      api_url=api, evaluation=when)
                assert (result.returncode == 0) is expected, (
                    case, result.stdout, result.stderr[-380:]
                )
        finally:
            process.terminate()
            process.wait(timeout=5)
