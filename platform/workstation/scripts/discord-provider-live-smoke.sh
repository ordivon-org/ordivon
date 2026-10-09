#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
RUNNER="${ORDIVON_DISCORD_RUNNER:-${SCRIPT_DIR}/discord-provider-run.sh}"
GUILD_ID="1134557553011998840"
CHANNEL_ID="1505183172474699827"
LIMIT=20

usage() {
  cat <<'EOF'
Usage:
  discord-provider-live-smoke.sh [--guild-id ID] [--channel-id ID] [--limit N]

Runs the unattended authenticated Discord smoke contract:
current-user -> guilds -> channel -> recent messages -> exact message -> one Gateway operation.

No provider call is made when no configured credential source exists.
EOF
}

while (($#)); do
  case "$1" in
    --guild-id)
      [[ $# -ge 2 ]] || { echo "--guild-id requires a value" >&2; exit 2; }
      GUILD_ID="$2"
      shift 2
      ;;
    --channel-id)
      [[ $# -ge 2 ]] || { echo "--channel-id requires a value" >&2; exit 2; }
      CHANNEL_ID="$2"
      shift 2
      ;;
    --limit)
      [[ $# -ge 2 ]] || { echo "--limit requires a value" >&2; exit 2; }
      LIMIT="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

[[ "$GUILD_ID" =~ ^[0-9]+$ ]] || { echo "guild id must be decimal" >&2; exit 2; }
[[ "$CHANNEL_ID" =~ ^[0-9]+$ ]] || { echo "channel id must be decimal" >&2; exit 2; }
[[ "$LIMIT" =~ ^[0-9]+$ ]] && (( LIMIT >= 1 && LIMIT <= 100 )) || {
  echo "limit must be an integer in 1..100" >&2
  exit 2
}
[[ -x "$RUNNER" ]] || { echo "Discord provider runner is not executable: $RUNNER" >&2; exit 2; }

DEFAULT_TOKEN_FILE="${HOME}/.config/ordivon/discord/user-token"
configured=false
if [[ -n "${ORDIVON_DISCORD_TOKEN_FILE:-}" ]]; then
  [[ -s "$ORDIVON_DISCORD_TOKEN_FILE" ]] && configured=true
elif [[ -s "$DEFAULT_TOKEN_FILE" ]]; then
  configured=true
elif [[ -n "${ORDIVON_DISCORD_USER_TOKEN:-}" ]]; then
  configured=true
fi

if [[ "$configured" != true ]]; then
  python3 - "$GUILD_ID" "$CHANNEL_ID" <<'PY'
import json, sys
print(json.dumps({
    "schemaVersion": 1,
    "kind": "ordivon.workstation.discord-authenticated-smoke",
    "status": "PENDING_CREDENTIAL",
    "guildId": sys.argv[1],
    "channelId": sys.argv[2],
    "providerCallsExecuted": 0,
}, sort_keys=True))
PY
  exit 20
fi

tmp="$(mktemp -d)"
cleanup() { rm -rf -- "$tmp"; }
trap cleanup EXIT

provider_calls=0
run_step() {
  local name="$1"
  shift
  provider_calls=$((provider_calls + 1))
  if "$RUNNER" "$@" >"$tmp/$name.json" 2>"$tmp/$name.stderr"; then
    return 0
  else
    local code=$?
    return "$code"
  fi
}

emit_failure() {
  local status="$1"
  local step="$2"
  local code="$3"
  python3 - "$status" "$step" "$code" "$GUILD_ID" "$CHANNEL_ID" "$provider_calls" <<'PY'
import json, sys
print(json.dumps({
    "schemaVersion": 1,
    "kind": "ordivon.workstation.discord-authenticated-smoke",
    "status": sys.argv[1],
    "failedStep": sys.argv[2],
    "exitCode": int(sys.argv[3]),
    "guildId": sys.argv[4],
    "channelId": sys.argv[5],
    "providerCallsExecuted": int(sys.argv[6]),
}, sort_keys=True))
PY
}

if run_step current_user current-user; then
  :
else
  code=$?
  emit_failure AUTH_FAILED current-user "$code"
  exit 21
fi

if ! python3 - "$tmp/current_user.json" <<'PY'
import json, sys
value=json.load(open(sys.argv[1], encoding="utf-8"))
assert isinstance(value, dict) and value.get("id") not in (None, "")
PY
then
  emit_failure AUTH_FAILED current-user-json 0
  exit 21
fi

if run_step guilds guilds; then
  :
else
  code=$?
  emit_failure ACCESS_FAILED guilds "$code"
  exit 22
fi

if ! python3 - "$tmp/guilds.json" "$GUILD_ID" <<'PY'
import json, sys
items=json.load(open(sys.argv[1], encoding="utf-8"))
target=sys.argv[2]
assert isinstance(items, list)
assert any(isinstance(x, dict) and str(x.get("id")) == target for x in items)
PY
then
  emit_failure ACCESS_FAILED target-guild 0
  exit 22
fi

if run_step channel channel --channel-id "$CHANNEL_ID"; then
  :
else
  code=$?
  emit_failure ACCESS_FAILED channel "$code"
  exit 22
fi

if ! python3 - "$tmp/channel.json" "$GUILD_ID" "$CHANNEL_ID" <<'PY'
import json, sys
value=json.load(open(sys.argv[1], encoding="utf-8"))
guild_id, channel_id=sys.argv[2:]
assert isinstance(value, dict)
assert str(value.get("id")) == channel_id
actual=value.get("guildId")
assert actual is None or str(actual) == guild_id
PY
then
  emit_failure ACCESS_FAILED target-channel 0
  exit 22
fi

if run_step messages messages --channel-id "$CHANNEL_ID" --limit "$LIMIT"; then
  :
else
  code=$?
  emit_failure DIRECT_READ_FAILED recent-history "$code"
  exit 23
fi

message_meta="$(python3 - "$tmp/messages.json" "$CHANNEL_ID" "$LIMIT" <<'PY'
import json, sys
items=json.load(open(sys.argv[1], encoding="utf-8"))
channel_id=sys.argv[2]
limit=int(sys.argv[3])
assert isinstance(items, list)
assert len(items) <= limit
for item in items:
    assert isinstance(item, dict)
    assert str(item.get("channelId")) == channel_id
selected=""
if items:
    selected=str(items[0].get("id") or "")
print(json.dumps({"count": len(items), "selectedMessageId": selected}))
PY
)" || {
  emit_failure DIRECT_READ_FAILED recent-history-json 0
  exit 23
}

message_count="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["count"])' "$message_meta")"
selected_message_id="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["selectedMessageId"])' "$message_meta")"
exact_message_pass=false

if [[ -n "$selected_message_id" ]]; then
  if run_step exact_message message --channel-id "$CHANNEL_ID" --message-id "$selected_message_id"; then
    :
  else
    code=$?
    emit_failure DIRECT_READ_FAILED exact-message "$code"
    exit 23
  fi
  if ! python3 - "$tmp/exact_message.json" "$CHANNEL_ID" "$selected_message_id" <<'PY'
import json, sys
value=json.load(open(sys.argv[1], encoding="utf-8"))
channel_id, message_id=sys.argv[2:]
assert isinstance(value, dict)
assert str(value.get("id")) == message_id
assert str(value.get("channelId")) == channel_id
PY
  then
    emit_failure DIRECT_READ_FAILED exact-message-json 0
    exit 23
  fi
  exact_message_pass=true
fi

gateway_operation=""
if run_step gateway channel-threads --channel-id "$CHANNEL_ID"; then
  gateway_operation="channel-threads"
else
  if run_step gateway_fallback members --guild-id "$GUILD_ID" --limit 10; then
    gateway_operation="members"
  else
    emit_failure GATEWAY_FAILED gateway-required-operation 0
    exit 25
  fi
fi

status="PASS_AUTHENTICATED_SMOKE"
exit_code=0
if [[ "$exact_message_pass" != true ]]; then
  status="PARTIAL_NO_MESSAGE_FOR_ROUNDTRIP"
  exit_code=24
fi

python3 - "$status" "$GUILD_ID" "$CHANNEL_ID" "$message_count" "$selected_message_id" "$gateway_operation" "$provider_calls" <<'PY'
import json, sys
print(json.dumps({
    "schemaVersion": 1,
    "kind": "ordivon.workstation.discord-authenticated-smoke",
    "status": sys.argv[1],
    "guildId": sys.argv[2],
    "channelId": sys.argv[3],
    "recentMessageCount": int(sys.argv[4]),
    "selectedMessageId": sys.argv[5] or None,
    "exactMessageRoundTrip": bool(sys.argv[5]),
    "gatewayOperation": sys.argv[6],
    "providerCallsExecuted": int(sys.argv[7]),
}, sort_keys=True))
PY
exit "$exit_code"
