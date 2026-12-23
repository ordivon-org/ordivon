#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
number=3288
expected_id=6894862310
expected_node='I_kwDOUj5xYs8AAAABmvc_5g'
body="$(mktemp)"
trap 'rm -f "$body"' EXIT
gh api "repos/ordivon-org/ordivon/issues/$number" > "$body"
actual_id="$(jq -r '.id' "$body")"
actual_node="$(jq -r '.node_id' "$body")"
actual_number="$(jq -r '.number' "$body")"
[[ "$actual_id" == "$expected_id" ]] || { echo "FAIL github readback id=$actual_id expected=$expected_id" >&2; exit 1; }
[[ "$actual_node" == "$expected_node" ]] || { echo "FAIL github readback node_id=$actual_node expected=$expected_node" >&2; exit 1; }
[[ "$actual_number" == "$number" ]] || { echo "FAIL github readback number=$actual_number expected=$number" >&2; exit 1; }
printf 'PASS GitHub provider-native object readback issue=%s id=%s node=%s state=%s\n' \
  "$actual_number" "$actual_id" "$actual_node" "$(jq -r '.state' "$body")"
