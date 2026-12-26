import { expect, it, vi } from 'vitest';
import { BatonApiClient, type ReviewSeparationPreview } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { converge, describeConflict, disabledReasonFor, policyLabel, shouldOfferDefaultUpgrade } from './reviewSeparation';

const preview: ReviewSeparationPreview = {
  policy: 'strict', active: true,
  conflicts: [
    { node_id: 't', kind: 'self_review', detail: '自审', suggestions: ['b'] },
    { node_id: 'm', kind: 'cross_node', detail: '上游写入', suggestions: ['c'] },
    { node_id: 'u', kind: 'unsatisfiable', detail: '无解', suggestions: [] },
  ],
  alternatives: { t: ['b'], m: ['c'], u: [] },
  disabled_reasons: { t: { a: '自审' } },
};

it('双语覆盖三档策略、冲突、离线评估与豁免', () => {
  for (const locale of ['zh', 'en'] as const) {
    const { launch, nodeModel, lab, signoff } = MESSAGES[locale];
    for (const policy of ['relaxed', 'default', 'strict'] as const) {
      expect(policyLabel(locale, policy)).toBeTruthy();
    }
    for (const conflict of preview.conflicts) {
      expect(nodeModel.reviewSeparation[conflict.kind]).toBeTruthy();
      expect(describeConflict(locale, conflict)).toContain(conflict.node_id);
    }
    expect(launch.reviewSeparation.converge).toBeTruthy();
    expect(lab.reviewSeparation.notEvaluated).toBeTruthy();
    expect(signoff.reviewSeparation.waived.title).toBeTruthy();
  }
});

it('选择器只禁用同节点自审，允许跨节点分步调整', () => {
  const option = { id: 'channel:a', model: 'a', provider: 'channel', label: 'A' };
  expect(disabledReasonFor('zh', preview, 't', item => item.model)(option)).toBe(MESSAGES.zh.nodeModel.reviewSeparation.self_review);
  expect(disabledReasonFor('zh', preview, 'm', item => item.model)(option)).toBeNull();
  expect(disabledReasonFor('zh', null, 't')(option)).toBeNull();
});

it('禁用原因按原因码取双语文案，不展示后端原文', () => {
  const reasonOf = (locale: 'zh' | 'en', reason: string) => disabledReasonFor(
    locale, { ...preview, disabled_reasons: { t: { a: reason } } }, 't',
  )({ id: 'a', model: 'a', provider: 'channel', label: 'A' });
  for (const locale of ['zh', 'en'] as const) {
    const copy = MESSAGES[locale].nodeModel.reviewSeparation;
    for (const code of ['self_review', 'cross_node', 'unsatisfiable'] as const) {
      expect(reasonOf(locale, code)).toBe(copy[code]);
    }
    // 'title' 是文案键但不是原因码。
    for (const detail of ['后端说明', 'title']) expect(reasonOf(locale, detail)).toBe(copy.self_review);
    expect(reasonOf(locale, '')).toBeNull();
  }
  expect(reasonOf('en', '后端说明')).toMatch(/^[\x20-\x7e]+$/);
  expect(reasonOf('zh', '后端说明')).toMatch(/[\u4e00-\u9fff]/);
});

it('按建议替换评审节点，保留写入者和无解节点', () => {
  const lineup = Object.freeze({ writer: 'a', t: 'a', m: 'a', u: 'a' });
  expect(converge(lineup, preview)).toEqual({ writer: 'a', t: 'b', m: 'c', u: 'a' });
  expect(converge(lineup, { ...preview, active: false })).toEqual(lineup);
});

it('仅向未关闭提示的旧项目推荐默认策略', () => {
  expect(shouldOfferDefaultUpgrade(true, null)).toBe(true);
  expect(shouldOfferDefaultUpgrade(false, null)).toBe(false);
  expect(shouldOfferDefaultUpgrade(true, '1')).toBe(false);
});

it('图校验显式开启才附加分离字段，预览绑定工作区，策略独立保存', async () => {
  const fetchImpl = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({ status: 'ok', version: 'test' }))
    .mockImplementation(async () => Response.json({}));
  const client = new BatonApiClient('', fetchImpl);
  await client.init();
  const graph = { id: 'g', name: 'G', schema_version: '1', nodes: [], edges: [] };
  await client.validate(graph);
  await client.validateGraph(graph, false);
  await client.validate(graph, true);
  const changes = { t: { review_model: 'b' } };
  const workspace = { path: '/repo', generation: 2 };
  await client.previewNodeModels('a/b', changes, workspace);
  await client.putConfigReviewSeparation('strict');
  expect(fetchImpl.mock.calls.slice(1).map(([path, init]) =>
    [path, init?.method, JSON.parse(String(init?.body))])).toEqual([
    ['/api/graph/validate', 'POST', { graph }],
    ['/api/graph/validate', 'POST', { graph }],
    ['/api/graph/validate', 'POST', { graph, include_review_separation: true }],
    ['/api/runs/a%2Fb/node-models/preview', 'POST', { changes, expected_workspace: workspace }],
    ['/api/config/review-separation', 'PUT', { review_separation: 'strict' }],
  ]);
});
