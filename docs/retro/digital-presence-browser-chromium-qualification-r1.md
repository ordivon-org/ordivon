# Digital Presence Browser/Touch Qualification R1

Date: 2026-10-18
Scope: an isolated Ordivon source Workspace; local test site only
Design rule: DELETE-CUSTOM -> REUSE -> COMPOSE; do not build another runtime/store/scheduler.

## Mechanism

- Reuse the production Harness `HarnessToolProgramAction`,
  `HarnessToolObservation`, `recover_tool_program_action` and
  `HarnessToolProgramActionExecutor` unchanged.
- Reuse the previous Digital Presence synthetic ToolProgram with exact
  agent/environment/account references and admitted `sim.*` test capabilities.
- Change **only** the test adapter to Playwright's real headless Chromium
  implementation, using an existing version-matched Chromium executable.
- Entire test site is fulfilled in-process for `https://reader.ordivon.invalid/`.
  No actual website, user profile, login, or account is touched.
- Page state is browser-owned localStorage, not the synthetic Python device state.
- A fresh DOM readback and an accessibility-tree/screenshot digest are collected.
- Process restart closes Chromium and starts a distinct process using the same
  isolated Playwright user-data directory; existing Harness observation identity
  derives the remaining steps without re-clicking.

## Tests (seven explicit node qualifications)

1. Actual Chromium process restart + durable prefix replay, with zero second click.
2. Simulated provider exit=0, no real DOM change -> UNKNOWN; no experience checkpoint.
3. Real click delivered, receipt UNKNOWN -> do not repeat it automatically.
4. Agent/account binding swap before click -> reject and preserve page state.
5. Chromium mobile-sized viewport + coarse touch -> same ToolProgram.
6. Two distinct browser storage profiles -> independent progress (not a real
   platform account isolation test).
7. Binding changes **after** semantic verification -> refuse checkpoint.

Source: `services/harness/tests/test_digital_presence_chromium_qualification.py`.
These cases are marked `node_qualification` because the node-local existing
Chromium carrier is not a source-hermetic CI dependency. Source review/test
discovery does not imply the tests ran on every node.

Observed results:
- First real Chromium browser persistence proof: Runtime Job
  `job-01a14e86-662b-7363-a870-31e74790bc25`: PASS;
- four real Chromium Harness tests:
  `job-01a14e89-bd36-7661-9062-31ad9c8d5e73`: 4 passed;
- expanded old simulator + real Chromium/touch:
  `job-01a14e8c-0b76-7111-b9a1-edd0012b4334`: **16 passed**;
- dedicated Ruff: `job-01a14e8a-b79e-7871-baca-305202e67a19`: PASS.

## Browserless physical boundary

The existing Browser Use -> Browserless adapter is
`services/harness/scripts/browser_use_browserless.py`.
Read-only native `doctor`:
- Runtime Job `job-01a14e8a-97fe-7f23-9e39-eb53ff06a14e`;
- Browser Use executable 0.1.13 AVAILABLE;
- Browserless `browser-agent-22`: `READY_ON_DEMAND`, not currently healthy;
- no shared provider activation or real account interactions were performed.

An independent, local-only Podman Browserless container was attempted using
the existing local image, with an ephemeral loopback port and a synthetic
token. Runtime Job `job-01a14e8e-3d08-72b0-9248-0ebbf56c075e`:
container start PASS; CDP connect **EHOSTUNREACH** to the forwarded port;
Browserless-backed GUI effects therefore **NOT QUALIFIED** on this path.
The one-off container was removed successfully (cleanup return 0).
This network reachability gap must not be recast as a browser automation
semantic defect or as evidence of the shared provider's inability to work.
Do not create a new Browserless manager to address it.

## Android environment

Read-only Linux census:
- `/opt/android-sdk/platform-tools/adb`: version 37.0.1 present.
- `/opt/android-sdk/emulator`: absent.
- Android system images and AVDs: absent.
- `/dev/kvm`: absent in current WSL2 host.
- No cached Podman Android container image found in the inspected inventory.
- The Chromium touch/mobile viewport is a **browser touch simulation**,
  **not** Android OS, AccessibilityService or ADB qualification.

Android Emulator download/bootstrap is deferred until there is a supported
virtualization or container mechanism; do not add a heavyweight Android image
to fill an unqualified environmental gap by guesswork. Android provider
semantics still require independent owner-native qualification.

## Boundaries and remaining gaps

- PASS: real browser DOM and visual observation, click/readback, exact Harness
  ToolProgram reuse, restart, negative cases, isolated browser profiles.
- UNKNOWN: production Browserless CDP path (isolated loopback EHOSTUNREACH).
- UNKNOWN: actual Android OS emulator/phone actions.
- UNKNOWN: persistent ExperienceCheckpoint promoted into Host/Artifact authority;
  this is a test-owned file only.
- UNKNOWN: third-party app, login, notification, media and game semantics.
- Production Browserless session, platform account and real phone were not
  mutated. No new production model, database, workflow manager or adapter
  registry was created.

## Next smallest qualified frontier

1. Verify actual Browserless network/cold-lane routing through the existing
   Workstation/Network owner, without touching a real account.
2. Attach an isolated local test page to the existing Browser Use/Browserless
   adapter only after a reachable owner-native browser carrier is established.
3. Select an available Android VM/container provider with real local
   virtualization support, or keep Android under UNKNOWN.
4. Only introduce durable ExperienceCheckpoint production code once a proven
   semantic gap remains after composing Harness observations + Runtime Artifacts
   + Host/Agent working state.
