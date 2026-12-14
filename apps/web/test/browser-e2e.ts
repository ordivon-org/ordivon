import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";

import { chromium } from "playwright";

import { createWebApp } from "../src/app.ts";
import type { WebConfig } from "../src/config.ts";
import { WebStore } from "../src/store.ts";

const config = {
  host: "127.0.0.1",
  port: 0,
  origin: "http://localhost:0",
  rpID: "localhost",
  rpName: "Ordivon Browser E2E",
  databasePath: ":memory:",
  bootstrapEnrollmentToken: "browser-bootstrap",
  sessionIdleSeconds: 300,
  sessionAbsoluteSeconds: 3600,
} satisfies WebConfig;

const chromiumExecutable = process.env.ORDIVON_WEB_CHROMIUM_EXECUTABLE ?? chromium.executablePath();
if (chromiumExecutable === "") {
  throw new Error("ORDIVON_WEB_CHROMIUM_EXECUTABLE must not be empty");
}
const bootstrapToken = config.bootstrapEnrollmentToken;
if (bootstrapToken === undefined || bootstrapToken === "") {
  throw new Error("bootstrap enrollment token is required for browser e2e");
}

const store = new WebStore(":memory:");
const app = await createWebApp(config, { store });
await app.listen({ host: config.host, port: config.port });
// The kernel owns port allocation. Use this exact listener's port for all
// WebAuthn, same-origin and audience checks before sending any requests.
const address = app.server.address();
assert.ok(address !== null && typeof address !== "string");
config.port = address.port;
config.origin = "http://localhost:" + address.port;


const browser = await chromium.launch({
  headless: true,
  executablePath: chromiumExecutable,
  args: ["--host-resolver-rules=MAP localhost 127.0.0.1"],
});
const context = await browser.newContext();
const bundlePath = fileURLToPath(
  new URL(
    "../node_modules/@simplewebauthn/browser/dist/bundle/index.umd.min.js",
    import.meta.url,
  ),
);
await context.addInitScript({ path: bundlePath });
const page = await context.newPage();
const cdp = await context.newCDPSession(page);
await cdp.send("WebAuthn.enable");
const virtual = (await cdp.send("WebAuthn.addVirtualAuthenticator", {
  options: {
    protocol: "ctap2",
    transport: "internal",
    hasResidentKey: true,
    hasUserVerification: true,
    isUserVerified: true,
    automaticPresenceSimulation: true,
  },
})) as { authenticatorId: string };

