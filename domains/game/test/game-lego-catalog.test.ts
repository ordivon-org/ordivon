import assert from 'node:assert/strict';
import {readFileSync,existsSync} from 'node:fs';
import test from 'node:test';

test('retired product directories remain absent',()=>{
  for(const name of ['products','experiments','kits'])
    assert.equal(existsSync(new URL('../'+name,import.meta.url)),false,'retired '+name);
});
test('native Godot verification remains wired', () => {
  // The native Godot fixture remains part of the existing verification task.
  const nativeMise = readFileSync(new URL('../mise.toml', import.meta.url), 'utf8');
  assert.ok(nativeMise.includes('godot = "4.7.2-stable"'),
    'Game native engine must be pinned to the current stable release');
  assert.ok(nativeMise.includes('&& mise run test:native'),
    'Game Owner verify must execute the native Godot consumer');
  assert.ok(nativeMise.includes('[tasks."test:native"]'));
});
