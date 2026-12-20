import { glossaryIndexPlugin } from './glossaryIndexPlugin';
import { defineConfig } from 'vitest/config';

// Vite can load a .cts config without staging a module in shared node_modules.
export default defineConfig({
  plugins: [glossaryIndexPlugin()],
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts', 'src/**/*.test.tsx'],
  },
});
