export { CommandPalette, type CommandPaletteProps } from './CommandPalette';
export { matchPaletteCommands } from './matcher';
export {
  PALETTE_COMMAND_DEFS,
  PALETTE_GROUP_ORDER,
  PALETTE_LIST_CAP,
  buildPaletteCommands,
  buildTermCommands,
  type PaletteCommand,
  type PaletteContext,
  type PaletteGroup,
  type PaletteHandlers,
  type PaletteInboxItem,
  type PaletteRunItem,
} from './registry';
export {
  CONFIRM_OPEN_ATTR,
  PALETTE_OVERLAY_ID,
  isPaletteBlocked,
  isPaletteShortcut,
  paletteShortcutAction,
  paletteShortcutLabel,
  type PaletteShortcutAction,
  type PaletteShortcutEvent,
} from './shortcut';
