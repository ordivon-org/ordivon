import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { buildMechanismRelationshipGraphFromSources } from "../src/mechanism-relationship-graph.ts";
import { queryMechanismRelationships } from "../scripts/mechanism-relationship-query.ts";

const libraryRaw = readFileSync(new URL("../knowledge/game_mechanism_experience_library_r1.json", import.meta.url), "utf8");
const specRaw = readFileSync(new URL("../knowledge/game_mechanism_relationship_spec_r1.json", import.meta.url), "utf8");
const library = JSON.parse(libraryRaw) as any;
const spec = JSON.parse(specRaw) as any;
const graph = buildMechanismRelationshipGraphFromSources({ raw: libraryRaw, value: library }, { raw: specRaw, value: spec });

const unique = (items: string[]) => new Set(items).size === items.length;

test("relationship graph is a derived memory projection rather than a mechanic ontology", () => {
  assert.equal(graph.schemaVersion, 1);
  assert.equal(graph.graphId, "ordivon-game-mechanism-relationship-graph-r1");
  assert.equal(graph.sourceLibrary.path, "knowledge/game_mechanism_experience_library_r1.json");
  assert.equal(graph.policy.closedOntology, false);
  assert.equal(graph.policy.canBlockNovelCombination, false);
  assert.equal(graph.policy.recommendationAuthority, "NONE");
  assert.equal(graph.policy.humanEvidenceInherited, false);
});

type Experience = {
  id: string;
  mechanisms: string[];
  referenceGame: string;
  kind: string;
};

type MechanismNode = {
  id: string;
  experienceRefs: string[];
  referenceGames: string[];
  relationKinds: string[];
  appearanceCount: number;
  authority: string;
  closedVocabulary: boolean;
};
type ExperienceEdge = {
  id: string;
  a: string;
  b: string;
  experienceRef: string;
  referenceGame: string;
  relationKind: string;
  authority: string;
  causalRelationEstablished: boolean;
  canBlockNovelCombination: boolean;
};

test("mechanism projection preserves exact incidence, provenance and permutation equivalence", () => {
  const experiences: Experience[] = library.experiences;
  const mechanisms = new Set(experiences.flatMap(experience => experience.mechanisms));
  const nodes: MechanismNode[] = graph.mechanismNodes;
  assert.deepEqual(new Set(nodes.map(node => node.id)), mechanisms);
  assert.ok(unique(nodes.map(node => node.id)));
  for (const node of nodes) {
    const witnesses = experiences.filter(experience => experience.mechanisms.includes(node.id));
    assert.deepEqual(new Set(node.experienceRefs), new Set(witnesses.map(x => x.id)));
    assert.deepEqual(new Set(node.referenceGames), new Set(witnesses.map(x => x.referenceGame)));
    assert.deepEqual(new Set(node.relationKinds), new Set(witnesses.map(x => x.kind)));
    assert.equal(node.appearanceCount, witnesses.reduce(
      (n, x) => n + x.mechanisms.filter(mechanism => mechanism === node.id).length, 0,
    ));
    assert.equal(node.authority, "RETRIEVAL_INDEX_ONLY");
    assert.equal(node.closedVocabulary, false);
  }

  // Independent ordered-product relation, quotiented by endpoint symmetry.
  const expected = new Set<string>();
  for (const x of experiences) {
    for (const a of x.mechanisms) {
      for (const b of x.mechanisms) {
        if (a < b) expected.add(JSON.stringify([x.id, a, b, x.referenceGame, x.kind]));
      }
    }
  }
  const edges: ExperienceEdge[] = graph.withinExperienceEdges;
  assert.ok(unique(edges.map(edge => edge.id)));
  assert.equal(edges.length, expected.size);
  assert.deepEqual(new Set(edges.map(edge => JSON.stringify([
    edge.experienceRef, edge.a, edge.b, edge.referenceGame, edge.relationKind,
  ]))), expected);
  for (const edge of edges) {
    assert.equal(edge.authority, "OBSERVED_WITHIN_SOURCE_GROUNDED_EXPERIENCE");
    assert.equal(edge.causalRelationEstablished, false);
    assert.equal(edge.canBlockNovelCombination, false);
  }

  // Input enumeration may change edge order and source digest, but not the
  // relation itself or the authored facet/conditionality projections.
  for (const reverseExperiences of [false, true]) {
    for (const reverseMechanisms of [false, true]) {
      const reordered = {
        ...library,
        experiences: (reverseExperiences ? [...experiences].reverse() : experiences).map(x => ({
          ...x, mechanisms: reverseMechanisms ? [...x.mechanisms].reverse() : x.mechanisms,
        })),
      };
      const projected = buildMechanismRelationshipGraphFromSources(
        {raw: JSON.stringify(reordered), value: reordered},
        {raw: specRaw, value: spec},
      );
      assert.deepEqual(projected.mechanismNodes, graph.mechanismNodes);
      const byId = (items: typeof edges) => [...items].sort((a, b) => a.id.localeCompare(b.id));
      assert.deepEqual(byId(projected.withinExperienceEdges), byId(edges));
      assert.deepEqual(projected.retrievalFacets, graph.retrievalFacets);
      assert.deepEqual(projected.conditionalities, graph.conditionalities);
    }
  }
});

