# Ordivon Workstation E2E v2

Workstation E2E v2 is the external-first execution-node operations, desired-state, inventory, realization, and composition layer. The former Operations v2 implementation is this Workstation v2 implementation; Operations is no longer a separate owner. It does **not** implement a second monitoring platform, scheduler, service supervisor, backup engine, incident manager, inventory database, policy engine, or infrastructure state engine.

## Core rule

Use mature upstream systems for generic operations capability. Keep Ordivon code only where an owner-specific semantic verdict, exact evidence binding, or Runtime execution-truth handoff cannot be delegated without losing meaning.

## Selected responsibility map

- host/service lifecycle: systemd + Podman/Quadlet
- host desired state: Ansible
- external infrastructure desired state: OpenTofu
- durable workflow: Temporal (generic substrate only; the retired Research v1 campaign worker is not part of the current Research path)
- integration edge: n8n (rootless Podman/Quadlet, official digest-pinned OCI images + external task runners)
- execution truth: Ordivon Runtime
- metrics: Prometheus + node_exporter
- black-box probing: Gatus
- telemetry semantics/protocol: OpenTelemetry
- logs: journald -> Vector -> Loki
- visualization: Grafana
- alert routing: Alertmanager-compatible Prometheus alerting path
- generic host facts: osquery; native package/application inventory: pacman + WinGet/Windows uninstall registry; on-demand standard SBOM: Syft
- PostgreSQL backup/PITR: pgBackRest
- secrets-at-rest: SOPS + age
- policy-as-code: OPA
- vulnerability/config/secret scanning: Trivy
- dependency update automation: Renovate
- load testing: k6 when admitted
- deterministic network fault injection: Toxiproxy
- maintained Cloudflare Edge provider: `providers/cloudflare/` (provider source/install/service realization only; remote Cloudflare state and consumer semantics remain externally owned)
- Discord Agent read surface: `workstation/discord_user_provider.py` + `discord_agent_api.py`; operations/currentness start at `docs/DISCORD_PROVIDER_OPERATIONS_R1.md` and `docs/DISCORD_AGENT_API_R1.md`

## Discord Agent read currentness

For user-account Discord reads, start from [`docs/DISCORD_PROVIDER_OPERATIONS_R1.md`](docs/DISCORD_PROVIDER_OPERATIONS_R1.md), then use [`docs/DISCORD_AGENT_API_R1.md`](docs/DISCORD_AGENT_API_R1.md) for DIRECT / INDEXED / AUTO access and [`docs/DISCORD_CANONICAL_ARCHIVE_R1.md`](docs/DISCORD_CANONICAL_ARCHIVE_R1.md) for archive semantics. The older [`docs/N8N_DISCORD_RESEARCH_V0.md`](docs/N8N_DISCORD_RESEARCH_V0.md) is bot-only historical continuity, not the current user-read authority.

## Non-goals

Workstation v2 MUST NOT become:

1. a second Runtime;
2. a second Temporal scheduler;
3. a semantic truth owner for Research, Finance, Network, Host, Security, Media, Game, or other domain E2Es;
4. a wrapper around an upstream tool merely to rename its concepts with Ordivon terminology;
5. a universal `health = green/red` oracle.

## Agent interpretation rules

- A file living under `platform/workstation/` does not transfer semantic authority to Workstation.
- A declaration is not proof of current physical availability; an available binding is not task authorization.
- Runtime Job/Attempt success is physical execution evidence, not consumer-domain success.
- Provider source/install/service maintenance does not transfer provider-native remote truth.
- Migration records and dated inventory snapshots are historical evidence, not live node-state probes.
- `workstation:ci` is portable/queue-safe verification; `workstation:verify` additionally checks current node consequences.

The concise authority and currentness contract is in `docs/authority.md`.

## Retained Ordivon residual

Only four classes of custom behavior are expected to survive migration:

1. **Evidence binding** — bind an observation/action to exact source, policy, binary/config identity, Runtime Job/Attempt, time, and artifact/evidence digest when that binding matters.
2. **Node-local realization/binding** — resolve a caller-selected local software/device/provider declaration to the exact current materialization without selecting its domain meaning.
3. **Owner-verification handoff** — preserve and hand off the exact physical evidence/readback needed by the natural owner; that owner, not Workstation, decides whether restored bytes or a mechanically healthy service are semantically usable.
4. **Cross-E2E handoff contracts** — explicit transfer between desired state, physical realization, Runtime execution truth, and owner verdict.

See `docs/ARCHITECTURE.md` and `docs/MIGRATION_R1.md`.

## Maintained provider implementations

Workstation v2 may physically maintain a concrete provider implementation when there is a real local operational lifecycle to own: source upgrades, installation, systemd realization, policy/config materialization, rollback tooling, and health/SLO plumbing. This does **not** transfer provider-native remote truth or consuming-domain semantics into Workstation v2.

The first retained provider is [`providers/cloudflare/`](providers/cloudflare/), absorbed on 2026-09-13 from the short-lived standalone `ordivon-cloudflare-provider` extraction. Cloudflare remains authoritative for Worker/R2/request/receipt state; callers remain authoritative for intent, authorization, and semantic verification.

## Shared PostgreSQL backup substrate

Workstation v2 owns only the generic node-operational substrate for the shared PostgreSQL service: Ansible desired state, packaged PostgreSQL, pgBackRest configuration/PITR, and the systemd backup timer. Consumer schemas, database meaning, migration admission, and restored-state semantic acceptance remain with Host/Research/Finance/other data owners. Routine Workstation v2 convergence never restarts PostgreSQL implicitly when `postgresql_alter_system` reports a restart requirement.

## Local host / WSL substrate

Workstation v2 owns generic host desired-state for systemd manager limits, coredump policy, the disabled `systemd-homed` lifecycle on this non-homed node, and the bounded WSL settings used by this node. WSL INI files are managed key-by-key rather than replaced wholesale: unknown or separately owned entries such as the current custom `kernel=` path remain untouched. Applying bytes does not activate a new WSL generation; distribution shutdown/restart is a separate explicit operation boundary.

## Retired legacy Workstation recovery

The old Workstation Restic recovery generation, Finance owner-capsule backup, timers, installers, and associated storage were destructively retired on 2026-10-15. They are not current capabilities. Shared PostgreSQL pgBackRest remains separate.

## Standards-first integration composition

The integration edge is **n8n**, deployed by Workstation v2 as a rootless Podman/Quadlet pod using official digest-pinned OCI images and external task runners. Temporal remains the durable-workflow authority and Ordivon Runtime remains the physical-execution authority. Cross-system event envelopes use CloudEvents 1.0; asynchronous contracts use AsyncAPI; reliable database-to-event handoff uses the Transactional Outbox pattern; synchronous HTTP APIs use OpenAPI only where a real API exists. n8n host-execution nodes are explicitly excluded so integration workflows cannot bypass Runtime. See `docs/STANDARDS_FIRST_COMPOSITION.md` and `contracts/`.
