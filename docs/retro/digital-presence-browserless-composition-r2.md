# Digital Presence R2 — Existing Browserless Carrier Composition

Date: 2026-10-18
Source base: Ordivon main `18a2fcf169205a1c20fa46b212fa96f7691934f8`.
Scope: test-only Browserless/Browser Use/Harness composition; no production carrier deployment.

## SEE: qualified boundary vs former failure

R1 already qualified exact Harness ToolProgram, synthetic restart and real local
Chromium. It did **not** qualify the separate Browserless Chrome carrier because
`podman run -p 127.0.0.1::<port>:3000` returned CDP `EHOSTUNREACH`.

R2 reproduces and reduces the boundary to a small network-carrier difference:
the same pre-cached `ghcr.io/browserless/chromium` image, served with the
official `HOST=127.0.0.1` and `PORT=<random-loopback-port>` options
under an **ephemeral, isolated Podman container** with `--network=host`.
No `-p` port-forward/NAT layer is involved. The Browserless endpoint is
only reachable over local loopback and requires a one-run randomly generated
TOKEN. No public URL or actual user account is opened.

This proves the host-loopback path for this test node. It does **not**
prove a universal production networking remedy or license modifying live
Browserless/Network-owned shared carriers.

## CHOOSE: reuse rather than implement

- Harness already owns `HarnessToolProgramAction`,
  `HarnessToolObservation`, `HarnessToolProgramActionExecutor` and
  `recover_tool_program_action`.
- Browserless already owns Chromium execution and CDP.
- Existing `browser_use_browserless.py` already exposes
  `open/observe/click/close` with explicit affordance identity.
- The test adds no new runtime code, scheduler, workflow store, network
  manager, account manager or mobile driver.

## CHECK: owner-native evidence

Tight live carrier smoke:
- `job-01a14ea4-e9fb-7b90-b30b-cdb9f746b2e8`:
  temporary container started; Browserless `/pressure` HTTP 200;
  Playwright CDP connected; synthetic page changed home→library;
  Podman cleanup returned 0.

Native Browser Use façade smoke:
- `job-01a14eaa-29b9-7c40-baed-c2e5362c4054`:
  existing Browser Use façade performed
  open→observe→click→observe on a `data:text/html` fixture,
  recognized a button from the accessibility affordance list,
  and independently observed changed visible text.

Automated node qualification:
- `services/harness/tests/test_digital_presence_browserless_qualification.py`.
- `job-01a14eab-9a91-75c2-b651-0b414bd19c28`: 6/6 PASS.

The six tests prove:
1. An omitted token is rejected by Browserless `/pressure`.
2. The existing Harness ToolProgram completes through real isolated
   Browserless CDP with DOM/readback + screenshot digest.
3. Simulated provider exit 0 without semantic page change produces UNKNOWN,
   not an Experience checkpoint.
4. An action physically delivered but returning UNKNOWN is not automatically
   reissued.
5. An exact account binding change blocks action before dispatch.
6. The **existing** Browser Use façade rejects a changed/incorrect button
   affordance and then correctly executes an admitted role/name click with
   independent second observation. Uses a test-only temporary config
   and test-only token, never the production Browserless profile.

## SCIENTIFIC / AUTHORITY LIMITS

- A page route on `*.invalid` and `data:` is not a real website or platform account.
- The fake semantic provider and transient filesystem Experience checkpoint
  remain test fixtures, not production claims.
- The R1 restart guarantee belongs to the real *local Chromium* qualification,
  not to ephemeral Browserless session persistence. Browserless reconnect after
  provider loss is a distinct test frontier.
- The root system's `browser-agent-22` was `READY_ON_DEMAND` at R1;
  R2 never activated or modified the live carrier or its token.
- Real Android Emulator and system image were absent in the WSL2 census;
  `/dev/kvm` was unavailable. Chromium mobile touch is browser-only.
- The previous EHOSTUNREACH occurred with a published Podman bridge port;
  root cause within Netavark/firewall is not independently established.
  The host-loopback route is a proven **minimal bypass** rather than a
  claim that the NAT path is repaired.

## NEXT MINIMAL FRONTIER

Use this qualification as a node-local source test. If a production user task
needs actual Browserless agent sessions, qualify the existing owner-native
cold start / namespaced Network path rather than changing provider lifecycle
from an unrelated experimental tool.

For Android, first discover an actually supported emulator carrier and
host virtualization ability (Windows or Linux); otherwise keep the Android OS
qualification UNKNOWN. Do not install a new simulator solely to conceal an
unsatisfied virtualization prerequisite.
