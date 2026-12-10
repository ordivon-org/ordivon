import assert from "node:assert/strict";
import test from "node:test";
import { boundedQueryLimit, normalizeQueryFilter } from "../src/query-input.ts";
import { queryExternalKnowledge, type ExternalKnowledgeQuery } from "../scripts/external-knowledge-query.ts";
import { queryMechanismExperiences } from "../scripts/mechanism-experience-query.ts";
import { queryDesignCounterexamples } from "../scripts/design-counterexample-query.ts";
import { queryCounterexampleSynthesis } from "../scripts/counterexample-synthesis-query.ts";
import { queryMechanismRelationships, type MechanismRelationshipQueryType } from "../scripts/mechanism-relationship-query.ts";


test("shared Game query filters preserve optional case-insensitive matching", () => {
  assert.equal(normalizeQueryFilter(undefined), undefined);
  assert.equal(normalizeQueryFilter(" 	 "), undefined);
  assert.equal(normalizeQueryFilter("  Factorio  "), "factorio");
  assert.equal(normalizeQueryFilter("  Failure Signal  "), "failure signal");
});

test("query result limits preserve explicit per-query maximum and invalid-input fallback", () => {
  for (const cap of [100, 200]) {
    for (const input of [undefined, 0, -1, 1.5, NaN, Infinity, -Infinity]) {
      assert.equal(boundedQueryLimit(input, cap), 50);
    }
    for (let candidate = 1; candidate <= 250; candidate++) {
      assert.equal(boundedQueryLimit(candidate, cap), Math.min(candidate, cap));
    }
  }
});

test("real Game query consumers preserve prefix composition and normalized filters", () => {
  type Observation = { query: { limit?: number }; totalMatched: number; returned: number; items: unknown[]; semanticAuthorityClaimed: false };
  type Route = { name: string; cap: number; run: (limit: number, q: string) => Observation };
  const routes: Route[] = [
    ...(["sources", "teardowns", "skills"] as ExternalKnowledgeQuery["type"][]).map(type => ({
      name: type, cap: 200, run: (limit: number, q: string) => queryExternalKnowledge({ type, limit, q }),
    })),
    { name: "experiences", cap: 200, run: (limit, q) => queryMechanismExperiences({ limit, q }) },
    { name: "counterexamples", cap: 200, run: (limit, q) => queryDesignCounterexamples({ limit, q }) },
    { name: "synthesis", cap: 100, run: (limit, q) => queryCounterexampleSynthesis({ limit, q }) },
    ...(["mechanisms", "edges", "facets", "conditionalities"] as MechanismRelationshipQueryType[]).map(type => ({
      name: type, cap: 200, run: (limit: number, q: string) => queryMechanismRelationships({ type, limit, q }),
    })),
  ];
  for (const { name, cap, run } of routes) {
    for (const [canonical, variant] of [["", " \t "], ["failure", "  FaIlUrE  "]] as const) {
      const full = run(cap, canonical);
      assert.equal(full.items.length, Math.min(full.totalMatched, cap), name);
      for (const requested of [1, 2, 7, 0, cap + 1]) {
        const expected = requested === 0 ? 50 : Math.min(requested, cap);
        const observed = run(requested, variant);
        assert.equal(observed.query.limit, expected, name);
        assert.equal(observed.totalMatched, full.totalMatched, name);
        assert.equal(observed.returned, Math.min(full.totalMatched, expected), name);
        assert.equal(observed.semanticAuthorityClaimed, false, name);
        assert.deepEqual(observed.items, full.items.slice(0, expected), name);
      }
    }
  }
});
