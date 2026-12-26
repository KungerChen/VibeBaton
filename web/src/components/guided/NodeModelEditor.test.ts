import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, type NodeModelsResponse, type PutNodeModelRequest, type ReviewSeparationConflict, type ReviewSeparationPreview, type SceneTargetOption } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { closeAllOverlays } from '../../lib/overlay';
import { LAUNCH_NOW_SEC } from '../../testSupport/launch';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { manualModelsTitle, NodeModelEditor, nodeModelText, type NodeModelEditorProps } from './NodeModelEditor';
import { describeConflict } from './reviewSeparation';

const EN = MESSAGES.en.guided.relay.nodeModels;
const ZH = MESSAGES.zh.guided.relay.nodeModels;

const OPUS: SceneTargetOption = {
  provider: 'claude_sub', model: 'claude-opus-5-5', label: 'Claude Opus 5.5', family: 'claude',
  efforts: ['medium', 'high', 'max'], default_effort: 'high',
};
const SOL: SceneTargetOption = {
  provider: 'codex_sub', model: 'gpt-6.2-sol', label: 'GPT-6.2 Sol', family: 'gpt',
  efforts: ['low', 'medium', 'high'], default_effort: 'medium',
};
const NEON_API: SceneTargetOption = {
  provider: 'gemini_http', model: 'gemini-4-neon', label: 'Gemini 4 Neon', family: 'gemini', efforts: [], default_effort: '',
};
const OPTIONS: NodeModelsResponse['options'] = { execute: [OPUS, SOL], review: [OPUS, SOL, NEON_API] };
const TASK: PutNodeModelRequest = { node_kind: 'task', target_id: 'M1-T2', execute_model: null, review_model: null };
const MILESTONE: PutNodeModelRequest = { node_kind: 'milestone', target_id: 'M1', review_model: null, fix_model: null };

