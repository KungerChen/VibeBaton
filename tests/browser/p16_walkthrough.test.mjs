import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import locations from './p16_locations.mjs';
import { hasPositionParams } from './p16_helpers.mjs';
import { extractLocationRegistry, generateMatrix, isAllowedLandingRequest } from './p16_walkthrough.mjs';

test('matrix covers both languages and themes on each viewport', () => {
  const matrix = generateMatrix();
  assert.deepEqual(matrix.map(cell => cell.name).sort(), [
    'en-dark-1280x860', 'en-dark-375x812', 'en-light-1280x860', 'en-light-375x812',
    'zh-dark-1280x860', 'zh-dark-375x812', 'zh-light-1280x860', 'zh-light-375x812',
  ]);
  for (const cell of matrix) {
    assert.equal(cell.name, `${cell.locale}-${cell.theme}-${cell.width}x${cell.height}`);
    assert.equal(cell.touch, cell.width === 375);
  }
});

const session = 'http://127.0.0.1:7860/api/guided/session';
const open_drawer = { run_id: 'run-example', task_id: 'M2-T3' };

test('GET and guided-session PUT with only the drawer patch are allowed', () => {
  assert.equal(isAllowedLandingRequest({ method: 'GET', url: '/api/runs' }), true);
  for (const body of [{}, { open_drawer }, JSON.stringify({ open_drawer: null })]) {
    assert.equal(isAllowedLandingRequest({ method: 'PUT', url: session, body }), true);
  }
});

test('rejects extra keys, unrecognizable bodies and other write requests', () => {
  for (const body of [{ open_drawer, active_run_id: 'other' }, '{"open_drawer":null,"extra":0}', [], null, undefined, '{']) {
    assert.equal(isAllowedLandingRequest({ method: 'PUT', url: session, body }), false);
  }
  for (const request of [
    { method: 'POST', url: session }, { method: 'HEAD', url: session },
    { method: 'PUT', url: session + '/reset', body: { open_drawer } },
  ]) {
    assert.equal(isAllowedLandingRequest(request), false);
  }
});

test('stripping position parameters permits the workspace query to remain', () => {
  const bare = '#/run/run-example/build?workspace=C%3A%5CPhase+16';
  assert.equal(hasPositionParams(bare), false);
  assert.equal(hasPositionParams(bare + '&task=M2-T3'), true);
  assert.equal(hasPositionParams(bare + '&unknown='), true);
  assert.equal(hasPositionParams('#/blueprint'), false);
});

test('every addressable sub-location in the generated registry has a highlight case', () => {
  const source = readFileSync(new URL('../../web/src/lib/locations.gen.ts', import.meta.url), 'utf8');
  const registry = extractLocationRegistry(source);
  const addressable = new Set(registry.filter(({ kind, route }) => kind !== 'page' && route !== null).map(({ id }) => id));
  for (const { id } of locations) assert(addressable.has(id), `${id} has no addressable sub-location`);
  assert.deepEqual(new Set(locations.filter(({ expect }) => expect === 'highlight').map(({ id }) => id)), addressable);
});
