import assert from 'node:assert/strict';
import test from 'node:test';
import { assertViewport } from './p15_viewport.mjs';

const desktop = { width: 1280, height: 860, locale: 'en', theme: 'light' };
const keyboard = { ...desktop, touch: false };

test('keyboard walkthrough accepts desktops with or without native touch points', () => {
  assertViewport({ ...desktop, touchPoints: 0 }, keyboard);
  assertViewport({ ...desktop, touchPoints: 10 }, keyboard);
});

test('keyboard walkthrough still checks viewport size, locale and theme', () => {
  const mismatches = { width: 1279, height: 859, locale: 'zh', theme: 'dark' };
  for (const [field, value] of Object.entries(mismatches)) {
    assert.throws(() => assertViewport({ ...desktop, touchPoints: 10, [field]: value }, keyboard), {
      code: 'ERR_ASSERTION',
    }, field);
  }
});

test('touch walkthrough requires five emulated touch points', () => {
  const mobile = { width: 375, height: 812, locale: 'zh', theme: 'dark' };
  const touch = { ...mobile, touch: true };
  assertViewport({ ...mobile, touchPoints: 5 }, touch);
  assert.throws(() => assertViewport({ ...mobile, touchPoints: 0 }, touch), /Chromium emulated touch input/);
  assert.throws(() => assertViewport({ ...mobile, touchPoints: 10 }, touch), /Chromium emulated touch input/);
});