afterEach(() => {
  unmountAll();
  closeAllOverlays();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function optionLabel(row: TestElement): string {
  const label = collectElements(row, (el) => el.getAttribute('class')?.split(/\s+/).includes('model-picker__label') === true)[0];
  return label?.textContent ?? row.textContent;
}

async function mountEditor(overrides: Partial<NodeModelEditorProps> = {}) {
  const onSave = vi.fn<NodeModelEditorProps['onSave']>(async () => undefined);
  let props: NodeModelEditorProps = { locale: 'en', current: TASK, options: OPTIONS, editable: true, onSave, ...overrides };
  const { doc, container, render: renderRoot } = await mount(createElement(NodeModelEditor, props));
  const render = async (next: Partial<NodeModelEditorProps> = {}) => {
    props = { ...props, ...next };
    await renderRoot(createElement(NodeModelEditor, props));
  };
  const all = (predicate: (el: TestElement) => boolean) => collectElements(container, predicate);
  const slot = (name: string) => {
    const [found] = all((el) => el.tagName === 'FIELDSET' && el.getAttribute('data-slot') === name);
    if (!found) throw new Error(`Expected the ${name} slot in: ${container.textContent}`);
    return found;
  };
  const select = (name: string, field: 'model' | 'effort') =>
    collectElements(slot(name), (el) => el.tagName === 'SELECT' && el.getAttribute('data-field') === field)[0];
  const trigger = (name: string) => {
    const [found] = collectElements(slot(name), (el) => el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox');
    if (!found) throw new Error(`Expected the ${name} model picker`);
    return found;
  };
  const rows = () => collectElements(doc.body, (el) => el.getAttribute('role') === 'option');
  const openPicker = async (name: string) => {
    await act(async () => { (propsOf(trigger(name)).onClick as () => void)(); });
  };
  const closePicker = async (name: string) => {
    await act(async () => { (propsOf(trigger(name)).onClick as () => void)(); });
  };
  const button = (action: 'apply' | 'reset') => all((el) => el.tagName === 'BUTTON' && el.getAttribute('data-action') === action)[0];
  return {
    container, render, select, button,
    onSave: props.onSave as typeof onSave,
    selects: () => all((el) => el.tagName === 'SELECT'),
    disabled: (action: 'apply' | 'reset') => propsOf(button(action)).disabled,
    effortValue: (name: string) => propsOf(select(name, 'effort')).value,
    effortOptionTexts: (name: string) => select(name, 'effort').options.map((option) => option.textContent),
    async chooseEffort(name: string, value: string) {
      await act(async () => { (propsOf(select(name, 'effort')).onChange as (event: object) => void)({ currentTarget: { value } }); });
    },
    async chooseModel(name: string, value: string) {
      await openPicker(name);
      const row = rows().find((el) => (value === ''
        ? el.getAttribute('data-model-picker-row') === 'auto'
        : el.getAttribute('data-model-picker-option') === value));
      if (!row) throw new Error(`Expected model option ${value} in ${name}`);
      await act(async () => { (propsOf(row).onClick as () => void)(); });
    },
    async selectedModel(name: string) {
      await openPicker(name);
      const row = rows().find((el) => el.getAttribute('aria-selected') === 'true');
      const value = row?.getAttribute('data-model-picker-option')
        ?? (row?.getAttribute('data-model-picker-row') === 'auto' ? '' : undefined);
      await closePicker(name);
      return value;
    },
    async modelMenu(name: string) {
      await openPicker(name);
      const labels = rows().map(optionLabel);
      const groups = collectElements(doc.body, (el) => el.getAttribute('class')?.split(/\s+/).includes('model-picker__group') === true)
        .map((group) => group.textContent);
      const saved = rows().find((row) => row.getAttribute('data-model-picker-option') === 'saved');
      const result = {
        labels, groups, savedLabel: saved ? optionLabel(saved) : undefined,
        ids: rows().map((row) => row.getAttribute('data-model-picker-option') ?? row.getAttribute('data-model-picker-row') ?? ''),
        texts: rows().map((row) => row.textContent ?? ''),
        disabled: rows().map((row) => row.getAttribute('aria-disabled') === 'true'),
      };
      await closePicker(name);
      return result;
    },
    async click(action: 'apply' | 'reset') {
      await act(async () => { (propsOf(button(action)).onClick as () => void)(); });
    },
  };
}

describe('NodeModelEditor', () => {
  test('a task offers its execution and per-task review models, with the review note; nothing is sent before Apply', async () => {
    const editor = await mountEditor();
    expect(editor.container.textContent).toContain(EN.taskTitle);
    expect(editor.container.textContent).toContain(EN.taskHint);
    for (const text of [EN.executeModel, EN.taskReviewModel, EN.taskReviewNote, EN.model, EN.effort]) {
      expect(editor.container.textContent).toContain(text);
    }
    const execute = await editor.modelMenu('execute_model');
    expect(execute.labels).toEqual([EN.useDefault, 'Claude Opus 5.5', 'GPT-6.2 Sol']);
    expect(execute.groups).toEqual(['Claude Code', 'OpenAI Codex']);
    // The review list also offers the API model, which cannot build.
    expect((await editor.modelMenu('review_model')).labels).toContain('Gemini 4 Neon');
    expect(await editor.selectedModel('execute_model')).toBe('');
    expect(propsOf(editor.select('execute_model', 'effort')).disabled).toBe(true);
    expect(editor.disabled('apply')).toBe(true);
    expect(editor.disabled('reset')).toBe(true);
    expect(editor.onSave).not.toHaveBeenCalled();
  });

  test('a cooling provider sorts after ready providers and carries the cooldown hint', async () => {
    const editor = await mountEditor({
      quotas: [{
        provider: 'claude_sub', cooldown_until: LAUNCH_NOW_SEC + 60, consecutive_429s: 1,
        reset_at: null, quota_kind: 'unknown', rate_limit_summary: '',
      }],
      nowSec: LAUNCH_NOW_SEC,
    });
    const execute = await editor.modelMenu('execute_model');
    expect(execute.ids).toEqual(['auto', 'codex_sub:gpt-6.2-sol', 'claude_sub:claude-opus-5-5']);
    expect(execute.labels).toEqual([EN.useDefault, 'GPT-6.2 Sol', 'Claude Opus 5.5']);
    const cooling = execute.texts[2];
    expect(cooling).toContain(MESSAGES.en.modelPicker.cooldown);
    expect(execute.texts[1]).not.toContain(MESSAGES.en.modelPicker.cooldown);
  });

  test('picking a model takes its default effort; Apply sends the whole choice with the other slot as it was', async () => {
    const editor = await mountEditor({ current: { ...TASK, review_model: 'claude_sub:claude-opus-5-5@max' } });
    expect(await editor.selectedModel('review_model')).toBe('claude_sub:claude-opus-5-5');
    expect(editor.effortValue('review_model')).toBe('max');

    await editor.chooseModel('execute_model', 'codex_sub:gpt-6.2-sol');
    expect(editor.effortValue('execute_model')).toBe('medium');
    expect(editor.effortOptionTexts('execute_model')).toEqual(['Low', 'Medium', 'High']);
    expect(editor.onSave).not.toHaveBeenCalled();
    expect(editor.disabled('apply')).toBe(false);

    await editor.chooseEffort('execute_model', 'high');
    await editor.click('apply');
    expect(editor.onSave).toHaveBeenCalledExactlyOnceWith({
      node_kind: 'task', target_id: 'M1-T2', execute_model: 'codex_sub:gpt-6.2-sol@high', review_model: 'claude_sub:claude-opus-5-5@max',
    });
  });

  test('a model without efforts is sent without one, and choosing the default again sends null', async () => {
    const editor = await mountEditor({ current: { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' } });
    await editor.chooseModel('review_model', 'gemini_http:gemini-4-neon');
    expect(propsOf(editor.select('review_model', 'effort')).disabled).toBe(true);
    await editor.chooseModel('execute_model', '');
    await editor.click('apply');
    expect(editor.onSave).toHaveBeenCalledExactlyOnceWith({
      node_kind: 'task', target_id: 'M1-T2', execute_model: null, review_model: 'gemini_http:gemini-4-neon',
    });
  });

  test('Reset to defaults saves both slots as null at once', async () => {
    const editor = await mountEditor({ current: { ...MILESTONE, fix_model: 'codex_sub:gpt-6.2-sol@low' } });
    expect(editor.disabled('reset')).toBe(false);
    await editor.click('reset');
    expect(editor.onSave).toHaveBeenCalledExactlyOnceWith({ node_kind: 'milestone', target_id: 'M1', review_model: null, fix_model: null });
  });

  test('a saved choice the lists cannot show stays as written and is sent back unchanged', async () => {
    const editor = await mountEditor({
      current: { ...TASK, execute_model: 'agy_sub:gemini-4-neon@high', review_model: 'claude_sub:claude-opus-5-5@high+fast' },
    });
    // A tool that is not ready now, and a speed the effort list does not offer.
    expect(await editor.selectedModel('execute_model')).toBe('saved');
    expect((await editor.modelMenu('execute_model')).savedLabel).toBe('agy_sub:gemini-4-neon@high');
    expect(await editor.selectedModel('review_model')).toBe('saved');
    expect((await editor.modelMenu('review_model')).savedLabel).toBe('claude_sub:claude-opus-5-5@high+fast');
    expect(propsOf(editor.select('review_model', 'effort')).disabled).toBe(true);
    expect(editor.disabled('apply')).toBe(true);

    await editor.chooseModel('review_model', 'claude_sub:claude-opus-5-5');
    expect(editor.effortValue('review_model')).toBe('high');
    await editor.chooseModel('review_model', 'saved');
    expect(editor.disabled('apply')).toBe(true);
    await editor.chooseModel('review_model', 'codex_sub:gpt-6.2-sol');
    await editor.click('apply');
    expect(editor.onSave).toHaveBeenCalledExactlyOnceWith({
      node_kind: 'task', target_id: 'M1-T2', execute_model: 'agy_sub:gemini-4-neon@high', review_model: 'codex_sub:gpt-6.2-sol@medium',
    });
  });

  test('an unapplied pick is dropped once the saved choice changes, and does not come back with the old choice', async () => {
    const editor = await mountEditor();
    await editor.chooseModel('execute_model', 'codex_sub:gpt-6.2-sol');
    expect(editor.disabled('apply')).toBe(false);
    await editor.render({ current: { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' } });
    expect(await editor.selectedModel('execute_model')).toBe('claude_sub:claude-opus-5-5');
    expect(editor.disabled('apply')).toBe(true);
    await editor.render({ current: TASK });
    expect(await editor.selectedModel('execute_model')).toBe('');
    expect(editor.disabled('apply')).toBe(true);
    expect(editor.onSave).not.toHaveBeenCalled();
  });

  test('a pick whose model left the lists is dropped, so Apply cannot send it', async () => {
    const editor = await mountEditor();
    await editor.chooseModel('execute_model', 'codex_sub:gpt-6.2-sol');
    await editor.render({ options: { ...OPTIONS, execute: [OPUS] } });
    expect(await editor.selectedModel('execute_model')).toBe('');
    expect(editor.disabled('apply')).toBe(true);
    // The model coming back to the lists does not bring the abandoned pick back.
    await editor.render({ options: OPTIONS });
    expect(await editor.selectedModel('execute_model')).toBe('');
    expect(editor.disabled('apply')).toBe(true);
    expect(editor.onSave).not.toHaveBeenCalled();
  });

  test('a milestone offers its review and fix models; the fix model comes from the execution list', async () => {
    const editor = await mountEditor({ current: MILESTONE });
    expect(editor.container.textContent).toContain(EN.milestoneTitle);
    expect(editor.container.textContent).toContain(EN.milestoneHint);
    expect(editor.container.textContent).toContain(EN.reviewModel);
    expect(editor.container.textContent).toContain(EN.fixModel);
    expect(editor.container.textContent).not.toContain(EN.taskReviewNote);
    expect((await editor.modelMenu('review_model')).labels).toContain('Gemini 4 Neon');
    expect((await editor.modelMenu('fix_model')).labels).not.toContain('Gemini 4 Neon');
  });

  test('a refused save explains the code in place and keeps the choices; an unknown code shows the server text', async () => {
    const editor = await mountEditor();
    editor.onSave.mockRejectedValueOnce(new ApiError(409, 'Task M1-T2 is RUNNING', { code: 'NODE_NOT_EDITABLE' }));
    await editor.chooseModel('execute_model', 'claude_sub:claude-opus-5-5');
    await editor.click('apply');
    const alert = () => collectElements(editor.container, (el) => el.getAttribute('role') === 'alert')[0]?.textContent;
    expect(alert()).toBe(EN.errors.NODE_NOT_EDITABLE);
    expect(await editor.selectedModel('execute_model')).toBe('claude_sub:claude-opus-5-5');
    expect(editor.disabled('apply')).toBe(false);

    editor.onSave.mockRejectedValueOnce(new ApiError(500, 'Disk full', { code: 'disk_full' }));
    await editor.click('apply');
    expect(alert()).toBe('Disk full');
    editor.onSave.mockRejectedValueOnce(new ApiError(400, 'unknown provider', { code: 'unknown_provider' }));
    await editor.click('apply');
    expect(alert()).toBe(EN.errors.unknown_provider);

    // The host reads the node again after NODE_NOT_EDITABLE and the editor turns read-only.
    editor.onSave.mockRejectedValueOnce(new ApiError(409, 'Task M1-T2 is RUNNING', { code: 'NODE_NOT_EDITABLE' }));
    await editor.click('apply');
    await editor.render({ editable: false });
    expect(editor.selects()).toEqual([]);
    expect(collectElements(editor.container, (el) => el.getAttribute('aria-haspopup') === 'listbox')).toEqual([]);
    expect(alert()).toBe(EN.errors.NODE_NOT_EDITABLE);
  });

  test('controls are disabled while saving and the draft clears once the save lands', async () => {
    let finish!: () => void;
    const editor = await mountEditor();
    editor.onSave.mockImplementationOnce(() => new Promise<void>((resolve) => { finish = resolve; }));
    await editor.chooseModel('execute_model', 'claude_sub:claude-opus-5-5');
    await editor.click('apply');
    expect(propsOf(collectElements(editor.container, (el) => el.tagName === 'FIELDSET')[0]).disabled).toBe(true);
    expect(editor.disabled('apply')).toBe(true);
    await editor.click('apply');
    expect(editor.onSave).toHaveBeenCalledOnce();
    await act(async () => finish());
    await editor.render({ current: { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' } });
    expect(await editor.selectedModel('execute_model')).toBe('claude_sub:claude-opus-5-5');
    expect(editor.disabled('apply')).toBe(true);
    expect(editor.disabled('reset')).toBe(false);
  });

  test('a node that cannot change shows its choice without controls, and nothing when there is none', () => {
    const none = renderToStaticMarkup(createElement(NodeModelEditor, {
      locale: 'en', current: TASK, options: OPTIONS, editable: false, onSave: vi.fn(),
    }));
    expect(none).toBe('');
    const html = renderToStaticMarkup(createElement(NodeModelEditor, {
      locale: 'en', current: { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' }, options: OPTIONS, editable: false,
      onSave: vi.fn(),
    }));
    expect(html).not.toContain('<select');
    expect(html).not.toContain('<button');
    expect(html).toContain('data-editable="false"');
    expect(html).toContain('Claude Code / Claude Opus 5.5 · High');
    expect(html).toContain(EN.useDefault);
  });

  test('shows Chinese labels', async () => {
    const editor = await mountEditor({ locale: 'zh' });
    for (const text of [ZH.taskTitle, ZH.executeModel, ZH.taskReviewModel, ZH.taskReviewNote, ZH.useDefault, ZH.apply, ZH.reset]) {
      expect(editor.container.textContent).toContain(text);
    }
  });

  test('review separation marks disallowed reviewers with their reason and keeps them unpicked', async () => {
    const preview: ReviewSeparationPreview = {
      policy: 'strict', active: true, conflicts: [], alternatives: {},
      disabled_reasons: { 'M1-T2': { [OPUS.model]: '后端说明' } },
    };
    const editor = await mountEditor({
      current: { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' },
      reviewSeparationPreview: preview,
    });
    const menu = await editor.modelMenu('review_model');
    const opus = menu.ids.indexOf('claude_sub:claude-opus-5-5');
    const sol = menu.ids.indexOf('codex_sub:gpt-6.2-sol');
    expect(opus).toBeGreaterThanOrEqual(0);
    expect(menu.texts[opus]).toContain(MESSAGES.en.nodeModel.reviewSeparation.self_review);
    expect(menu.texts[opus]).not.toContain('后端说明');
    expect(menu.disabled[opus]).toBe(true);
    expect(menu.disabled[sol]).toBe(false);
    const execute = await editor.modelMenu('execute_model');
    expect(execute.disabled.every((disabled) => disabled === false)).toBe(true);
    await editor.render({ locale: 'zh' });
    const zhMenu = await editor.modelMenu('review_model');
    expect(zhMenu.texts[opus]).toContain(MESSAGES.zh.nodeModel.reviewSeparation.self_review);
    expect(zhMenu.texts[opus]).not.toContain('后端说明');
    await editor.chooseModel('review_model', 'claude_sub:claude-opus-5-5');
    expect(editor.disabled('apply')).toBe(true);
  });

  test('a cross-node conflict leaves every reviewer selectable', async () => {
    const editor = await mountEditor({
      reviewSeparationPreview: {
        policy: 'strict', active: true, alternatives: {}, disabled_reasons: {},
        conflicts: [{ node_id: 'M1-T2', kind: 'cross_node', detail: '上游写入', suggestions: [] }],
      },
    });
    expect((await editor.modelMenu('review_model')).disabled).not.toContain(true);
  });

  test('opening an editable node previews its saved choice once; a new node or saved choice asks again', async () => {
    const onRequestPreview = vi.fn((_changes: PutNodeModelRequest) => undefined);
    const current: PutNodeModelRequest = { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' };
    const editor = await mountEditor({ current, onRequestPreview });
    expect(onRequestPreview).toHaveBeenCalledExactlyOnceWith(current);

    // The host passes new objects and a new callback on every render.
    const latest = vi.fn((_changes: PutNodeModelRequest) => undefined);
    await editor.render({ current: { ...current }, options: { ...OPTIONS }, onRequestPreview: latest });
    expect(latest).not.toHaveBeenCalled();

    const saved = { ...current, review_model: 'codex_sub:gpt-6.2-sol@low' };
    await editor.render({ current: saved });
    expect(latest).toHaveBeenCalledExactlyOnceWith(saved);
    await editor.render({ current: MILESTONE });
    expect(latest).toHaveBeenCalledTimes(2);
    expect(latest).toHaveBeenLastCalledWith(MILESTONE);
    expect(onRequestPreview).toHaveBeenCalledOnce();
  });

  test('a read-only node asks for no preview until it becomes editable', async () => {
    const onRequestPreview = vi.fn((_changes: PutNodeModelRequest) => undefined);
    const editor = await mountEditor({ editable: false, onRequestPreview });
    await editor.render({ current: { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' } });
    expect(onRequestPreview).not.toHaveBeenCalled();
    await editor.render({ editable: true });
    expect(onRequestPreview).toHaveBeenCalledOnce();
  });

  test('saving a draft previews the saved choice again although the models are the same', async () => {
    vi.useFakeTimers();
    const onRequestPreview = vi.fn((_changes: PutNodeModelRequest) => undefined);
    const editor = await mountEditor({ onRequestPreview });
    await editor.chooseModel('execute_model', 'claude_sub:claude-opus-5-5');
    await act(async () => { vi.advanceTimersByTime(200); });
    expect(onRequestPreview).toHaveBeenCalledTimes(2);
    const saved: PutNodeModelRequest = { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' };
    await editor.render({ current: saved });
    expect(onRequestPreview).toHaveBeenCalledTimes(3);
    expect(onRequestPreview).toHaveBeenLastCalledWith(saved);
  });

  test.each(['opening', 'edit'] as const)('the edit preview wins when the %s request answers first', async (first) => {
    vi.useFakeTimers();
    const previewWith = (kind: ReviewSeparationConflict['kind']): ReviewSeparationPreview => ({
      policy: 'strict', active: true, alternatives: {}, disabled_reasons: {},
      conflicts: [{ node_id: 'M1-T2', kind, detail: '', suggestions: [] }],
    });
    const calls: { changes: PutNodeModelRequest; resolve(preview: ReviewSeparationPreview): void }[] = [];
    let sequence = 0;
    let shown: ReviewSeparationPreview | null = null;
    // Same request numbering as GuidedWorkbench: only the latest request may set the preview.
    const onRequestPreview = async (changes: PutNodeModelRequest) => {
      const ticket = ++sequence;
      const data = await new Promise<ReviewSeparationPreview>((resolve) => { calls.push({ changes, resolve }); });
      if (ticket === sequence) shown = data;
    };
    const editor = await mountEditor({ onRequestPreview });
    await editor.chooseModel('execute_model', 'claude_sub:claude-opus-5-5');
    await act(async () => { vi.advanceTimersByTime(200); });
    expect(calls.map((call) => call.changes)).toEqual([
      TASK, { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' },
    ]);

    const answers = [() => calls[0].resolve(previewWith('cross_node')), () => calls[1].resolve(previewWith('self_review'))];
    for (const answer of first === 'opening' ? answers : answers.reverse()) {
      await act(async () => answer());
      await editor.render({ reviewSeparationPreview: shown });
    }
    const copy = MESSAGES.en.nodeModel.reviewSeparation;
    expect(editor.container.textContent).toContain(copy.self_review);
    expect(editor.container.textContent).not.toContain(copy.cross_node);
  });

  test('a changed choice asks for a debounced preview of the whole node choice', async () => {
    vi.useFakeTimers();
    try {
      const onRequestPreview = vi.fn((_changes: PutNodeModelRequest) => undefined);
      const editor = await mountEditor({ onRequestPreview });
      expect(onRequestPreview).toHaveBeenCalledExactlyOnceWith(TASK);
      onRequestPreview.mockClear();
      await editor.chooseModel('execute_model', 'claude_sub:claude-opus-5-5');
      await editor.chooseEffort('execute_model', 'max');
      expect(onRequestPreview).not.toHaveBeenCalled();
      await act(async () => {
        vi.advanceTimersByTime(200);
        await Promise.resolve();
      });
      expect(onRequestPreview).toHaveBeenCalledExactlyOnceWith({
        node_kind: 'task', target_id: 'M1-T2', execute_model: 'claude_sub:claude-opus-5-5@max', review_model: null,
      });
    } finally {
      vi.useRealTimers();
    }
  });

  test('a preview conflict renders its description and suggested reviewer buttons that replace the model', async () => {
    const conflict: ReviewSeparationConflict = {
      node_id: 'M1-T2', kind: 'self_review', detail: 'same model writes and reviews', suggestions: [SOL.model],
    };
    const preview: ReviewSeparationPreview = {
      policy: 'strict', active: true,
      conflicts: [conflict],
      alternatives: { 'M1-T2': [SOL.model] },
      disabled_reasons: { 'M1-T2': { [OPUS.model]: 'Same-node self review is blocked' } },
    };
    const editor = await mountEditor({
      current: { ...TASK, execute_model: 'claude_sub:claude-opus-5-5@high' },
      reviewSeparationPreview: preview,
    });
    expect(editor.container.textContent).toContain(MESSAGES.en.nodeModel.reviewSeparation.title);
    expect(editor.container.textContent).toContain(describeConflict('en', conflict));
    expect(editor.container.textContent).toContain(MESSAGES.en.nodeModel.reviewSeparation.alternatives);
    const [suggest] = collectElements(editor.container, (el) => el.tagName === 'BUTTON'
      && el.getAttribute('data-action') === 'suggest-review-model');
    expect(suggest.textContent).toContain('GPT-6.2 Sol');
    await act(async () => { (propsOf(suggest).onClick as () => void)(); });
    expect(await editor.selectedModel('review_model')).toBe('codex_sub:gpt-6.2-sol');
    await editor.click('apply');
    expect(editor.onSave).toHaveBeenCalledExactlyOnceWith({
      node_kind: 'task', target_id: 'M1-T2', execute_model: 'claude_sub:claude-opus-5-5@high',
      review_model: 'codex_sub:gpt-6.2-sol@medium',
    });
  });

  test('a 409 review separation refusal shows the conflict text in the existing error line', async () => {
    const conflict: ReviewSeparationConflict = {
      node_id: 'M1-T2', kind: 'self_review', detail: 'same model writes and reviews', suggestions: [SOL.model],
    };
    const editor = await mountEditor();
    editor.onSave.mockRejectedValueOnce(new ApiError(409, 'Review separation conflict', {
      code: 'REVIEW_SEPARATION_CONFLICT', conflicts: [conflict] as unknown as string[],
    }));
    await editor.chooseModel('review_model', 'claude_sub:claude-opus-5-5');
    await editor.click('apply');
    const alert = () => collectElements(editor.container, (el) => el.getAttribute('role') === 'alert')[0]?.textContent;
    expect(alert()).toBe(describeConflict('en', conflict));
    expect(await editor.selectedModel('review_model')).toBe('claude_sub:claude-opus-5-5');
  });
});

describe('node model text', () => {
  test('listed choices use display names; others keep the rest as written', () => {
    expect(nodeModelText('claude_sub:claude-opus-5-5@max', [OPUS], 'en')).toBe('Claude Code / Claude Opus 5.5 · Max');
    expect(nodeModelText('claude_sub:claude-opus-5-5@high+fast', [OPUS], 'zh')).toBe('Claude Code / claude-opus-5-5@high+fast');
    expect(nodeModelText('gemini_http:gemini-4-neon', [NEON_API], 'en')).toBe('Gemini API / Gemini 4 Neon');
  });

  test('the manual mark names each slot chosen by hand, or nothing', () => {
    expect(manualModelsTitle(TASK, OPTIONS, 'en')).toBeNull();
    expect(manualModelsTitle({ ...TASK, execute_model: 'codex_sub:gpt-6.2-sol@low' }, OPTIONS, 'en'))
      .toBe('Execution model: OpenAI Codex / GPT-6.2 Sol · Low');
    expect(manualModelsTitle({ ...MILESTONE, review_model: 'gemini_http:gemini-4-neon', fix_model: 'codex_sub:gpt-6.2-sol@low' },
      OPTIONS, 'zh')).toBe('评审模型：Gemini API / Gemini 4 Neon；修复模型：OpenAI Codex / GPT-6.2 Sol · 低');
  });
});
