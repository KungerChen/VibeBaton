import { glossaryIndexPlugin } from './glossaryIndexPlugin';
import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

function packageName(normalizedId: string): string | null {
  const marker = '/node_modules/';
  const idx = normalizedId.lastIndexOf(marker);
  if (idx === -1) return null;
  const rest = normalizedId.slice(idx + marker.length);
  const parts = rest.split('/');
  if (parts.length === 0) return null;
  return parts[0].startsWith('@') && parts.length > 1 ? `${parts[0]}/${parts[1]}` : parts[0];
}

function manualChunks(id: string): string | undefined {
  const normalized = id.replace(/\\/g, '/');
  const pkg = packageName(normalized);
  if (pkg) {
    if (pkg === 'react' || pkg === 'react-dom' || pkg === 'scheduler') return 'react-vendor';
    if (pkg === 'tailwind-merge' || pkg === 'clsx' || pkg === 'class-variance-authority' || pkg === 'lucide-react') {
      return 'ui-vendor';
    }
    if (pkg === 'marked') return 'markdown-vendor';
    if (pkg === 'katex') return 'katex-vendor';
    if (pkg === 'highlight.js') return 'highlight-vendor';
    if (pkg.startsWith('@xyflow/') || pkg.startsWith('d3-')) return 'flow-vendor';
    if (pkg.startsWith('@base-ui/') || pkg.startsWith('@floating-ui/')) return 'base-ui-vendor';
    if (pkg.startsWith('@dnd-kit/')) return 'dnd-vendor';
    if (pkg === 'react-day-picker' || pkg === 'date-fns' || pkg.startsWith('@date-fns/')) return 'calendar-vendor';
    if (pkg.startsWith('@tanstack/')) return 'table-vendor';
    if (pkg === 'sonner') return 'toast-vendor';
    return undefined;
  }

  if (
    normalized.endsWith('/src/i18n/messages.ts')
    || normalized.endsWith('/src/components/assistant/strings.ts')
  ) {
    return 'i18n-messages';
  }
  if (
    normalized.includes('/presets/')
    || normalized.includes('/src/api/')
    || normalized.includes('/src/policy/')
    || normalized.includes('/src/types/')
    || normalized.includes('/src/data/presets')
    || normalized.endsWith('/src/data/demoConfig.ts')
    || normalized.endsWith('/src/i18n/presets.ts')
    || normalized.endsWith('/src/engine/localSimulator.ts')
    || (normalized.includes('/src/lib/') && !normalized.endsWith('/src/lib/landingModules.ts') && !normalized.endsWith('/src/lib/focusTrap.ts'))
  ) {
    return 'app-core';
  }
  if (
    normalized.includes('/src/components/assistant/')
    && !normalized.includes('/src/components/assistant/MemoryDrawer')
  ) {
    return 'assistant';
  }
  if (
    normalized.includes('/src/components/guided/GuidedBrainstormStep.')
    || normalized.includes('/src/components/guided/GuidedSetupStep.')
    || normalized.includes('/src/components/guided/GuidedLaunchBar.')
  ) {
    return 'guided-blueprint';
  }
  return undefined;
}

export default defineConfig({
  plugins: [glossaryIndexPlugin(), react(), tailwindcss()],
  base: './',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    rollupOptions: {
      output: {
        manualChunks,
      },
    },
  },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:7860',
    },
  },
});
