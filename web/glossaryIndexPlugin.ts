import { readFile } from 'node:fs/promises';
import { transformWithEsbuild, type Plugin } from 'vite';
import { GLOSSARY_TERM_IDS } from './src/data/glossary/manifest';
import type { GlossaryEntry } from './src/data/glossary/types';

const name = 'virtual:glossary-index';

export function glossaryIndexPlugin(): Plugin {
  let directory: string;
  return {
    name: 'glossary-index',
    configResolved(config) { directory = config.root + '/src/data/glossary'; },
    resolveId(id) { if (id === name) return '\0' + name; },
    async load(id) {
      if (id !== '\0' + name) return;
      const groups = await Promise.all(Object.entries(GLOSSARY_TERM_IDS).map(async ([key, ids]) => {
        const path = directory + '/' + key + '.ts';
        this.addWatchFile(path);
        const { code } = await transformWithEsbuild(await readFile(path, 'utf8'), path, { format: 'cjs' });
        // Only evaluate the repository's data-only category modules, with no runtime imports.
        const mod = { exports: {} as Record<string, GlossaryEntry[]> };
        new Function('module', code)(mod);
        const entries = new Map(mod.exports[key.toUpperCase() + '_TERMS'].map(entry => [entry.id, entry]));
        return ids.map(id => {
          const { term, aliases, matchCase, autoMatch, category } = entries.get(id)!;
          return { id, term, aliases, matchCase, autoMatch, category };
        });
      }));
      return 'export default ' + JSON.stringify(groups.flat());
    },
  };
}
