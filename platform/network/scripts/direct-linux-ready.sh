#!/usr/bin/env bash
set -euo pipefail

PROXY=http://127.0.0.1:28080
DNS_HOST=127.0.0.1
DNS_PORT=25353
BLACKBOX=http://127.0.0.1:29115

for unit in   network-v2-r0.target   network-v2-dnsproxy.service   network-v2-singbox.service   network-v2-blackbox.service   network-v2-prometheus.service; do
  /usr/bin/systemctl is-active --quiet "$unit"
done

dns_a=$(/usr/bin/dig +time=2 +tries=1 @"$DNS_HOST" -p "$DNS_PORT" example.com A +short | /usr/bin/sed '/^$/d' | /usr/bin/head -n 1)
dns_aaaa=$(/usr/bin/dig +time=2 +tries=1 @"$DNS_HOST" -p "$DNS_PORT" example.com AAAA +short | /usr/bin/sed '/^$/d' | /usr/bin/head -n 1)
test -n "$dns_a"
test -n "$dns_aaaa"

proxy_http=$(/usr/bin/curl --fail --silent --show-error   --proxy "$PROXY"   --connect-timeout 3 --max-time 8   -o /dev/null -w '%{http_code}'   https://example.com/)
test "$proxy_http" = "200"

probe_ipv4=$(/usr/bin/curl -fsS "$BLACKBOX/probe?module=http_2xx_ipv4&target=https://example.com/" | /usr/bin/awk '/^probe_success / {print $2}')
probe_ipv6=$(/usr/bin/curl -fsS "$BLACKBOX/probe?module=http_2xx_ipv6&target=https://example.com/" | /usr/bin/awk '/^probe_success / {print $2}')
test "$probe_ipv4" = "1"
test "$probe_ipv6" = "1"

printf '{"schemaVersion":1,"kind":"ordivon.network-v2.direct-linux-readiness","standing":"READY","proxy":"%s","dns":"%s:%s","proxyHttp":%s,"ipv4Probe":"PASS","ipv6Probe":"PASS"}\n'   "$PROXY" "$DNS_HOST" "$DNS_PORT" "$proxy_http"
