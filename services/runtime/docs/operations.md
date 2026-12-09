---
schema_version: 1
id: runtime.operations
title: Runtime Operations
type: operations
profile: engineering
lifecycle: active
source_role: canonical
visibility: public
owners:
  - ordivon-runtime
audience:
  - operator
  - builder
  - agent
updated: 2026-11-18
summary: Canonical deployment, health, capacity, Workspace lifecycle, reclaim, rollback, and operational verification contract.
evidence_status: verified
readiness: READY
applies_to:
  - ordivon-runtime
related:
  - runtime.model
  - runtime.recovery
  - runtime.authority
---
<!-- cspell:words aria2c hyperfine libexec nocapture nonselected rclone rsync toplevel -->

# Runtime Operations

## Installed backend selection (safety-critical)

**Observed 2026-11-18:** the connected Linux `ordivon-runtime.service` runs the **PostgreSQL-native** `ordivon-runtime-pg` server; the native Windows R6 candidate remains independently qualified and is **not** an accepted PG-only Runtime Writer. Before applying any command in this document, verify the live `runtime.describe`, installed service `ExecStart`, actual Registry backend, deployed executable digest, and original consumer evidence. Commands below with `--database .../registry.sqlite3`, `transactional-runtime` or the legacy `ordivon-runtime-reclaim`/`ordivon-runtime-lifecycle` operators describe **SQLite-backed source/legacy installations**, not the current Linux PG deployment. Linux PG Workspace cleanup uses the installed `ordivon-runtime-pg-reclaim` contract and must retain its original owner/consumer safeguards.

The source package's periodic timer is **not** proof of live automation. At this observation the Linux `ordivon-runtime-lifecycle.timer` was `disabled/inactive`, deliberately pending full original Harness Run / Workspace-claim release qualification. Never enable it or invoke a destructive sweep merely because this page describes packaged cadence or four-hour retention. Preserve dirty, ignored-output and unaccepted Artifact consumers. See the [operator guide](guides/operator-runtime.md) and [Agent consumer guide](guides/agent-runtime.md); Source, Installed, and Consumer acceptance are separate states.

## Scope

This document owns the operational path for local deployment, health inspection, capacity acceptance, Workspace lifecycle, reclaim, cache hygiene, rollback, and contained-local acceptance.

Runtime operations stop at physical execution and Workspace state. They do not assess Host Task completion, resume a Harness Run, invoke a Provider, or decide whether domain evidence is sufficient. Use Host operations for Journal/CAS and Task reconciliation, and Harness operations for Assignment/Run recovery.

## Normal operation

Operate through the receipted service, bounded health path, configured lifecycle timers, explicit Workspace ownership, and the canonical deployment scripts described below. Frequent automation should use the fast health path rather than maintenance scans.

## Failure detection

Treat unhealthy service state, unresolved Registry conditions, held reservations, orphan directories, dirty or active Workspaces, digest mismatches, failed cache cleanup, and deployment-receipt mismatch as explicit operational signals rather than inferred success.

## Recovery

Recover through Runtime reconciliation, documented repair or quarantine paths, explicit Workspace close/reclaim operations, and receipt-bound Git rollback. Never delete live state or redispatch ambiguous work as a substitute for diagnosis.

## PostgreSQL backup recovery: verified isolated consumer path

Prefer the already installed **pgBackRest + PostgreSQL 18**, not a new backup
registry or a repeated logical-`pg_restore` rebuild of every Host search GIN
index. As of 2026-11-15, production stanza `ordivon` had seven retained full
backups. A fresh, never-used `/var/tmp` target recovered with pgBackRest
`--type=immediate` in 59.6 seconds, and the isolated PostgreSQL server reached
read-only SQL in another 10.8 seconds. These are measured trial durations,
**not an end-to-end failover RTO or current-data RPO**.

For an operator-owned isolated drill: confirm an adequate free-space budget,
create and chown a distinct empty PGDATA and private Unix-socket directory,
and inspect `pgbackrest info` as the PostgreSQL service user. Run existing
`pgbackrest --stanza=ordivon --pg1-path=/isolated/pgdata --type=immediate restore`. Start the restored server using its **restored**
`postgresql.conf`, an isolated socket and unique port, and no TCP listener.
Crucially, retain recovery-critical source settings: the initial drill
failed because its `max_connections=12` was below the primary WAL's `100`.
With `max_connections=100` the original native PostgreSQL 18 WAL archive
restored to consistency, `pg_is_in_recovery()` returned true, and read-only SQL
confirmed Host 21, Harness 6 and Linux Runtime 16 application tables.
Never disable authentication or expose the drill's socket to other users.

Use native `pg_ctl -w stop`, then remove **only the verified exact drill
directory** after checking no postmaster remains. Preserve failure logs until
classified. An `immediate` recovery pauses at the earliest consistent point.

A separate **time-target PITR** drill (2026-11-15) reused pgBackRest with
`--type=time --target="2026-11-15 12:00:00+08" --target-action=pause`
on a fresh isolated PGDATA. PostgreSQL 18 stopped *before* a commit at
12:00:00.537749+08 and confirmed `pg_is_wal_replay_paused()=true`; the last
replayed transaction was at 11:59:51.582089+08. Read-only SQL confirmed the
same Host 21, Harness 6, Linux Runtime 16 application tables. **Count all
non-system schemas**, not just `public`, or Runtime/Harness may falsely appear
empty. Restore and isolated boot took 59.58 and 10.69 seconds respectively,
excluding target replay and SQL checks.

These drills prove selected backup/WAL/SQL recovery only, **not** current-time
RPO, writer promotion, application-level correctness, external Agent effects
or a failover service switch. Those require separate real-consumer acceptance.
Production PGDATA, original WAL repository, qualified Runtime epoch and other
Agents' Workspaces are untouched.

## PostgreSQL Runtime recovery branch qualification (source candidate)

The opt-in PostgreSQL-native Runtime has TWO distinct conditions in its
existing operator-owned _stage_control table. The source record retains
state=QUALIFIED_WRITER, exact source SHA-256, promotion_allowed=true.
A second row has id=epoch, state=QUALIFIED_EPOCH, promotion_allowed=true,
and a 64-character digest of source SHA-256, physical PostgreSQL system
identifier, and current WAL timeline ID. This adds no table, general
Registry, or automatic promotion path.

After ordinary restart on the same WAL timeline, the existing epoch record
remains valid. After PITR/archive recovery promotion onto a new timeline,
a restored source row alone is insufficient: Rust startup, Job admission,
dispatch and Workspace write gates must reject the old epoch. The producer
does not stamp or repair its own record; only an approved independent PG
operator may requalify a recovered branch AFTER reconciling provider effect
receipts and establishing that the old writers are fenced.

The operator first reads the CURRENT database physical identity using SQL:

    SELECT (SELECT system_identifier::text FROM pg_control_system()) AS system_id,
           (SELECT timeline_id FROM pg_control_checkpoint()) AS checkpoint_timeline,
           (SELECT left(pg_walfile_name(pg_current_wal_lsn()), 8)) AS live_wal_timeline_hex;

The last two timeline values must agree, otherwise leave admission denied.
For the exact approved source hash, let SOURCE, SYSTEM_ID and TLI denote the
readback values. Compute the record digest with Python 3's standard library,
exactly matching the pg_writer_epoch_digest Rust function:

    import hashlib
    source, system_id, timeline_id = SOURCE, SYSTEM_ID, int(TLI)
    epoch_digest = hashlib.sha256(
        f"ordivon-pg-writer-epoch-v1\0{source}\0{system_id}\0{timeline_id}".encode()
    ).hexdigest()

Only an operator-approved transaction may write this digest as the existing
_stage_control(id, state, source_sha256, promotion_allowed) row
('epoch','QUALIFIED_EPOCH',epoch_digest,true), preserving the separate source
authorization row. A missing/mismatched epoch refuses effects. The Runtime
application role must not have INSERT/DELETE or protected UPDATE authority
on this control table.

**Proof boundary:** (system_identifier,timeline_id,source) detects an old
qualification on a branched timeline, but is NOT a globally unique
incarnation or dual-writer lease. Independently cloned histories can
carry the same timeline number; PG snapshots can also roll back effect-ID
uniqueness. Keep the existing service/orchestrator single-writer and
provider-receipt fences. An epoch requalification does not prove external
effects did not occur, and a green scratch test does not install or
authorize a production PG Writer.

The no-production-write physical falsifier is
services/runtime/scripts/tests/pg_recovery_pitr_probe.py; Rust natural
consumers are in crates/ordivon-runtime-mcp/tests/pg_vertical.rs.
PostgreSQL source: https://www.postgresql.org/docs/18/continuous-archiving.html
and https://www.postgresql.org/docs/18/functions-info.html .

## Verification

Use service status, Runtime doctor and inspect commands, capacity acceptance, lifecycle receipts, contained-local acceptance, deployment manifests, and the repository test suite. The architecture is defined in [`runtime.md`](runtime.md), focused repair guidance is in [`recovery.md`](recovery.md), and exact command sequences and acceptance conditions follow in the detailed sections.

Operational tools are narrow wrappers around existing truth owners. They do not create a second deployment database, scheduler, Workspace lifecycle service, or Python-side interpretation of Runtime Registry tables. Registry-backed operator facts are projected by Rust Core through `ordivon-runtime-inspect`; physical SQLite backup/restore remains a separate storage operation.

## Prefer mature host utilities

Do not recreate mature file transfer, structured-data filtering, archive, media, PDF, database, GitHub, or benchmarking behavior in one-off Python or shell scripts. Use the installed host utility through `workspace.exec` or `workspace.execPlan` with an absolute executable and explicit arguments. Runtime owns admission, execution, observation, cancellation, evidence, and process state; the utility remains responsible for its own operation semantics.

The canonical Arch WSL workstation currently provisions the following additional utilities:

```bash
pacman -S --needed aria2 rsync yq hyperfine rclone
```

These packages are host capabilities, not mandatory Runtime server dependencies and not additional MCP Tools. Query their live paths and versions before a version-sensitive operation rather than copying version claims into durable documentation.

| Need | Preferred utility | Operational rule |
| --- | --- | --- |
| repository and text search | `/usr/bin/rg`, `/usr/bin/fd` | Prefer them over recursive `grep` and complex `find` expressions. |
| JSON and YAML inspection | `/usr/bin/jq`, `/usr/bin/yq` | Use jq-style queries. Do not rewrite comment- or formatting-sensitive YAML with `yq`; use a parser or an exact text patch. |
| ordinary API calls and small probes | `/usr/bin/curl` | Keep API requests and bounded health probes on `curl`; do not substitute a download manager for protocol-aware application calls. |
| large or interruption-prone HTTP downloads | `/usr/bin/aria2c` | Enable continuation and write to an explicit destination. Prefer this over custom retry loops and partial-file scripts. |
| local or SSH directory copying | `/usr/bin/rsync` | Preserve trailing-slash intent. Use `--dry-run` before any deletion-capable invocation; never add `--delete` by default. |
| remote or object-storage transfer | `/usr/bin/rclone` | Start with `copy` and verify with `check`. Treat `sync` as deletion-capable and require explicit target semantics. Installation does not configure a remote. |
| archive inspection and creation | `/usr/bin/7z`, `/usr/bin/bsdtar`, `/usr/bin/zstd` | Prefer mature format support over new `zipfile` or `tarfile` scripts unless product code genuinely requires a library API. |
| repeatable command benchmarks | `/usr/bin/hyperfine` | Use warmups and multiple runs; use `--shell=none` when shell behavior is not part of the measurement. |
| media inspection | `/usr/bin/ffprobe` | Request JSON output instead of parsing human-oriented FFmpeg logs. |
| PDF inspection and text extraction | `/usr/bin/qpdf`, `/usr/bin/pdfinfo`, `/usr/bin/pdftotext` | Use `qpdf --check` for structural validity and the Poppler tools for metadata or text. |
| SQLite physical administration and GitHub operations | `/usr/bin/sqlite3`, SQLite backup API, `/usr/bin/gh` | Use direct SQLite only for physical backup/restore/integrity operations. Runtime Registry semantics are consumed through `ordivon-runtime-inspect` projections rather than ad hoc queries; use the official GitHub CLI for GitHub operations. |

