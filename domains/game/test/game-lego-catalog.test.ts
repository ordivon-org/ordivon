import assert from 'node:assert/strict';
import {readFileSync,existsSync} from 'node:fs';
import test from 'node:test';
import {queryExternalKnowledge} from '../scripts/external-knowledge-query.ts';
import {queryMechanismExperiences} from '../scripts/mechanism-experience-query.ts';
import {queryMechanismRelationships} from '../scripts/mechanism-relationship-query.ts';
import {queryDesignCounterexamples} from '../scripts/design-counterexample-query.ts';
import {queryCounterexampleSynthesis} from '../scripts/counterexample-synthesis-query.ts';

const load=(p:string)=>JSON.parse(readFileSync(new URL('../'+p,import.meta.url),'utf8'));
test('retired product directories remain absent',()=>{
  for(const name of ['products','experiments','kits'])
    assert.equal(existsSync(new URL('../'+name,import.meta.url)),false,'retired '+name);
});
test('native knowledge readers are immediately consumable',()=>{
  const sources=queryExternalKnowledge({type:'sources',q:'curiosity'});
  assert.equal(sources.semanticAuthorityClaimed,false);
  assert.ok(sources.items.length>0);
  const mechanics=queryMechanismExperiences({mechanism:'knowledge-progression'});
  assert.equal(mechanics.semanticAuthorityClaimed,false);
  assert.equal(mechanics.recommendationClaimed,false);
  assert.ok(mechanics.items.length>0);

  // Execute the real on-demand readers over existing JSON, not just a source
  // substring test. Their output remains advisory, never product adoption.
  const relationships = queryMechanismRelationships({type:'conditionalities', limit:1});
  const counterexamples = queryDesignCounterexamples({limit:1});
  const themes = queryCounterexampleSynthesis({limit:1});
  for (const result of [relationships,counterexamples,themes]) {
    assert.equal(result.semanticAuthorityClaimed,false);
    assert.equal(result.recommendationClaimed,false);
    assert.equal(result.returned,1);
    assert.equal(result.items.length,1);
  }
});

test('native package routes and Godot verification remain wired', () => {
  // Existing mature CLI entrypoints and independent Node tests are real
  // source consumers. The tests below must fail if a route drifts.
  const scripts = load('package.json').scripts;
  assert.equal(scripts['knowledge:external'], 'node scripts/external-knowledge-query.ts');
  assert.equal(scripts['decide:external-knowledge'], undefined);
  assert.equal(scripts['knowledge:mechanisms'], 'node scripts/mechanism-experience-query.ts');
  assert.equal(scripts['knowledge:relationships'], 'node scripts/mechanism-relationship-query.ts');
  assert.equal(scripts['knowledge:counterexamples'], 'node scripts/design-counterexample-query.ts');
  assert.equal(scripts['knowledge:counterexample-themes'], 'node scripts/counterexample-synthesis-query.ts');

  const externalTest = readFileSync(new URL('./game-external-knowledge-query.test.ts', import.meta.url), 'utf8');
  assert.ok(externalTest.includes('from "../scripts/external-knowledge-query.ts"'));
  const thisTest = readFileSync(new URL('./game-lego-catalog.test.ts', import.meta.url), 'utf8');
  assert.ok(thisTest.includes("from '../scripts/mechanism-experience-query.ts'"));
  const graphTest = readFileSync(new URL('./game-mechanism-relationship-graph.test.ts', import.meta.url), 'utf8');
  assert.ok(graphTest.includes('../src/mechanism-relationship-graph.ts'));
  const memoryTest = readFileSync(new URL('./game-design-counterexample-memory.test.ts', import.meta.url), 'utf8');
  assert.ok(memoryTest.includes('../knowledge/game_design_counterexample_memory_r1.json'));

  // The native Godot fixture remains part of the existing verification task.
  const nativeMise = readFileSync(new URL('../mise.toml', import.meta.url), 'utf8');
  assert.ok(nativeMise.includes('godot = "4.7.2-stable"'),
    'Game native engine must be pinned to the current stable release');
  assert.ok(nativeMise.includes('&& mise run test:native'),
    'Game Owner verify must execute the native Godot consumer');
  assert.ok(nativeMise.includes('[tasks."test:native"]'));
});
