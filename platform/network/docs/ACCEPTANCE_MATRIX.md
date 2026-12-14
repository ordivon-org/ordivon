# Generic Network acceptance matrix

Acceptance is capability-based rather than round-based.

| Capability | Evidence | Current local standing |
|---|---|---|
| IPv4 | forced IPv4 HTTPS | PASS |
| IPv6 | forced IPv6 HTTPS | PASS |
| DNS A / AAAA | UDP/TCP queries | PASS |
| Address-family fallback | preferred family unavailable in deterministic local origin | PASS both directions |
| HTTP/1.1 | proxied request with negotiated version assertion | PASS |
| HTTP/2 | proxied request with negotiated version assertion | PASS |
| Long flow | deterministic local 5 MB origin through isolated sing-box proxy, exact size + SHA-256 | PASS |
| Concurrency | parallel proxied external requests | PASS |
| External egress observation | one valid public IP observation through live proxy | PASS |
| UDP/QUIC | HTTP/3 through isolated TUN/netns | PASS |
| DNS partial failure | one upstream unavailable | PASS UDP/TCP |
| DNS all-upstream failure | uncached/expired query returns SERVFAIL | PASS |
| DNS recovery | upstream returns without dnsproxy restart | PASS |
| Observability | Blackbox IPv4/IPv6/A/AAAA/TCP + Prometheus | PASS |
| L4 fault injection | Toxiproxy | PASS |
| Local topology | netns + veth | PASS |
| Whole-platform cold start | stop/start target + functional readiness | PASS |
| Process recovery | kill live sing-box and observe systemd recovery | PASS |
| WSL reboot recovery | paired WSL boots + live verification before repair | Not witnessed by `accept:local` |
| Control-plane independence | R0 stopped while Runtime/Cloudflare remain healthy | PASS |
| Packet delay/loss/reorder | tc/netem on standard-Linux KVM reference | PASS on reference Linux |
| Full topology fidelity | containerlab two-node Linux topology + data-link reachability | PASS on reference Linux |
| Kernel WireGuard differential | kernel WG lifecycle vs direct wireguard-go TUN/UAPI lifecycle | PASS on reference Linux |

A target restart or process recovery stays inside the same WSL boot.
For a separate reboot acceptance, an observer outside the distro must retain
the distro identity, source revision and kernel boot ID with a successful
`task core:verify` **before** the boundary. After a naturally occurring
WSL restart, observe a different kernel boot ID on the same distro and
source, and run `task core:verify` before any converge, start or repair.
If that ordering cannot be established, the cross-boot result is not
witnessed. A Windows host reboot with distro autolaunch is a separate
Workstation obligation. Historical reports are not reissued as new evidence.

## Public task entry points

```text
task core:validate
task core:verify
task core:converge

task accept:source
task accept:live
task accept:local
```

Provider and consumer acceptance use their own namespaces and are not generic graduation prerequisites.

### N03 ProbeEvidence: scoped, time-indexed Prometheus observation

The generic core and process-recovery acceptance reuse one native jq
\`prometheus-singbox-sample.sh\` predicate: exactly one successful Prometheus
instant-vector API response must include
\`probe_success{job="blackbox-singbox",instance="127.0.0.1:28080"} == 1\`
with a numeric sample timestamp. Generic readiness demands a sample no
more than 20 seconds old; process recovery requires a sample generated
**after** the recovered process was observed. A historical scrape, the
wrong job/metric/target, a malformed body or API error cannot witness
present success.

This repairs an abstraction-to-observation gap: the old free-text
\`"value" ... "1"\` match accepted unrelated or stale values. Native
\`tests/test_prometheus_singbox_witness.py\` checks actual Bash consumers
with fake external effects, including a post-restart temporal
counterexample. This is bounded evidence about **the Prometheus witness**
only, not a proof of DNS, all IP families, semantic goal success or a
live deployed Network path. The real proxy and Blackbox acceptance
checks remain separate mandatory consumers.

## Evidence projection

`evidence/current-capabilities.json` is a generated acceptance projection, not hand-authored authority.

The local authority path is:

```text
task accept:local
  → every generic source/live acceptance gate passes
  → scripts/capability-report.py write-local
  → evidence/current-capabilities.json
```

The report records:

- the acceptance entry point;
- acceptance timestamp;
- source Git revision;
- a content+mode fingerprint over generic Task/config/systemd/acceptance/evidence-generator inputs;
- a stable platform fingerprint (OS, architecture, kernel release, WSL classification).

`task evidence:verify-local` fails if the checked-in report no longer matches the generic source or current platform. This prevents a historical PASS document from silently remaining current after behavior-defining files or the execution kernel change.


## Standard-Linux reference authority

The current reference standing is **STANDARD_LINUX_REFERENCE_GRADUATED**. The authority record is `evidence/reference-linux-20260912.json`. Local WSL evidence and standard-Linux reference evidence are intentionally separate projections: WSL proves the real workstation path; KVM reference Linux proves kernel capabilities unavailable to WSL.
