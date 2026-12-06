#!/usr/bin/env python3
"""One-shot, guarded adapter to Gluetun's existing authenticated VPN API.

No separate VPN, daemon, background queue, new provider, public control port,
or bypass of the original Gluetun kill switch.  The default is read-only.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request

# Future immutable release consumers must launch from a retained physical
# generation. Resolve once, not again at each child invocation.
SOURCE_SCRIPT = Path(__file__).resolve()
SOURCE_DIR = SOURCE_SCRIPT.parent

import native_profile as native
from native_selection import country_patch, project_settings, selected_snapshot
import quality_history as quality
from active_observation import receive_observation

AUTH = Path("/var/lib/network-v2/gluetun/auth/config.toml")
API_URL = "http://127.0.0.1:8000/v1/vpn/settings"
CONTAINER = "network-v2-gluetun-owned-r1"
LOCK = Path("/run/network-v2-gluetun-native-switch.lock")
LAST_SWITCH = Path("/run/network-v2-gluetun-native-switch-last-attempt")
PENDING_PUT = Path("/run/network-v2-gluetun-native-pending-put")
COOLDOWN = timedelta(minutes=10)
RELEASE_ROOT = Path("/usr/local/libexec/network-v2/gluetun-native")
RELEASE_LOCK = Path("/run/network-v2-gluetun-native-release.lock")
RELEASE_TOKEN = re.compile(r"[a-f0-9]{64}")

RECONCILE = "network-v2-gluetun-owned-reconcile.service"
RECONCILE_START_SECONDS = 240
RECONCILE_SETTLE_SECONDS = 5
PID_TIMEOUT_SECONDS = 9
API_WORKER_TIMEOUT_SECONDS = 25
API_CALL_BUDGET = PID_TIMEOUT_SECONDS + API_WORKER_TIMEOUT_SECONDS
ROLLBACK_BUDGET = 2 * API_CALL_BUDGET
TRIAL_OBSERVER_TIMEOUT = 20
TRIAL_SAMPLE_BUDGET = TRIAL_OBSERVER_TIMEOUT + quality.RAW_SAMPLE_TIMEOUT
TRIAL_BUDGET = 2 * API_CALL_BUDGET + TRIAL_SAMPLE_BUDGET
NATIVE_HEALTH_TIMEOUT = 8
RESTART_CHECK_INTERVAL = 3


def reconcile_deadline(started: float) -> float:
    """Use the owning service activation clock or the manual launcher clock."""
    groups = Path("/proc/self/cgroup").read_text(encoding="ascii").splitlines()
    paths = [line.split(":", 2)[-1].split("/") for line in groups]
    if not any(RECONCILE in path for path in paths):
        # The supported manual Task uses the same pinned launcher outside the
        # reconcile unit. Its own bounded budget starts before the effect lock.
        return started + RECONCILE_START_SECONDS - RECONCILE_SETTLE_SECONDS
    receipt = subprocess.run(
        ["/usr/bin/systemctl", "show", RECONCILE, "--no-pager",
         "--property=ActiveState,InvocationID,InactiveExitTimestampMonotonic,TimeoutStartUSec"],
        capture_output=True, text=True, check=True, timeout=3,
    )
    props = dict(line.split("=", 1) for line in receipt.stdout.splitlines() if "=" in line)
    start = int(props.get("InactiveExitTimestampMonotonic", "0")) / 1_000_000
    invocation = os.environ.get("INVOCATION_ID")
    # This is intentionally bound to the checked-in service's time contract.
    # Do not guess a deadline for an altered unit, foreign invocation or stale clock.
    if (not invocation or invocation != props.get("InvocationID")
            or props.get("ActiveState") != "activating"
            or props.get("TimeoutStartUSec") != "4min" or not 0 < start <= time.monotonic()):
        raise ValueError("Cannot bind recovery deadline to current service activation")
    return start + RECONCILE_START_SECONDS - RECONCILE_SETTLE_SECONDS


def fits(deadline: float | None, seconds: int) -> bool:
    return deadline is None or time.monotonic() + seconds <= deadline


def restart_budget(timeout: int, observe: int, checks: int) -> int:
    return timeout + checks * (NATIVE_HEALTH_TIMEOUT + observe) + (checks-1) * RESTART_CHECK_INTERVAL


def last_attempt() -> datetime | None:
    try:
        raw = LAST_SWITCH.read_text(encoding="ascii").strip()
        result = datetime.fromisoformat(raw)
        if result.tzinfo is None or result > datetime.now(timezone.utc):
            return None
        return result
    except (OSError, ValueError):
        return None


def mark_attempt() -> None:
    # The lock is already owned by the caller. Record BEFORE the native PUT,
    # since a network timeout does not prove the upstream ignored the request.
    LAST_SWITCH.write_text(datetime.now(timezone.utc).isoformat(), encoding="ascii")
    os.chmod(LAST_SWITCH, 0o600)



def protected_key() -> str:
    stat = AUTH.lstat()
    if stat.st_uid != 0 or stat.st_mode & 0o077 or not AUTH.is_file():
        raise ValueError("Gluetun native control auth config must be root-only")
    roles = tomllib.loads(AUTH.read_text(encoding="utf-8")).get("roles", [])
    selected = [r for r in roles
                if r.get("name") == "ordivon-native-country-switch"]
    if len(selected) != 1:
        raise ValueError("Missing unique authorized country-switch role")
    r = selected[0]
    if r.get("auth") != "apikey":
        raise ValueError("Native country-switch role is not API-key authenticated")
    if set(r.get("routes", [])) != {"GET /v1/vpn/settings", "PUT /v1/vpn/settings"}:
        raise ValueError("Native country-switch role has unexpected permissions")
    token = r.get("apikey")
    if not isinstance(token, str) or len(token) < 28:
        raise ValueError("No adequate Gluetun control credential")
    return token


def internal_http(method: str) -> int:
    # Run only in Gluetun's own loopback namespace. The API is NOT published.
    if method not in ("GET", "PUT"):
        raise ValueError("Unsupported API verb")
    try:
        key = protected_key()
    except (OSError, ValueError, tomllib.TOMLDecodeError) as e:
        print(json.dumps({"standing": "AUTH_NOT_CONFIGURED",
                          "reasonClass": type(e).__name__}))
        return 42
    payload = sys.stdin.read() if method == "PUT" else None
    req = urllib.request.Request(
        API_URL, data=payload.encode() if payload is not None else None,
        headers={"X-API-Key": key, "Content-Type": "application/json"},
        method=method,
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=16) as response:
            body = response.read(50000)
            status = response.status
        if method == "GET":
            # The pure schema projection never serializes VPN secrets.
            output = project_settings(json.loads(body), status)
        else:
            output = {"status": status, "outcome": body.decode(errors="replace")[:200]}
        print(json.dumps(output))
        return 0 if status == 200 else 3
    except urllib.error.HTTPError as exc:
        print(json.dumps({"standing": "NATIVE_API_HTTP_REJECTED", "status": exc.code}))
        return 3
    except (OSError, ValueError) as exc:
        print(json.dumps({"standing": "NATIVE_API_UNKNOWN", "reasonClass": type(exc).__name__}))
        return 3


def container_pid() -> str:
    data = subprocess.run(
        ["/usr/bin/podman", "inspect", CONTAINER,
         "--format", "{{.State.Pid}}"],
        capture_output=True, text=True, check=True, timeout=PID_TIMEOUT_SECONDS,
    ).stdout.strip()
    if not data.isdecimal() or int(data) <= 1:
        raise ValueError("No active Gluetun process namespace")
    return data


def process_start_ticks(pid: str) -> str:
    # Linux proc stat field 22 is starttime. The executable name may contain
    # spaces and parentheses. /run and these process identities share a boot.
    stat = Path(f"/proc/{pid}/stat").read_text()
    return str(int(stat.rsplit(")", 1)[1].split()[19]))


def reserve_put(pid: str) -> None:
    """Called under the recovery flock before sending to the provider."""
    generation = f"{pid} {process_start_ticks(pid)}"
    try:
        pending = PENDING_PUT.read_text(encoding="ascii")
    except FileNotFoundError:
        pending = None
    if pending is not None:
        parts = pending.split()
        if len(parts) != 2 or not all(part.isdecimal() for part in parts):
            raise ValueError("Malformed unresolved native PUT record")
        previous_pid, previous_start = parts
        try:
            if process_start_ticks(previous_pid) == previous_start:
                raise ValueError("Previous native PUT unresolved for a live provider process")
        except (FileNotFoundError, ProcessLookupError):
            pass
    temporary = PENDING_PUT.with_suffix(".tmp")
    temporary.write_text(generation, encoding="ascii")
    temporary.replace(PENDING_PUT)


def api_call(method: str, payload: dict | None = None) -> dict:
    pid = container_pid()
    cmd = ["/usr/bin/nsenter", "-t", pid, "-n",
           "/usr/bin/python3", str(SOURCE_SCRIPT),
           "--internal-api", method]
    body = json.dumps(payload) if payload is not None else ""
    if method == "PUT":
        reserve_put(pid)
    receipt = subprocess.run(
        cmd, input=body,
        capture_output=True, text=True, timeout=API_WORKER_TIMEOUT_SECONDS,
    )
    # The internal worker deliberately redacts any Gluetun private key from
    # GET /v1/vpn/settings before producing subprocess output.
    try:
        data = json.loads(receipt.stdout)
    except (json.JSONDecodeError, ValueError):
        raise ValueError("Native VPN API returned no inspectable receipt") from None
    if not isinstance(data, dict):
        raise ValueError("Native VPN API returned no inspectable receipt")
    if receipt.returncode != 0:
        if method == "PUT" and data.get("standing") == "AUTH_NOT_CONFIGURED":
            # The worker returns this verdict before constructing its request.
            PENDING_PUT.unlink()
        raise ValueError("Native VPN API not authorized or unavailable: "+str(data.get("standing","UNKNOWN")))
    if method == "PUT":
        if data.get("status") != 200:
            raise ValueError("Missing native PUT acknowledgement")
        PENDING_PUT.unlink()
    return data


def initial_preflight() -> dict:
    subprocess.run(
        ["/usr/bin/python3", str(SOURCE_DIR/"native_profile.py"), "--verify"],
        check=True, capture_output=True, timeout=20,
    )
    key = protected_key()  # do not log or expose
    del key
    allowed = set(native.read_selector_policy()["selectedCountries"])
    current = selected_snapshot(api_call("GET"), allowed)
    return {"standing": "NATIVE_API_AUTHORIZED_READONLY", "countryCount": len(current["countries"]),
            "forbiddenCountrySelected": False, "effectAttempted": False}


def bounded_consumer_observe(seconds: int = 25) -> dict[str, object]:
    """Real user traffic check with a hard wall clock bound during outages.

    A hung TLS origin cannot consume an unlimited portion of the original
    systemd one'shot timeout and prevent native settings restoration.
    """
    try:
        receipt = subprocess.run(
            ["/usr/bin/python3", str(SOURCE_DIR/"observe_active.py")],
            capture_output=True, text=True, timeout=seconds,
        )
        return receive_observation(receipt.stdout, receipt.returncode)
    except (OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError):
        return {"standing": "UNKNOWN_BOUNDED_CONSUMER_OBSERVATION"}


def native_health_state() -> bool | None:
    """Official Gluetun health, independently of proxy HTTPS readiness.

    Only a definite upstream HTTP 500 means unhealthy. A missing container,
    timeout, or changed vendor response remains UNKNOWN, never permission to
    restart a shared provider.
    """
    try:
        receipt = subprocess.run(
            ["/usr/bin/podman", "exec", CONTAINER,
             "/gluetun-entrypoint", "healthcheck"],
            capture_output=True, text=True, timeout=NATIVE_HEALTH_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if receipt.returncode == 0:
        return True
    if (receipt.returncode == 1 and
        "HTTP response status is not OK: 500" in
        (receipt.stdout + receipt.stderr)):
        return False
    return None


def restart_existing_provider(*, timeout: int = 70,
                              observe_seconds: int = 25, checks: int = 3) -> bool:
    """One bounded restart of the SAME native provider, then business proof.

    Reuse this capability for both partial native-health failure and a
    confirmed total consumer outage whose Gluetun API trial/rollback cannot
    be verified. This does not create a second service or VPN identity.
    """
    try:
        subprocess.run(
            ["/usr/bin/systemctl", "restart", "network-v2-gluetun-owned.service"],
            capture_output=True, text=True, check=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    for attempt in range(checks):
        if native_health_state() is True:
            live = bounded_consumer_observe(seconds=observe_seconds)
            if live.get("standing") == "QUALIFIED_ACTIVE_SAMPLE":
                return True
        if attempt + 1 < checks:
            time.sleep(RESTART_CHECK_INTERVAL)
    return False


def repair_partial_native_health(deadline: float | None = None) -> dict:
    """One existing systemd service restart on a sustained partial outage.

    The already-running 1m timer invokes this function only when three fresh
    consumer lanes have NOT all failed. A native HTTP 500 then must persist,
    host-direct underlay must work, and the existing 10m VPN-effect cooldown
    must have expired. No new watchdog, selector, VPN or persistent registry.
    """
    first = native_health_state()
    if first is True:
        return {"standing": "HOLD_CONSUMER_HEALTHY_OR_PARTIAL", "effectAttempted": False}
    if first is None:
        return {"standing": "HOLD_NATIVE_HEALTH_UNKNOWN", "effectAttempted": False}
    previous = last_attempt()
    if previous is not None and datetime.now(timezone.utc)-previous < COOLDOWN:
        return {"standing": "HOLD_COOLDOWN", "effectAttempted": False}
    time.sleep(3)
    if native_health_state() is not False:
        return {"standing": "HOLD_NATIVE_HEALTH_RECOVERED_OR_UNKNOWN",
                "effectAttempted": False}
    # Two different *host-direct* origins, but one shared physical WAN.
    if quality.direct_underlay_witness() is not True:
        return {"standing": "HOLD_NATIVE_HEALTH_UNDERLAY_UNKNOWN_OR_DOWN",
                "effectAttempted": False}
    # The independent underlay probe may itself take several seconds.
    if native_health_state() is not False:
        return {"standing": "HOLD_NATIVE_HEALTH_RECOVERED_OR_UNKNOWN",
                "effectAttempted": False}
    if not fits(deadline, restart_budget(70, 25, 3)):
        return {"standing": "HOLD_RECOVERY_BUDGET_EXHAUSTED", "effectAttempted": False}
    mark_attempt()  # Before the first possible restart effect.
    if not fits(deadline, restart_budget(70, 25, 3)):
        return {"standing": "HOLD_RECOVERY_BUDGET_EXHAUSTED", "effectAttempted": False}
    restored = restart_existing_provider()
    return {"standing": ("NATIVE_HEALTH_RESTART_CONSUMED" if restored
                         else "NATIVE_HEALTH_RESTART_UNQUALIFIED"),
            "effectAttempted": True, "recoveryProved": restored}


def guarded_recover(*, deadline: float | None = None) -> dict:
    # The existing three-lane raw Blackbox witness separates two actions:
    # total scoped outage -> existing country trial; partial/healthy lanes ->
    # check for a *persistent native health failure* hidden by good HTTPS.
    # Missing or stale series authorize neither action.
    try:
        recent = quality.recent_failure_witness(datetime.now(timezone.utc))
    except (OSError, ValueError):
        recent = None
    if recent is None:
        return {"standing": "HOLD_CONSUMER_OBSERVATION_UNKNOWN",
                "effectAttempted": False}
    if recent is False:
        return repair_partial_native_health(deadline)
    # A one-shot guarded native settings change, not a second autonomous
    # provider or an unconditional "speed optimization" when users are healthy.
    allowed = set(native.read_selector_policy()["selectedCountries"])
    plan = quality.observe(hours=48)
    outcome = plan["recommended"]
    if outcome["decision"] != "TRIAL_ONLY_REQUIRES_NATIVE_AUTH_AND_POST_SWITCH_CONSUMER_PROOF":
        return {"standing": outcome["decision"], "effectAttempted": False}
    # Keep only two distinct, verified historical countries. A failed
    # first candidate must not permanently starve the next successful one.
    countries = outcome.get("trialCountries") or [outcome["trialCountry"]]
    chosen_countries = []
    for country in countries:
        country_patch(country, allowed)  # policy and HK rejection, no API call
        if country not in chosen_countries:
            chosen_countries.append(country)
        if len(chosen_countries) == 2:
            break
    initial_preflight()
    current = selected_snapshot(api_call("GET"), allowed)
    previous = current["countries"]
    chosen_countries = [c for c in chosen_countries if previous != [c]]
    if not chosen_countries:
        return {"standing": "HOLD_ALREADY_SELECTED", "effectAttempted": False}
    # A previous failure cannot justify a fresh global cutover if the user
    # consumer is already healthy again. Revalidate immediately at effect edge.
    active = bounded_consumer_observe(seconds=25)
    if active.get("standing") == "QUALIFIED_ACTIVE_SAMPLE":
        return {"standing": "HOLD_CONSUMER_RECOVERED", "effectAttempted": False}
    if quality.recent_failure_witness(datetime.now(timezone.utc)) is not True:
        return {"standing": "HOLD_FAILURE_WITNESS_NOT_REPRODUCED", "effectAttempted": False}
    previous_attempt = last_attempt()
    if previous_attempt is not None and datetime.now(timezone.utc)-previous_attempt < COOLDOWN:
        return {"standing": "HOLD_COOLDOWN", "effectAttempted": False}
    started = time.monotonic()
    switched = False
    trials: list[dict[str, object]] = []
    try:
        for country in chosen_countries:
            # In addition to the service deadline, cap when the bounded
            # one-shot may begin its second country trial.
            # A slow candidate is not a certified hot standby.
            if time.monotonic() - started >= 118:
                break
            if not fits(deadline, TRIAL_BUDGET + ROLLBACK_BUDGET):
                if not switched:
                    return {"standing": "HOLD_RECOVERY_BUDGET_EXHAUSTED", "effectAttempted": False}
                break
            if not switched:
                mark_attempt()
                # The cooldown write can block; do not spend rollback reserve
                # based on a budget check that predates it.
                if not fits(deadline, TRIAL_BUDGET + ROLLBACK_BUDGET):
                    return {"standing": "HOLD_RECOVERY_BUDGET_EXHAUSTED",
                            "effectAttempted": False}
            trial_phase = "PUT"
            carrier = False
            carrier_standing = "UNKNOWN"
            lane_sample = "UNKNOWN"
            try:
                switched = True  # a timed-out PUT might still be applied
                api_call("PUT", country_patch(country, allowed))
                trial_phase = "GET"
                if selected_snapshot(api_call("GET"), allowed)["countries"] != [country]:
                    raise ValueError("Native settings did not adopt requested candidate")
                trial_started = time.monotonic()
                post_readback = datetime.now(timezone.utc)
                # Carrier and the same outage lanes answer different questions.
                # Neither synthetic receipt has the scope of a live Agent flow.
                trial_phase = "CONSUMER"
                while (time.monotonic() - trial_started < 43
                       and fits(deadline, TRIAL_SAMPLE_BUDGET + ROLLBACK_BUDGET)):
                    try:
                        checked = bounded_consumer_observe(seconds=TRIAL_OBSERVER_TIMEOUT)
                        carrier_standing = checked.get("standing", "UNKNOWN")
                        carrier = (carrier_standing == "QUALIFIED_ACTIVE_SAMPLE"
                                   and checked.get("currentCatalogCountry") == country)
                        lane_sample = quality.recovery_lane_sample(
                            post_readback, datetime.now(timezone.utc),
                        )
                        if carrier and lane_sample == "PASS":
                            return {
                                "standing": "NATIVE_SWITCH_CONSUMED",
                                "country": country,
                                "countriesTried": [x["country"] for x in trials] + [country],
                                "recoverySeconds": round(time.monotonic()-started, 1),
                                "effectAttempted": True, "sourceRuntimeOverride": True,
                                "carrierRecovered": True, "carrierStanding": carrier_standing,
                                "outageLaneSample": "PASS",
                                "realSessionRecovery": "UNKNOWN",
                            }
                    except (OSError, ValueError, subprocess.SubprocessError):
                        pass
                    if (time.monotonic() - trial_started >= 43
                            or not fits(deadline, 3 + TRIAL_SAMPLE_BUDGET + ROLLBACK_BUDGET)):
                        break
                    time.sleep(3)
                if carrier and lane_sample == "UNKNOWN":
                    # Missing lane receipts alone do not authorize disturbing
                    # a carrier that passed the original active safety gate.
                    # Lane PASS must never bypass a non-qualified carrier.
                    return {
                        "standing": "NATIVE_SWITCH_RECOVERY_UNVERIFIED",
                        "country": country,
                        "countriesTried": [x["country"] for x in trials] + [country],
                        "effectAttempted": True, "sourceRuntimeOverride": True,
                        "carrierRecovered": True, "carrierStanding": carrier_standing,
                        "outageLaneSample": lane_sample,
                        "realSessionRecovery": "UNKNOWN",
                    }
                trials.append({"country": country, "standing": "TRIAL_UNQUALIFIED",
                               "carrierRecovered": True if carrier else None,
                               "carrierStanding": carrier_standing, "outageLaneSample": lane_sample})
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                trials.append({"country": country, "standing": "TRIAL_UNKNOWN",
                               "failureStage": trial_phase,
                               "reasonClass": type(exc).__name__})
        raise ValueError("No recent-success candidate passed live business acceptance")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Never claim a working old session simply because PUT was accepted.
        # Verify the old *filter* was restored via authorized API readback.
        rollback = "NOT_NEEDED"
        if switched and not fits(deadline, ROLLBACK_BUDGET):
            rollback = "NO_SAFE_REMAINING_BUDGET"
        elif switched:
            try:
                api_call("PUT", {"provider": {"server_selection": {"countries": previous}}})
                check = selected_snapshot(api_call("GET"), allowed)["countries"]
                rollback = ("SELECTION_READBACK_VERIFIED" if check == previous
                            else "READBACK_MISMATCH")
            except (OSError, ValueError, subprocess.SubprocessError):
                rollback = "UNKNOWN_OR_FAILED"
        # Real production counterexample, 2026-11-15: repeated authenticated
        # native API trial errors with an UNKNOWN rollback during a *confirmed*
        # VPN-only outage. Once both direct origins work and the three fresh
        # consumer lanes still fail, the native service is the next mature
        # recovery boundary. The existing cooldown was marked before PUT.
        #
        # Limit this to an early failed trial in the ORIGINAL 4-minute
        # systemd one-shot, rather than adding a second long recovery loop.
        if (switched and rollback == "UNKNOWN_OR_FAILED"
                and any(x.get("standing") == "TRIAL_UNKNOWN" for x in trials)
                and time.monotonic() - started <= 45
                and fits(deadline, quality.RAW_SAMPLE_TIMEOUT + quality.DIRECT_UNDERLAY_BUDGET
                         + 12 + restart_budget(45, 18, 2) + quality.RAW_SAMPLE_TIMEOUT)):
            try:
                if (quality.recent_failure_witness(datetime.now(timezone.utc)) is True
                        and quality.direct_underlay_witness() is True
                        and bounded_consumer_observe(seconds=12).get("standing")
                        == "NOT_QUALIFIED"
                        and fits(deadline, restart_budget(45, 18, 2) + quality.RAW_SAMPLE_TIMEOUT)):
                    restart_started = datetime.now(timezone.utc)
                    carrier_restored = restart_existing_provider(
                        timeout=45, observe_seconds=18, checks=2,
                    )
                    restart_lanes = (quality.recovery_lane_sample(restart_started, datetime.now(timezone.utc))
                                     if carrier_restored else "UNKNOWN")
                    restored = carrier_restored and restart_lanes == "PASS"
                    return {
                        "standing": ("NATIVE_SWITCH_RESTART_CONSUMED" if restored
                                     else "NATIVE_SWITCH_RESTART_UNQUALIFIED"),
                        "reasonClass": type(exc).__name__,
                        "trials": trials, "rollback": rollback,
                        "effectAttempted": True, "recoveryProved": restored,
                        "carrierRecovered": True if carrier_restored else None,
                        "outageLaneSample": restart_lanes, "realSessionRecovery": "UNKNOWN",
                    }
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        return {"standing": "NATIVE_SWITCH_FAILED", "reasonClass": type(exc).__name__,
                "trials": trials, "rollback": rollback, "effectAttempted": switched}


def main() -> int:
    parser = argparse.ArgumentParser()
    choice = parser.add_mutually_exclusive_group(required=False)
    choice.add_argument("--preflight", action="store_true")
    choice.add_argument("--recover", action="store_true")
    parser.add_argument("--internal-api", choices=("GET", "PUT"))
    args = parser.parse_args()
    if args.internal_api:
        return internal_http(args.internal_api)
    invocation_started = time.monotonic()
    if not (args.preflight or args.recover):
        parser.error("select --preflight (default) or --recover")
    if args.recover:
        # The launcher retains a shared lock across exec; recovery must not
        # enter mutable paths from the source checkout or a legacy flat tree.
        try:
            fd = int(os.environ["ORDIVON_GLUE_RELEASE_LOCK_FD"])
            ref = RELEASE_ROOT / "generations"
            if fd < 3 or SOURCE_DIR.parent != ref or not RELEASE_TOKEN.fullmatch(SOURCE_DIR.name):
                raise ValueError("Recovery generation was not pinned")
            expect = RELEASE_LOCK.stat()
            actual = os.fstat(fd)
            if (expect.st_dev, expect.st_ino) != (actual.st_dev, actual.st_ino):
                raise ValueError("Recovery release lock identity mismatch")
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except (KeyError, OSError, ValueError):
            print(json.dumps({"standing": "HOLD_UNPINNED_NATIVE_RECOVERY",
                              "effectAttempted": False}))
            return 1
    with LOCK.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            result = initial_preflight() if args.preflight else guarded_recover(deadline=reconcile_deadline(invocation_started))
        except (ValueError, OSError, subprocess.SubprocessError, tomllib.TOMLDecodeError) as e:
            result = {"standing": "HOLD_NATIVE_API_NOT_READY",
                      "reasonClass": type(e).__name__, "effectAttempted": False}
    print(json.dumps(result, sort_keys=True))
    # Healthy/unknown hold is a successful NO-OP decision, not a service
    # failure. Auth/effect failure remains nonzero for native systemd callers.
    if result["standing"] in ("NATIVE_API_AUTHORIZED_READONLY", "NATIVE_SWITCH_CONSUMED",
                             "NATIVE_HEALTH_RESTART_CONSUMED", "NATIVE_SWITCH_RESTART_CONSUMED"):
        return 0
    if args.recover and result.get("effectAttempted") is False and (
        result["standing"].startswith("HOLD_")
        and result["standing"] != "HOLD_NATIVE_API_NOT_READY"
    ):
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
