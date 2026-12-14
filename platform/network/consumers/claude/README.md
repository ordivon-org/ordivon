# Claude Code consumer profile

This consumer projects a dedicated Claude Code egress authority over the already-running Gluetun-owned shared Surfshark WireGuard carrier. It does not own the provider tunnel and does not create a second WireGuard session.

## Boundary

- Host listener: `127.0.0.1:19481` (HTTP proxy).
- Namespace listener: `127.0.0.1:19480` inside `nv2-browserless-prod`.
- Carrier: shared physical Gluetun-owned Surfshark WireGuard; Browserless target remains the mode-neutral client network namespace substrate.
- DNS: Browserless namespace DNS, IPv4-only.
- Direct fallback: forbidden.
- Destination policy: the proxy forwards through one `provider-carrier` outbound, not a destination allowlist. The six domains in `config/authority.json` describe first-party services; they are not sing-box route rules. See [the route and outbound](config/sing-box.json).

This is a routing contract, not permission to use an account, connector or third-party service. An independent HTTPS origin can be reached through the proxy without giving the isolated client a direct Internet route.

This consumer is a network authority only. Claude process identity, timezone/locale projection, filesystem projection, foreground/background convergence and OAuth browser isolation belong to separate Claude privacy/runtime owners.

## Evidence and native acceptance

The [readiness check](ready.sh) samples the Anthropic API, installer redirect and an independent public HTTPS origin through the client proxy. A proxy CONNECT alone does not pass: the check requires TLS and an accepted origin response. It separately checks the client namespace's routes and a direct request. `TRANSPORT_READY` is not proof that a Claude process used this path.

`consumer:claude:verify` also runs the [carrier witness](../../acceptance/egress/live-carrier-witness.py). It checks forwarding and origin completion for two HTTPS samples. For the other port and IP literals it checks a forwarding attempt, not origin availability. None of these samples proves universal DNS/IPv6 coverage or account eligibility.

## Client process and timezone evidence boundary

Network validates the dedicated proxy, not a running Claude Code PID. Its
consumer:claude:verify composes exact source/deployed bytes, the no-direct-route
client namespace, sampled HTTPS, observed carrier forwarding, and
process continuity. None of these certifies a signed-in account, region
eligibility, the actual Claude Code launch, or background worker inheritance.

The general Linux development shell can use the shared Gluetun HTTP proxy
10.252.246.2:19680. That is **not** the Claude-specific client proxy at
10.252.247.1:19482 in nv2-claude-client, nor the loopback host relay
127.0.0.1:19481. A plain host-shell Claude invocation does not inherit
Claude-specific routing solely because HTTPS_PROXY is set. Workstation and
Harness own the process startup identity and tool worker decomposition;
Network owns the verified dedicated egress policy.

Evidence needed for a real Claude Code consumer:

1. Attribute the actual executable SHA, running PID and start time. Verify
   its /proc/PID/ns/net is the intended Claude client namespace; if no live
   process exists, report PROCESS_BOUND=UNKNOWN, never PASS.
2. Redact all credentials and tokens. Inspect only effective proxy target,
   NO_PROXY bypass semantics and any explicitly configured LLM gateway.
   Claude Code checks lowercase https_proxy before uppercase HTTPS_PROXY,
   then lowercase http_proxy and uppercase HTTP_PROXY. A generic inherited
   lowercase variable can silently supersede the intended upper-case proxy.
   ANTHROPIC_BASE_URL chooses an LLM API/gateway, **not** an HTTP forward proxy.
3. Keep the existing native Network task as transport and independent
   upstream forwarding evidence; maintain explicit sampled IPv4 HTTPS, DNS,
   IPv6 and process-memory evidence limitations. Do not infer runtime use from
   curl-only tests, nor policy denial merely from CONNECT=200 then TLS close.
4. For long-lived Claude Code background sessions, confirm configuration in
   the actual supervisor/worker. Shell-only exports and PATH wrappers are
   insufficient for all worker modes; follow the documented settings env
   precedence and processWrapper integration under Workstation/Harness.
5. The readiness samples do not test enterprise SSO, hosted MCP connectors,
   browser bridges, registries or telemetry. Verify the specific application
   operation before reporting it as working.
6. Record host UTC synchronization, physical provider egress observation,
   process timezone and locale as different facts. Do not use a timezone-IP
   equivalence score, alter the OS timezone to masquerade as another region,
   or treat network success as Anthropic supported-region approval.
   Authentication and account eligibility remain the provider's authority.

References (living external contracts):
https://code.claude.com/docs/en/network-config
https://code.claude.com/docs/en/settings
https://code.claude.com/docs/en/legal-and-compliance
https://privacy.claude.com/en/articles/11186740-does-claude-use-my-location
