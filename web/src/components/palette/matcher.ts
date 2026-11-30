import { PALETTE_GROUP_ORDER, type PaletteCommand } from './registry';

export function matchPaletteCommands(commands: readonly PaletteCommand[], query: string): PaletteCommand[] {
  const text = query.trim().toLowerCase();
  const ordered = [...commands].sort((a, b) => PALETTE_GROUP_ORDER.indexOf(a.group) - PALETTE_GROUP_ORDER.indexOf(b.group));
  if (!text) return ordered.filter(({ group }) => group !== 'runs' && group !== 'terms');

  const prefixes: PaletteCommand[] = [];
  const matches: PaletteCommand[] = [];
  for (const command of ordered) {
    const labels = [command.label.en.toLowerCase(), command.label.zh.toLowerCase()];
    if (labels.some((label) => label.startsWith(text))) {
      prefixes.push(command);
    } else if (labels.some((label) => label.includes(text)) || command.keywords.some((keyword) => keyword.toLowerCase().includes(text))) {
      matches.push(command);
    }
  }
  return [...prefixes, ...matches];
}