Typical invocations are intentionally thin:

```bash
/usr/bin/aria2c --continue=true --dir "$destination" --out "$name" "$url"
/usr/bin/rsync -aH --partial --info=progress2 "$source/" "$destination/"
/usr/bin/yq -r '.runtime.preferred' configuration.yaml
/usr/bin/hyperfine --warmup 3 --runs 10 --shell=none '/absolute/command'
/usr/bin/rclone copy "$source" remote:path
/usr/bin/rclone check "$source" remote:path
```

Do not add a Runtime wrapper or MCP projection merely to rename one of these commands. Add a narrow adapter only after repeated real failures show that callers cannot safely express the operation through explicit arguments, or when structured effect semantics must be enforced rather than merely documented.

## Encrypted credential provisioning

Runtime does not invent a secret store. Linux credential decryption is owned by systemd. Create one operator-only authority directory, encrypt each credential before placing it there, and configure only the authority root plus the authenticated Runtime principals allowed to use it. For a host-key-backed credential on a machine whose systemd credential key has already been initialized, a minimal provisioning flow is:

```bash
install -d -m 0700 /var/lib/ordivon/credentials/finance-provider
umask 077
printf '%s' "$PROVIDER_API_KEY" | systemd-creds encrypt \
  --with-key=host \
  --name=api_key \
  - \
  /var/lib/ordivon/credentials/finance-provider/api_key
unset PROVIDER_API_KEY
```

Do not put the plaintext in the Runtime environment file. Configure the authority itself in the Runtime environment file, for example:

```text
ORDIVON_CREDENTIAL_AUTHORITIES_JSON=[{"name":"finance-provider","root":"/var/lib/ordivon/credentials/finance-provider","allowedPrincipals":["principal:local-owner"]}]
```

`allowedPrincipals` is mandatory and non-empty. Runtime checks that authenticated principal before object resolution. `runtime.describe` intentionally exposes only the configured authority names. New credential-bound execution accepts only an authority name and credential name; systemd receives the Job-owned encrypted snapshot through `LoadCredentialEncrypted=` and exposes decrypted files below `CREDENTIALS_DIRECTORY`.

Rotation is replacement plus a new Runtime request identity: write a newly encrypted blob to the authority under the same logical credential name, then admit a new `workspace.execCredentialBoundTrusted` request. Replaying the old `clientRequestId` must return the historical Job/result without reopening the authority, even after Runtime restart. Durable terminal Jobs do not retain their encrypted snapshot; periodic Runtime reconciliation removes it without a secret-specific TTL.

Host-key encryption is a deployment choice, not a universal security claim. Verify the protection of `/var/lib/systemd/credential.secret` and its backing storage on the actual host. If policy requires TPM2-bound credentials, provision and qualify that systemd mode separately before claiming it; do not infer TPM protection from successful `systemd-creds encrypt --with-key=host`. Root and the service authority remain outside this confidentiality boundary.

## Resource receipt workload profiles

On Linux, a successful Runner may write `resource-receipt.json` beside `result.json`. Runtime treats receipt collection as best-effort so an unavailable counter does not reinterpret the execution result; when a receipt exists, Runtime strictly validates schema, Job/Attempt/launch-token identity, scope, and provider before registering it as an immutable `resource_receipt` Artifact. The R1 scope string remains `attempt_cgroup_including_runner`, but its exact semantics are a terminal pre-result snapshot: it includes Runner overhead and descendants observed up to sampling and does not claim the tiny post-sampling result-write/Runner-teardown tail or payload-only attribution.

CPU `usageUsec` is cumulative cgroup CPU time, not a CPU rate. Do not divide it by Job-list `durationMs`, step duration, or the resource request to infer utilization: those quantities do not establish the cgroup counter's measurement interval. Even the Runner result's elapsed time starts after request loading and does not establish the complete cgroup accounting interval. A CPU rate requires counter deltas and a matching elapsed interval for the same cgroup; without that evidence it is unknown. Memory peak is not a time average, and a peak above the requested memory is not by itself a hard-limit violation. Keep these observations separate from admission and reservation authority.

Workload profiling is deliberately read-side and non-authoritative. Export or otherwise materialize a caller-bounded set of receipt JSON files, then run:

```bash
python3 scripts/resource_workload_profile.py \
  --expected-attempts 250 \
  --max-files 1000 \
  /path/to/receipt-export
```

The script scans only explicitly supplied files/directories, fails closed when the file bound is exceeded or a candidate receipt violates the R1 identity/value contract, and emits deterministic JSON with unique-Attempt receipt count, P50/P95/P99 CPU usage, memory peak, read/write/total I/O bytes, optional swap coverage, memory-event totals, and observation window. Receipt identity is `(jobId, attemptId)`: identical validated payloads for the same identity are idempotently counted once, while conflicting copies of one identity are rejected rather than silently inflating coverage or event totals. `--expected-attempts` is the caller-owned terminal-Attempt denominator; only when it is supplied does `coverage.basisPoints` claim unique-Attempt receipt coverage. Without it, coverage is marked `receipt_files_only` and no missing-receipt rate is invented. The script does not open or mutate the Runtime Registry, rank machines/providers, price cloud resources, or create a second scheduler/telemetry authority.

## Local deployment

`scripts/ordivon-runtime-deploy` replaces the ad hoc deployment shell used during development. It has four commands:

```text
prepare   materialize one exact Commit and write a digest-bound release manifest
plan      read-only eligibility and installed-artifact report
apply     lock, retain previous artifacts, install, restart, probe, receipt
rollback  restore the exact previous artifact set from one receipt
```

For the **legacy SQLite Runtime only** (not the installed Linux PostgreSQL Runtime), the historical deployment command sequence is:

```bash
owner=$(pwd -P)
git_root=$(git rev-parse --show-toplevel)
repo_head=$(git -C "$git_root" rev-parse HEAD)
commit=$(git -C "$owner" log -1 --format=%H "$repo_head" -- .)
candidate="$owner/target/ordivon-release-candidates/$commit/release"
manifest="$candidate/ordivon-deployment-manifest.json"
cargo=$(command -v cargo)
test -x "$cargo"

scripts/ordivon-runtime-deploy prepare \
  --source-repo "$repo" \
  --commit "$commit" \
  --candidate-dir "$candidate" \
  --candidate-manifest "$manifest" \
  --cargo "$cargo"

scripts/ordivon-runtime-deploy plan \
  --source-repo "$repo" \
  --commit "$commit" \
  --candidate-dir "$candidate" \
  --candidate-manifest "$manifest" \
  --install-dir /usr/local/libexec/ordivon \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --env-file /etc/ordivon/ordivon-runtime.env \
  --receipt-root /var/lib/ordivon/deployments \
  --expected-tool-count 26 \
  --pretty

scripts/ordivon-runtime-deploy apply \
  --source-repo "$repo" \
  --commit "$commit" \
  --confirm-commit "$commit" \
  --candidate-dir "$candidate" \
  --candidate-manifest "$manifest" \
  --install-dir /usr/local/libexec/ordivon \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --env-file /etc/ordivon/ordivon-runtime.env \
  --receipt-root /var/lib/ordivon/deployments \
  --expected-tool-count 26 \
  --drain-seconds 30
```

The default production release has one artifact authority rather than separate binary and operator-script installations. It contains **13 receipt-bound artifacts**: five Rust binaries, the seven installed Runtime operator executables (`deploy`, `lifecycle`, `reclaim`, `cache`, `status`, `pressure-control`, and `capacity-acceptance`), and their shared `mcp_probe.py` support module. Every artifact is bound by name, kind, byte length, SHA-256 digest, and canonical mode (`0755` for executable artifacts and `0644` for `mcp_probe.py`). The same exact-commit candidate manifest also binds the non-secret Runtime policy extracted from `packaging/systemd/ordivon-runtime.env.example`: required `defaultRuntimeMs` / `maxRuntimeMs` Job-timeout values and `globalMaxConcurrency` when that optional field is present. Candidate-owned policy values are part of the full release transaction even though the environment file itself remains installation-owned and may contain unrelated credentials, paths, and settings. Repository-owned systemd units and the Windows launcher are installation/provider concerns outside this contracted Runtime release set; changing either requires its own operator-owned update rather than being smuggled into an ordinary Runtime self-release. Passing explicit `--binary` values intentionally selects a binary-only subset for focused testing or exceptional maintenance; it is not the canonical production release set and does not manage Runtime policy.

Eligibility requires:

- the configured release source is the canonical Runtime owner directory; in a standalone repository its owner prefix is empty, while in the modular monorepo it is `services/runtime`;
- repository revisions are resolved to the latest commit at or before that revision that actually touched the Runtime owner, so sibling-owner commits do not create a new Runtime release identity;
- for a nested Runtime owner, the required repository ref authorizes the candidate only when the candidate owner Commit is an ancestor of the required-ref Commit and both revisions resolve to the same Runtime owner tree; the plan records both the repository-level required-ref Commit and the owner-scoped Runtime Commit;
- a full release treats `ORDIVON_RELEASE_SOURCE_REPO` and `ORDIVON_RELEASE_REQUIRED_REF` as receipted deployment state: they are compare-and-swapped atomically with candidate-owned Runtime policy after ingress is stopped, and rollback restores their previous values together with the previous artifact set;
- the exact requested Commit can be materialized from the source repository;
- `prepare` constructs a temporary detached Git checkout of that exact Commit and both builds binaries and stages operator/support artifacts from that checkout, so mutable checkout state, including Git index flags such as `assume-unchanged`, cannot enter the candidate;
- the detached release source remains clean after the build;
- the explicit required ref (by default `origin/main`) resolves to the requested Commit; local `HEAD` and dirty state remain visible in the plan as diagnostics but do not become release authority;
- the candidate manifest binds the exact source repository, Commit, `sourceMaterialization=detached_git_checkout`, candidate directory, complete release artifact set, modes, sizes, digests, and for a full release the positive `defaultRuntimeMs <= maxRuntimeMs` timeout policy plus optional positive `globalMaxConcurrency` extracted from that exact source;
- the candidate manifest binds the Cargo/rustc invocation paths, their resolved launcher SHA-256 digests, version output, and Rust host target; proxy invocation paths such as rustup's `cargo`/`rustc` symlinks are preserved during the build;
- `plan` verifies the complete candidate-manifest digest before installation eligibility is reported;
- every candidate artifact and currently installed artifact is a regular file and every executable-mode artifact is executable;
- `plan` reports any active or held Job (except a provable deployment Job) as an eligibility blocker; `apply` may proceed past that single blocker only to stage a reversible candidate and acquire the Registry admission fence, then it must drain those Jobs naturally within `--drain-seconds`;
- the confirmation commit exactly matches the requested commit.

