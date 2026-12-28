import ts from 'typescript';
import { describe, expect, test } from 'vitest';
import claudeOnlyPreset from '../../../presets/claude_only_3tier.baton.json';
import codexOnlyPreset from '../../../presets/codex_only_3tier.baton.json';
import deepseekBulkPreset from '../../../presets/deepseek_bulk_factory.baton.json';
import { LAUNCH_MESSAGES } from '../components/inspector/wizard/messages';
import { EMBEDDED_PRESETS, flagship_4tier } from '../data/presets';
import { STAGE1_REPLAY_TRACE, STAGE1_REPLAY_TRACE_ZH } from '../data/stage1Replay';
import { APPROVAL_GATES, APPROVAL_PRESETS } from '../policy/approvalPolicy';
import { readStoredLocale } from './index';
import { MESSAGES, type Messages } from './messages';
import messageSource from './messages.ts?raw';
import {
  DSH_GROUP_VALUE, EN_TO_ZH_PRESET_TEXT, formatDshChannelLabel, formatProviderDisplay,
  formatProviderIdsInText, groupProvidersForSelect, registerProviderDisplayNames,
  translateHandle, translatePresetText, translateRole,
} from './presets';

const CJK_PATTERN = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
const HAN_PATTERN = /\p{Script=Han}/u;
const OPENCODE_PATTERN = /opencode/i;
const CONDESCENDING_PATTERN = /小白|菜鸟|傻瓜|笨蛋|noob|dummy/i;
const QUICK_START_IDENTIFIERS = /^MESSAGES\.zh\.quickStart\.(?:legendTiers\[\d+\]\.key|legendEdges\[\d+\]\.tone|shortcuts\[\d+\]\.keys)$/;
const PRESETS = [...EMBEDDED_PRESETS, claudeOnlyPreset, codexOnlyPreset, deepseekBulkPreset];
// UI primitives added this phase (IconButton, Segmented, Menu, Tooltip) will keep their copy
// under dedicated namespaces; these prefixes reserve the shared parity assertion for them.
const UI_PRIMITIVE_NAMESPACES = ['ui', 'ui.iconButton', 'ui.segmented', 'ui.menu', 'ui.tooltip'] as const;

function collectStrings(value: unknown, path = 'root', out: { path: string; text: string }[] = []) {
  if (typeof value === 'string') {
    out.push({ path, text: value });
    return out;
  }
  if (typeof value === 'function') {
    const sample = value(2, 3);
    if (typeof sample === 'string') out.push({ path: `${path}()`, text: sample });
    return out;
  }
  if (Array.isArray(value)) {
    value.forEach((item, index) => collectStrings(item, `${path}[${index}]`, out));
    return out;
  }
  if (value && typeof value === 'object') {
    for (const [key, entry] of Object.entries(value)) {
      collectStrings(entry, `${path}.${key}`, out);
    }
  }
  return out;
}

function placeholdersOf(text: string) {
  const names = [...text.matchAll(/\{([A-Za-z_][A-Za-z0-9_]*)\}/g)].map((match) => match[1]);
  return [...new Set(names)].sort();
}

function entriesForPrefix(prefix?: string) {
  const matches = (path: string) => !prefix
    || path === `root.${prefix}`
    || path.startsWith(`root.${prefix}.`)
    || path.startsWith(`root.${prefix}[`);
  return {
    en: collectStrings(MESSAGES.en).filter(({ path }) => matches(path)),
    zh: collectStrings(MESSAGES.zh).filter(({ path }) => matches(path)),
  };
}

