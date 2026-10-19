# Ordivon Network E2E

Network E2E composes mature networking mechanisms and proves that the resulting path satisfies a workload requirement. It is not a custom network stack or a universal network controller.

## Model

```text
Requirement
  → classify network problem
  → select mature mechanism
  → compose an isolated realization
  → falsify failure modes
  → emit evidence
```

The generic live platform is intentionally small:

```text
network-v2-r0.target
├─ dnsproxy           DNS carrier, A/AAAA, parallel upstreams, cache
├─ sing-box           dual-stack mixed proxy data plane
├─ blackbox_exporter  functional probes
└─ Prometheus         evidence time series
```

`network-v2-r0.target` is the stable live unit name. The historical `r0` token is retained only to avoid an unnecessary service-identity migration.

## Repository boundaries

```text
config/        generic live configuration
systemd/       generic live lifecycle
acceptance/    generic capability acceptance
capabilities/  optional reusable mechanisms such as WireGuard/failover
providers/     provider-specific profiles and evidence
consumers/     consumer-specific policy and migration artifacts
history/       archived evolution/round evidence
docs/          current architecture, decisions and acceptance matrix
evidence/      current capability standing
```

Generic core tasks do not depend on provider or consumer profiles.

## Public workflow

```text
# Source/config validation
task core:validate

# Verify the currently installed live generation
task core:verify

# Isolated generic tests without live convergence
task accept:source

# Revalidate current live lifecycle/protocol/resilience
task accept:live

# Full local WSL graduation
task accept:local
```

Optional provider and consumer surfaces use their own namespaces, for example `provider:surfshark:*`, `consumer:finance:*`, and `consumer:discord:*`. The Discord consumer lives under `consumers/discord/` and provides scoped provider egress without owning Discord credentials. These surfaces are not generic Network graduation prerequisites.

## Current standing

Last accepted WSL evidence standing: **LOCAL_WSL_GRADUATED**.

That label is historical acceptance evidence, not unconditional present-tense readiness. Current readiness must be re-established with `task evidence:verify-local`; source, kernel, or platform drift makes the checked-in capability projection stale and callers must fail closed or requalify the affected route.

The last accepted local evidence proved:

- IPv4 and IPv6;
- A/AAAA DNS over UDP/TCP;
- bidirectional address-family fallback;
- HTTP/1.1 and HTTP/2;
- long-flow and concurrent traffic;
- isolated TUN TCP + UDP/QUIC/HTTP3;
- DNS partial failure, all-upstream fail-closed behavior, cache expiry and recovery;
- Blackbox + Prometheus evidence;
- Toxiproxy L4 faults;
- netns/veth topology;
- process recovery and whole-platform cold start;
- a real 2026-09-12 WSL instance reboot recovery witness, retained as historical evidence rather than requalified by every `accept:local` run;
- control-plane independence while the generic R0 data plane is stopped.

The last accepted Standard-Linux reference run is retained as historical evidence, not present-source qualification:

- 2026-09-12 `tc/netem` packet loss plus delay/reorder: historical PASS;
- containerlab two-node data topology: historical PASS;
- kernel WireGuard initial/failure/recovery: historical PASS;
- direct userspace `wireguard-go` initial/failure/recovery: historical PASS;
- kernel-vs-userspace WireGuard differential: historical PASS.

That run used a clean Arch Linux KVM base plus a disposable qcow2 overlay. Its evidence predates current source-fingerprint binding, so present source requires a fresh `task reference:linux:accept` on an eligible standard-Linux runner before the reference lane may be called current again.

Windows-host reboot plus WSL auto-launch belongs to Workstation/bootstrap. Consumer cutover and legacy retirement belong to consumer migration.

See `docs/ARCHITECTURE.md`, `docs/DECISION_MATRIX.md`, `docs/ACCEPTANCE_MATRIX.md`, and `evidence/current-capabilities.json`.

## Evidence and reference fidelity

A full `task accept:local` run now generates a local capability candidate only after all local acceptance gates pass. `task evidence:verify-local-candidate` checks that uncommitted candidate against current source/platform semantics. `task evidence:verify-local` is stricter: it accepts only the canonical checked-in report carried by a dedicated evidence-only commit whose parent is the report's exact `sourceRevision`. The Network router consumes only that committed-current verification path. Historical one-off evidence is preserved separately and is not silently promoted by a later refresh.

Cross-platform kernel fidelity is expressed separately under `reference/linux/`. A 2026-09-12 isolated KVM run remains historical evidence; current source is not reference-qualified until `task reference:linux:accept` is replayed on a dedicated non-WSL self-hosted runner labelled `network-e2e`. The checked-in GitHub Actions workflow remains a replay contract until this repository is attached to an appropriate Git remote/runner.
