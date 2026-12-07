export const ASSISTANT_SHORTCUT_KEY = '/';

type ShortcutEvent = Partial<Pick<KeyboardEvent,
  'key' | 'ctrlKey' | 'metaKey' | 'altKey' | 'shiftKey' | 'isComposing' | 'keyCode' | 'repeat'
>>;

function isMac(platform: string): boolean {
  return /^mac/i.test(platform);
}

function currentPlatform(): string {
  return typeof navigator === 'undefined' ? '' : navigator.platform;
}

export function isAssistantShortcut(event: ShortcutEvent, platform = currentPlatform()): boolean {
  const mac = isMac(platform);
  return event.key === ASSISTANT_SHORTCUT_KEY
    && (mac ? event.metaKey === true && !event.ctrlKey : event.ctrlKey === true && !event.metaKey)
    && !event.altKey && !event.shiftKey && !event.repeat && !event.isComposing && event.keyCode !== 229;
}

export function assistantShortcutLabel(platform = currentPlatform()): string {
  return `${isMac(platform) ? 'Cmd' : 'Ctrl'}+${ASSISTANT_SHORTCUT_KEY}`;
}
