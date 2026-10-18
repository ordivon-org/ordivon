# Digital Presence R3 — Owner-native Browserless & Runtime Artifact qualification

Date: 2026-10-18
Source context: /root/projects/ordivon, baseline main cff8b799e8719a564f8550f46182cec6ce1cba71
Scope: native owner qualification + test-only Experience evidence; no new production services, credentials, session managers or stores.

## CURRENTNESS / objective

Continue R1 synthetic Harness ToolProgram and R2 Chromium/Browserless qualification,
taking the smallest remaining frontier rather than adding a Digital Presence runtime.

**Target 1:** Browserless `browser-agent-22` cold → test session → independently read UI result → explicit close → cold, without touching signed-in sites.
**Target 2:** an actual Runtime Job-produced synthetic Experience observation sequence should survive destruction of its source Workspace and reconstruct its exact Harness ToolProgram outcome in a separate Workspace.
**Target 3:** independently qualify whether Android OS emulator can run on the current Windows/WSL estate; never infer it from Chromium mobile-touch simulation.

## SEE / methods

- Ordivon Recursive LEGO: separated identity, observation/effect, physical carrier, control session and Artifact durability.
- Matt diagnosing-bugs: demanded exact observed errors, tight red/green feedback loops and minimisation.
- ECC automation-audit-ops: distinguished configured, READY_ON_DEMAND and truly tested rather than inferring liveness.
- Superpowers verification-before-completion and TDD: only claim the exact measured predicate and preserve existing owner boundaries.

## ACTIONS & EVIDENCE

### Browserless R3 production-owner cold qualification

Before: `browser-agent-22` doctor = `READY_ON_DEMAND`; native
`ordivon-browserless@22.service` and `ordivon-browser-agent.target` inactive.

One unique test-only session `digital-presence-r3-coldtest-20261018` via
`services/harness/scripts/browser_use_browserless.py` with a synthetic
`data:text/html` Reader page:

1. `open`: `OPENED`
2. `observe --include-text`: `OBSERVED`, button role/name, page text `home`
3. `click --expect-role button --expect-name 'Open library'`: `CLICKED`
4. `observe --include-text`: `OBSERVED`, page text `library`
5. `close`: `CLOSED`; lifecycle `COLD` (carrier Target, Browserless instance and operator proxy stopped)
6. `doctor`: `READY_ON_DEMAND` after close

Source Job:
`job-01a14ee7-6070-7b72-bc0d-84918f4a9830`: **PASS**.

Independent fresh Job:
`job-01a14ee8-e91b-7123-8aa6-618881c3c955`: **PASS**.
It checked native `doctor` after the first Job ended, and verified
`ordivon-browserless@22.service`, `ordivon-browser-agent.target`,
`ordivon-browserless-operator-proxy@22.service` all **inactive**.

This is a real production-owner Browserless cold path and physical session
lifecycle test with a fake webpage, not a real platform identity or real user account.
The test did not use any credential, external website, real Profile or human browsing session.
No operator override/deployment change was made.

### Runtime Artifact Experience evidence

Producer source: existing R1 `test_digital_presence_simulated_slice.py` Harness ToolProgram,
including agent/environment/account identity, observations, target verification,
and a mock ExperienceCheckpoint. It generated a 5-observation canonical
envelope through a **real Runtime Job**.

Producer: `job-01a14ee4-cac4-74a3-a738-a84397ca2918`, succeeded.
The Runtime retained stdout Artifact
`attempt-01a14ee4-cac4-74a3-a738-a854e3abb01f.stdout`,
digest `sha256:b816112aa6ba4d6cdbb63bdf953dfada2da08bc8b2a40d5d644af4a6668b8ad5`,
6,426 bytes.

Procedure:
1. Exact `artifact.read` by producer Job + Artifact ID returned the complete digest-bound bytes.
2. **Closed and physically removed producer Workspace** `ws-digital-presence-artifact-replay-r3-20261018` (closure `removed=true`).
3. Re-read the Artifact through Runtime, rather than the now-absent Workspace.
4. In a new Workspace `ws-dp-experience-artifact-consumer-r3-20261018`,
   reconstituted `HarnessToolProgramAction.from_dict` and
   `HarnessToolObservation.from_dict`, then called the existing
   `recover_tool_program_action`.
5. Recovery projected `terminal=True`, `status=completed`,
   `verified=PASS`, `lastPage=library`,
   `experienceRef=simulated-experience:alice-reader`.
6. Negative probes: modified observation payload fails digest match;
   changed Tool Call ID rejected; changed action ID rejected.

Consumer: `job-01a14ee5-f720-7a53-9341-cba8e0dc5156`: **PASS**.

This qualifies **durable evidence retrieval and exact terminal-replay** after
workspace destruction. It does NOT qualify:
- production Agent Experience semantic indexing/retrieval;
- long-term user memory or data privacy/retention policy;
- provider-native screen/OS state reconstruction;
- cross-device login state or social-account permission;
- attacker-resistant origin signing solely from a plain digest.
No additional Experience database or control plane is currently justified.

### Android emulator native environment

Linux: `/opt/android-sdk/platform-tools/adb` (37.0.1) present; emulator
binary, AVD/system images and `/dev/kvm` absent (prior R2 physical census).

Windows Runtime direct limited-authority check:
`job-01a14ee2-79d0-7ce2-85ad-0018885f434c`:
`VirtualizationFirmwareEnabled=True`, `HypervisorPresent=True`;
common Android Studio/SDK/BlueStacks paths absent.
Windows optional-feature detailed flags were **UNKNOWN** because the
limited token cannot query DISM feature state; do not interpret that denial
as "disabled". Virtualization presence is not emulator startup acceptance.

**Standing:** Android OS emulator still `UNKNOWN / not qualified`.
No huge Android image was installed, no Windows feature mutated, and browser
touch emulation is not relabelled Android.

## COMPETITIVE WIP / NEXT

1. Existing Browserless/Workstation/Network owner: KEEP, no custom replacement.
2. Existing Harness ToolProgram & Runtime Artifacts: REUSE; no new identity,
   effect or storage backend now.
3. Android: HOLD until owner-native simulator carrier or physical phone transport
   is actually qualified. Do not create a speculative emulator framework.
4. Actual video/novel/manga/game semantic Experiences: evaluate one domain-specific
   test predicate after a legitimate media use-case; only add a typed thin
   checkpoint reference if existing Artifact/Host vocabulary proves insufficient.
5. External send/payment/message effects remain separately permissioned and require
   exact read-back; no authority is inferred from browse or storage visibility.

## SHIP / REVIEW

R3 added an evidence record only; no production code or live Browserless
configuration changed. Real owner-native Browserless journey and independent
cold readback: PASS. Runtime Artifact post-deletion replay + negative probes:
PASS. Android Emulator qualification: UNKNOWN. No claim of real-account
automation or production Experience API.
