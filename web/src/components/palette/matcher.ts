import { plain } from '../../data/glossary';
import { PALETTE_GROUP_ORDER, PALETTE_LIST_CAP, type PaletteCommand, type PaletteGroup } from './registry';

// Too many to browse; they only answer a search.
const SEARCH_ONLY: readonly PaletteGroup[] = ['terms', 'settings', 'tasks'];

function capGroup(group: PaletteGroup, items: PaletteCommand[]): PaletteCommand[] {
  return group === 'runs' || SEARCH_ONLY.includes(group) ? items.slice(0, PALETTE_LIST_CAP) : items;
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
      if (!SEARCH_ONLY.includes(command.group)) buckets.get(command.group)?.matches.push(command);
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

  // An exact task ID stays inside the cap however many longer IDs come before it. Separators count first: M1-1 is not M11.
  const typed = query.trim();
  const idRank = ({ label: { en: id } }: PaletteCommand) =>
    [id === typed, id.toLowerCase() === typed.toLowerCase(), plain(id) === text, true].indexOf(true);
  buckets.get('tasks')!.prefixes.sort((a, b) => idRank(a) - idRank(b));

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
