import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const source = 'tokens/baseline.tokens.json';
function fixture(t) {
  const path = mkdtempSync(join(tmpdir(), 'media-identity-'));
  t.after(() => rmSync(path, {recursive: true, force: true}));
  // Keep the production compiler's relative package-root resolution.
  cpSync(join(root, 'scripts'), join(path, 'scripts'), {recursive: true});
  cpSync(join(root, 'tokens'), join(path, 'tokens'), {recursive: true});
  writeFileSync(join(path, 'package.json'), '{"type":"module"}');
  return path;
}
function compile(path) {
  return spawnSync(process.execPath, ['--experimental-strip-types', join(path, 'scripts/build-tokens.ts')], {encoding: 'utf8'});
}
const token = (value) => ({$type:'dimension', $value:{value, unit:'px'}});

test('baseline CSS and TS agree, bind source bytes and rebuild identically', (t) => {
  const path = fixture(t);
  const run = compile(path);
  assert.equal(run.status, 0, run.stderr);
  const read = (name) => readFileSync(join(path, 'dist', name), 'utf8');
  const css = read('tokens.css');
  const ts = read('tokens.ts');
  const hash = createHash('sha256').update(readFileSync(join(path, source))).digest('hex');
  const entries = [...css.matchAll(/^  --ordivon-([^:]+): (.*);$/gm)].map((m) => [m[1], m[2]]);
  const values = JSON.parse(ts.match(/export const tokens = (\{[\s\S]*?\}) as const;/)[1]);
  assert.ok(entries.length > 0);
  assert.equal(new Set(entries.map(([name]) => name)).size, entries.length);
  assert.deepEqual(Object.fromEntries(entries), values);
  assert.ok(css.includes('sha256:' + hash));
  assert.ok(ts.includes('sha256:' + hash));
  assert.equal(read('source.sha256'), hash + '  ' + source + '\n');
  assert.equal(compile(path).status, 0);
  assert.equal(read('tokens.css'), css);
  assert.equal(read('tokens.ts'), ts);
});

test('normalization collisions are rejected before output, including nested paths', (t) => {
  for (const collision of [
    {fooBar:token(4), 'foo-bar':token(8)},
    {foo:{bar:token(4)}, 'foo-bar':token(8)},
  ]) {
    const path = fixture(t);
    const doc = JSON.parse(readFileSync(join(path, source), 'utf8'));
    doc.collision = collision;
    writeFileSync(join(path, source), JSON.stringify(doc));
    const run = compile(path);
    assert.notEqual(run.status, 0);
    assert.match(run.stderr, /collision/i);
    assert.equal(existsSync(join(path, 'dist')), false);
  }
});

test('packed package exposes native JavaScript, types and matching CSS outside the workspace', (t) => {
  const path = fixture(t);
  cpSync(join(root, 'package.json'), join(path, 'package.json'));
  cpSync(join(root, 'tsconfig.build.json'), join(path, 'tsconfig.build.json'));
  const archives = join(path, 'archives');
  const consumer = join(path, 'consumer');
  mkdirSync(archives);
  mkdirSync(consumer);

  // Pack a clean source fixture: native prepack must materialize every export.
  const run = (command, args, cwd) => {
    const result = spawnSync(command, args, {cwd, encoding: 'utf8', timeout: 30000});
    assert.equal(result.status, 0, result.error?.message ?? result.stderr);
    return result.stdout;
  };
  run('pnpm', ['pack', '--pack-destination', archives], path);
  const tarballs = readdirSync(archives).filter((name) => name.endsWith('.tgz'));
  assert.equal(tarballs.length, 1);
  writeFileSync(join(consumer, 'package.json'), '{"name":"identity-consumer","version":"0.0.0","private":true,"type":"module"}');
  run('pnpm', ['add', '--offline', join(archives, tarballs[0])], consumer);
  const observation = JSON.parse(run(process.execPath, ['--input-type=module', '-e',
    'import {tokens,tokenSourceDigest} from "@ordivon/identity/tokens";' +
    'import {readFileSync} from "node:fs";' +
    'const css=readFileSync(new URL(import.meta.resolve("@ordivon/identity/tokens.css")),"utf8");' +
    'console.log(JSON.stringify({tokens,tokenSourceDigest,css}));'], consumer));
  const hash = createHash('sha256').update(readFileSync(join(path, source))).digest('hex');
  assert.equal(observation.tokenSourceDigest, 'sha256:' + hash);
  assert.ok(observation.css.includes('sha256:' + hash));
  assert.deepEqual(Object.fromEntries([...observation.css.matchAll(/^  --ordivon-([^:]+): (.*);$/gm)].map((m) => [m[1], m[2]])), observation.tokens);

  // Verify the installed export's declaration using the existing TypeScript compiler.
  writeFileSync(join(consumer, 'index.ts'), 'import { tokens, tokenSourceDigest } from "@ordivon/identity/tokens";\nconst digest: `sha256:${string}` = tokenSourceDigest;\nconst values: Readonly<Record<string, string>> = tokens;\nvoid [digest, values];\n');
  writeFileSync(join(consumer, 'tsconfig.json'), JSON.stringify({
    compilerOptions: {target:'ES2022', module:'NodeNext', types:[], strict:true, noEmit:true},
    files:['index.ts'],
  }));
  run('tsc', ['-p', 'tsconfig.json'], consumer);
});
