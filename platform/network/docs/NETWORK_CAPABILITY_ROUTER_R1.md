# Network Capability Router R1

The Network Capability Router is a read-only pre-execution planner. Callers provide explicit
NetworkRequirement features; the router does not infer requirements from natural language.

Current routes:

- direct-linux-v1: current Network v2 core/direct Linux path, admitted only when the source-bound
  direct readiness owner proves the target plus core services, DNS A/AAAA, real HTTPS proxy traffic,
  and live IPv4/IPv6 probes. Target-active alone is not readiness.
- provider-egress-v1: semantic shared provider-egress through the current compatibility carrier; the
  installed readiness owner must be byte-identical to its declared source helper before live READY is consumed,
  and the consumer namespace must have no IPv4 or IPv6 default route before the route may claim fail-closed.
- windows-real-chrome-projected-v1: projected cross-OS/browser-egress route whose installed readiness owner
  must be byte-identical to its declared source helper and whose declared provider-egress route dependency must
  also be READY; the route grants neither browser-control authority nor provider-effect authority.
- isolated-tun-v1: full-IP/UDP/QUIC isolated TUN route, admitted only when its committed qualification
  evidence is bound to the current kernel.

The router grants no Network authority and no ProviderEffect authority. A selected route is only a
current compatibility/readiness projection. Historical PASS evidence is not current readiness: an
evidence-bound route becomes QUALIFICATION_STALE when its platform kernel binding no longer matches
the observed kernel.

This is intentionally not a network controller, network DSL, credential materializer, or effect
dispatcher.

A readiness owner failure is isolated to that candidate. Launch errors, timeouts, or other route-local
probe exceptions become `READINESS_PROBE_ERROR` for that route; the planner still evaluates other
eligible candidates. If an explicitly requested route is the failing route, the result is
`HOLD_NO_READY_ROUTE`, not an unhandled planner exception.
