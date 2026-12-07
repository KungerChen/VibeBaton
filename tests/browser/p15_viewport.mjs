import assert from 'node:assert/strict';

export function assertViewport({ touchPoints, ...actual }, { width, height, locale, theme, touch }) {
  assert.deepEqual(actual, { width, height, locale, theme });
  // With emulation disabled, Chromium can report the host's native touch points.
  if (touch) assert.equal(touchPoints, 5, 'Chromium emulated touch input');
}