Runtime startup does not run an unbounded reconciliation scan before binding MCP ingress. Core construction performs the recovery that must precede serving (including recoverable orphan/input ownership convergence); after the listener is established, the existing maintenance loop fires immediately and processes recovery-required, held-orphaned, and other nonterminal Attempts in operator-bounded batches (`ORDIVON_RECONCILE_BATCH_SIZE`, default 32). Registry history size therefore does not gate socket readiness.

The tool first stages receipt-local previous artifacts without replacing the running release. It then takes an exclusive Registry `admission.lock`. Runtime new admission takes a shared lock only after exact replay has been checked, so a deployed Runtime returns retryable `DEPLOYMENT_IN_PROGRESS` for new work while already committed requests remain replayable. Under the exclusive fence, `apply` waits for active/held reservations to drain naturally and then stops MCP ingress immediately. It rechecks the Registry with ingress closed, reruns the complete deployment plan, and writes that final plan to the receipt before any release replacement. Only then are `.next` / `.previous` install artifacts staged. For a full release, the deployer verifies every candidate-owned Runtime-policy key against the pre-drain observation, atomically updates only those owned keys in the installation-owned environment file, and then commits the staged Runtime artifact set below `--install-dir`; unrelated environment lines are preserved. The two timeout keys are always owned. `ORDIVON_GLOBAL_MAX_CONCURRENCY` is owned only when the exact candidate Runtime policy contains `globalMaxConcurrency`; legacy manifests that omit it neither compare-and-swap nor mutate that key. New receipts mirror the candidate's optional-field ownership on their previous side, recording a numeric preimage or explicit absence only when the candidate owns that optional field. If the post-commit probe fails, the deployer re-observes the Registry migration version before choosing any binary rollback. Automatic restoration of the receipt-local previous Runtime artifact set and previous candidate-owned Runtime-policy values is permitted only when the Registry migration version is provably unchanged from the pre-commit cut. If the schema advanced, otherwise changed, or cannot be re-observed reliably, previous-binary restoration is suppressed and the release is receipted as reconciliation_required; this prevents a schema-new Registry from being restarted under a schema-old Runtime. The new service must become `active`, complete modern discovery, expose the expected 26-Tool catalog including `release.apply`, `release.get`, `runtime.describe`, `workspace.file`, `workspace.content`, and `artifact.content`, and match the bound candidate identities.

Structured self-release is opt-in operator authority. Set `ORDIVON_RELEASE_SOURCE_REPO` to the canonical Runtime owner directory (the repository root in a standalone checkout, or `services/runtime` in the modular monorepo) and keep `ORDIVON_RELEASE_REQUIRED_REF` as the repository publication authority. Runtime derives the enclosing Git root and owner prefix, and `release.apply.commit` is the Runtime-owner Commit resolved from the bound Workspace HEAD. The deploy transaction owns any transition of those two settings, records previous/candidate authority in its receipt, and rolls the authority back with the artifact set on a safe rollback; optional `ORDIVON_RELEASE_INSTALL_DIR`, `ORDIVON_RELEASE_ENV_FILE`, `ORDIVON_RELEASE_RECEIPT_ROOT`, `ORDIVON_RELEASE_REQUIRED_REF`, and `ORDIVON_RELEASE_TIMEOUT_MS` refine the installation-owned boundary. `ORDIVON_RELEASE_DRAIN_TIMEOUT_MS` is an installation-owned deployer policy for structured releases: when present, the candidate deployer uses that positive millisecond window while holding the exclusive admission fence, rather than the compatibility CLI drain value supplied by an older Runtime. Agents cannot set or override this value through `release.apply`, and the applied plan records both the effective drain duration and its policy source. The Registry database is derived from `ORDIVON_REGISTRY_ROOT`. Callers do not provide these host paths. `runtime.describe.structuredReleaseConfigured` reports whether the authority exists. `release.apply` accepts only a Workspace identity, exact Commit, exact candidate-manifest digest, expected Tool count, and durable `clientRequestId`. If the initiating connection disappears while Runtime replaces itself, do **not** send a new release request: reconnect and call `release.get` with the same `clientRequestId`. A deterministic `effect-<effectId>` receipt is the release-effect evidence; generic process exit or transport loss is not. Explicit rollback remains `ordivon-runtime-deploy rollback --receipt <receipt>` and is never selected automatically by Runtime.

The Windows structured deployer also treats these two non-secret release-authority settings as one preflight-frozen transition. Its plan records the previous and candidate values, applies them with the launcher/broker environment under the deployment admission fence, and checks them immediately after cutover. Missing or invalid keys fail closed; a safe rollback restores the original environment bytes. This uses the existing Runtime release receipt and does not create a second deployment authority.

### External MCP client catalog acceptance

Runtime discovery is server truth, not proof of what a remote controller can invoke. Some MCP clients maintain an approved or frozen Tool/action snapshot independently of the live server catalog. After any `toolCatalogDigest` change, every such supported client must complete its native refresh/review flow and the effective client-side Tool projection must be re-observed before that client is accepted for workflows that depend on newly added or changed Tools. A matching local deployment receipt or successful `server/discover` probe cannot be promoted into connector parity evidence.

For the current ChatGPT custom-app model, approved MCP app changes are not automatically applied: the app owner/admin refreshes the action set and reviews newly discovered actions in ChatGPT before they become effective. This is external client state, not Runtime Registry or deployment state, and Runtime must not fabricate it. When the controlling client does not expose `release.apply` and `release.get`, self-release is `HOLD_CONNECTOR_REFRESH_REQUIRED`. Do not invoke `ordivon-runtime-deploy apply` through generic `workspace.exec` as a substitute: the low-level command remains available for explicit operator maintenance, but it does not give that controller the structured `release.apply`/`release.get` effect boundary or make transport loss safe to interpret.

A drain timeout leaves both the running installed release and the environment file untouched; it does not cancel another Agent's work. The drain window is deliberately bounded: increasing it allows already-admitted long Jobs to finish naturally under the fence, but does not create a cancel-active-work override or permit new admissions during the cutover. For the one-time bootstrap from an older Runtime that does not yet participate in `admission.lock`, moving full plan revalidation after ingress stop reduces the unavoidable zero-active→stop race to the `systemctl stop` transition itself; the post-stop Registry check still fails closed and restarts the original service if a Job entered that window. After the fenced Runtime is deployed, future cutovers no longer depend on winning a plan→apply idle-window race. The source deployer projects current and previous candidate retention preferences without deleting older candidates: candidate-retention-inspect exposes missing retirement evidence, not deletion authority. Rollback remains receipt-owned. A newly installed candidate may not pass through the legacy fallback. Recovery of an uncommitted replacement and explicit rollback probe modern discovery first but may use the previous service's 2025 `initialize` Session lifecycle. A failure after replacement automatically restores the receipt-local previous artifact set and, for full releases, the previous candidate-owned Runtime-policy keys. There is no cancel-active-work override in the normal deployment contract.

Rollback is explicit and receipt-bound:

```bash
receipt=/var/lib/ordivon/deployments/<deployment-receipt>

scripts/ordivon-runtime-deploy rollback \
  --receipt "$receipt" \
  --confirm-receipt "$receipt" \
  --install-dir /usr/local/libexec/ordivon \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --env-file /etc/ordivon/ordivon-runtime.env \
  --drain-seconds 30
```

Rollback validates the receipt-bound install directory, service, environment file, artifact set, previous digests, recorded modes, and any receipt-bound Runtime-policy transition. Before any artifact replacement it resolves the Registry database from explicit `--database` or `ORDIVON_REGISTRY_ROOT`, acquires the same exclusive `admission.lock` used by forward deployment, and waits for active/held Jobs to drain naturally within `--drain-seconds`; there is no cancel-active-work escape hatch. The fence remains held through policy/artifact restoration and service probing, so an older binary cannot receive a newly admitted Job during the cutover. It preserves the displaced current artifacts inside the same receipt before restoring the previous set. `ORDIVON_DEFAULT_RUNTIME_MS` and `ORDIVON_MAX_RUNTIME_MS` are restored to their prior value or absence; `ORDIVON_GLOBAL_MAX_CONCURRENCY` is restored or removed only when that receipt's candidate policy owned the field and only after matching candidate-state CAS. Legacy manifests/receipts that omit `globalMaxConcurrency` do not own, CAS-check, mutate, or roll back that key. Unrelated environment content is not copied into the receipt or rolled back. If restoring the previous state fails, it attempts to restore the displaced current artifact/policy state and receipts both outcomes. A successful `rollback-result.json` is itself a later release-state event: `ordivon-runtime-status` verifies the restored artifact set against it instead of continuing to compare physical state with the superseded forward deployment. At apply time the deployer records `previousCommit` only when the complete pre-deployment Runtime artifact fingerprint exactly matches an earlier compatible receipted release event. A later rollback may therefore recover that exact commit; when the restored bytes predate or use a broader historical release authority, their artifact truth remains exact but revision identity may remain explicitly unknown rather than invented. Release schema v2 owns the current 13-artifact Runtime install set; schema-v1 binary-only receipts retain explicit rollback compatibility. Historical target-aware receipts from the retired broader release authority are not silently reinterpreted by the contracted deployer. Its MCP probe accepts either the modern lifecycle or the prior legacy Session lifecycle, because rollback must be able to prove a genuinely old Runtime rather than require it to implement the new protocol. Additive query indexes and the isolated Workspace Patch receipt table are maintained outside `schema_migrations`; neither changes existing Job, Attempt, or repair semantics.

### MCP probe module placement

`ordivon-runtime-deploy`, `ordivon-runtime-reclaim`, and `ordivon-runtime-capacity-acceptance` share `mcp_probe.py`; they do not embed separate protocol clients. Repository execution remains useful during development and bootstrap, but canonical production installation is the receipt-bound release artifact set above: the three consumers and `mcp_probe.py` are installed and rolled back together with the Runtime binaries. Repository-owned systemd units and provider binaries remain outside this ordinary Runtime release transaction. A manually copied executable or support module is therefore outside canonical deployment truth until a normal release brings its digest and mode under the latest receipt. Candidate deployment requires modern discovery; reclaim uses modern discovery first and falls back to legacy initialization only so that an installed previous Runtime can still release a Workspace through its own `workspace.close` contract.

The probe identifies itself as `ordivon-mcp-probe/1` instead of inheriting Python urllib's default User-Agent. This is an explicit machine-client identity, not browser impersonation: public edge policy can observe or selectively exempt it without Browser Integrity Check turning a valid MCP route into a false negative. Local bearer credentials remain separate from any Cloudflare Access token required by the public origin.

## Runtime history archival inspection

`scripts/ordivon-runtime-archive` is currently a **repository-owned read-only planning surface** for the append-oriented Runtime Registry and immutable Attempt bundles. It is deliberately not part of the stable schema-v2 installed release artifact set yet: adding an artifact to that set requires its own additive-install/rollback contract instead of weakening the current deployer's pre-install completeness check. The Python surface owns policy and report presentation only; Registry capability validation, classification, closure counts, and sample selection come from the Rust `ordivon-runtime-inspect registry-archive` projection. The inspector does not export an archive, delete hot rows, move bundles, VACUUM SQLite, or establish deletion authority. The default seven-day policy classifies only stable terminal Jobs (`succeeded`, `failed`, `timed_out`, `cancelled`) as candidates. `lost` and `orphaned` remain excluded because Runtime repair semantics can still strengthen those states; Jobs with Runtime release effects, active/held reservations, or residual supervisor ownership are also excluded. Every Attempt must have exactly one recorded released reservation; missing, duplicate or unrecognized reservation evidence and null Attempt states exclude the Job from candidates. This is not consumer release or deletion authority. Historical Jobs whose `current_attempt_id` is null use the same latest-`attempt_number` fallback as Runtime Core rather than being misclassified as corrupt.

