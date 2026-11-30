export { CommandPalette, type CommandPaletteProps } from './CommandPalette';
export { matchPaletteCommands } from './matcher';
export {
  PALETTE_COMMAND_DEFS,
  PALETTE_GROUP_ORDER,
  buildPaletteCommands,
  type PaletteCommand,
  type PaletteContext,
  type PaletteGroup,
  type PaletteHandlers,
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