function expectLocaleParity(prefix?: string) {
  const { en, zh } = entriesForPrefix(prefix);
  const scope = prefix ? ` in ${prefix}` : '';
  const enByKey = new Map(en.map(({ path, text }) => [path, text]));
  const zhByKey = new Map(zh.map(({ path, text }) => [path, text]));

  const missingInZh = [...enByKey.keys()].filter((key) => !zhByKey.has(key)).sort();
  const missingInEn = [...zhByKey.keys()].filter((key) => !enByKey.has(key)).sort();
  expect(missingInZh, `Missing keys in zh${scope}: ${missingInZh.join(', ')}`).toEqual([]);
  expect(missingInEn, `Missing keys in en${scope}: ${missingInEn.join(', ')}`).toEqual([]);

  for (const [locale, entries] of Object.entries({ en, zh })) {
    for (const { path, text } of entries) {
      expect(text.trim(), `Empty message at ${locale}.${path}`).not.toBe('');
    }
  }

  for (const key of [...enByKey.keys()].filter((key) => zhByKey.has(key)).sort()) {
    const enPlaceholders = placeholdersOf(enByKey.get(key)!);
    const zhPlaceholders = placeholdersOf(zhByKey.get(key)!);
    expect(
      zhPlaceholders,
      `Placeholder mismatch at ${key}: en={${enPlaceholders.join(', ')}}, zh={${zhPlaceholders.join(', ')}}`,
    ).toEqual(enPlaceholders);
  }

  return { en, zh };
}