test("cross-game retrieval facets are broad aliases, not exhaustive categories", () => {
  assert.ok(graph.retrievalFacets.length > 0, "query must preserve at least one authored retrieval facet");
  assert.ok(unique(graph.retrievalFacets.map((facet: any) => facet.id)));
  const experienceIds = new Set(library.experiences.map((experience: any) => experience.id));
  for (const facet of graph.retrievalFacets) {
    assert.equal(facet.authority, "ADVISORY_RETRIEVAL_ALIAS");
    assert.equal(facet.exhaustive, false);
    assert.equal(facet.canRejectUnmatchedMechanism, false);
    assert.ok(facet.mechanismTags.length >= 2, `${facet.id} needs mechanism tags`);
    assert.ok(facet.experienceRefs.length >= 2, `${facet.id} needs cross-experience support`);
    assert.ok(facet.referenceGames.length >= 2, `${facet.id} needs cross-game support`);
    for (const ref of facet.experienceRefs) assert.ok(experienceIds.has(ref), `${facet.id} missing ${ref}`);
  }
});

test("conditionalities preserve apparent conflicts as conditions rather than universal verdicts", () => {
  assert.ok(graph.conditionalities.length > 0, "query must preserve at least one falsifiable conditionality");
  assert.ok(unique(graph.conditionalities.map((item: any) => item.id)));
  const experienceIds = new Set(library.experiences.map((experience: any) => experience.id));
  for (const item of graph.conditionalities) {
    assert.equal(item.authority, "ADVISORY_CONDITIONAL_HYPOTHESIS");
    assert.equal(item.canBlockNovelCombination, false);
    assert.ok(item.apparentConflict.length > 0, `${item.id} conflict`);
    assert.ok(item.distinguishingConditions.length >= 2, `${item.id} conditions`);
    assert.ok(item.cheapDiscriminator.length > 0, `${item.id} discriminator`);
    assert.ok(item.falseUniversalizations.length >= 2, `${item.id} universalization traps`);
    assert.ok(item.experienceRefs.length >= 2, `${item.id} experiences`);
    assert.ok(item.referenceGames.length >= 2, `${item.id} games`);
    for (const ref of item.experienceRefs) assert.ok(experienceIds.has(ref), `${item.id} missing ${ref}`);
  }

  for (const id of [
    "conditional.guidance-vs-productive-opacity",
    "conditional.fast-retry-vs-consequence-carrying-failure",
    "conditional.affordance-consistency-vs-strategic-omission",
    "conditional.predictable-resolution-vs-replay-variation",
    "conditional.broad-idea-search-vs-shipped-scope-restraint",
    "conditional.preserve-core-vs-break-form",
    "conditional.explicit-direction-vs-curiosity-direction",
    "conditional.reset-vs-persistence-partition",
  ]) assert.ok(graph.conditionalities.some((item: any) => item.id === id), `missing ${id}`);
});

