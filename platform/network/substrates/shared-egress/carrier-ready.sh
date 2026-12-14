#!/usr/bin/env bash
set -euo pipefail
NS=nv2-browserless-prod
PROXY=http://10.252.246.2:19680
TARGET=network-v2-shared-egress.target
LEGACY_WG=network-v2-browserless-wireguard.service
LEGACY_CARRIER=network-v2-browserless-provider-carrier.service
OWNED=network-v2-gluetun-owned.service
OWNED_ADAPTER=network-v2-gluetun-owned-adapter.service

OPENAI_ORIGIN=https://api.openai.com/v1/models

REGISTRY_ORIGIN=https://registry-1.docker.io/v2/

ANTHROPIC_ORIGIN=https://api.anthropic.com/

OKX_ORIGIN=https://openapi.okx.com/api/v5/public/time

check_default_route() {
  local family=$1 present_exit=$2 routes
  if ! routes=$(ip netns exec "$NS" ip "-$family" route show default); then
    echo "consumer namespace IPv$family default route UNKNOWN (query failed)" >&2
    return 44
  fi
  if [[ -n $routes ]]; then
    echo "consumer namespace unexpectedly has an IPv$family default route" >&2
    return "$present_exit"
  fi
}

probe_code() {
  local origin=$1 url=$2 allowed=$3 attempts=$4 code=000 tunnel=000 extra="" result="" attempt
  for ((attempt=1; attempt<=attempts; attempt++)); do
    code=000 tunnel=000 extra=""
    # curl -q must be first to ignore user curlrc. A recognized origin status
    # alone is not proof that HTTPS CONNECT reached the actual Provider.
    if result=$(curl -q -4 --noproxy "" -x "$PROXY" -I -sS \
      --connect-timeout 6 --max-time 15 -o /dev/null \
      -w '%{http_code} %{http_connect}' "$url" 2>/dev/null); then
      read -r code tunnel extra <<< "$result"
      if [[ $tunnel == 200 && -z $extra && $code =~ ^($allowed)$ ]]; then
        printf '%s' "$code"
        return 0
      fi
    fi
    if ((attempt < attempts)); then sleep 1; fi
  done
  echo "$origin CONNECT or origin status invalid (http=$code, connect=$tunnel)" >&2
  return 1
}

probe_origin() {
  local origin=$1 attempts=$2
  case "$origin" in
    openai) probe_code "$origin" "$OPENAI_ORIGIN" '401|403' "$attempts";;
    registry) probe_code "$origin" "$REGISTRY_ORIGIN" '200|401' "$attempts";;
    anthropic) probe_code "$origin" "$ANTHROPIC_ORIGIN" '401|403|404|405' "$attempts";;
    *) return 2;;
  esac
}

check_carrier() {
  local mode=$1 mechanism
  # Attribute the listener only when precisely one complete service pair was
  # observed. A successful CONNECT does not identify a backend during overlap.
  local -a states=()
  local unit state
  for unit in "$OWNED" "$OWNED_ADAPTER" "$LEGACY_WG" "$LEGACY_CARRIER"; do
    if ! state=$(systemctl show --property=ActiveState --value "$unit") || [[ -z $state ]]; then
      echo "shared carrier identity unobserved: $unit" >&2
      return 45
    fi
    states+=("$state")
  done
  case "${states[*]}" in
    'active active inactive inactive') mechanism=gluetun ;;
    'inactive inactive active active') mechanism=legacy-wireguard ;;
    'inactive inactive inactive inactive'|'active inactive inactive inactive'|\
    'inactive active inactive inactive'|'inactive inactive active inactive'|\
    'inactive inactive inactive active')
      echo "no complete active shared carrier: ${states[*]}" >&2; return 41 ;;
    *) echo "shared carrier identity unresolved (owned/adapter/legacy/carrier): ${states[*]}" >&2; return 45 ;;
  esac

  systemctl is-active --quiet "$TARGET"
  test -e "/run/netns/$NS"
  ip netns exec "$NS" ss -ltn | grep -F -- "${PROXY#http://}" >/dev/null

  check_default_route 4 42
  check_default_route 6 43

  if [[ $mode == transport ]]; then
    transport_ready "$mechanism"
  else
    qualify_origins "$mechanism"
  fi
}

transport_ready() {
  local mechanism=$1 code witness
  # A genuine HTTPS receipt through one existing scoped origin is bounded
  # transport evidence. This deliberately does not declare other lanes ready.
  for witness in openai registry anthropic; do
    if code=$(probe_origin "$witness" 1); then
      printf '{"schemaVersion":1,"kind":"ordivon.network-v2.shared-provider-transport-readiness","standing":"READY","mechanism":"%s","witness":"%s","originHttp":%s,"proxy":"%s","ipv4DefaultRoute":"ABSENT","ipv6DefaultRoute":"ABSENT"}\n' "$mechanism" "$witness" "$code" "$PROXY"
      return 0
    fi
  done
  printf '{"schemaVersion":1,"kind":"ordivon.network-v2.shared-provider-transport-readiness","standing":"UNKNOWN","mechanism":"%s","witness":null}\n' "$mechanism"
  return 1
}

qualify_origins() {
  local mechanism=$1 openai registry anthropic okx_ready receipt code tunnel extra
  openai=$(probe_origin openai 3)
  registry=$(probe_origin registry 3)
  anthropic=$(probe_origin anthropic 3)
  okx_json=$(mktemp)
  trap 'rm -f "$okx_json"' EXIT
  okx_ready=0
  local attempt
  for attempt in 1 2 3; do
    receipt=
    code=000 tunnel=000 extra=
    if receipt=$(curl -q -4 --noproxy "" -fsS -x "$PROXY" \
      --connect-timeout 6 --max-time 15 -o "$okx_json" \
      -w '%{http_code} %{http_connect}' \
      "$OKX_ORIGIN" 2>/dev/null); then
      read -r code tunnel extra <<< "$receipt"
      if [[ $code == 200 && $tunnel == 200 && -z $extra ]] \
        && jq -e '.code=="0" and (.data|type)=="array" and (.data|length>=1)' "$okx_json" >/dev/null 2>&1; then
        okx_ready=1
        break
      fi
    fi
    if ((attempt < 3)); then sleep 1; fi
  done
  test "$okx_ready" = 1
  printf '{"schemaVersion":1,"kind":"ordivon.network-v2.shared-provider-readiness","standing":"READY","mechanism":"%s","openaiHttp":%s,"registryHttp":%s,"anthropicHttp":%s,"okx":"PASS","proxy":"%s","ipv4DefaultRoute":"ABSENT","ipv6DefaultRoute":"ABSENT"}\n' "$mechanism" "$openai" "$registry" "$anthropic" "$PROXY"
}

# The child imports only the definitions, then runs the selected witness.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  if (($# == 0)); then
    mode=qualification
    deadline=195s
  elif [[ $# == 1 && $1 == --transport ]]; then
    mode=transport
    deadline=50s
  else
    echo "usage: carrier-ready.sh [--transport]" >&2
    exit 2
  fi
  # One envelope includes namespace/daemon queries, curl, retry waits and jq.
  # Keep the old default's request/retry behavior; TERM, then KILL after 1s.
  if timeout --kill-after=1s "$deadline" "$BASH" -c "source \"\$1\"; check_carrier \"\$2\"" carrier-readiness "$0" "$mode"; then
    exit 0
  else
    rc=$?
    if [[ $rc == 124 || $rc == 137 ]]; then
      echo "shared provider $mode UNKNOWN (deadline exceeded or killed)" >&2
    fi
    exit "$rc"
  fi
fi
