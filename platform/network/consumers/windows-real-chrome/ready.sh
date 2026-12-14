#!/usr/bin/env bash
set -euo pipefail
target=network-v2-windows-real-chrome.target
proxy=network-v2-windows-real-chrome-proxy.service
relay=network-v2-windows-real-chrome-relay.service
provider=/usr/local/libexec/network-v2/browserless-provider-carrier-ready
RELAY_PROXY=http://127.0.0.1:19781
EXAMPLE_ORIGIN=https://example.com/
CHATGPT_ORIGIN=https://chatgpt.com/

check_local_relay() {
  systemctl is-active --quiet "$target" &&
    systemctl is-active --quiet "$proxy" &&
    systemctl is-active --quiet "$relay" &&
    ss -ltn "( sport = :${RELAY_PROXY##*:} )" | grep -F -- "${RELAY_PROXY#http://}" >/dev/null
}
# Network readiness verifies only the scoped HTTPS tunnel and origin response.
# Do not let inherited ~/.curlrc, HTTPS_PROXY or NO_PROXY change this path.
probe() {
  local url=$1 response="" code=000 tunnel=000 extra=""
  response=$(curl -q -4 --noproxy "" -x "$RELAY_PROXY" -I -sS     --connect-timeout 5 --max-time 15 -o /dev/null     -w '%{http_code} %{http_connect}' "$url") || return 1
  read -r code tunnel extra <<< "$response"
  # An origin 200/403 without a completed proxy CONNECT is not READY.
  if [[ $tunnel != 200 || -n $extra || ! $code =~ ^(2[0-9]{2}|4[0-9]{2})$     || $code == 407 || $code == 408 || $code == 429 ]]; then
    return 1
  fi
  printf '%s' "$code"
}

observe_paths() {
  local qualification=UNKNOWN qualification_exit=0
  local relay_https=UNKNOWN reason=LOCAL_PRECONDITION_UNVERIFIED
  local example=null chatgpt=null

  # Use the existing strict qualification as its own observation, not as a
  # gate on checking the Linux relay. Failure does not locate a bad carrier.
  if "$provider" >/dev/null; then
    qualification=READY
  else
    qualification_exit=$?
  fi

  if check_local_relay; then
    reason=HTTPS_RECEIPT_UNVERIFIED
    example=$(probe "$EXAMPLE_ORIGIN") || example=null
    chatgpt=$(probe "$CHATGPT_ORIGIN") || chatgpt=null
    if [[ $example != null && $chatgpt != null ]]; then
      relay_https=READY
      reason=BOTH_HTTPS_RECEIPTS
    fi
  fi

  # No observation is attributed to the Windows app, current selected lane,
  # or T11 transport mode. Exit zero means a report, not overall readiness.
  printf '{"schemaVersion":1,"kind":"ordivon.network-v2.windows-real-chrome-path-observation","sharedCarrierQualification":"%s","sharedCarrierQualificationExitCode":%s,"sharedCarrierTransport":"UNKNOWN","linuxRelayHttps":"%s","linuxRelayReason":"%s","exampleHttp":%s,"chatgptHttp":%s,"selectedCarrier":"UNKNOWN","windowsChromeProcessEgress":"UNKNOWN","windowsCodexProcessEgress":"UNKNOWN"}\n' \
    "$qualification" "$qualification_exit" "$relay_https" "$reason" "$example" "$chatgpt"
}

if [[ $# == 1 && $1 == --observe ]]; then
  observe_paths
  exit
fi
if (($# != 0)); then
  echo "usage: windows-real-chrome-ready [--observe]" >&2
  exit 2
fi

"$provider" >/dev/null
check_local_relay
example=$(probe "$EXAMPLE_ORIGIN")
chatgpt=$(probe "$CHATGPT_ORIGIN")
printf '{"schemaVersion":1,"kind":"ordivon.network-v2.windows-real-chrome-readiness","standing":"READY","exampleHttp":%s,"chatgptHttp":%s,"proxy":"%s","directFallback":false,"providerEffectAttempted":false}\n' "$example" "$chatgpt" "$RELAY_PROXY"
