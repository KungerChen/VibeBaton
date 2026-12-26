import { plain } from '../../data/glossary';
import { PALETTE_GROUP_ORDER, PALETTE_LIST_CAP, type PaletteCommand, type PaletteGroup } from './registry';

function capGroup(group: PaletteGroup, items: PaletteCommand[]): PaletteCommand[] {
  return group === 'runs' || group === 'terms' || group === 'settings' ? items.slice(0, PALETTE_LIST_CAP) : items;
}

export function matchPaletteCommands(commands: readonly PaletteCommand[], query: string): PaletteCommand[] {
  const words = query.split(/\s+/).map(plain).filter(Boolean);
  const text = words.join('');
  const buckets = new Map<PaletteGroup, { prefixes: PaletteCommand[]; matches: PaletteCommand[]; hasPrefix: boolean }>();
  for (const group of PALETTE_GROUP_ORDER) {
    buckets.set(group, { prefixes: [], matches: [], hasPrefix: false });
  }

  if (!text) {
    for (const command of commands) {
      // Terms and single settings are too many to browse; they only answer a search.
      if (command.group !== 'terms' && command.group !== 'settings') buckets.get(command.group)?.matches.push(command);
    }
    return PALETTE_GROUP_ORDER.flatMap((group) => capGroup(group, buckets.get(group)!.matches));
  }

  for (const command of commands) {
    const labels = [plain(command.label.en), plain(command.label.zh)];
    const isPrefix = labels.some((label) => label.startsWith(text));
    const isMatch = isPrefix
      || words.every((word) => [...labels, ...command.keywords.map(plain),
        ...(words.length > 1 && command.value ? [plain(command.value.en), plain(command.value.zh)] : [])].some((field) => field.includes(word)));
    if (!isMatch) continue;
    const bucket = buckets.get(command.group)!;
    if (isPrefix) bucket.hasPrefix = true;
    // Terms already arrive in searchGlossary relevance order (exact alias/id before mere label prefix).
    if (command.group === 'terms' || !isPrefix) bucket.matches.push(command);
    else bucket.prefixes.push(command);
  }

  const activeGroups = PALETTE_GROUP_ORDER.filter((group) => {
    const b = buckets.get(group)!;
    return b.prefixes.length > 0 || b.matches.length > 0;
  });
  // Rank groups with at least one prefix match ahead of non-prefix groups so each group renders under a single contiguous heading.
  activeGroups.sort((a, b) => {
    const aRank = buckets.get(a)!.hasPrefix ? 0 : 1;
    const bRank = buckets.get(b)!.hasPrefix ? 0 : 1;
    return aRank - bRank || PALETTE_GROUP_ORDER.indexOf(a) - PALETTE_GROUP_ORDER.indexOf(b);
  });

  return activeGroups.flatMap((group) => {
    const b = buckets.get(group)!;
    return capGroup(group, [...b.prefixes, ...b.matches]);
  });
}