try {
  await page.goto(config.origin + "/", { waitUntil: "domcontentloaded" });

  const auth = await page.evaluate(
    async ({ bootstrapToken }) => {
      const api = (globalThis as unknown as {
        SimpleWebAuthnBrowser: {
          startRegistration(input: { optionsJSON: unknown }): Promise<unknown>;
          startAuthentication(input: { optionsJSON: unknown }): Promise<unknown>;
        };
      }).SimpleWebAuthnBrowser;

      const enrollOptions = await fetch("/api/auth/enroll/options", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-bootstrap-enrollment-token": bootstrapToken,
        },
        body: JSON.stringify({
          principalId: "principal:browser-e2e",
          userName: "browser-e2e",
          displayName: "Browser E2E",
        }),
      });
      const enrollment = (await enrollOptions.json()) as {
        challengeId: string;
        options: unknown;
      };
      const registration = await api.startRegistration({
        optionsJSON: enrollment.options,
      });
      const enrollVerify = await fetch("/api/auth/enroll/verify", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-bootstrap-enrollment-token": bootstrapToken,
        },
        body: JSON.stringify({
          challengeId: enrollment.challengeId,
          response: registration,
        }),
      });
      const enrollVerifyBody = await enrollVerify.json();

      const enrollReplay = await fetch("/api/auth/enroll/verify", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-bootstrap-enrollment-token": bootstrapToken,
        },
        body: JSON.stringify({
          challengeId: enrollment.challengeId,
          response: registration,
        }),
      });

      const loginOptions = await fetch("/api/auth/login/options", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ userName: "browser-e2e" }),
      });
      const login = (await loginOptions.json()) as {
        challengeId: string;
        options: unknown;
      };
      const assertion = await api.startAuthentication({
        optionsJSON: login.options,
      });
      const loginVerify = await fetch("/api/auth/login/verify", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          challengeId: login.challengeId,
          response: assertion,
        }),
      });
      const loginVerifyBody = await loginVerify.json();

      const loginReplay = await fetch("/api/auth/login/verify", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          challengeId: login.challengeId,
          response: assertion,
        }),
      });

      return {
        enrollOptions: enrollOptions.status,
        enrollVerify: enrollVerify.status,
        enrollVerifyBody,
        enrollReplay: enrollReplay.status,
        loginOptions: loginOptions.status,
        loginVerify: loginVerify.status,
        loginVerifyBody,
        loginReplay: loginReplay.status,
      };
    },
    { bootstrapToken },
  );

  assert.equal(auth.enrollOptions, 200);
  assert.equal(auth.enrollVerify, 200);
  assert.equal(auth.enrollReplay, 409);
  assert.equal(auth.loginOptions, 200);
  assert.equal(auth.loginVerify, 200);
  assert.equal(auth.loginReplay, 409);

  const cookies = await context.cookies(config.origin);
  const session = cookies.find((cookie) => cookie.name === "__Host-session");
  assert.ok(session);
  assert.equal(session.secure, true);
  assert.equal(session.httpOnly, true);
  assert.equal(session.sameSite, "Lax");
  assert.equal(session.path, "/");

  const grantFlow = await page.evaluate(async () => {
    const api = (globalThis as unknown as {
      SimpleWebAuthnBrowser: {
        startAuthentication(input: { optionsJSON: unknown }): Promise<unknown>;
      };
    }).SimpleWebAuthnBrowser;
    const csrf = await fetch("/api/session/csrf");
    const csrfBody = (await csrf.json()) as { token: string };

    const optionsResponse = await fetch("/api/security/agents/grants/options", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-csrf-token": csrfBody.token,
      },
      body: JSON.stringify({ agentId: "oauth-client:agent-browser-e2e" }),
    });
    const optionsBody = (await optionsResponse.json()) as {
      challengeId: string;
      options: unknown;
      grant: { grantId: string };
    };
    const assertion = await api.startAuthentication({
      optionsJSON: optionsBody.options,
    });
    const verifyResponse = await fetch("/api/security/agents/grants/verify", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-csrf-token": csrfBody.token,
      },
      body: JSON.stringify({
        challengeId: optionsBody.challengeId,
        response: assertion,
      }),
    });
    const verifyBody = await verifyResponse.json();
    const replayResponse = await fetch("/api/security/agents/grants/verify", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-csrf-token": csrfBody.token,
      },
      body: JSON.stringify({
        challengeId: optionsBody.challengeId,
        response: assertion,
      }),
    });
    const grantsResponse = await fetch("/api/security/agents/grants");
    return {
      optionsStatus: optionsResponse.status,
      verifyStatus: verifyResponse.status,
      verifyBody,
      replayStatus: replayResponse.status,
      replayBody: await replayResponse.json(),
      grantsStatus: grantsResponse.status,
      grantsBody: await grantsResponse.json(),
      csrfToken: csrfBody.token,
    };
  });

  assert.equal(grantFlow.optionsStatus, 200);
  assert.equal(grantFlow.verifyStatus, 201);
  assert.equal(grantFlow.replayStatus, 409);
  assert.equal(grantFlow.grantsStatus, 200);
  assert.equal(grantFlow.grantsBody.grants.length, 1);
  assert.equal(grantFlow.grantsBody.grants[0].active, true);
  const hostileAgent = 'agent:<ScRiPt>alert(1)</ScRiPt><img src=x onerror="alert(2)">';
  store.createAgentGrant({
    grantId: "grant:browser-escaping-fixture",
    principalId: "principal:browser-e2e",
    agentId: hostileAgent,
    audience: config.origin,
    allowedActions: ["canary.note.create"],
    resourcePrefixes: ["/canary/notes"],
    expiresAtEpochSeconds: Math.floor(Date.now() / 1000) + 60,
    maxRiskClass: "R2",
    stepUpAtOrAbove: "R4",
    remainingEffects: 1,
  }, Math.floor(Date.now() / 1000));
  const operatorCurrent = await page.goto(config.origin + "/operator/grants");
  assert.equal(operatorCurrent?.status(), 200);
  assert.equal(operatorCurrent?.headers()["cache-control"], "no-store");
  assert.equal(await page.getByRole("heading", { name: "Agent grants" }).count(), 1);
  const hostileRow = page.getByRole("row").filter({ hasText: "grant:browser-escaping-fixture" });
  assert.equal(await hostileRow.getByRole("cell", { name: hostileAgent, exact: true }).count(), 1);
  assert.equal(await hostileRow.locator("script, img").count(), 0);

  const grantRow = page.getByRole("row").filter({
    hasText: grantFlow.verifyBody.grant.grantId as string,
  });
  assert.equal(await grantRow.getByRole("cell", { name: "Candidate (not an admission decision)" }).count(), 1);

  const pendingEffect = {
    effectId:
      "sha256:" +
      createHash("sha256").update("browser-e2e-pending-effect").digest("hex"),
    effectDigest:
      "sha256:" +
      createHash("sha256").update("browser-e2e-pending-digest").digest("hex"),
    action: "canary.note.publish",
    resource: "/canary/notes/browser-e2e-note",
    audience: config.origin,
    riskClass: "R4" as const,
    effectType: "website.canary.note.publish",
  };
  store.registerPendingEffectApproval(
    "principal:browser-e2e",
    pendingEffect,
    Math.floor(Date.now() / 1000),
  );

  const approvalFlow = await page.evaluate(
    async ({ effectId }) => {
      const api = (globalThis as unknown as {
        SimpleWebAuthnBrowser: {
          startAuthentication(input: { optionsJSON: unknown }): Promise<unknown>;
        };
      }).SimpleWebAuthnBrowser;
      const csrf = await fetch("/api/session/csrf");
      const csrfBody = (await csrf.json()) as { token: string };
      const optionsResponse = await fetch("/api/security/agent-approvals/options", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-csrf-token": csrfBody.token,
        },
        body: JSON.stringify({ effectId }),
      });
      const optionsBody = (await optionsResponse.json()) as {
        challengeId: string;
        options: unknown;
      };
      const assertion = await api.startAuthentication({
        optionsJSON: optionsBody.options,
      });
      const verifyResponse = await fetch("/api/security/agent-approvals/verify", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-csrf-token": csrfBody.token,
        },
        body: JSON.stringify({
          challengeId: optionsBody.challengeId,
          response: assertion,
        }),
      });
      const verifyBody = await verifyResponse.json();
      const replayResponse = await fetch("/api/security/agent-approvals/verify", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-csrf-token": csrfBody.token,
        },
        body: JSON.stringify({
          challengeId: optionsBody.challengeId,
          response: assertion,
        }),
      });
      return {
        optionsStatus: optionsResponse.status,
        verifyStatus: verifyResponse.status,
        verifyBody,
        replayStatus: replayResponse.status,
        replayBody: await replayResponse.json(),
      };
    },
    { effectId: pendingEffect.effectId },
  );

  assert.equal(approvalFlow.optionsStatus, 200);
  assert.equal(approvalFlow.verifyStatus, 201);
  assert.equal(approvalFlow.replayStatus, 409);
  assert.equal(
    store.effectApproval(
      "principal:browser-e2e",
      pendingEffect,
      Math.floor(Date.now() / 1000),
    ).verified,
    true,
  );

  const issuedGrantId = grantFlow.verifyBody.grant.grantId as string;
  const revokeFlow = await page.evaluate(
    async ({ grantId }) => {
      const api = (globalThis as unknown as {
        SimpleWebAuthnBrowser: {
          startAuthentication(input: { optionsJSON: unknown }): Promise<unknown>;
        };
      }).SimpleWebAuthnBrowser;
      const csrf = await fetch("/api/session/csrf");
      const csrfBody = (await csrf.json()) as { token: string };
      const optionsResponse = await fetch("/api/security/agents/grants/revoke/options", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-csrf-token": csrfBody.token,
        },
        body: JSON.stringify({ grantId }),
      });
      const optionsBody = (await optionsResponse.json()) as {
        challengeId: string;
        options: unknown;
      };
      const assertion = await api.startAuthentication({
        optionsJSON: optionsBody.options,
      });
      const verifyResponse = await fetch("/api/security/agents/grants/revoke/verify", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-csrf-token": csrfBody.token,
        },
        body: JSON.stringify({
          challengeId: optionsBody.challengeId,
          response: assertion,
        }),
      });
      const verifyBody = await verifyResponse.json();
      const replayResponse = await fetch("/api/security/agents/grants/revoke/verify", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-csrf-token": csrfBody.token,
        },
        body: JSON.stringify({
          challengeId: optionsBody.challengeId,
          response: assertion,
        }),
      });
      return {
        optionsStatus: optionsResponse.status,
        verifyStatus: verifyResponse.status,
        verifyBody,
        replayStatus: replayResponse.status,
        replayBody: await replayResponse.json(),
      };
    },
    { grantId: issuedGrantId },
  );

  assert.equal(revokeFlow.optionsStatus, 200);
  assert.equal(revokeFlow.verifyStatus, 200);
  assert.equal(revokeFlow.replayStatus, 409);
  assert.equal(revokeFlow.verifyBody.grant.active, false);
  await page.getByRole("link", { name: "Refresh owner observation" }).click();
  assert.equal(await page.getByRole("row").filter({
    hasText: issuedGrantId,
  }).getByRole("cell", { name: "Revoked", exact: true }).count(), 1);

  const browserFlow = await page.evaluate(async () => {
    const me = await fetch("/api/me");
    const meBody = await me.json();

    const csrf = await fetch("/api/session/csrf");
    const csrfBody = (await csrf.json()) as { token: string };

    const create = await fetch("/api/canary/notes", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-csrf-token": csrfBody.token,
      },
      body: JSON.stringify({ content: "browser canary draft" }),
    });
    const createBody = await create.json();

    const notes = await fetch("/api/canary/notes");
    const notesBody = await notes.json();

    const sessions = await fetch("/api/security/sessions");
    const sessionsBody = await sessions.json();

    const passkeys = await fetch("/api/security/passkeys");
    const passkeysBody = await passkeys.json();

    const logout = await fetch("/api/session/logout", {
      method: "POST",
      headers: { "x-csrf-token": csrfBody.token },
    });
    const logoutBody = await logout.json();

    const afterLogout = await fetch("/api/me");
    return {
      me: { status: me.status, body: meBody },
      create: { status: create.status, body: createBody },
      notes: { status: notes.status, body: notesBody },
      sessions: { status: sessions.status, body: sessionsBody },
      passkeys: { status: passkeys.status, body: passkeysBody },
      logout: { status: logout.status, body: logoutBody },
      afterLogout: {
        status: afterLogout.status,
        body: await afterLogout.json(),
      },
    };
  });

  assert.equal(browserFlow.me.status, 200);
  assert.equal(browserFlow.create.status, 201);
  assert.equal(browserFlow.create.body.note.state, "DRAFT");
  assert.equal(browserFlow.notes.body.notes.length, 1);
  assert.equal(browserFlow.sessions.body.sessions.length, 1);
  assert.equal(browserFlow.passkeys.body.credentials.length, 1);
  assert.equal(browserFlow.logout.status, 200);
  assert.equal(browserFlow.afterLogout.status, 401);
  const operatorDenied = await page.goto(config.origin + "/operator/grants");
  assert.equal(operatorDenied?.status(), 401);
  assert.equal(operatorDenied?.headers()["cache-control"], "no-store");
  assert.equal(await page.getByRole("heading", {name: "Agent grants"}).count(), 0);

  const afterCookies = await context.cookies(config.origin);
  assert.equal(
    afterCookies.some((cookie) => cookie.name === "__Host-session"),
    false,
  );

  const auditCount = (
    store.db.prepare("SELECT count(*) AS n FROM audit_events").get() as {
      n: number;
    }
  ).n;
  assert.ok(auditCount >= 4);

  console.log(
    JSON.stringify(
      {
        auth,
        grantFlow,
        approvalFlow,
        revokeFlow,
        sessionCookie: {
          secure: session.secure,
          httpOnly: session.httpOnly,
          sameSite: session.sameSite,
          path: session.path,
        },
        browserFlow,
        auditCount,
        listenerOrigin: config.origin,
        productionHumanPresenceClaim: false,
      },
      null,
      2,
    ),
  );
} finally {
  await cdp.send("WebAuthn.removeVirtualAuthenticator", {
    authenticatorId: virtual.authenticatorId,
  });
  await context.close();
  await browser.close();
  await app.close();
  store.close();
}
