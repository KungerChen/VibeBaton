import { expect, test, vi } from 'vitest';
import { resolveConfig } from 'vitest/node';

test('loads the Studio test config with a read-only dependency cache', async () => {
  const { default: fs } = await vi.importActual<{
    default: { writeFile: (path: unknown, ...args: unknown[]) => Promise<void> };
  }>('node:fs/promises');
  const { fileURLToPath } = await vi.importActual<{
    fileURLToPath: (url: URL) => string;
  }>('node:url');
  const root = fileURLToPath(new URL('../', import.meta.url));
  const writeFile = fs.writeFile;
  const readOnlyCache = Object.assign(new Error('Read-only Vite config cache'), { code: 'EPERM' });
  const write = vi.spyOn(fs, 'writeFile').mockImplementation((path, ...args) => {
    if (typeof path === 'string' && path.split(/[/\\]/).includes('.vite-temp')) {
      return Promise.reject(readOnlyCache);
    }
    return writeFile(path, ...args);
  });

  try {
    const { vitestConfig } = await resolveConfig({ root });
    expect(vitestConfig.include).toContain('src/**/*.test.ts');
  } finally {
    write.mockRestore();
  }
});
