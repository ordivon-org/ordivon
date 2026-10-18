# Native Windows R6c Remaining LEGO Plan R2

> **Historical planning snapshot:** `C4/C5 pending` records the 2026-09-19 planning frontier. It is superseded for current standing by [`RUNTIME_WINDOWS_R6C_ACCEPTANCE_R1.md`](RUNTIME_WINDOWS_R6C_ACCEPTANCE_R1.md), which records the later C5 live-topology cutover and WSL-carrier retirement. Do not use this file as current deployment or topology truth.

Status at the recorded planning frontier: C1/C2/C3 PASS; C4/C5 pending
Date: 2026-09-19
Candidate service: OrdivonRuntimeR6Candidate
Candidate node: windows-main-r6-candidate
Candidate endpoint: 127.0.0.1:18997
Production endpoint 127.0.0.1:8897 remains out of scope until final cutover.

## LEGO C1 — crash / SCM recovery

Verified on 2026-09-20 against release 00ae7525ff0d444f91f6250d5f055c635c0e092e: **PASS**.

Bound crash witness:
- harness Job job-01a0bd5c-d89e-7e31-9db5-7e331c9bfa67;
- candidate PID 18528 -> 13248;
- old PID absent after recovery;
- SCM state returned to Running;
- authenticated runtime.describe before/after reported the same native windows-main-r6-candidate node.

Later repeated faults advanced SCM to its third 60-second recovery action. The final C2 run
therefore also exercised candidate PID 5180 -> 7032 under the longest configured restart delay.

Authority owner:
- Windows SCM owns service failure detection and restart timing.

Fault:
- terminate only the candidate service process, never the live Linux Runtime.

Current candidate SCM recovery policy:
- restart after 5 seconds on the first failure;
- restart after 15 seconds on the second failure;
- restart after 60 seconds on the third and subsequent failures;
- failure counter reset period is 86400 seconds.

Acceptance harness rule:
- the recovery observation window must cover the longest configured SCM delay plus startup/probe margin;
- the current harness uses 90 seconds and records that value in its evidence;
- a fixed 30-second window is invalid because repeated acceptance faults legitimately advance SCM to the 60-second action.

Required evidence:
1. bind candidate PID before the fault;
2. cause an unambiguous non-graceful exit;
3. observe the candidate endpoint become unavailable or service process identity disappear;
4. observe SCM return the service to RUNNING;
5. bind a different process identity after restart;
6. authenticated MCP runtime.describe succeeds from the restarted process.

Acceptance:
- all six observations belong to one causally bound experiment.

Non-evidence:
- a lost external probe Attempt by itself;
- HTTP 401 without proof that a crash actually occurred;
- SCM configuration read-back without failure injection.

## LEGO C2 — active Job reconciliation

Verified on 2026-09-20 against release 00ae7525ff0d444f91f6250d5f055c635c0e092e: **PASS**.

Final authority-correct witness:
- acceptance harness Job job-01a0bd75-b54d-78a2-b6f6-1197f29c0007;
- prepared source created by the real limited service identity;
- target Workspace ws-r6c-native-recovery-1aaa4fb800bd424f;
- target Job job-01a0bd75-b93e-7a91-a921-2887b415179d;
- target Attempt attempt-01a0bd75-b93e-7a91-a921-289b1a392b9b;
- Runtime PID 5180 -> 7032;
- recovery observation window 90s, covering the configured 60s final SCM action;
- target terminal state succeeded, delivery committed;
- stdout R6C_ACTIVE_JOB_DONE;
- exact replay returned the same Job and Attempt identities;
- replaySameJob = true;
- post-fault Doctor Job job-01a0bd77-0258-7153-81ae-77d1d655757a reported
  integrityCheck=ok, violationCount=0, recoveryRequiredAttempts=0, migration 6.

A previous 60-second-window run also proved that the Windows Job Object target completed while
the Runtime service was down, and exact replay later returned the same Job/Attempt. The only
failure in that run was the obsolete fixed 30-second SCM observation timeout.

Authority owner:
- Runtime Registry/Attempt reconciliation owns physical execution truth after restart.

Setup:
- admit one candidate-owned Windows Job whose target remains live long enough to overlap a Runtime
  service crash.

Fault:
- crash the candidate Runtime service process while that Job is nonterminal.

Required evidence:
1. exact Job and Attempt identities are durable before the fault;
2. restart does not create a second Job for the same client request;
3. the surviving/terminated Windows Job Object state is observed by the restarted Runtime;
4. terminal classification is based on durable/native evidence, not guessed from transport loss;
5. global/workspace capacity is released only after terminal evidence is committed;
6. exact request replay returns the same Job identity.

Acceptance:
- no duplicate dispatch and no speculative success/failure classification.

Acceptance-tooling residual, not a C1/C2 blocker:
- two earlier fixture workspaces remain as missing-worktree Registry records:
  ws-r6c-native-recovery-509dae846b9c48b0 and ws-r6c-native-recovery-db1bd49be2f34721;
- workspace.list isolates both as dirty_probe issues because their Git worktree metadata was
  removed when an earlier acceptance fixture source was re-materialized;
- current source now repairs the generic workspace.close missing-worktree reconciliation path:
  force=false refuses to guess cleanliness after Git metadata loss, force=true removes the residual
  directory and commits recovered_missing, and expectedSourceStateDigest still fails closed because
  the exact source state cannot be proven after metadata loss;