test("relationship spec is the authored semantic layer and graph preserves its identities", () => {
  assert.equal(spec.schemaVersion, 1);
  assert.equal(spec.specId, "ordivon-game-mechanism-relationship-spec-r1");
  assert.deepEqual(graph.retrievalFacets.map((item: any) => item.id), spec.retrievalFacets.map((item: any) => item.id));
  assert.deepEqual(graph.conditionalities.map((item: any) => item.id), spec.conditionalities.map((item: any) => item.id));
});


test("one source-grounded facet is derivable without a minimum catalog quota", () => {
  const oneFacet = spec.retrievalFacets[0];
  assert.ok(oneFacet);
  const referenced = new Set(oneFacet.experienceRefs);
  const smallLibrary = {
    ...library,
    experiences: library.experiences.filter((experience: any) => referenced.has(experience.id)),
  };
  const smallSpec = { ...spec, retrievalFacets: [oneFacet], conditionalities: [] };
  const reduced = buildMechanismRelationshipGraphFromSources(
    {raw: JSON.stringify(smallLibrary), value: smallLibrary},
    {raw: JSON.stringify(smallSpec), value: smallSpec},
  );
  assert.deepEqual(reduced.retrievalFacets.map((item: any) => item.id), [oneFacet.id]);
  assert.equal(reduced.conditionalities.length, 0);
  assert.equal(reduced.policy.recommendationAuthority, "NONE");
  assert.equal(reduced.policy.closedOntology, false);
  assert.equal(reduced.sourceLibrary.libraryId, library.libraryId);
});

test("on-demand CLI consumes the source-derived relationship graph", () => {
  for (const [type, items] of Object.entries({
    mechanisms: graph.mechanismNodes, edges: graph.withinExperienceEdges,
    facets: graph.retrievalFacets, conditionalities: graph.conditionalities,
  })) {
    const result = queryMechanismRelationships({ type: type as "mechanisms" | "edges" | "facets" | "conditionalities", limit: 200 });
    assert.equal(result.totalMatched, (items as any[]).length);
    assert.deepEqual(result.items, (items as any[]).slice(0, 200));
  }
});

test("pure relationship projection takes source bytes without filesystem or CLI access", async () => {
  assert.deepEqual(
    buildMechanismRelationshipGraphFromSources(
      { raw: libraryRaw, value: JSON.parse(libraryRaw) },
      { raw: specRaw, value: JSON.parse(specRaw) },
    ),
    graph,
  );

  const corruptedSpec = structuredClone(spec);
  corruptedSpec.retrievalFacets[0].experienceRefs[0] = "nonexistent-experience-ref";
  assert.throws(
    () => buildMechanismRelationshipGraphFromSources(
      { raw: libraryRaw, value: library },
      { raw: JSON.stringify(corruptedSpec), value: corruptedSpec },
    ),
    /references unknown experience nonexistent-experience-ref/,
  );
});

test("derived relationship graph is linked from owner-native LEGO registration", () => {
  const readme = readFileSync(new URL("../README.md", import.meta.url), "utf8");
  const project = readFileSync(new URL("../.ordivon/project.yaml", import.meta.url), "utf8");
  const plan = JSON.parse(readFileSync(new URL("../planning/lego-plan-r1.json", import.meta.url), "utf8")) as any;
  const node = plan.nodes.find((x: any) => x.id === "G03");
  assert.ok(node);
  assert.match(readme, /knowledge:relationships/);
  for (const path of [
    "knowledge/game_mechanism_relationship_spec_r1.json",
    "src/mechanism-relationship-graph.ts",
    "knowledge/game_mechanism_experience_library_r1.json",
    "scripts/mechanism-relationship-query.ts",
  ]) assert.match(project, new RegExp(path.replaceAll("/", "\\/")));
  assert.ok(node.evidence.includes("src/mechanism-relationship-graph.ts"));
  assert.match(node.behavioralContract, /never a closed game ontology/i);
});
