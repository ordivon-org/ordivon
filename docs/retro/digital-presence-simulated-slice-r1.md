# Digital Presence — simulated tracer bullet R1

Date: 2026-10-18
Source cut: /root/projects/ordivon @ 3a54b1decd20dde3ae2187921e2b0cfe8d236f40
Producer Workspace: ws-digital-presence-sim-slice-20261018
Mode: isolated candidate, synthetic environment only, zero real account/device/browser effects

## Decision

Do **not** build a second Mobile Runtime, Browser Manager, device scheduler,
Tool Program interpreter, or durable store. Existing Harness
`HarnessToolProgramAction`, `HarnessToolObservation`, and
`recover_tool_program_action` already represent an admitted action program,
evidence observations, and restart continuation.

This tranche adds only a simulated contract/negative-case test. It does not
introduce production modules, accounts, credentials, or new workflows.

## Exact exercised slice

- Agent identity: `agent:sim-alice`
- Environment identity: `environment:simulated-reader-1`
- Account reference: `account:demo-alice`
- Capability surface: synthetic `sim.observe`, `sim.tap`, `sim.verify`,
  `sim.checkpoint`.
- Program: observe home -> tap library -> observe library -> verify transition
  -> save experience checkpoint.
- Durable observation prefix: JSON fixture envelope with canonical content digest.
- Restart: discard in-memory Agent/Bridge and reconstruct from recorded exact
  Harness observations; do not repeat the already-observed tap.
- Experience state: synthetic lastPage and account reference on filesystem,
  **not** a production experience store.

## False-acceptance and regression probes

1. Command exit 0 with no state change stops with UNKNOWN and cannot checkpoint.
2. Unknown delivery stops before another action and is not retried.
3. Account identity swap before action blocks the action.
4. Account swap *after* verification blocks checkpoint.
5. Forged Tool Call identity is rejected by Harness recovery.
6. Durable observation content drift against checkpoint digest fails closed.
7. Unadmitted Tool surface is blocked before execution.
8. Exact test-only repeated effect token does not mutate simulator twice.
   This idempotence is **not** a claim about real messaging/tap providers.

## Evidence (exact Runtime Jobs)

- Initial 6-case RED: `job-01a14e3e-2d87-79e2-ae31-88525b55fed3`.
  One test assertion used an inaccurate error-message regex; logic 5/6 passed.
- Focused/adjacent corrected baseline: `job-01a14e40-3b03-7d80-95c2-c368ca74d011`,
  22 passed.
- Expanded 9-case simulator + original ToolProgram neighbors:
  `job-01a14e41-f0e2-7673-8137-1b4ab565beeb`, 25 passed.
- Whole Harness non-node qualification pytest:
  `job-01a14e42-252e-7df0-b9e6-045e4844932a`,
  **1213 passed, 2 deselected, 114 subtests passed**, 97.85 s.

## Owner boundaries

- Harness: exact Tool Program action admission, cognition/tool effect fencing,
  durable observation semantics and derivation.
- Runtime: physical execution/Job/Attempt and retained Artifact truth.
- Host: Work and collaboration continuity, not physical Tool effects.
- Workstation: node-local native tool/phone carrier and process realization.
- Agent Automation/Temporal: event-triggered and scheduled Agent Run lifetime.
- Browserless: browser process/pool ownership.
- DeviceKit/mobilecli/go-ios/ADB: provider-native UI primitives.

The fake fixture is *not* an independent semantic oracle; its verifier relies on
synthetic page states. The checkpoint digest proves accidental drift detection
only, not provenance against an attacker able to replace the data and digest.
Production evidence must be bound to Runtime/Artifact currentness, provider-native
readback and externally qualified domain predicates.

## Next legal slice

1. Browserless **local static test page** under synthetic account (no real login).
   Replace the fake screen/act adapter with the existing
   `services/harness/scripts/browser_use_browserless.py` seam, retaining the
   Harness observations/action IDs; require independent page-state readback.
2. Test browser process/session interruption and recovery, including readback
   before any replay of uncertain external effects.
3. Only then try physical mobile transport. Existing iOS Workstation source has
   `mobile_ios_tunnel`, go-ios 1.3.2, mobilecli 1.0.20, DeviceKit 0.0.34
   carrier; actual DeviceKit installation/UI E2E was still blocked by Developer
   Mode and approved signing materials in the inspected 2026-10-17 evidence.
4. Add production ExperienceCheckpoint **only if** no existing Artifact/Host
   owner-native state satisfies the actual data model. Do not create a new
   Memory/Identity database on a hypothetical gap.

## Acceptance

- One-sentence kernel: PASS (no new orchestrator needed).
- Module boundary and owner map: PASS for simulated path.
- Minimal simulated vertical slice: PASS.
- False-green/identity/recovery probes: PASS (synthetic only).
- Real browser/media/mobile operation: UNKNOWN, not qualified here.
- Production service release: NOT ATTEMPTED. Source mainline integration requires a separate exact receipt.
