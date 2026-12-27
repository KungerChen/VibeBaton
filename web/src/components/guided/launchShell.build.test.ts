import { expect, onTestFinished, test, vi } from 'vitest';

test('生产构建包含开始施工策略控件和审查分离预检', async () => {
  // 独立工作树需要为随后的 gzip 预算检查生成真实入口包，保留已有输出目录中的其他文件。
  vi.stubEnv('NODE_ENV', 'production');
  onTestFinished(() => { vi.unstubAllEnvs(); });
  const { build } = await import('vite');
  const result = await build({
    configLoader: 'runner', logLevel: 'error', build: { emptyOutDir: false },
  });
  const modules = [result].flat().flatMap(bundle => 'output' in bundle
    ? bundle.output.flatMap(item => item.type === 'chunk' ? item.moduleIds : []) : []);
  for (const file of ['LaunchPolicySlot.tsx', 'reviewSeparation.ts']) {
    expect(modules.some(id => id.endsWith('/guided/' + file)), file).toBe(true);
  }
}, 60_000);
