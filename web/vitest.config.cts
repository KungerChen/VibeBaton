import { glossaryIndexPlugin } from './glossaryIndexPlugin';
import { configDefaults, defineConfig } from 'vitest/config';

const FORKS_TESTS = [
  'src/**/AssistantSettings.test.ts',
  'src/**/launchShell.build.test.ts',
];

// Vite can load a .cts config without staging a module in shared node_modules.
export default defineConfig({
  plugins: [glossaryIndexPlugin()],
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts', 'src/**/*.test.tsx'],
    poolOptions: {
      threads: {
        maxThreads: 10,
      },
      forks: {
        minForks: 1,
        maxForks: FORKS_TESTS.length,
      },
    },
    projects: [
      {
        plugins: [glossaryIndexPlugin()],
        test: {
          name: 'threads',
          environment: 'node',
          include: ['src/**/*.test.ts', 'src/**/*.test.tsx'],
          exclude: [...configDefaults.exclude, ...FORKS_TESTS],
          pool: 'threads',
        },
      },
      {
        plugins: [glossaryIndexPlugin()],
        test: {
          name: 'forks',
          environment: 'node',
          include: FORKS_TESTS,
          exclude: [...configDefaults.exclude],
          pool: 'forks',
        },
      },
    ],
  },
});