```bash
scripts/ordivon-runtime-archive \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --minimum-age-hours 168 \
  --pretty
```

The report consumes one Runtime-owned read-only Registry projection and exposes classification counts, the exact eligible relational-closure row counts, registered Artifact logical payload bytes, and Job plan/snapshot logical bytes. The wrapper does not open SQLite itself. Those logical-byte values are **not** physical reclaim estimates. Attempt bundles are intentionally not recursively measured by the default inspection because live admission creates transient staging directories and an unfenced tree walk is not snapshot-consistent. A future export/apply contract must revalidate the selected identities under the Registry admission fence, preserve exact replay routing and rollback boundaries, and pack cold immutable bundles into archive segments rather than merely moving their small-file directory trees.

## Workspace lifecycle and reclaim

Workspace lifecycle has separate states and release rules:

| Classification | Meaning | Automatic action |
| --- | --- | --- |
| `blocked_active` | an unresolved Job or active/held reservation exists | never |
| `blocked_dirty` | tracked, staged, deleted, or untracked state exists | owner disposition/checkpoint review required; the packaged ephemeral/review lifecycle must not force-close it solely because time elapsed |
| `blocked_unintegrated` | clean Workspace contains branch-exclusive source state not proven on canonical source | low-level reclaim never selects it; policy-driven lifecycle may force-close it only when its configured retention class is eligible |
| `unknown` | identity, metadata, or Git health cannot be proven | never automatically; repair or exact-ID quarantine first |
| `orphan_directory` | directory exists without an identity record | never automatically; exact-ID quarantine only |
| `stale_record` | open record exists but the physical Workspace is absent | old record may be archived and deleted |
| `closable` | Workspace is healthy, clean, and has no active Job | old Workspace may be released through `workspace.close` |

Inspection remains read-only:

```bash
scripts/ordivon-runtime-reclaim inspect \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --runtime-store-root /var/lib/ordivon/runtime \
  --measure-bytes \
  --pretty
```

Conservative apply uses a minimum age, an exact policy confirmation, a process lock, and receipts:

```bash
scripts/ordivon-runtime-reclaim apply \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --runtime-store-root /var/lib/ordivon/runtime \
  --env-file /etc/ordivon/ordivon-runtime.env \
  --receipt-root /var/lib/ordivon/runtime/reclaim-receipts \
  --lock-file /run/ordivon-runtime-reclaim.lock \
  --minimum-age-hours 168 \
  --classification stale_record \
  --classification closable \
  --confirm-policy RECLAIM_ELIGIBLE_WORKSPACES \
  --pretty
```

The low-level `ordivon-runtime-reclaim apply` default is a seven-day conservative clean/stale policy and includes only `stale_record` and `closable`. It is intentionally narrower than the policy-driven lifecycle described below. A `stale_record` candidate carries a digest from inspection; apply requires the record to remain a regular file with the same digest, rechecks Workspace absence and active Jobs, copies it into the receipt, and only then deletes it. `closable` Workspaces are never removed directly; the low-level tool calls the Runtime's `workspace.close` contract with `force=false`, preserving active-Job exclusion, dirty-state refusal, rescue refs, tombstones, and idempotency.

Dirty Workspaces remain outside the automatic **low-level reclaim** path. Policy-driven lifecycle may separately select eligible dirty Workspaces under the configured disposable-carrier retention class. When an owner wants to inspect or preserve recoverable bytes before policy expiry, use the evidence-only review first:

```bash
ordivon-runtime-lifecycle dirty-review \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --runtime-store-root /var/lib/ordivon/runtime \
  --receipt-root /var/lib/ordivon/runtime/lifecycle-receipts \
  --lock-file /run/ordivon-runtime-lifecycle.lock \
  --workspace-id <workspace-id>
```

When owner review needs the Workspace bytes to become recoverable independently of the live worktree, `dirty-checkpoint` implements the previously advisory `checkpoint_or_export` step:

```bash
ordivon-runtime-lifecycle dirty-checkpoint \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --runtime-store-root /var/lib/ordivon/runtime \
  --receipt-root /var/lib/ordivon/runtime/lifecycle-receipts \
  --lock-file /run/ordivon-runtime-lifecycle.lock \
  --workspace-id <workspace-id> \
  --confirm-policy CHECKPOINT_DIRTY_WORKSPACE_STATE
```

The command is a **physical recovery operation, not a semantic disposition and not a release operation**. It refuses active/held Jobs, requires the current lifecycle classification to remain `blocked_dirty`, leaves the Workspace dirty and open, and sets `automaticDeletionAllowed=false`. It writes one immutable source-repository ref under `refs/ordivon/checkpoints/<workspace>/<stateDigest>`. The bundle retains:

- original `HEAD` as the checkpoint commit parent;
- exact raw Git index serialization in `index.raw`;
- stable index/stage projections;
- a complete `worktree/` tree containing tracked working bytes plus non-ignored untracked paths;
- an `index/` tree for the staged state; v1 fails closed on unmerged indexes and in-progress Git operations rather than pretending their continuation metadata is recoverable;
- a manifest whose `truthRole` is `physical-recovery-carrier-not-semantic-standing`.

`stateDigest` identifies this Git recovery representation. It is **not** Runtime `sourceStateDigest` and must never substitute for it. For an owner-directed release that chooses to preserve dirty bytes independently of the live worktree, the recovery sequence is:

```text
workspace.get -> exact Runtime sourceStateDigest
-> dirty-review / owner adjudication
-> dirty-checkpoint when independent recovery is required
-> workspace.get again (checkpoint must not change Runtime state)
-> owner explicitly chooses release
-> workspace.close(force=true, expectedSourceStateDigest=<exact current Runtime digest>)
```

A checkpoint does not imply that the state is current, useful, admitted, superseded, or safe to delete. It only removes the false coupling `preserve dirty bytes == keep a live worktree forever`. Sparse-checkout, split-index, gitlink/submodule, unmerged-index, and in-progress merge/rebase/cherry-pick/revert/sequencer Workspaces fail closed until an exact recovery contract exists for those cases.

The apply command is a policy executor, not a timer. Scheduling is intentionally separate because retention age and cadence are user policy. Failed items are recorded independently and produce a partial result instead of hiding successful actions or deleting a broader set.

### Policy-driven lifecycle

The low-level reclaim command remains the clean/stale release executor. `ordivon-runtime-lifecycle` adds the installed disposable-carrier retention policy without creating another Workspace database or querying Registry tables directly. It derives inactivity from Workspace creation plus the Runtime-projected latest durable Job/Attempt activity, while the absolute lifetime remains anchored to Workspace creation. The packaged `ephemeral` and `review` classes use a 4-hour inactivity lease for clean carriers and a separate 48-hour dirty review threshold. The 48-hour maximum lifetime is informational for dirty carriers, not permission for an unconfirmed forced close, because both dirty and max-lifetime force-close defaults are disabled. Active or held Jobs and explicitly `pinned` Workspaces remain protected regardless of age. Clean-but-unintegrated carriers may close only through the existing preservation and receipted `workspace.close` / reclaim boundary; dirty carriers require a separately authorized owner disposition before any force-close; `unknown` and `orphan_directory` identities stay on repair/quarantine paths because their target identity is not proven. Exact/prefix rules, not naming conventions, select non-default classes.

```bash
scripts/ordivon-runtime-lifecycle inspect \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --runtime-store-root /var/lib/ordivon/runtime \
  --policy-file /etc/ordivon/workspace-retention.json \
  --measure-bytes --pretty

scripts/ordivon-runtime-lifecycle sweep \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --runtime-store-root /var/lib/ordivon/runtime \
  --policy-file /etc/ordivon/workspace-retention.json \
  --env-file /etc/ordivon/ordivon-runtime.env \
  --receipt-root /var/lib/ordivon/runtime/lifecycle-receipts \
  --lock-file /run/ordivon-runtime-lifecycle.lock \
  --confirm-policy APPLY_WORKSPACE_RETENTION_POLICY --pretty
```

In the **legacy SQLite deployment only**, when its packaged timer is explicitly enabled, the Runtime lifecycle service runs hourly with a small randomized delay. Each run first applies the mature low-level reclaim path to clean `closable` Workspaces at 4 hours, then runs policy-driven lifecycle handling for the remaining classes, then runs cache maintenance. Clean and clean-but-unintegrated carriers become policy-eligible after 4 hours of inactivity; packaged dirty carriers are *not* automatically eligible at 48 hours, and hard lifetime cannot override their owner-disposition requirement. Active or held Jobs and explicitly pinned Workspaces remain protected. Clean-but-unintegrated closures use the Runtime `workspace.close` boundary after source preservation. A dirty close requires an explicit disposition outside the automatic packaged lifecycle; neither case permits direct filesystem deletion. `unknown` and `orphan_directory` identities are not blindly deleted because Runtime cannot prove the target identity; they continue through repair/quarantine. Lifecycle exit 1 is a service failure rather than an accepted systemd success; exit 2 remains the accepted partial-maintenance status.

The **legacy SQLite** low-level reclaim apply path also re-reads `workspace.get` immediately before deletion. The fresh `currentHeadRevision` must equal the revision classified during planning, the Workspace must still be clean, and the fresh `sourceStateDigest` is passed unchanged to `workspace.close(expectedSourceStateDigest=...)`. This makes the low-level clean/stale removal a compare-and-swap transition rather than a time-of-check/time-of-use guess. The subordinate reclaim receipt is linked from the lifecycle receipt. The same oneshot then runs cache pruning as a separate receipt domain; Workspace retention does not become cache authority. Packaged cache pruning reads `ORDIVON_CACHE_HIGH_WATERMARK_BYTES` and `ORDIVON_CACHE_LOW_WATERMARK_BYTES` from the same Runtime operator environment used by health/status. An explicit `ordivon-runtime-cache prune` invocation may override those values with CLI watermarks; without either an environment file or explicit values, the standalone command retains its 64 GiB / 48 GiB defaults.

The `--confirm-policy` / `--confirm-quarantine` phrases on these root-operated maintenance CLIs are human/operator anti-mistake ceremony, not semantic authority. The actual protection comes from classification, exact Workspace identity, active-Job checks, locks, before/after receipts, and preserved bytes. Future Agent-facing control surfaces should express deliberate intent and affected identities structurally rather than asking an Agent to echo a magic phrase.

Repository renames can leave a healthy worktree registered in the new Git repository while its `.git` file and Runtime record still name the old path. The repair command accepts exact `sourceRepoAliases`, verifies the recorded commit in the mapped repository, runs `git worktree repair`, rechecks the exact HEAD, and updates only the record's source repository. Unrepairable recorded data may be moved atomically to a quarantine directory and replaced by a valid closed tombstone only with a second explicit confirmation; bytes are preserved rather than deleted. A true `orphan_directory` has no Runtime opening record to repair, so it is never selected in bulk: only an exact `--workspace-id` together with the explicit quarantine flags may quarantine it. Runtime first commits an identity-unknown closed tombstone (no invented `sourceRepo`/`sourceRevision`) to fence same-ID reuse, atomically moves the bytes, and repairs linked-Git worktree registration when Git evidence is available. The quarantine receipt retains the observed current Git HEAD/status as observation only, not reconstructed opening identity.

```bash
scripts/ordivon-runtime-lifecycle repair \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --runtime-store-root /var/lib/ordivon/runtime \
  --policy-file /etc/ordivon/workspace-retention.json \
  --receipt-root /var/lib/ordivon/runtime/lifecycle-receipts \
  --lock-file /run/ordivon-runtime-lifecycle.lock \
  --confirm-policy REPAIR_WORKSPACE_IDENTITIES --pretty
```