describe('i18n guarantees', () => {
  test('defaults to pure English when no stored locale exists', () => {
    expect(readStoredLocale()).toBe('en');
  });

  test('TypeScript 编译时拒绝任一语言缺少 header.guideButton', () => {
    const options = ts.convertCompilerOptionsFromJson(
      ts.readConfigFile('tsconfig.json', ts.sys.readFile).config.compilerOptions, '.',
    ).options;
    const host = ts.createCompilerHost(options);
    const read = host.readFile;
    const cases = ['en', 'zh'] as const;
    const { en, zh } = MESSAGES;
    const pair = `guideButton: text('${en.header.guideButton}', '${zh.header.guideButton}')`;
    const samples = new Map<string, string>();
    for (const locale of cases) {
      const other = locale === 'en' ? zh : en;
      samples.set(`src/i18n/missing-${locale}.ts`, messageSource.replace(
        pair, `guideButton: text('${other.header.guideButton}')`,
      ) + `
        const { guideButton, ...incomplete } = MESSAGES.${locale}.header;
        const header: Messages['header'] = incomplete;
      `);
    }
    host.readFile = (path) => samples.get(path) ?? read(path);
    const program = ts.createProgram([...samples.keys()], options, host);
    for (const locale of cases) {
      const file = program.getSourceFile(`src/i18n/missing-${locale}.ts`)!;
      const diagnostics = program.getSemanticDiagnostics(file);
      expect(diagnostics.map((d) => d.code), locale).toEqual([2554, 2741]);
      expect(file.text.slice(diagnostics[0].start!, diagnostics[0].start! + diagnostics[0].length!)).toBe('text');
      expect(ts.flattenDiagnosticMessageText(diagnostics[1].messageText, ' ')).toContain('guideButton');
    }
  });

  test('both locales have the same non-empty message keys and {name} placeholders', () => {
    const { en, zh } = expectLocaleParity();

    for (const [locale, entries] of Object.entries({ en, zh })) {
      for (const { path, text } of entries) {
        const copy = /^root\.(quickStart|tutorialDiagrams)\./.test(path) ? text.replaceAll('OpenCode Go', '') : text;
        expect(copy, `Unexpected provider name at ${locale}.${path}`).not.toMatch(OPENCODE_PATTERN);
      }
    }
  });

  test.each(UI_PRIMITIVE_NAMESPACES)('%s UI primitive copy keeps EN/ZH parity once added', (prefix) => {
    const { en, zh } = entriesForPrefix(prefix);
    if (en.length === 0 && zh.length === 0) return;
    expectLocaleParity(prefix);
  });

  test('Chinese labels and copy contain Han characters', () => {
    for (const { path, text } of collectStrings(MESSAGES.zh, 'MESSAGES.zh')) {
      if (QUICK_START_IDENTIFIERS.test(path)) continue;
      expect(text, `Missing Chinese text at ${path}`).toMatch(HAN_PATTERN);
    }
  });

  test('the RFC wizard and Guided paste entry share all draft action labels', () => {
    const actionKeys = [
      'appendMissingSections',
      'carryDraftIntoChat',
      'clipboardUnavailable',
      'copyFormattingPrompt',
      'copyTemplate',
      'fillTemplate',
      'formatWithModel',
      'templateAlreadyComplete',
      'viewTemplate',
    ];
    for (const locale of ['en', 'zh'] as const) {
      const actions = MESSAGES[locale].guided.pasteRfc.draftActions;
      expect(Object.keys(actions).sort()).toEqual(actionKeys);
      expect(LAUNCH_MESSAGES[locale]).toMatchObject(actions);
    }
  });

  test('both RFC entry points share formatting copy and interpolate elapsed seconds', () => {
    const keys = [
      'adopt', 'confirmRestoreBody', 'confirmRestoreTitle', 'downloadMd', 'elapsedSeconds',
      'failed', 'noReadyModel', 'restoreOriginal', 'start',
    ];
    for (const locale of ['en', 'zh'] as const) {
      const copy = MESSAGES[locale].guided.pasteRfc.format;
      expect(Object.keys(copy).sort()).toEqual(keys);
      expect(LAUNCH_MESSAGES[locale].format).toBe(copy);
      expect(copy.elapsedSeconds(17)).toContain('17');
    }
  });

  test('cross-review confirmation and drawer copy use symmetric keys and interpolate call counts', () => {
    const keys = [
      'cancel', 'challenge', 'codeContentUnverified', 'confirmEnable', 'costNote', 'endorse',
      'ineligibleReasons', 'limitsInEffect', 'notReviewed', 'planChanged', 'plannedCallsChange',
      'seats', 'switchLabel', 'synthesizer', 'title',
    ];
    for (const locale of ['en', 'zh'] as const) {
      const copy = MESSAGES[locale].guided.crossReview;
      expect(Object.keys(copy).sort()).toEqual(keys);
      expect(Object.keys(copy.ineligibleReasons).sort()).toEqual(['ineligible', 'single_model', 'too_many_models']);
      expect(copy.plannedCallsChange(4, 6)).toContain('4 -> 6');
      expect(copy.plannedCallsChange(4, 7)).toContain('4 -> 7');
    }
    const en = MESSAGES.en.guided.crossReview;
    expect(en.title).toBe('Enable cross-review');
    expect(MESSAGES.zh.guided.crossReview.title).toBe('开启交叉复核');
    for (const { path, text } of collectStrings(en)) {
      for (const sentence of text.split(/(?<=[.!?]) /)) {
        expect(sentence, `Expected sentence case at ${path}`).toMatch(/^[A-Z][^A-Z]*$/);
      }
    }
  });

  test('every Phase 9 message exists in both locales and English starts with an uppercase ASCII letter', () => {
    function phase9Copy({ guided }: Messages) {
      const { draftActions, format, reviewDraftLaunch } = guided.pasteRfc;
      return collectStrings({ pasteRfc: { draftActions, format, reviewDraftLaunch }, crossReview: guided.crossReview }, 'guided');
    }

    const en = phase9Copy(MESSAGES.en);
    const zh = phase9Copy(MESSAGES.zh);
    const enPaths = en.map(({ path }) => path).sort();
    expect(enPaths).toContain('guided.pasteRfc.reviewDraftLaunch');
    expect(zh.map(({ path }) => path).sort()).toEqual(enPaths);

    for (const { path, text } of en) {
      expect(text, `English copy at ${path}`).toMatch(/^[A-Z][\x20-\x7E]*$/);
    }
    for (const { path, text } of zh) {
      expect(text, `Chinese copy at ${path}`).toMatch(HAN_PATTERN);
    }
  });

  test('approval policy copy is symmetric and uses ASCII sentence case in English', () => {
    const en = collectStrings(MESSAGES.en.approvalPolicy, 'approvalPolicy');
    const zh = collectStrings(MESSAGES.zh.approvalPolicy, 'approvalPolicy');
    expect(zh.map(({ path }) => path).sort()).toEqual(en.map(({ path }) => path).sort());
    for (const { path, text } of en) {
      expect(text, path).toMatch(/^[A-Z][\x20-\x7E]*$/);
      for (const sentence of text.split(/(?<=[.!?]) /)) {
        expect(sentence, path).toMatch(/^[A-Z](?:[^A-Z]|\bGit\b)*$/);
      }
    }

    for (const { approvalPolicy: copy } of Object.values(MESSAGES)) {
      expect(Object.keys(copy.presets).sort()).toEqual([...Object.keys(APPROVAL_PRESETS), 'custom'].sort());
      expect(Object.keys(copy.kindLabels).sort()).toEqual([...APPROVAL_GATES, 'merge_conflict', 'general'].sort());
      expect(Object.keys(copy.effects).sort()).toEqual(Object.keys(copy.kindLabels).filter((key) => key !== 'final_merge').sort());
      expect(copy.gateCount(2, 4)).toMatch(/2.*4/);
      expect(copy.version(17)).toContain('17');
      expect(copy.openDeferrals(13)).toContain('13');
      expect(copy.applyPolicyAndContinue(5)).toContain('5');
      expect(copy.humanApproval).not.toBe(copy.policyAutoHandled);
    }
    expect(MESSAGES.en.approvalPolicy.applyPolicyAndContinue(1)).toBe('Apply new policy to 1 item and continue');
    expect(MESSAGES.en.approvalPolicy.applyPolicyAndContinue(2)).toBe('Apply new policy to 2 items and continue');
    for (const rule of ['physical whitelist', 'symlink guard', '[limits]', 'Git merge conflicts']) {
      expect(MESSAGES.en.approvalPolicy.hardFloor).toContain(rule);
    }
  });

  test('pricing messages use the Studio titles, sync actions, and source labels', () => {
    expect(MESSAGES.en.pricing).toMatchObject({
      title: 'Model pricing',
      syncButton: 'Sync official prices',
      unit: 'USD / 1M tokens',
      sourceCustom: 'Custom',
      sourceOfficialCache: 'Official cache',
      sourceBuiltin: 'Built-in',
    });
    expect(MESSAGES.zh.pricing).toMatchObject({
      title: '模型单价',
      syncButton: '立即同步官方价',
      sourceCustom: '自定义',
      sourceOfficialCache: '官方缓存',
      sourceBuiltin: '内置官方价',
    });
  });

  test('Stage 3 messages preserve credential identifiers and interpolate readiness values', () => {
    for (const [locale, messages] of Object.entries(MESSAGES)) {
      expect(Object.keys(messages.credentials.keyLabels).sort(), locale).toEqual([
        'ANTHROPIC_API_KEY',
        'CLAUDE_CODE_OAUTH_TOKEN',
        'DEEPSEEK_API_KEY',
        'GEMINI_API_KEY',
        'OPENAI_API_KEY',
        'OPENCODE_API_KEY',
        'VIBEBATON_ASSISTANT_API_KEY',
      ]);
      expect(messages.credentials.keyLabels.DEEPSEEK_API_KEY, locale).toContain('DeepSeek Harness');
      expect(messages.credentials.keyLabels.OPENCODE_API_KEY, locale).toContain('DeepSeek Harness');
      expect(messages.credentials.keyLabels.CLAUDE_CODE_OAUTH_TOKEN, locale).toContain('claude setup-token');
      expect(messages.nodeReadiness.latency(125), locale).toContain('125');
      expect(messages.wizard.readinessScore(85), locale).toContain('85/100');
      expect(messages.wizard.warnings.ambiguityMarker('TODO'), locale).toContain('TODO');
    }
  });

  test('English messages use ASCII and canonical presets and Stage 1 trace contain zero CJK characters', () => {
    for (const { path, text } of collectStrings(MESSAGES.en, 'MESSAGES.en')) {
      expect(text, `Non-ASCII copy at ${path}`).toMatch(/^[\x00-\x7f]*$/);
    }

    for (const { path, text } of PRESETS.flatMap(preset => collectStrings(preset, preset.id))) {
      expect(text, `Unexpected CJK at ${path}`).not.toMatch(CJK_PATTERN);
    }

    for (const event of STAGE1_REPLAY_TRACE) {
      expect(event.message, `Unexpected CJK in Stage 1 seq=${event.seq}`).not.toMatch(CJK_PATTERN);
    }
  });

  test('translates all built-in preset names, descriptions, and node labels to Chinese while preserving custom text', () => {
    for (const preset of PRESETS) {
      const texts = [preset.name, ...preset.nodes.map((node) => node.label)];
      if (preset.description !== undefined) {
        texts.push(preset.description);
      }
      for (const text of texts) {
        const en = translatePresetText(text, 'en');
        const zh = translatePresetText(text, 'zh');
        expect(zh, text).toMatch(HAN_PATTERN);
        expect(zh, text).toBe(EN_TO_ZH_PRESET_TEXT[en]);
        if (Object.hasOwn(EN_TO_ZH_PRESET_TEXT, text)) {
          expect(en, text).toBe(text);
        }
      }
    }

    expect(translatePresetText('Custom Build Step', 'zh')).toBe('Custom Build Step');
    expect(translateRole('critical_executor', 'zh')).toMatch(HAN_PATTERN);
    expect(translateRole('critical_executor', 'en')).not.toMatch(CJK_PATTERN);
    expect(translateHandle('minor_fix', 'zh')).toMatch(HAN_PATTERN);
    expect(translateHandle('minor_fix', 'en')).toBe('minor_fix');
  });

  test('uses DeepSeek Harness channel labels while preserving the stored provider ID', () => {
    expect(formatProviderDisplay('dsh_opencode')).toBe('DeepSeek Harness · OpenCode Go');
    expect(formatProviderDisplay('dsh_deepseek')).toBe('DeepSeek Harness · DeepSeek');
    expect(formatProviderDisplay('dsh_custom_api')).toBe('DeepSeek Harness · custom_api');
    registerProviderDisplayNames({ dsh_qianwen: 'DeepSeek Harness · 千问AI平台' });
    expect(formatProviderDisplay('dsh_qianwen')).toBe('DeepSeek Harness · 千问AI平台');
    // Built-in providers show the same names as the Workspace tool list; HTTP ones say "API".
    expect(formatProviderDisplay('claude_sub')).toBe('Claude Code');
    expect(formatProviderDisplay('codex_sub')).toBe('OpenAI Codex');
    expect(formatProviderDisplay('gemini_sub')).toBe('Gemini CLI');
    expect(formatProviderDisplay('agy_sub')).toBe('Antigravity CLI');
    expect(formatProviderDisplay('openai_http')).toBe('OpenAI API');
    expect(formatProviderDisplay('gemini_http')).toBe('Gemini API');
    expect(formatProviderDisplay('my_custom_cli')).toBe('my_custom_cli');
    expect(formatProviderIdsInText('所有角色均已分配到可用的服务商：agy_sub, claude_sub, dsh_opencode, dsh_qianwen。'))
      .toBe('所有角色均已分配到可用的服务商：Antigravity CLI, Claude Code, DeepSeek Harness · OpenCode Go, DeepSeek Harness · 千问AI平台。');
    expect(formatProviderIdsInText('path/claude_sub_x and claude_subtle stay')).toBe('path/claude_sub_x and claude_subtle stay');

    expect(formatDshChannelLabel('dsh_account', 'zh')).toBe('DeepSeek 官方账号');
    expect(formatDshChannelLabel('dsh_account', 'en')).toBe('DeepSeek Account');
    expect(formatDshChannelLabel('dsh_deepseek', 'zh')).toBe('DeepSeek 官方 API');
    expect(formatDshChannelLabel('dsh_deepseek', 'en')).toBe('DeepSeek Official API');
    expect(formatDshChannelLabel('dsh_opencode', 'zh')).toBe('OpenCode Go');
    expect(formatDshChannelLabel('dsh_qianwen', 'zh')).toBe('千问AI平台');

    const grouped = groupProvidersForSelect(['claude_sub', 'dsh_opencode', 'dsh_qianwen', 'dsh_account', 'dsh_deepseek', 'codex_sub']);
    expect(grouped.toolOptions).toEqual([
      { value: 'claude_sub', label: 'Claude Code' },
      { value: DSH_GROUP_VALUE, label: 'DeepSeek Harness' },
      { value: 'codex_sub', label: 'OpenAI Codex' },
    ]);
    expect(grouped.dshChannels).toEqual(['dsh_account', 'dsh_deepseek', 'dsh_opencode', 'dsh_qianwen']);
    expect(grouped.selectedToolValue('dsh_qianwen')).toBe(DSH_GROUP_VALUE);
    expect(grouped.selectedToolValue('claude_sub')).toBe('claude_sub');
    expect(grouped.resolveToolSelection(DSH_GROUP_VALUE, 'claude_sub')).toBe('dsh_account');
    expect(grouped.resolveToolSelection(DSH_GROUP_VALUE, 'dsh_qianwen')).toBe('dsh_qianwen');
    expect(grouped.resolveToolSelection('codex_sub', 'dsh_qianwen')).toBe('codex_sub');

    for (const [en, zh] of Object.entries(EN_TO_ZH_PRESET_TEXT)) {
      expect(en.trim()).not.toBe('');
      expect(en).not.toMatch(CJK_PATTERN);
      expect(zh, en).toMatch(HAN_PATTERN);
      expect(en.replaceAll('OpenCode Go', '')).not.toMatch(OPENCODE_PATTERN);
      expect(zh.replaceAll('OpenCode Go', ''), en).not.toMatch(OPENCODE_PATTERN);
      expect(zh.includes('OpenCode Go'), en).toBe(en.includes('OpenCode Go'));
    }

    expect(translatePresetText(deepseekBulkPreset.name, 'en')).toBe('OpenCode Go Bulk Factory');
    expect(translatePresetText(deepseekBulkPreset.name, 'zh')).toBe('OpenCode Go 批量工厂');
    for (const [locale, messages] of Object.entries(MESSAGES)) {
      expect(messages.quickStart.steps.tryStarterDesc, locale).toContain('OpenCode Go');
      expect(messages.tutorialDiagrams.l3Workers, locale).toContain('OpenCode Go');
    }
    for (const locale of ['en', 'zh'] as const) {
      expect(translatePresetText(deepseekBulkPreset.description, locale)).toContain('OpenCode Go');
      for (const node of deepseekBulkPreset.nodes) {
        expect(translatePresetText(node.label, locale), node.id).toContain('OpenCode Go');
      }
    }

    for (const preset of PRESETS) {
      const usesGo = preset.nodes.some((node) => node.config?.provider === 'opencode_cli');
      const labels = [preset.name, preset.description ?? '', ...(preset.recommended_for ?? []),
        ...preset.nodes.map((node) => node.label)];
      for (const text of labels) {
        for (const label of [text, translatePresetText(text, 'zh')]) {
          if (usesGo) expect(label).not.toMatch(/\bDSH\b/);
          expect(usesGo ? label.replaceAll('OpenCode Go', '') : label).not.toMatch(OPENCODE_PATTERN);
        }
      }
    }

    for (const event of [...STAGE1_REPLAY_TRACE, ...STAGE1_REPLAY_TRACE_ZH]) {
      expect(event.message).not.toMatch(OPENCODE_PATTERN);
    }

    const bulkNode = flagship_4tier.nodes.find((node) => node.id === 'l3_bulk');
    expect(bulkNode?.config?.provider).toBe('opencode_cli');
    expect(bulkNode?.config?.model).toBe('deepseek-v4.1-flash@max');
  });

  test.each(['guided', 'glossary'] as const)('%s namespace has EN/ZH parity, clean English, Han Chinese, and respectful copy', (namespace) => {
    const en = collectStrings(MESSAGES.en[namespace], namespace);
    const zh = collectStrings(MESSAGES.zh[namespace], namespace);
    expect(en.length).toBeGreaterThan(0);
    expect(zh.map(({ path }) => path).sort()).toEqual(en.map(({ path }) => path).sort());

    for (const { path, text } of en) {
      expect(text.trim(), `Empty message at en.${path}`).not.toBe('');
      expect(text, `Unexpected CJK at en.${path}`).not.toMatch(CJK_PATTERN);
      expect(text, `Unexpected provider name at en.${path}`).not.toMatch(OPENCODE_PATTERN);
      expect(text, `Condescending wording at en.${path}`).not.toMatch(CONDESCENDING_PATTERN);
    }
    for (const { path, text } of zh) {
      expect(text, `Missing Chinese text at zh.${path}`).toMatch(HAN_PATTERN);
      expect(text, `Unexpected provider name at zh.${path}`).not.toMatch(OPENCODE_PATTERN);
      expect(text, `Condescending wording at zh.${path}`).not.toMatch(CONDESCENDING_PATTERN);
    }
  });

  test('guided messages expose the Lab and workbench entries and the three numbered stages in both locales', () => {
    expect([MESSAGES.en.header.lab, MESSAGES.en.header.backToWorkbench]).toEqual(['Workflow Lab', 'Back to workbench']);
    expect([MESSAGES.zh.header.lab, MESSAGES.zh.header.backToWorkbench]).toEqual(['工作流实验室', '返回工作台']);
    expect(MESSAGES.en.guided.steps.map(({ title }) => title)).toEqual(['Blueprint', 'Build', 'Sign-Off']);
    expect(MESSAGES.zh.guided.steps.map(({ title }) => title)).toEqual(['蓝图', '施工', '验收']);
  });

  test('M3 copy covers each planned Guided area and every server recommendation reason', () => {
    const { session, settings, folder } = MESSAGES.en.guided.m3.readiness;
    expect([session, settings, folder]).toEqual(['Loading session...', 'Reading project settings...', 'Checking project folder...']);
    const groups = [
      'stepper', 'cliSummary', 'installConfirm', 'signin', 'l0Model', 'brainstorm', 'launch', 'launchPolicy',
      'lineup', 'recommendation', 'workflowSwitch', 'humanGate', 'failed', 'diagnosis', 'signOff', 'revision',
      'rollback', 'drift', 'session', 'errors', 'readiness',
    ];
    // workflow_recommend no longer emits previous_lineup_preserved or preset_unavailable.
    const reasons = [
      'size_from_model', 'size_estimated', 'size_defaulted_to_medium',
      'small_eco', 'medium_relay', 'large_panel', 'large_relay', 'custom_lineup_kept', 'project_roles_kept',
      'eco_model_unavailable', 'provider_substituted', 'no_ready_provider', 'lineup_unavailable',
      'synthesizer_not_configured', 'synthesizer_provider_unavailable',
      'synthesizer_credentials_missing', 'panelist_unavailable', 'panel_needs_two_models', 'panelist_not_ready', 'effort_adjusted',
    ];
    for (const locale of ['en', 'zh'] as const) {
      expect(Object.keys(MESSAGES[locale].guided.m3).sort()).toEqual(groups.sort());
      expect(Object.keys(MESSAGES[locale].guided.m3.recommendation.reasons).sort()).toEqual(reasons.sort());
    }
  });

  test('no message in either locale uses condescending wording', () => {
    for (const { path, text } of collectStrings(MESSAGES, 'MESSAGES')) {
      expect(text, `Condescending wording at ${path}`).not.toMatch(CONDESCENDING_PATTERN);
    }
  });

  test('localizes the legacy bulk preset title and preserves custom recipe text', () => {
    const legacyTitle = ['DeepSeek', 'API Bulk Factory'].join(' ');
    const customTitle = ['Direct DeepSeek', 'API Migration'].join(' ');
    expect(translatePresetText(legacyTitle, 'en')).toBe('DSH Bulk Factory');
    expect(translatePresetText(legacyTitle, 'zh')).toBe('DSH 批量工厂');
    expect(translatePresetText(customTitle, 'en')).toBe(customTitle);
    expect(translatePresetText(customTitle, 'zh')).toBe(customTitle);
  });

  test('translateRole and translateHandle ignore Object.prototype keys', () => {
    for (const key of ['toString', 'constructor', 'valueOf']) {
      for (const locale of ['en', 'zh'] as const) {
        expect(translateRole(key, locale)).toBe(key);
        expect(translateHandle(key, locale)).toBe(key);
      }
    }
  });
});