- the two live candidate records remain untouched until this source change is released to the
  Windows node. Direct SQLite mutation remains prohibited.

## LEGO C3 — WSL independence

Verified on 2026-09-20 against release 00ae7525ff0d444f91f6250d5f055c635c0e092e: **PASS**.

Authority owner:
- Windows SCM / OrdivonRuntimeR6Candidate owns candidate lifecycle and observation;
- the interactive Windows user that owns the Lxss registration owns WSL distribution lifecycle;
- Microsoft wsl.exe remains the fault mechanism and runs under the owning interactive-user identity;
- Workstation owns the node-local Cloudflare connector realization; Runtime Core does not.

Preflight established that neither the limited Windows Runtime service identity nor LocalSystem is
the correct authority for destructive user-WSL lifecycle operations. The qualified interactive-user
carrier was therefore used only to inject the fault.

Accepted experiment:
1. native OrdivonRuntimeR6Candidate was Running/Auto at PID 7032;
2. native Windows Cloudflared was Running/Auto at PID 7464 with four provider-native HA connections;
3. the interactive-user fault executed exact wsl.exe --terminate archlinux and returned exit code 0;
4. archlinux was absent from the post-fault running-distribution observation;
5. Runtime remained Running/Auto at PID 7032;
6. Cloudflared remained Running/Auto at PID 7464 with four HA connections;
7. authenticated remote runtime.describe and a new native Windows Runtime Job both succeeded while
   archlinux was still offline.

Evidence:
- machine-readable witness: docs/evidence/windows-r6c-c3-pass-20260920.json;
- fault evidence digest:
  sha256:75c1b06c9b649ea46f78732e1f8d8a8be724455e22784867ff3fd3957f982d83;
- frozen preflight digest:
  sha256:dfa42acb7aa34ad98cfd0addbd796ccd5ef29ccb0488e87818d29f582156e41a.

Post-acceptance, the WSL-only ordivon-cloudflare-canary.service was disabled and stopped while
production Cloudflare A/B remained active. The Windows Runtime connector remained remotely
reachable after that retirement. This deletes the WSL dependency from the Windows Runtime ingress
without moving Linux Runtime/Host ingress to Windows.

A later wsl.exe --shutdown experiment remains an optional broader workstation fault and is not
required to establish this C3 distribution-independence result.

## LEGO C4 — cold boot / auto start

Pre-reboot baseline frozen on 2026-09-20 for exact release
00ae7525ff0d444f91f6250d5f055c635c0e092e:
- structured-release receipt digest
  sha256:120eb79f9fe5e8a0dee3206b82f412f8ce8b23a303409ccd5957d98e3fe13360;
- candidate-manifest digest
  sha256:aa998de651709323e7b480f0554257291b7f502f561c338940c01e0b6da40db3;
- preflight v3 evidence digest
  sha256:dfa42acb7aa34ad98cfd0addbd796ccd5ef29ccb0488e87818d29f582156e41a;
- Windows boot witness 2026-09-20T13:02:10.5000000+08:00;
- Runtime service was Running / Auto with PID 7032 when the baseline was frozen.

This is only the before-reboot side of C4. It does not turn the earlier reboot into an exact-00ae
cold-boot witness because 00ae was deployed after that boot.

Authority owner:
- Windows boot + SCM AUTO_START.

Required evidence:
1. service is configured AUTO_START before reboot;
2. exact candidate artifact/config digests are recorded;
3. after a real Windows reboot, SCM reports a new boot/process identity and RUNNING;
4. MCP runtime.describe reports the same node/config identity;
5. Registry reconciliation completes without duplicate dispatch.

Safety:
- a real reboot is a host-wide destructive operation. It is deferred until active conversations,
  Runtime workspaces and other host workloads have an explicit recovery disposition.

Acceptance:
- no interactive login, WSL startup, Task Scheduler wrapper or manual command is required.

## LEGO C5 — final cutover and carrier deletion

Authority owner:
- release/cutover operation owns the single production transition.

Preconditions:
- C1 and C2 PASS;
- C3 PASS;
- C4 PASS or an explicitly accepted equivalent boot witness;
- production source/main has absorbed the accepted candidate chain without unresolved concurrent
  changes;
- full Windows/Linux regression gates pass on the exact release commit.

Cutover:
1. make accepted native Windows build windows-main;
2. verify production MCP/tool catalog and native node projection;
3. verify Host/clients can reach the new authority;
4. mark WSL-hosted Windows provider unreachable;
5. delete the WSL Windows control-plane carrier, obsolete watchdog/supervisor material and retired
   EF6 workflow artifacts only after claimant checks.

Terminal condition:
- no production semantic depends on the old WSL-hosted Windows control path.

## Dependency graph

C1 crash recovery
       |
       +------+
       |      |
       v      v
C2 reconciliation   C3 WSL independence
       |              |
       +------+-------+
              |
              v
          C4 cold boot
              |
              v
        C5 final cutover
              |
              v
     compatibility deletion

C1, C2, and C3 are now closed by native candidate evidence. C4 remains deliberately gated
because they can disrupt unrelated active work. Production 8897/windows-main remains untouched.