### Installation hygiene

The one-time pre-release installation hygiene pass is complete and remains available through Git history and its receipts rather than as a permanent Runtime subsystem. Target commands do not inherit the Runtime service environment. `ORDIVON_EXEC_PATH` and `ORDIVON_EXEC_HOME` explicitly retain trusted root toolchains, while request `env` values remain the only per-operation overrides. The trusted-local root authority model remains unchanged.

## Shared execution caches

Runtime separates source isolation from reusable toolchain state:

```text
cache/shared/                    global trusted-local package-download caches
cache/build/<workspaceId>/       Workspace-scoped compiled build targets for both profiles
cache/build/sources/<sha256>/    legacy source-scoped build caches retained for migration/reclaim only
cache/workspaces/<workspaceId>/  Workspace generic cache and contained-local home/tooling
cache/tmp/<workspaceId>/         Workspace temporary-file backing
```

For `trusted_local`, Runtime keeps temporary bytes in the Workspace-owned `cache/tmp/<workspaceId>/` backing but presents `TMPDIR` through the fixed-length `/tmp/ordivon-t/<20hex>` symlink derived from the canonical physical Runtime store namespace plus Workspace identity. The bounded presentation prevents child tools that derive Unix-domain sockets below `TMPDIR` from inheriting arbitrary Runtime-store or Workspace-ID path length; it does not move temporary bytes into shared `/tmp`. The alias lives below a Runtime-owned mode-0700 presentation root, is disposable, verified against the exact backing, and removed by normal Workspace close and broken-Workspace quarantine. `contained_local` continues to receive the direct Workspace-private backing path.

The committed execution environment sets explicit paths for Cargo, uv, pip, npm, pnpm/Corepack, Bun, and Go. Every Workspace still owns its own physical Cargo target backing under `cache/build/<workspaceId>/cargo`. For new `trusted_local` plans, the existing systemd transient Unit binds the Workspace-private Cargo directory to stable `CARGO_TARGET_DIR=/run/ordivon/cargo-target`. Each Unit owns its mount namespace: identical compiler-visible paths map to separate physical Workspace build backings. Ordinary nested subprocesses cannot invalidate that path merely by closing inherited descriptors. This preserves the goal of sccache-friendly stable target identity without sharing mutable Cargo bytes or installing another cache service. Previously committed `/proc/self/fd/198` plans continue to use the old Runner FD path, including its known nested-process limit. Cross-Workspace cache economics after changing the lexical target are a measured release qualification. Package-download caches remain global in trusted-local, while contained-local keeps its tooling/package cache Workspace-scoped.

Inspect cache retention authority without mutation. The projection separates directly reclaimable candidates, idle-open Workspace build targets that require an admission-fenced eviction cut, still-protected Workspace caches, and package-manager-owned shared caches; it does not imply authority to delete every measured byte:

```bash
scripts/ordivon-runtime-cache inspect \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --runtime-store-root /var/lib/ordivon/runtime --pretty
```

### PostgreSQL-only rebuildable build-cache eviction

The native PostgreSQL Runtime lifecycle reclaimer closes eligible Workspaces but does
not invoke the SQLite Registry-backed `ordivon-runtime-cache prune`. Therefore
open Workspace private Cargo targets can accumulate even after successful Jobs.
The PG-only targeted operator adapter
`scripts/ordivon-runtime-pg-buildcache-evict` reuses the mature cache operator's
**detach under admission fence, unlink outside the fence** algorithm without
opening SQLite or closing Git Workspaces. This adapter is a manual source
capability unless separately installed into the operator's systemd lifecycle.

Use the **effective** installed PG Runtime configuration, preserving systemd
`EnvironmentFile=` precedence: later overlays override earlier definitions.
A base env file alone is insufficient if the running PG Writer SourceCut came
from a later overlay. Supply the actual `workspace.get` HEAD and
`sourceStateDigest`; the adapter rechecks source cleanliness, native PG
Workspace status, source qualification, no unresolved or held PG Job, a
minimum four-hour quiet interval, and physical cache identity under the same
PG advisory lock that serializes Job admission. Dry run is the default.
`--apply` records a plan, atomically detaches only
`cache/build/<workspaceId>/`, releases the PG fence, deletes detached bytes,
and records the final result. Git source, untracked/ignored Workspace outputs,
PG Job/Attempt, and Artifacts are not its deletion target. Interrupted
post-detach cleanup leaves a named `.prune-detached` candidate and a
recoverable plan receipt; do not assume the caller's error means no effects.

Example (use the exact current values returned by `workspace.get`):

For scoped `--incremental-only --apply`, persist one non-nil canonical
operation UUID before invocation and pass it as `--operation-id`. On response
loss or operator death, repeat the same exact Workspace/head/source-digest and
UUID; never generate a replacement identity for the ambiguous effect.
The installed native PG executable owns the physical transaction and its
immutable plan/detached/result receipts. The scoped apply has no Python
physical fallback. Whole-cache retirement remains the existing legacy path.
For a budgeted pressure cycle, pass the exact compiler crate basename
(`--crate-name`) and the remaining cycle budget (`--budget-bytes`, maximum
2 GiB) together. The Rust effect remeasures allocated blocks under the
existing PG fence, requires compiler metadata, and binds scope, budget and
allocation to the immutable receipt. Deduplicate `allocatedBytes` by
`operationId` on retries; it is an allocation charge, not an observed
filesystem free-space gain. Whole incremental scope remains available for
the existing explicit operator contract, not the budgeted scheduler.

The existing cache-pressure service consumes the scoped native operation
through its original local operator. Its owner-private
`lifecycle-receipts/cache-pressure-cycle.json` is written atomically before
a candidate effect and after its result, using the existing cycle lock.
The native child inherits the lock descriptor; parent death cannot release
the lock while that child still runs. Resume the durable pending UUID before
new candidates, even above the soft trigger. The accumulated allocation
charge is deduplicated by operation and capped at 2 GiB, with at most 12
successful effects. A terminal native refusal with no durable plan or
detached object is a zero-charge outcome; ambiguous failures retain intent.
Completed legacy bytecode receipts can be reconciled; unresolved legacy
detaches require explicit recovery, not a repeated deletion. The source
change alone does not authorize installation or switching the live timer.

The explicit `--include-pg-cache-pressure` release profile adds the existing
cache-pressure script, PG buildcache evictor, pressure observer and MCP helper
to the native PG/Runner candidate manifest, together with the two existing
PG qualification imports (the operator module and deploy script). Their
bytes/modes are taken from the same source release; they do not create a
second release-dispatch service or change the independent root bundle
authority. The root-owned dispatcher opt-in
is `includePgCachePressure`; absent/false retains the existing profile.
The scheduler requires the adjacent native PG binary for observation and
effects, not an independently installed sidecar. The existing payload
operator also holds the original pressure cycle lock and requires the
existing service to use that same payload carrier and its timer to be
persistently disabled/inactive. The mandatory native PG/Runner preimages must exist. For the fixed cache
pressure profile, the existing PG installer can record explicit absent
support artifacts alongside present bytes/modes, with directory fsync before
cutover. Recheck both existence and absence under the admission/cycle locks;
rollback accepts only the known old/candidate generation, reuses the existing
backend-neutral restore to remove originally absent support files, and
re-observes the complete restored preimage. A conflicting or unsafe path
requires reconciliation, not replacement. This does not authorize initial
Unit migration or change the quiescence requirement.
The independent outer release owner must perform the initial qualified
migration of the existing service path and its preimage/restore transaction;
this profile neither changes a Unit nor enables/disables a timer, and does
not change the existing root-owned storage pressure policy.



The current separate live pressure timer is not qualified by this local
operator contract alone; it must persist caller intent and consume the native
receipt before claiming a new automatic effect.

```bash
python3 scripts/ordivon-runtime-pg-buildcache-evict \
  --env-file /etc/ordivon/ordivon-runtime-pg-only.env \
  --env-overlay /etc/ordivon/runtime-resource-scheduler.env \
  --env-overlay /etc/ordivon/runtime-pg-only-build.env \
  --store-root /var/lib/ordivon/pg-candidate \
  --workspace-id '<workspace-id>' \
  --expected-head '<40-hex-current-HEAD>' \
  --expected-source-state-digest 'sha256:<64-hex-source-digest>'
```

This is **not** a semantic consumer-release proof or an installed automatic
GC policy. Reusing compiled outputs after cache eviction incurs rebuild costs,
and external non-Runtime consumers require independent observation. Native
successful source/PG evidence does not establish domain task completion.

The former source-cache migration path is retired. Current execution never consumes `cache/build/sources/<sha256>/`; keeping an operator that moved Workspace build targets into that hierarchy would manufacture unused state. Existing source-scoped caches are therefore legacy reconstructible bytes and are eligible for ordinary capacity reclamation even when the same source repository still has an open Workspace.

Cache reclamation is capacity-driven rather than a blind age sweep. The packaged daily lifecycle service resolves its watermarks from `ORDIVON_CACHE_HIGH_WATERMARK_BYTES` and `ORDIVON_CACHE_LOW_WATERMARK_BYTES` in `/etc/ordivon/ordivon-runtime.env`; the packaged example remains 64 GiB / 48 GiB, while an installation may deliberately choose another pair. Those watermarks bind one explicit Runtime retention metric, `path-apparent-nondirectory-bytes-count-hardlinks-v1`: every regular-file or symlink pathname contributes its apparent byte length, hardlinks count once per retained pathname, and directory inode bytes are excluded. This additive metric is used for candidate budgeting; it is not a claim about unique filesystem allocation or bytes that `df` would recover after deletion. Active or held Workspace build targets remain protected. An open but idle Workspace does not by itself make its reconstructible Cargo/build target semantic state. Effectful prune binds `--registry-root` separately from `--database`: Runtime Core owns `registryRoot/admission.lock`, so the maintenance fence must come from that explicit authority coordinate rather than being guessed from an arbitrary database pathname. The database must be the direct canonical `registryRoot/registry.sqlite3` file; symlink or hardlink aliases fail closed before a receipt or cache effect, preventing two pathnames for one SQLite database from silently producing two unrelated admission locks. Cache inspection and fenced revalidation consume Runtime Core `registry` / `registry-markers` projections rather than reconstructing Job/Attempt semantics in Python. Under retention pressure the LRU-selected candidate carries a digest of its observed Registry Job/Attempt identity into the durable prune plan. Prune then acquires the same exclusive Registry `admission.lock` used by deployment and, while new admission is fenced, rechecks active/held ownership, the Workspace record standing, and the exact planned activity digest. A new Job that was admitted and even completed while prune waited for the fence therefore invalidates the old candidate without requiring an arbitrary one-hour, six-hour, or other age threshold. Only a still-current candidate is atomically renamed out of the execution path; recursive deletion happens after releasing the admission fence. A later Job recreates the empty Workspace build directory through normal execution-environment construction. If post-detach deletion fails, the bytes remain under `cache/.prune-detached/` and are reported as an explicit `detached_eviction` residual on the next inspection rather than disappearing from ownership. Generic and temporary cache roots remain protected for every open Workspace because this change does not establish equivalent cross-Job semantics for those paths. Legacy source-scoped build caches have no current execution consumer and remain capacity-reclaimable regardless of repository-open state. Global package-manager caches are measured but not interpreted or deleted by Runtime; mature package-manager-native pruning remains their owner. Prune execution truth is separate from retention pressure: deletion failures or a still-reclaimable residual produce `status=partial` and a nonzero exit, while a cache that remains above the high watermark only because no policy-eligible bytes remain is a successful maintenance execution with `capacityDisposition=protected_residual`. Its receipt records the residual overage and zero remaining reclaimable bytes; `runtime-status --diagnose` uses the same retention metric identity for `CACHE_HIGH_WATERMARK` rather than comparing the policy with a different hardlink-deduplicated byte count.

