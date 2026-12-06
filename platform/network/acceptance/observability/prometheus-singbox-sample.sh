#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -ne 2 ] || ! [[ "$2" =~ ^[0-9]+$ ]]; then
  echo 'expected Prometheus URL and minimum observation timestamp (milliseconds)' >&2
  exit 2
fi

# The instant API tuple timestamp is the evaluation time. Encode the selected
# raw sample timestamp as the value; a non-success becomes 0, without dropping
# its series and hiding an ambiguous source. Both selectors see the same instant.
selector='probe_success{job="blackbox-singbox"}'
payload=$(curl -fsS --connect-timeout 1 --max-time 3 --get \
  --data-urlencode "query=timestamp($selector) * ($selector == bool 1)" "$1/api/v1/query") || exit 1

jq -s -e --argjson minimum_ms "$2" --argjson current_ms "$(date +%s%3N)" '
  length == 1 and
  .[0].status == "success" and
  .[0].data.resultType == "vector" and
  (.[0].data.result | type == "array" and length == 1) and
  (.[0].data.result[0] |
    (try (.value[1] | tonumber * 1000 | round) catch null) as $sample_ms |
    .metric == {job: "blackbox-singbox", instance: "127.0.0.1:28080"} and
    (.value | type == "array" and length == 2 and
      (.[0] | type == "number") and (.[1] | type == "string")) and
    ($sample_ms | type == "number") and
    ($sample_ms > $minimum_ms) and
    ($sample_ms >= $current_ms - 20000) and
    ($sample_ms <= $current_ms) and
    ($sample_ms <= (.value[0] * 1000 | round))
  )
' >/dev/null <<<"$payload"
