declare module 'virtual:glossary-index' {
  const index: readonly import('./types').GlossaryIndexEntry[];
  export default index;
}

declare module 'node:fs/promises' {
  export function readFile(path: string, encoding: 'utf8'): Promise<string>;
}