```bash
scripts/ordivon-runtime-cache prune \
  --database /var/lib/ordivon/registry/registry.sqlite3 \
  --registry-root /var/lib/ordivon/registry \
  --runtime-store-root /var/lib/ordivon/runtime \
  --receipt-root /var/lib/ordivon/runtime/cache-receipts \
  --lock-file /run/ordivon-runtime-cache.lock \
  --high-watermark-bytes 68719476736 \
  --low-watermark-bytes 51539607552 \
  --confirm-policy PRUNE_EXECUTION_CACHES --pretty
```

## Capacity acceptance

`scripts/ordivon-runtime-pressure-control` reuses Runtime-owned observation,
pressure decisions, bounded samples and backoff. The packaged PG policy binds
its storage path to the actual PG store root; the 20 GiB hard floor and 28 GiB
soft trigger are unchanged. The five-minute timer is a sampling cadence, not
an unconditional semantic sweep. Host backing-carrier capacity remains a
separate admission concern.

`observe-pg` is read-only; `sample-pg` persists qualified carrier/epoch samples
without reclamation. `cycle-pg` additionally invokes the existing native PG
reclaimer only when the pressure decision requests action, with the shared
reclaim lock, exact ordered environment overlays, and mandatory
`--require-owner-disposition`. It records partial/unknown subordinate effects
without asserting consumer release or retrying them in the same cycle. It
requalifies the writer epoch and physical carrier around reclamation; observed
free-space deltas can include concurrent activity. No-action samples need no
per-cycle receipt directory. The initial PG actuator is limited to certified
Workspace retirement (including its native cache retirement); it does not
sweep private build caches independently or erase ignored/unknown outputs.
The old `cycle` and its cache-first SQLite actuators remain legacy-only and
refuse the live PG service. They are not the packaged PG timer path.

Do not enable the PG pressure or lifecycle timer until the exact guarded
reclaimer, pressure executable/support modules, systemd units and policy have
been installed through the existing qualified release/maintenance path, and
actual paused/held-consumer refusal and delivered-consumer reclamation are
independently verified. Exact owner disposition is a transitional requirement;
quiet successful Jobs alone cannot establish legacy external consumer release.


### Storage-pressure input/type refinement (LEGO R2.1 / CEGAR)

Natural Owner: Runtime storage-pressure controller; consumers are the
existing five-minute observation and guarded cache-then-Workspace-reclaim
decisions. Issues **STORAGE_POLICY_COERCION**, **HISTORICAL_SAMPLE_FALSIFICATION**
and **BACKOFF_COUNTER_OUT_OF_RANGE** share one mathematical kernel:

```text
PolicySeconds, PolicyBytes : positive exact JSON integers (bool excluded)
Sample                    : (timestamp_ms: nonnegative int,
                             free_bytes: nonnegative int)
BackoffStreak              : bounded integer in [0, 20]
current free-space         : fresh physical disk observation, not a saved sample
```

A policy float or numeric string cannot silently become a storage floor.
The policy JSON source is single-valued (no duplicate keys), closed over
the declared policy fields (no ignored typos), and bound to an exact integer
schemaVersion; all three fail before the controller attempts an effect.
Malformed saved observations are excluded from slope estimation; they cannot
invent a consumption rate that bypasses expensive-probe backoff. Corrupted
historical streaks reenter at zero, then follow the existing saturating
counter; invalid data must not produce a fractional or negative cooldown.
The physical hard-floor branch and the existing D-drive-only Owner scope
remain unchanged. A C: drive capacity measurement is **not** evidence that
the D: drive Runtime reclaim actuators would free any C: bytes.

Concrete CEGAR falsifiers were first executed against the original Owner:
fractional/string policy thresholds, boolean/negative historical samples,
and negative/boolean old streaks caused invalid decisions or states. The
native `scripts.tests.test_pressure_control` suite now rejects these
counterexamples. Runtime's existing `scripts/owner-environment test`
already discovers this suite; no second test runner, state schema, service,
agent, or model checker is introduced. This establishes bounded input and
transition invariants, **not** total disk-failure prevention, VHDX compaction
safety, or correctness of independently owned physical reclaim effects.

`scripts/ordivon-runtime-capacity-acceptance` is the repeatable public-surface proof for global admission. It opens `N+1` isolated Workspaces, admits exactly `N` bounded sleep Jobs, requires the next Job to fail with `CONCURRENCY_LIMIT`, verifies exact `active`/`limit` truth plus an explicit `holdersTruncated` completeness signal, checks that the holder identities are either complete or an honest bounded subset, waits for every admitted Job to succeed, and closes every acceptance Workspace. It emits a digest-bound JSON receipt and never reads the Registry directly.

Run it from a host shell or independent systemd unit, not from a Runtime Job: a Runtime Job would itself consume one of the slots being measured.

```bash
scripts/ordivon-runtime-capacity-acceptance \
  --env-file /etc/ordivon/ordivon-runtime.env \
  --source-repo /root/projects/ordivon \
  --source-revision "$(git -C /root/projects/ordivon rev-parse HEAD)" \
  --limit 8 \
  --receipt /var/lib/ordivon/runtime/evidence/runtime-capacity-live.json \
  --pretty
```

The command resolves the same private Runtime credential source as deploy/reclaim through the shared `mcp_probe.py`; `--token-env` is retained only as an explicit legacy override and is not the production default. The command is parameterized rather than hard-coded to eight. The Runtime capacity value follows its positive `u32` representation; the holder-identity projection may remain bounded, but incompleteness is explicit through `holdersTruncated` rather than being silently presented as the full active set.

## Secret-free status

`scripts/ordivon-runtime-status` separates three read-only operator views. The default and `--health` path is the fast automation contract: it verifies the latest successful deployment receipt, the complete installed release-artifact digests and modes, systemd state, allowlisted numeric Runtime configuration, and Runtime-projected Registry/recovery consistency. The status wrapper does not query Registry tables directly; bounded health counts and dashboard Job rows come from `ordivon-runtime-inspect registry-status`. `--dashboard` adds only cheap cockpit projections: deployment/MCP identity, capacity and recovery counts, open Workspace record/physical counts, bounded active and recent Job summaries, Runner progress freshness, and output freshness. It deliberately does **not** read stdout/stderr contents, reconcile Jobs, run Git status across all Workspaces, measure storage recursively, or scan protocol history. An optional `--source-repo` compares one local checkout with the deployed commit without making source/deployment drift a production-health failure. `--diagnose` remains the deeper maintenance path and adds protocol compatibility history, Workspace Git consistency, recursive storage measurements, stale dirty Workspace counts, and lifecycle receipts. None of the modes opens the MCP endpoint or reads/emits the bearer token.

```bash
# Fast health path; default and suitable for frequent automation.
scripts/ordivon-runtime-status
scripts/ordivon-runtime-status --health --json

# Fast human cockpit; ordinary `watch` provides refresh without another state owner.
scripts/ordivon-runtime-status --dashboard \
  --source-repo "$(git rev-parse --show-toplevel)"
watch -n 1 'scripts/ordivon-runtime-status --dashboard --width 120'

# Explicit maintenance and compatibility diagnosis; this may scan large cache trees.
scripts/ordivon-runtime-status --diagnose --json
scripts/ordivon-runtime-status --diagnose --json \
  --expected-commit "$(git rev-parse HEAD)"
```

The dashboard reports elapsed, output-idle, and progress-idle time as mechanical freshness only. It does not label a silent Job `stuck`, infer semantic completion, or turn display state into Runtime truth. Job tokens use the distinguishing suffix of the durable Job ID because UUIDv7 prefixes are deliberately time-correlated and therefore poor terminal identifiers.

The JSON schema reports separate `health` and `maintenance` states. The deployment projection names the current `releaseEvent` and `releaseDisposition`; a successful explicit rollback supersedes the forward deployment for installed-artifact truth. Exit code `1` is reserved for operational health failures such as service, deployment, Registry, recovery, exact release-artifact inconsistency, or a rollback whose restored artifact set is known but whose coherent source Commit cannot be proven. Maintenance findings such as a stale dirty Workspace produce top-level `status=attention` but retain exit code `0`; automation must inspect `maintenanceAction` when maintenance policy should gate a workflow. Compatibility observations remain advisory deletion evidence: an unreadable or truncated trace, unknown rollback protocol, or incomplete observation window blocks deletion but does not create a health incident. Exit code `2` remains reserved for an invalid invocation or unreadable mandatory input.

## Independent PostgreSQL ReleaseEffect handoff (opt-in, source-only)

A running PostgreSQL Runtime's normal Runner MUST NOT execute a self-release.
The native PG MCP adapter accepts a release only after both the qualified
PostgreSQL release record and a running, configured
ordivon-runtime-pg-release-dispatch.timer are observed. Without these
conditions release.apply is absent from the actual PG MCP Tool catalog,
and runtime.describe.structuredReleaseConfigured remains false.
The existing release.get remains read-only throughout.

The release request contains only clientRequestId, Workspace ID, exact Git
owner commit, candidate manifest SHA-256 and expected MCP Tool count.
Runtime validates the clean Workspace and its actual source identity, then
commits the Job + ReleaseEffect in one PostgreSQL transaction. It never runs
the release as a general-purpose Workspace command. Exact replay resolves
the original intent BEFORE new candidate validation.

The independent consumer scripts/ordivon-runtime-pg-release-dispatch
is a privileged one-shot, driven by the standard native systemd timer
and service in packaging/systemd/. It reads at most one pending release from
qualified PostgreSQL, uses a root-owned Operator JSON configuration,
and invokes the already-tested ordivon-runtime-pg-operator for that exact
committed effect. PostgreSQL dispatch and immutable receipt semantics
guard replay, unknown commit, restart recovery, rollback and readback.
No additional Registry, workflow engine or scheduler is introduced.

Production installation is NOT performed by checking in this source.
Here "Root operator" names the privileged execution control plane, not a
separate human product role or an additional discretionary approval
committee. The goal is an evidence-driven, automated release through the
existing authorized mechanism: exact protected source, relevant passing
tests, candidate identity, physical preimage, admission fencing, durable
receipt and independent consumer readback. Test success establishes a
correctness qualification; it neither changes the execution identity nor
proves that a production effect has occurred. Until the control-plane
upgrader is implemented and qualified, staging alone cannot perform it.
The separately controlled Root release-operator bundle (dispatcher,
its Python operator module, the existing ordivon-runtime-deploy helper and
mcp_probe.py) is installed together under
/usr/local/libexec/ordivon/pg-release-operator/, distinct from the released
Server/Runner/Reclaimer payloads under /usr/local/libexec/ordivon/.
The packaged dispatcher systemd unit must reference that *effective*
Root-bundle path; check systemctl show ExecStart and the actual installed
script hashes before deployment. The existing Runtime deployer also has a
**read-only** Root-bundle currentness consumer (root-bundle-plan): provide
its full, approved Git commit and independently recorded Runtime owner-tree
OID using source-repo, commit, expected-owner-tree, require-ref
and the actual install-dir options. Its five-entry output distinguishes
current, drifted, missing and unsafe source-to-install byte identities;
neither a GREEN plan nor five matching bytes grant permission to mutate
the Root control plane. Treat the plan as an operator review input, not an
installer, a signed authorization, or a live Service receipt.

