import { describe, expect, test } from 'vitest';
import { assistantShortcutLabel, isAssistantShortcut } from './shortcut';

describe('Assistant shortcut', () => {
  test.each(['Win32', 'Linux x86_64'])('matches only Ctrl+/ on %s', (platform) => {
    expect(isAssistantShortcut({ key: '/', ctrlKey: true }, platform)).toBe(true);
    expect(isAssistantShortcut({ key: '/', metaKey: true }, platform)).toBe(false);
    expect(assistantShortcutLabel(platform)).toBe('Ctrl+/');
  });

  test('matches only Cmd+/ on macOS', () => {
    expect(isAssistantShortcut({ key: '/', metaKey: true }, 'MacIntel')).toBe(true);
    expect(isAssistantShortcut({ key: '/', ctrlKey: true }, 'MacIntel')).toBe(false);
    expect(isAssistantShortcut({ key: '/', metaKey: true, ctrlKey: true }, 'MacIntel')).toBe(false);
    expect(assistantShortcutLabel('MacIntel')).toBe('Cmd+/');
  });

  test.each([
    { key: '/' },
    { key: '?', ctrlKey: true },
    { key: 'k', ctrlKey: true },
    { key: '/', ctrlKey: true, metaKey: true },
    { key: '/', ctrlKey: true, shiftKey: true },
    { key: '/', ctrlKey: true, altKey: true },
    { key: '/', ctrlKey: true, repeat: true },
    { key: '/', ctrlKey: true, isComposing: true },
    { key: '/', ctrlKey: true, keyCode: 229 },
  ])('ignores a different key or input state (%j)', (event) => {
    expect(isAssistantShortcut(event, 'Win32')).toBe(false);
  });
});
