import { escape, renderToString, ssrElement } from "@solidjs/web";

import type { AgentGrantSnapshot, Principal } from "./model.ts";
import { grantAvailability, type GrantAvailability } from "./grant-observation.ts";

const labels: Record<GrantAvailability, string> = {
  revoked: "Revoked",
  expired: "Expired",
  exhausted: "Quota exhausted",
  candidate: "Candidate (not an admission decision)",
};

function time(value: number) {
  const iso = new Date(value * 1000).toISOString();
  return ssrElement("time", { datetime: iso }, escape(iso), false);
}

// Same-owner, synchronous read-only projection. Grant availability is not an
// authorization decision: actual admission still checks request, scope, risk,
// approval and current mutable authority at the point of execution.
// Solid SSR's low-level element primitive takes raw children; escape every
// dynamic text leaf before passing it in. No client hydration or scripts.
export function renderOperatorGrants(
  principal: Principal,
  grants: readonly AgentGrantSnapshot[],
  observedAt: number,
): string {
  return "<!doctype html>" + renderToString(() => {
    const rows = grants.map((grant) => {
      const status = grantAvailability(grant, observedAt);
      return ssrElement("tr", {}, [
        ssrElement("th", { scope: "row" }, escape(grant.grantId), false),
        ssrElement("td", {}, escape(grant.agentId), false),
        ssrElement("td", { "data-availability": status }, escape(labels[status]), false),
        ssrElement("td", {}, grant.remainingEffects, false),
        ssrElement("td", {}, grant.revision, false),
        ssrElement("td", {}, time(grant.expiresAtEpochSeconds), false),
        ssrElement("td", {}, escape(grant.allowedActions.join(", ")), false),
        ssrElement("td", {}, escape(grant.resourcePrefixes.join(", ")), false),
      ], false);
    });
    return ssrElement("html", { lang: "en" }, [
      ssrElement("head", {}, [
        ssrElement("meta", { charset: "utf-8" }, undefined, false),
        ssrElement("meta", { name: "viewport", content: "width=device-width, initial-scale=1" }, undefined, false),
        ssrElement("title", {}, "Agent grants | Ordivon", false),
      ], false),
      ssrElement("body", {}, ssrElement("main", {}, [
        ssrElement("h1", {}, "Agent grants", false),
        ssrElement("p", {}, [
          "Signed in as ",
          ssrElement("strong", {}, escape(principal.displayName), false),
        ], false),
        ssrElement("p", {}, ["Owner observation: ", time(observedAt)], false),
        ssrElement("p", {}, "Read-only snapshot. A candidate grant is not permission to execute an action. The current request must still pass Security admission and the Owner commit fence.", false),
        ssrElement("p", {}, ssrElement("a", { href: "/operator/grants" }, "Refresh owner observation", false), false),
        ssrElement("table", {}, [
          ssrElement("caption", {}, "Grants belonging to the current principal", false),
          ssrElement("thead", {}, ssrElement("tr", {}, [
            "Grant", "Agent", "Availability", "Remaining effects", "Revision", "Expires (UTC)", "Actions", "Resource scopes",
          ].map(label => ssrElement("th", { scope: "col" }, label, false)), false), false),
          ssrElement("tbody", {}, rows, false),
        ], false),
        grants.length === 0 ? ssrElement("p", {}, "No grants for this principal.", false) : undefined,
      ], false), false),
    ], false);
  }, { noScripts: true });
}