For a nested monorepo checkout, the `--source-repo` must be the actual
Runtime **owner directory** (`<checkout>/services/runtime`), not the Git
repository root. Bind `--expected-owner-tree` to the exact
`git -C <checkout> rev-parse '<commit>:services/runtime'` object. A Git
repository-root source and a Runtime-owner source have different tree
identities; do not weaken the source authority if the plan rejects them.

An isolated Root candidate may now be **staged but never installed** using
the same existing deployer command with the root-bundle-stage subcommand and
the plan's source-repo, commit, require-ref, expected-owner-tree and live
install-dir inputs, plus a fresh absolute candidate-dir outside the live
bundle. The command rejects an existing candidate directory, checks Git
blob identity twice, preserves each original installed preimage digest only
as a **read-only observation**, and writes a five-file candidate manifest.
It never calls systemctl, changes release admission, copies over installed
Root scripts, writes the operator config, or issues a PG ReleaseEffect.
The resulting candidate directory belongs to the staging caller, **not**
to Root's authorization or rollback domain; do not copy or trust it merely
because its manifest reports correct bytes. The independent Root owner must
revalidate the protected Git SourceCut and all five files, retain a root-owned
durable preimage, fence new PG release admissions, quiesce the independent
dispatcher timer/service across reboots, and attest installation and
rollback under its existing Root credential before enabling a new release.
The 2026-11-12 historical one-time first-install bootstraps covered only
Server/Runner payloads, not the Root control plane and not those conditions.

The existing deployer now contains a **private Linux filesystem exchange
primitive** and conservative two-directory readback, intentionally without a
Root install CLI or MCP endpoint. For a trusted Root-owned staging directory
on the *same device and same parent* as the live Root bundle,
renameat2(RENAME_EXCHANGE) switches the two nonempty directories at one
namespace linearization point without changing the effective systemd
ExecStart address. The old directory is retained at the staging path for
rollback, rather than lost by successive per-file overwrites. The primitive
uses O_DIRECTORY|O_NOFOLLOW for directory descriptors, synchronizes both
directories before the exchange and the parent directory afterward, and
returns RECONCILIATION_REQUIRED if a post-exchange durability/readback
operation fails. The classifier returns PREPARED, EXCHANGED, or UNKNOWN
from five old/new real file byte sets; identical old/new byte sets, wrong
file modes, missing files, unexpected staged importable scripts / bytecode,
or drift are always UNKNOWN, never an auto-approved retry. Only the five
committed candidate files and its optional stage manifest may occupy the
NEW Root directory before activation; the old directory can retain its
separate historical artifacts as a protected rollback preimage. Python
normally creates __pycache__ on first import: the packaged one-shot
dispatcher therefore runs its interpreter with the native -B flag. Root
administrator CLI entrypoints must also set native Python
sys.dont_write_bytecode before their first bundled local import: a simple
Deployer/Operator --help invocation must not regenerate an unqualified
__pycache__ in an already qualified Root install. Both paths are tested
against real isolated Python program invocation with host cache redirects
unset. The physical Root owner must compare the **effective installed systemd ExecStart**
to this package definition before applying/accepting a switch; changing
the package source alone cannot update a running unit. On unsupported
Linux filesystems there is **no non-atomic fallback**.

**This primitive is not yet a production upgrader**. The natural Root
operator must still journal exact candidate/preimage inode and SHA evidence
outside the two mutable directories, bind approval to the protected Git
commit and independent Root credential, revoke PostgreSQL Release admission
under the existing shared advisory lock, verify all outstanding Release
effects are settled, persistently stop the dispatcher timer and confirm its
one-shot service is inactive. Only then may its own trusted process consume
the internal directory switch, authenticate five new on-disk files and
effective systemd imports, attest a Root-owned rollback/terminal receipt and
restore Release admission/timer. Uncertain physical effects must be
reconciled against that journal rather than reissued. Existing Agent
Workspace staging output remains **untrusted** and must never be used as
a Root-owned preimage or physical approval.
Install the hash-locked Python venv, and
set root-owned independent Operator env/config under /etc/ordivon/. The PG
Operator DSN and allowed service list are never sent by an MCP caller.
The Runtime app role must not be able to alter the qualification stage.
A Git source merge or package Unit edit is not a Root-bundle upgrade:
the trusted Root owner must qualify its own exact preimage, replacement,
rollback and readback before enabling includePgReclaimer in the operator
JSON. The ordinary PG ReleaseEffect then installs the three payloads under
one exact manifest; do not manually copy binaries or enable the automatic
Workspace GC timer while external PAUSED Run Finalizer remains unqualified.

After the independent release stage is qualified and the systemd timer
is installed and running, configure the actual PG Runtime service with:

    ORDIVON_PG_RELEASE_SOURCE_REPO=/root/projects/ordivon/services/runtime
    ORDIVON_PG_RELEASE_OPERATOR_BIN=/usr/local/libexec/ordivon/ordivon-runtime-pg-operator
    ORDIVON_PG_RELEASE_RECEIPT_ROOT=/var/lib/ordivon/release-receipts
    ORDIVON_PG_RELEASE_DISPATCH_TIMER=ordivon-runtime-pg-release-dispatch.timer

These are sample values only, NOT proof of an installed service. Before
activating a live node, perform disposable PG/systemd whole-chain tests:
exact admission, durable dispatcher wake-up, native service replacement,
separate HTTP MCP release.get, source/binary Tool digests, restart and
rollback. The Windows R6 SQLite backend is NOT addressed by this Linux
systemd release path.

## PostgreSQL-native operator release evidence (source, not production rollout)

The PG ReleaseEffect reader, the atomic pre-dispatch admission and the
independent host operator are separate consumers of one durable effect
identity. This prevents a PG transaction, a process launch or a GitHub
source merge from being mistaken for an installed Runtime version.

The operator's Python database driver is deliberately an ordinary mature
psycopg 3.x dependency, not a hand-written libpq wrapper. Install it into a
dedicated operator virtual environment from the checked-in, SHA-256-verified
lock file. A reproducible host installation (run from services/runtime) is:

    uv venv /opt/ordivon/runtime-pg-operator/.venv --python python3
    uv pip sync --python /opt/ordivon/runtime-pg-operator/.venv/bin/python \
        requirements-runtime-pg-operator.lock.txt --require-hashes

Run the operator entrypoint through that environment's Python interpreter,
with its separately provisioned PostgreSQL DSN and exact service allowlist.
Do not assume the interactive shell's site packages are present for systemd.
The pinned operator driver is independent of requirements-tooling.lock.txt,
which is only for development checks.

The independently qualified operator module is
scripts/ordivon_runtime_pg_operator.py (entrypoint
scripts/ordivon-runtime-pg-operator). It does not implement another
Registry, process manager, runner or installer. It imports and reuses
the existing Runtime deployer's candidate manifest, source ref
authorization, file preimage and atomic copy, systemd controls, MCP
readiness probe, rollback and immutable receipt primitives.

Before any production invocation, an independently installed operator
must be given its own PostgreSQL connection through
ORDIVON_PG_RELEASE_OPERATOR_DSN and a nonempty, exact, operator-owned
ORDIVON_PG_RELEASE_ALLOWED_SERVICES_JSON. Neither value comes from MCP
Tool arguments. Its PG role must be able to update the protected
_stage_control.promotion_allowed column; the ordinary Runtime
application role must NOT. Rows source, release and epoch must be
independently qualified for the same physical PG WAL timeline and
source SHA. The referenced ReleaseEffect must already be atomically
admitted by the separately qualified PostgreSQL contract. The existing
PG MCP server still does NOT advertise release.apply.

An inspection or apply operation binds: authenticated principal,
clientRequestId, effectId, complete request/Job/Effect digests,
40-character Git commit, exact manifest SHA-256, expected Tool count,
service, receipt root and candidate/installed artifact sets. The
operator first commits one release-specific dispatch event in
PostgreSQL, then uses a second transaction and OS flock to fence
ordinary admission while draining, stopping systemd, revalidating
candidate/world inputs, replacing exact bytes and restarting. It
requires real PG MCP Catalog readback. An attempted partial rename is
already a physical effect. On a qualified unchanged PG epoch, rollback
restores the original bytes; uncertainty suppresses unsafe rollback.

An unknown dispatch COMMIT or missing result receipt is NEVER
auto-redispatched. A verified immutable operator result is committed as
the distinct RELEASE_EFFECT_RECEIPTED event rather than pretending
the normal Runner observed a PROCESS_EXITED event. PG terminalization of a successful installation requires exact installed
artifact digests and live MCP tool catalog. A qualified deterministic
pre-dispatch refusal has a distinct no-install failure receipt; uncertain
physical effects still require reconciliation. In both cases release.get
is a separate authenticated read/receipt verification.
An already-terminal exact replay does not repeat systemd or reinstall,
including if new-release qualification was later revoked.

Execute the disposable real-system acceptance explicitly from
services/runtime after building ordivon-runtime-runner and
ordivon-runtime-pg with their documented Cargo features:

    ORDIVON_RUN_NATIVE_PG_SYSTEMD_RELEASE=1 python3 -m unittest discover -s scripts/tests -p test_pg_operator_release.py -v

That test creates its own PostgreSQL cluster, its own unique temporary
systemd unit, and a real MCP endpoint. It replaces only its temporary
binary and reads release.get from the restarted service, then removes
the unit and database. Failure tests also cover a forged result,
Operator privilege and WAL-epoch revocation, unknown dispatch reply,
partial file replace, systemd start failure and exact replay.

**Live release capability is not installed release evidence.** A Linux PG
Runtime can report `structuredReleaseConfigured=true` and accept a
`release.apply` as one durable ReleaseEffect while the independent Root
dispatcher is configured, without replacing the live Server/Runner. The
source candidate distinguishes durable release intent from the independent
operator's dispatch boundary: before that boundary ordinary Jobs can
continue; after it new ordinary admission is fenced until qualified
settlement. This candidate contract must not be mistaken for installed
production behavior. Do not create a second cordon or hold the source/
transaction lock while older Jobs need to terminalize. A release
can still finish `not_committed` when previously admitted Agent Jobs
exceed the Root Operator's finite `drainSeconds` budget.

Before a fresh source-qualified release, read the actual Root operator
configuration and effective systemd one-shot `TimeoutStartUSec`:
`drainSeconds`, MCP `waitSeconds`, stop/start, physical preimage
retention and possible rollback must fit a bounded, verified maintenance
window. Never cancel unrelated Owner Jobs to obtain a green drain and
never replay a terminal failed ReleaseEffect under the old identity.
Only the original `release.get` result, immutable operator receipt,
exact installed Server/Runner digests and live authenticated MCP
readback can establish a completed installation; an accepted request,
source merge, or successful disposable PostgreSQL test cannot.

### PostgreSQL serialization-abort admission (2026-11-08)

PostgreSQL SQLSTATE 40001 means a Serializable transaction was aborted and
the complete admission read/decision/write sequence must be replayed from a
new snapshot. Runtime retries only a proven, pre-COMMIT 40001 from its
PostgreSQL admission transaction, with bounded 4/8/16/32/64/64/64ms pauses
and at most eight attempts. If contention persists, the last 40001 remains
visible rather than falsely claiming the Job was delivered.

