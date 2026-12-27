import { mount, unmountAll } from '../../testSupport/reactDom';
import { sortModelPickerOptions } from '../ui/modelPickerSort';
import { createElement, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { LAUNCH_NOW_SEC } from '../../testSupport/launch';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import { Button } from '../ui/button';
import { Select } from '../ui/input';
import { ModelPicker } from '../ui/ModelPicker';
import {
  L0ModelSwitcher,
  type L0ModelSwitcherOption,
  type L0ModelSwitcherProps,
} from './L0ModelSwitcher';

vi.mock('../ui/button', () => ({
  Button: vi.fn(({ children, variant: _variant, size: _size, ...props }: ComponentProps<typeof Button>) =>
    createElement('button', props, children)),
}));

vi.mock('../ui/input', () => ({
  Select: vi.fn(({ children, ...props }: ComponentProps<typeof Select>) =>
    createElement('select', props, children)),
}));

vi.mock('../ui/ModelPicker', () => ({
  ModelPicker: vi.fn(({ options, value, autoLabel, disabled, ariaLabel }: ComponentProps<typeof ModelPicker>) => createElement('button', {
    disabled,
    'data-value': value,
    'aria-label': ariaLabel,
  }, options.find((option) => option.id === value)?.label ?? (value || autoLabel || ''))),
}));

function modelOption(provider: string, model: string, label: string, effort = 'high') {
  return { provider, model, label, effort, spec: `${provider}:${model}@${effort}` };
}

const MODELS: L0ModelSwitcherOption[] = [
  modelOption('codex_sub', 'gpt-test', 'GPT Test'),
  { ...modelOption('claude_sub', 'claude-test', 'Claude Test'), ready: false, reason: 'Sign in <required>' },
  { ...modelOption('gemini_sub', 'gemini-test', 'Gemini Test', 'medium'), ready: true },
];
const RECOMMENDED = MODELS[0].spec;

const baseProps: L0ModelSwitcherProps = {
  models: MODELS,
  selected: null,
  autoSelected: RECOMMENDED,
  loading: false,
  onChange: () => {},
  onRetry: () => {},
};

function renderSwitcher(locale: 'en' | 'zh', props: Partial<L0ModelSwitcherProps> = {}): string {
  vi.stubGlobal('window', { localStorage: { getItem: () => locale } });
  return renderToStaticMarkup(createElement(I18nProvider, {
    children: createElement(L0ModelSwitcher, { ...baseProps, ...props }),
  }));
}

function lastPicker() {
  const props = vi.mocked(ModelPicker).mock.lastCall?.[0];
  if (!props) throw new Error('Expected the model picker to render');
  return props;
}

afterEach(() => {
  unmountAll();
  vi.restoreAllMocks();
  vi.mocked(Button).mockClear();
  vi.mocked(Select).mockClear();
  vi.mocked(ModelPicker).mockClear();
  vi.unstubAllGlobals();
});

describe('L0ModelSwitcher', () => {
  test.each(['en', 'zh'] as const)('renders the current, recommended and unavailable models in %s', (locale) => {
    const copy = MESSAGES[locale].guided.m3.l0Model;
    const html = renderSwitcher(locale);
    const picker = lastPicker();
    expect(html).toContain(copy.label);
    expect(html).toContain(copy.selected);
    expect(html).toContain(copy.auto);
    expect(html).toContain(MODELS[0].label);
    expect(html).toContain(`<strong>${copy.auto} — ${MODELS[0].label}</strong>`);
    expect(picker.value).toBe('');
    expect(picker.allowAuto).toBe(true);
    expect(picker.autoLabel).toBe(copy.auto);
    expect(picker.disabled).toBe(false);
    expect(picker.options).toHaveLength(3);
    expect(picker.options[0]).toMatchObject({
      id: RECOMMENDED,
      label: MODELS[0].label,
      provider: 'codex_sub',
      model: 'gpt-test',
      effort: 'high',
      badge: copy.recommended,
    });
    expect(picker.options[0].disabledReason).toBeNull();
    expect(picker.options[2].disabledReason).toBeNull();
    expect(picker.options[1]).toMatchObject({
      id: MODELS[1].spec,
      label: MODELS[1].label,
      disabledReason: 'Sign in <required>',
    });
    expect(picker.options[1].badge).toBeUndefined();
  });

  test('reports the chosen spec, clears to automatic mode, and ignores unavailable models', () => {
    const onChange = vi.fn();
    const html = renderSwitcher('en', { selected: RECOMMENDED, onChange });
    const picker = lastPicker();
    expect(picker.value).toBe(RECOMMENDED);
    expect(html).toContain(`<strong>${MODELS[0].label}</strong>`);

    picker.onChange(MODELS[2].spec);
    expect(onChange).toHaveBeenLastCalledWith(MODELS[2].spec);
    picker.onChange('');
    expect(onChange).toHaveBeenLastCalledWith(null);
    picker.onChange(MODELS[1].spec);
    picker.onChange('gone:model@high');
    expect(onChange).toHaveBeenCalledTimes(2);
  });

  test('does not recommend a model that is no longer ready', () => {
    const html = renderSwitcher('en', { autoSelected: MODELS[1].spec });
    const picker = lastPicker();
    expect(picker.options[1].disabledReason).toBe('Sign in <required>');
    expect(picker.options.some((option) => option.badge)).toBe(false);
    expect(html).toContain(`<strong>${MESSAGES.en.guided.m3.l0Model.auto}</strong>`);
  });

  test.each(['en', 'zh'] as const)('shows a truthful fallback when an unavailable model has no reason in %s', (locale) => {
    const model = { ...MODELS[1], reason: null };
    const html = renderSwitcher(locale, { models: [MODELS[0], model] });
    const picker = lastPicker();
    expect(picker.options[1]).toMatchObject({ label: model.label, disabledReason: MESSAGES[locale].guided.m3.l0Model.toolNotReady });
    expect(html).not.toContain(MESSAGES[locale].guided.m3.l0Model.unavailable);
  });

  test('keeps a selection that is no longer listed visible and unavailable', () => {
    const html = renderSwitcher('en', { selected: 'gone:model@high' });
    const picker = lastPicker();
    expect(html).toContain('<strong>gone:model@high</strong>');
    expect(picker.value).toBe('gone:model@high');
    expect(picker.options.find((option) => option.id === 'gone:model@high')).toMatchObject({
      label: 'gone:model@high',
      disabledReason: MESSAGES.en.guided.m3.l0Model.toolNotReady,
    });
  });

  test('keeps a selected but unready model visible with its reason', () => {
    const html = renderSwitcher('en', { selected: MODELS[1].spec });
    const picker = lastPicker();
    expect(picker.value).toBe(MODELS[1].spec);
    expect(html).toContain(`<strong>${MODELS[1].label}</strong>`);
    expect(picker.options[1].disabledReason).toBe('Sign in <required>');
  });

  test.each(['missing', 'unready'])('keeps the effort on the chosen channel when it is %s', (status) => {
    const model = { ...MODELS[0], provider: 'other', spec: 'other:gpt-test@high' };
    const props = { selected: 'other:gpt-test@medium', catalog: BUILTIN_MODEL_CATALOG, onChange: vi.fn() };
    renderSwitcher('en', { ...props, models: status === 'missing' ? MODELS : [...MODELS, { ...model, ready: false }] });
    expect(Select).not.toHaveBeenCalled();
    lastPicker().onChange(RECOMMENDED);
    expect(props.onChange).toHaveBeenCalledWith(RECOMMENDED);

    renderSwitcher('en', { ...props, models: [...MODELS, model] });
    const effort = vi.mocked(Select).mock.lastCall![0];
    expect(effort.value).toBe('medium');
    effort.onChange?.({ currentTarget: { value: 'high' } } as never);
    expect(props.onChange).toHaveBeenLastCalledWith(model.spec);
  });

  test('does not make API calls', () => {
    const fetch = vi.fn();
    vi.stubGlobal('fetch', fetch);
    renderSwitcher('en');
    expect(fetch).not.toHaveBeenCalled();
  });

  test('shows the empty message when every listed model is unavailable', () => {
    const html = renderSwitcher('en', { models: [MODELS[1]] });
    const picker = lastPicker();
    expect(html).toContain(MESSAGES.en.guided.m3.l0Model.unavailable);
    expect(picker.options[0].disabledReason).toBe('Sign in <required>');
    expect(picker.options.some((option) => option.badge)).toBe(false);
  });

  test('shows loading, failure with retry, and the empty state', () => {
    const copy = MESSAGES.en.guided.m3.l0Model;
    let html = renderSwitcher('en', { models: [], loading: true });
    expect(html).toContain(copy.loading);
    expect(lastPicker().disabled).toBe(true);

    const onRetry = vi.fn();
    html = renderSwitcher('en', { models: [], error: 'Scan <failed>', onRetry });
    expect(html).toContain(copy.failed);
    expect(html).toContain('Scan &lt;failed&gt;');
    expect(html).toContain(copy.retry);
    expect(lastPicker().disabled).toBe(true);
    vi.mocked(Button).mock.lastCall?.[0].onClick?.({} as never);
    expect(onRetry).toHaveBeenCalledOnce();

    html = renderSwitcher('en', { models: [] });
    expect(html).toContain(copy.unavailable);
    expect(html).not.toContain(copy.failed);
  });

  test('renders custom thinking effort selector when catalog is passed and emits updated effort spec', () => {
    const onChange = vi.fn();
    const html = renderSwitcher('zh', { catalog: BUILTIN_MODEL_CATALOG, onChange });
    const effortSelect = vi.mocked(Select).mock.lastCall?.[0];
    expect(effortSelect?.['aria-label']).toBe(MESSAGES.zh.guided.m3.lineup.effort);
    expect(html).toContain('value="high"');
    expect(html).toContain('value="xhigh"');

    effortSelect?.onChange?.({ currentTarget: { value: 'xhigh' } } as never);
    expect(onChange).toHaveBeenLastCalledWith('codex_sub:gpt-test@xhigh');
  });

  test('matches a custom effort selection to its base model without marking it unavailable', () => {
    const html = renderSwitcher('en', {
      catalog: BUILTIN_MODEL_CATALOG,
      selected: 'codex_sub:gpt-test@xhigh',
    });
    const picker = lastPicker();
    expect(picker.value).toBe(MODELS[0].spec);
    expect(html).toContain(`<strong>${MODELS[0].label} · XHigh</strong>`);
    expect(picker.options.some((option) => option.id === 'codex_sub:gpt-test@xhigh')).toBe(false);
  });

  test('refreshes cooldown order on parent render without nowSec', async () => {
    const clock = vi.spyOn(Date, 'now').mockReturnValue(1000000);
    const quotas = [{ provider: 'codex_sub', cooldown_until: 1010 }];
    const parent = () => createElement(L0ModelSwitcher, { ...baseProps, quotas });
    const dom = await mount(parent());
    const first = () => sortModelPickerOptions(lastPicker().options, lastPicker().sortContext)[0].id;
    expect(first()).toBe(MODELS[2].spec);
    clock.mockReturnValue(1011000);
    await dom.render(parent());
    expect(Array.from(lastPicker().sortContext!.cooldownProviders!)).toEqual([]);
    expect(first()).toBe(RECOMMENDED);
  });

  test('passes active quota cooldowns into the picker sort context', () => {
    renderSwitcher('en', {
      quotas: [{ provider: 'codex_sub', cooldown_until: LAUNCH_NOW_SEC + 60 }],
      nowSec: LAUNCH_NOW_SEC,
    });
    const picker = lastPicker();
    expect(Array.from(picker.sortContext?.readyProviders ?? [])).toEqual(['codex_sub', 'gemini_sub']);
    expect(Array.from(picker.sortContext?.cooldownProviders ?? [])).toEqual(['codex_sub']);
  });

  test('looks up every option without rescanning the catalog and keeps the order of repeated models', () => {
    let reads = 0;
    const entry = { ...BUILTIN_MODEL_CATALOG.models[0], id: 'gpt-test', providers: ['codex_sub'], provider_efforts: undefined };
    const fillers = Array.from({ length: 100 }, () => ({ ...entry, get id() { reads += 1; return 'other'; } }));
    const html = renderSwitcher('en', {
      models: Array.from({ length: 100 }, (_, index) => ({ ...MODELS[0], spec: index ? `${RECOMMENDED}${index}` : RECOMMENDED })),
      catalog: { efforts: [], models: [...fillers,
        { ...entry, providers: ['claude_sub'], context_window: 1 },
        { ...entry, rank: 2, context_window: 2, provider_context_windows: { codex_sub: 0 }, efforts: ['low'] },
        { ...entry, rank: 1, context_window: 3, provider_context_windows: undefined, efforts: ['max'] }] },
    });
    expect(lastPicker().options.every((option) => option.contextWindow === 0)).toBe(true);
    expect(html).toContain('value="max"');
    expect(html).not.toContain('value="low"');
    expect(reads).toBeLessThan(1000);
  });

  test.each(['auto', 'saved', 'standard', 'other provider'])('keep advertised speed options with the effort (%s)', mode => {
    const fastModel: L0ModelSwitcherOption = {
      provider: 'codex_sub', model: 'gpt-fast', effort: 'high+fast',
      spec: 'codex_sub:gpt-fast@high+fast', label: 'GPT Fast',
    };
    const onChange = vi.fn();
    const html = renderSwitcher('en', {
      models: [fastModel],
      autoSelected: fastModel.spec,
      selected: mode === 'auto' ? null : mode === 'standard' ? 'codex_sub:gpt-fast@high' : fastModel.spec,
      onChange,
      catalog: {
        models: [{
          id: 'gpt-fast', label: 'GPT Fast', family: 'gpt', providers: ['codex_sub'], status: 'latest',
          cost_tier: 'standard', rank: 1, context_window: 128_000,
          provider_context_windows: { codex_sub: 400_000, claude_sub: 200_000 },
          efforts: ['high', 'xhigh'], default_effort: 'high',
          provider_speeds: { [mode === 'other provider' ? 'claude_sub' : 'codex_sub']: ['fast'] },
        }],
        efforts: [],
      },
    });
    expect(lastPicker().options[0]).toMatchObject({
      effort: 'high',
      speed: 'fast',
      contextWindow: 400_000,
      provider_context_windows: { codex_sub: 400_000, claude_sub: 200_000 },
    });
    const select = vi.mocked(Select).mock.calls[0][0];
    const keepSpeed = mode === 'auto' || mode === 'saved';
    expect(html.includes('value="xhigh+fast"')).toBe(keepSpeed);
    if (keepSpeed) {
      expect(html).toContain('XHigh+fast');
      select.onChange?.({ currentTarget: { value: 'xhigh+fast' } } as never);
      expect(onChange).toHaveBeenLastCalledWith('codex_sub:gpt-fast@xhigh+fast');
    }
    expect(html).toContain('value="xhigh"');
    select.onChange?.({ currentTarget: { value: 'xhigh' } } as never);
    expect(onChange).toHaveBeenLastCalledWith('codex_sub:gpt-fast@xhigh');
  });
});

/*
 * Implementation record: 20261126-134112-m3-r3 (PST, baton/e33e97/m3-r3, base 1efb078).
 * Revised the previous attempt's three untracked files within the whitelist;
 * the parent supplies model readiness, reasons and the automatic selection.
 * Eleven targeted tests passed with --configLoader runner; typecheck passed.
 * The exact test command failed before tests with EPERM on shared node_modules.
 * Browser access and an isolated verification script were blocked by policy.
 * Self-tested, pending user acceptance; real UI remains unverified. The API currently
 * returns only ready models; a parent must supply any unready options and reasons.
 * No commit or backup of the previous untracked files was created in this round.
 */
