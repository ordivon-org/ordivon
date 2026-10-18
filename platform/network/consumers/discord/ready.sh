#!/usr/bin/env bash
set -euo pipefail

target=network-v2-discord.target
service=network-v2-discord-egress.service
proxy=http://127.0.0.1:19981

for _ in $(seq 1 120); do
  if systemctl is-active --quiet "$target" \
    && systemctl is-active --quiet "$service" \
    && ss -ltn '( sport = :19981 )' | grep -q '127.0.0.1:19981'; then
    break
  fi
  sleep 0.25
done

systemctl is-active --quiet "$target"
systemctl is-active --quiet "$service"
ss -ltn '( sport = :19981 )' | grep -q '127.0.0.1:19981'

gateway=$(curl -4 -sS --proxy "$proxy" \
  --connect-timeout 6 --max-time 15 \
  https://discord.com/api/v10/gateway)
gateway_url=$(printf '%s' "$gateway" | jq -r '.url // empty')
test "$gateway_url" = "wss://gateway.discord.gg"

set +e
curl -4 -sS -o /dev/null --proxy "$proxy" \
  --connect-timeout 2 --max-time 5 https://example.com/ >/dev/null 2>&1
unknown_rc=$?
set -e
test "$unknown_rc" -ne 0

printf '%s\n' '{"schemaVersion":1,"kind":"ordivon.network-v2.discord-readiness","standing":"READY","proxy":"http://127.0.0.1:19981","gatewayDiscovery":"PASS","gatewayHost":"gateway.discord.gg","unknownDestination":"REJECTED","directFallback":false,"credentialMaterialized":false}'