This must not be generalized to a failed transport response, an uncertain
COMMIT acknowledgement, post-admission observation, or an effect-opaque
workspace.exec that may have run a Git command. Those require exact
clientRequestId/Job/Artifact/consumer readback before redispatch, not another
automatic execution. On job.observe, successful principal-scoped authorization establishes durable Job identity; errors after that observation retain operationId and require reconcile-first recovery. PostgreSQL's documented transaction-retry rule applies
to database transactions, not arbitrary process side effects.

## Real-system release acceptance

Portable CI proves source, schema, Registry, protocol, operational-script, documentation, dependency, and secret-scanning contracts. It cannot prove the production systemd/cgroup path.

The real-system gate is:

```bash
export ORDIVON_ACCEPTANCE_OUTPUT=target/acceptance/runtime-system-acceptance.json
scripts/local-acceptance run
```

This executes all ignored systemd/cgroup fixtures serially and then performs the complete public MCP journey against a temporary loopback Runtime. The optional output path receives a JSON receipt binding the tested source commit, candidate binary digests, Tool catalog digest, and every asserted journey check.

Run this path on an owner-trusted environment that satisfies the root, systemd, and cgroup v2 requirements; ordinary hosted CI is not equivalent evidence. A release that changes dispatch, Runner behavior, supervision, cancellation, authority profiles, resource controls, or recovery must retain a successful receipt for the exact candidate commit.

## Native Windows acceptance

The Windows Job Object launcher has a separate low-level real-system acceptance because ordinary Linux CI cannot exercise Win32 Job ownership:

```bash
scripts/windows-job-launcher-acceptance.py
```

That proof exercises launcher mechanics only. The Runtime acceptance boundary is the native Windows service: SCM owns daemon lifecycle, the node advertises only `windows_native`, the launcher/privileged broker are native Windows files, and WSL is not a provider or transport dependency.

For a release/cutover acceptance, preserve evidence for all of the following:

1. The PostgreSQL service `OrdivonRuntimePg` is `Running` with automatic SCM start.
2. Windows `runtime.describe` reports a native Windows node and only the `windows_native` execution target.
3. A limited native execution succeeds and commits launcher/target identity evidence.
4. An elevated native execution succeeds only through configured, already-present elevated provider authority.
5. Exact replay does not redispatch the effect.
6. Timeout/cancel removes the Windows Job process tree and Attempt-scoped Power Request.
7. Native immutable-input execution is limited-only and the committed limited child cannot mutate or rename the protected presentation tree.
8. Stopping the WSL distribution leaves the Windows Runtime service, native cloudflared ingress, and remote `runtime.describe` available.
9. After a real Windows reboot, SCM and ingress recover without WSL assistance.

`ORDIVON_WINDOWS_WSL_DISTRIBUTION`, `WSL_INTEROP`, `\\wsl.localhost` path projection, the WSL systemd Windows carrier, and the old WSL restart watchdog/supervisor are retired. Historical destructive-WSL evidence remains useful as migration evidence, but it is not part of the current operational procedure.

See `RUNTIME_WINDOWS_R6C_ACCEPTANCE_R1.md` for the historical R6 migration ledger and `NATIVE_RUNTIME_NODES_R1.md` for the node-ownership design history.

## Contained-local acceptance

The contained profile has a root/systemd integration fixture that uses the real Runner and cgroup v2. It proves that an unmounted secret below host `/var` is invisible, network socket creation or connection is blocked, the Workspace remains writable, inherited credential variables are absent, the systemd/Runner cgroup identity remains consistent, and `terminal_evidence` reports a clean process tree with the supplied foreign reference.

```sh
cargo build -p ordivon-runtime-core --bin ordivon-runtime-runner
ORDIVON_RUN_INTEGRATION=1 \
ORDIVON_RUNNER_PATH="$CARGO_TARGET_DIR/debug/ordivon-runtime-runner" \
  cargo test -p ordivon-runtime-core \
  runtime::integration_tests::contained_local_hides_unmounted_state_blocks_egress_and_preserves_evidence \
  -- --ignored --nocapture
```

A failed namespace setup is terminal `RUNNER_START_FAILED`; contained execution does not retry as trusted-local. `ProtectControlGroups=yes` is intentional: it keeps the host cgroup path readable but immutable so Runner-start identity, cancellation, restart recovery, and recursive residual checks refer to the same supervisor object. The stronger `strict` cgroup namespace is not used because it rewrites the Runner-visible path to `/` and destroys that identity invariant.


## PostgreSQL runtime remote authentication

The `ordivon-runtime-pg` loopback listener accepts its existing `ORDIVON_PG_TOKEN`
for trusted-local calls. Remote access is opt-in: configure
`ORDIVON_REMOTE_BEARER_TOKEN_FILE` with an absolute, private regular file containing
an independently rotatable remote token of at least 32 characters. It must differ
from the local token. Tokens and JWTs are transport credentials; PG retains the
configured static `ORDIVON_PG_PRINCIPAL` for admitted calls.

To retain Cloudflare Access Managed OAuth ingress, set `ORDIVON_TRUST_CF_ACCESS=true`,
`ORDIVON_CF_ACCESS_ISSUER` and `ORDIVON_CF_ACCESS_AUDIENCE`. The PG endpoint reuses
the existing RS256 Access verifier, including issuer, audience, expiry and JWKS
validation. `ORDIVON_CF_ACCESS_JWKS_URL` is optional. JWKS are loaded lazily, so a
provider outage denies Access requests without breaking either Bearer path.
Missing or invalid credentials return HTTP 401 before MCP session admission.
The MCP transport keeps its default loopback Host allowlist. Public Tunnel ingress
must additionally declare exact public hostnames in `ORDIVON_PG_ALLOWED_HOSTS_JSON`
(a JSON string array). An authenticated request using any other Host is rejected
with HTTP 403; authentication success does not bypass Host validation.
Restore the operator-owned JWKS direct-egress environment when replacing service
EnvironmentFile lists; do not silently drop its NO_PROXY configuration.

Cloudflare control-plane API credentials are separate. An account-owned API token
uses `/accounts/{account_id}/tokens/verify`; a user API token uses
`/user/tokens/verify`. Neither is a Runtime Bearer or Access service token. Keep
control-plane tokens outside the Runtime service environment. Browser Integrity
Check exceptions for machine MCP clients should match only the named Runtime
hostnames and `/mcp` paths, preserving Access and origin authentication.

Before deployment, verify local Bearer, independent remote Bearer, genuine signed
Access assertion, rejection of missing/forged authentication, and MCP discovery.
Use the owner-native `cargo test -p ordivon-runtime-mcp --features postgres-runtime
--bin ordivon-runtime-pg` for transport and signature checks, and explicitly run
`--test pg_vertical -- --ignored --test-threads=1` after building the native Runner
for disposable PostgreSQL lifecycle verification. A transport repair does not
import historical state or authorize a schema epoch transition.

### PostgreSQL Workspace activity generation (additive R1)

Before enabling the native age24 lifecycle consumer on an existing qualified
Runtime schema, the existing authorized PostgreSQL operator must install
`crates/ordivon-runtime-core/sql/pg_workspace_activity_generation_r1.sql` from
the exact protected release source. Use the existing native psql maintenance
procedure with `-X -w -v ON_ERROR_STOP=1`, the approved schema-owner connection,
the exact private Runtime schema as search_path, the existing qualified writer
role bound as the session setting ordivon.activity_writer_role, bounded lock/statement
timeouts, and the existing admission fence. Verify the qualified writer
source/epoch and backup/restore compatibility before changing schema; never
use a historical staging schema or the Runtime job's ordinary writer role as
DDL authority. The SQL owns its transaction, table lock, backfill, triggers and minimal
projection grants to the existing writer.

The existing Workstation `ansible/postgresql-backup.yml` also exposes the
explicit `runtime_activity_generation` maintenance tag (excluded from routine
convergence). Supply the approved `runtime_activity_database`,
`runtime_activity_schema`, and `runtime_activity_writer` using the existing
inventory endpoint. Run with `--check` to observe the target and existing
projection without DDL; only request apply after the operator qualification
above. The native psql invocation consumes this same SQL file; an already
present projection is verified rather than replayed. This entry point does
not itself qualify the writer epoch, control admission, or reopen the fence.

Before reopening admission, verify the existing qualified writer has only
SELECT/INSERT/UPDATE on the activity projection (no DELETE or TRUNCATE),
expected table/index and enabled
trigger identities, backfilled generation/count and latest-created timestamp
against the fenced retained history. Verify a normal writer admission and
exact replay through the existing Runtime consumer. The migration is one-shot:
a duplicate invocation fails atomically, so after uncertain completion
inspect the actual catalog and writer privileges rather than blindly rerun or
drop the witness. Keep admission fenced if any step is incomplete. Do not
downgrade by discarding the persistent witness: establish old-binary writer
compatibility before rollback. Only after this readback and qualified helper/
unit installation should the existing native-age24 plans be evaluated without
`--apply`; physical retirement remains governed by the native close contract.

### PostgreSQL Artifact Job lookup index (additive R1)

The fresh-epoch schema includes `idx_artifacts_job`, a non-unique B-tree
on `artifacts(job_id)`. It is a derived query access path, not new execution,
retention, or Artifact authority. The existing Attempt composite unique index
continues to serve the reverse lookup.

For an **existing, operator-approved active Runtime schema**, use
`crates/ordivon-runtime-core/sql/pg_artifact_job_lookup_r1.sql` with native
`psql -X -w -v ON_ERROR_STOP=1` in autocommit mode, explicitly supplying
`search_path`, `ordivon.runtime_schema`, and `ordivon.source_sha256` as
connection/session settings (for example via approved PGOPTIONS). Connect using the approved
operator DSN through the normal secret handling; never place credentials
in logs. Do not use `--single-transaction`. Set bounded lock/statement
timeouts appropriate to the measured table size and active workload.
Do not apply to a historical staging schema, restored unqualified epoch,
public or Harness. The operator must separately exclude concurrent schema
administration, source/epoch cutover and maintenance conflicts; the script's
preflight is not a lock spanning concurrent index construction.

The migration verifies current source and native physical epoch both before
and after DDL, uses `CREATE INDEX CONCURRENTLY`, and accepts an existing
same-name object only if PostgreSQL catalogs verify the exact usable
index (default B-tree, one key, no predicate, expression or INCLUDE).
No automatic DROP/REINDEX is performed. An interrupted build can leave an
invalid index: inspect the native catalog and `pg_stat_progress_create_index`,
resolve the incomplete object under the operator's own approved maintenance
procedure, then rerun. A successful psql exit and native catalog readback
are required; a matching name alone is not acceptance. Reverify the qualified
epoch and actual consumer plans after the operation. Measure write overhead,
index space and both read directions before claiming a performance win.
Reverting this derived access path is a separate operator-approved
`DROP INDEX CONCURRENTLY` of the exact qualified index, not data retirement.


### Independent native Runtime site unit

The site unit is independently versioned from the PG payload and reclaimer.
Stage the exact canonical `packaging/systemd/ordivon-runtime.service` beside
`packaging/arch/site-unit/PKGBUILD` in a private build directory; use native
`makepkg` to verify the declared source digest and produce the archive.
For a reviewed site-specific declaration, stage that approved file instead,
advance the site package version/release, and regenerate the source checksum
with native `updpkgsums`. Retain the old archive and the approved source;
do not include environment-file contents in the package.

The unit is a pacman backup file. Review any resulting `.pacnew` against the
actual site's effective systemd configuration before activating it. A package
transaction is not evidence that a changed unit has been loaded. Preserve
the site-specific environment, authentication, networking and resource
directives, verify with the native systemd parser and compare effective
properties across daemon-reload. Use the existing release transaction for
binary upgrades and rollback; neither archive should own this site unit.
