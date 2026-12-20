// Node 22+, Python and Chromium. Build Studio, then run with a fresh OUTPUT directory.
// Phase 13 manual acceptance evidence, not part of the automated gate:
// node tests/browser/p13_walkthrough.mjs DIST OUTPUT [en-light-1280x860]
import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import { Page, poller, walkthrough, focusState, viewport } from './walkthrough_driver.mjs';

const until = poller(13);
const surfaces = [
  'html', '.assistant-root', '.assistant-root__surface', '[data-assistant-panel]',
  '.offline-guide', 'dialog[data-settings-centre]', 'dialog[data-command-palette]',
  '.context-drawer', '.markdown-view', '.markdown-view__code',
];
const copy = {
  en: {
    tier: 'Can query the project on demand', send: 'Send', stop: 'Stop generating',
    stopped: 'Generation stopped', newConversation: 'New conversation',
    copyCode: 'Copy code', copied: 'Copied', settingsQuestion: 'Where do I change the theme?',
    question: 'Why did this run stop, and what can I do now?', paletteQuery: 'Open/Close',
    offline: 'Offline guide', search: 'Search Studio terms', readiness: 'Readiness checklist',
    setUp: 'Set up the assistant', ready: 'Ready', apiKey: 'API key needed',
    glossary: 'gate', glossaryDefinition: 'checkpoint',
  },
  zh: {
    tier: '可按需查项目', send: '发送', stop: '停止生成',
    stopped: '已停止生成', newConversation: '新对话',
    copyCode: '复制代码', copied: '已复制', settingsQuestion: '在哪里修改主题？',
    question: '这次运行为什么停了，我现在能做什么？', paletteQuery: '打开/收起',
    offline: '离线向导', search: '搜索 Studio 术语', readiness: '就绪清单',
    setUp: '去设置助手', ready: '已就绪', apiKey: '需要设置 API Key',
    glossary: '门禁', glossaryDefinition: '检查点',
  },
};

class StudioPage extends Page {
  async focus(selector, attempts = 300) {
    await this.wait(selector);
    if (this.result.touch) return this.tap(selector);
    const initial = await this.read(focusState, selector, true);
    if (initial?.visible) {
      this.result.focus.push({ selector, label: initial.label });
      return;
    }
    // The assistant portal is appended after the whole app; from the document edge its controls
    // are one reverse Tab away, while app controls are reached going forward.
    const internal = await this.read(value => Boolean(document.querySelector(value)
      ?.closest('.assistant-root, dialog[data-settings-centre], dialog[data-command-palette]')), selector);
    if (internal) {
      const atEdge = await this.read(() => {
        const active = document.activeElement;
        return !active || active === document.body || active === document.documentElement;
      });
      if (!atEdge) {
        await this.read(() => document.activeElement?.blur?.());
        await delay(50);
      }
    }
    const directions = internal ? [true, false] : [false, true];
    for (const shift of directions) {
      for (let attempt = 0; attempt < attempts; attempt += 1) {
        const state = await this.read(focusState, selector, true);
        if (state?.visible) {
          this.result.focus.push({ selector, label: state.label });
          return;
        }
        await this.key('Tab', { shift });
      }
    }
    throw new Error(`Cannot reach ${selector} with Tab`);
  }

  reach(selector) {
    return this.focus(selector);
  }
}

async function probeShortcut(page, result, label) {
  await page.wait('[data-assistant-launcher]');
  const expanded = await page.read(
    () => document.querySelector('[data-assistant-launcher]')?.getAttribute('aria-expanded'));
  assert.equal(expanded, 'false', `${label}: the assistant was already open`);
  await page.read(() => {
    window.p13Shortcut.seen = 0;
    window.p13Shortcut.prevented = false;
  });
  const assistantOpened = () => page.read(
    () => document.querySelector('[data-assistant-launcher]')?.getAttribute('aria-expanded') === 'true');
  await page.key('Slash', { ctrl: true });
  await delay(150);
  const opened = await until(assistantOpened, `${label} after Ctrl+/`, 5000).then(() => true, () => false);
  const state = await page.read(() => ({
    seen: window.p13Shortcut?.seen ?? 0,
    prevented: window.p13Shortcut?.prevented ?? false,
  }));
  const record = {
    label, keys: 'Ctrl+/', pageSawEvent: state.seen > 0, capturedByBrowser: state.seen === 0,
    appPreventedDefault: state.prevented, opened, fallbackKeys: 'Alt+/', fallback: null,
  };
  // Keep the capture result even when the assertion below fails.
  result.shortcuts.push(record);
  result.shortcut = record;
  if (!opened) {
    // A page that saw the chord and ignored it is a Studio failure, not a browser capture.
    assert.equal(record.pageSawEvent, false,
      `${label}: Studio received Ctrl+/ but did not open the assistant`);
    // The RFC falls back to Alt+/ when the browser keeps Ctrl+/. Never click the launcher here.
    await page.key('Slash', { alt: true });
    await delay(150);
    record.fallback = {
      keys: 'Alt+/',
      opened: await until(assistantOpened, `${label} after Alt+/`, 5000).then(() => true, () => false),
    };
    assert(record.fallback.opened,
      `${label}: neither Ctrl+/ nor the Alt+/ fallback opened the assistant`);
  }
  return opened || Boolean(record.fallback?.opened);
}

async function collectLayout(page, result, label) {
  const layout = await page.read(() => window.p13Layout);
  assert(layout?.samples > 0, `${label}: the layout sampler did not run`);
  for (const [selector, width] of Object.entries(layout.widths)) {
    result.widths[selector] = Math.max(result.widths[selector] ?? 0, width);
  }
  result.layoutSamples += layout.samples;
}
async function walk(page, fixture, server, out) {
  const { origin, runs, failedTaskId, verifyCommand, exitCode, stopPrompt } = fixture;
  const strings = copy[page.result.locale];
  const runArgs = encodeURIComponent(runs.a);
  const overview = '.context-drawer [data-panel="overview"]:not([hidden])';
  const overviewToggle = `${overview} .context-drawer__details-toggle`;
  const taskButton = `${overview} button[data-task="${failedTaskId}"]`;
  const decisionLater = '.context-drawer [data-panel="decision"]:not([hidden]) button[data-action="later"]';
  const failureFacts = '.context-drawer [data-panel="decision"]:not([hidden]) [data-field="failure-facts"]';

  await page.send('Page.navigate', { url: `${origin}/#/run/${runArgs}/build` });
  await page.wait(`.bottom-dock[data-run="${runs.a}"]`);
  // The task rows live in the technical details, collapsed by default on a fresh profile.
  const owner = await until(() => page.read((toggle, later) => {
    if (document.querySelector(toggle)?.getClientRects().length) return 'overview';
    if (document.querySelector(later)?.getClientRects().length) return 'later';
    return false;
  }, overviewToggle, decisionLater), 'the run overview or the failed-run decision');
  if (owner === 'later') {
    // The receipt facts load asynchronously and shift the actions; settle them before the touch tap.
    await page.wait(failureFacts);
    await page.activate(decisionLater);
  }
  await page.wait(overviewToggle);
  const detailsOpen = await page.read(value =>
    document.querySelector(value)?.getAttribute('aria-expanded') === 'true', overviewToggle);
  if (!detailsOpen) {
    await page.activate(overviewToggle);
    await until(() => page.read(value =>
      document.querySelector(value)?.getAttribute('aria-expanded') === 'true', overviewToggle),
    'the run overview technical details to expand');
  }
  await page.wait(taskButton);
  await page.activate(taskButton);
  await page.wait('.node-detail-drawer__task-id');
  assert.equal((await page.text('.node-detail-drawer__task-id')).trim(), failedTaskId);
  await page.wait(`.guided-relay__node--selected[data-id="live-task-${failedTaskId}"]`);
  // The app mirrors the relay selection into the assistant view through a MutationObserver.
  await delay(300);

  await probeShortcut(page, page.result, 'the run build view');
  if (page.result.touch) {
    // The launcher is a separate touch path: close the keyboard-opened panel, then reopen it by tap.
    await page.activate('[data-assistant-launcher]');
    await until(() => page.read(() => !document.querySelector('[data-assistant-panel], .offline-guide')),
      'the shortcut-opened assistant to close');
    await page.activate('[data-assistant-launcher]');
  }
  await page.wait('[data-assistant-panel]');
  await until(() => page.read(() => Boolean(document.querySelector('[data-assistant-tier]'))), 'the assistant channel');
  assert.equal((await page.text('[data-assistant-tier]')).trim(), strings.tier);
  assert.match(await page.text('[data-assistant-channel]'), /api/);
  assert.match(await page.text('[data-assistant-model]'), new RegExp(fixture.assistantModel));
  assert.match(await page.text('[data-assistant-destination]'), /127\.0\.0\.1/);
  await until(() => page.read(() => Boolean(document.activeElement?.matches('.assistant-panel__input'))),
    'the composer focus');

  await page.send('Input.insertText', { text: strings.question });
  await until(() => page.read((question) => document.querySelector('.assistant-panel__input')?.value === question,
    strings.question), 'the typed question');
  await page.activate('.assistant-panel__actions button');

  await page.wait('[data-assistant-panel] .assistant-panel__message[data-role="assistant"] .markdown-view');
  await page.wait('.markdown-view__copy');
  await until(() => page.read(() => !document.querySelector('[data-active-answer="true"]')), 'the answer to finish');
  const answer = await page.read((panel) => {
    const message = document.querySelector(`${panel} .assistant-panel__message[data-role="assistant"] .markdown-view`);
    return {
      text: message.innerText,
      heading: message.querySelector('h3')?.innerText.trim(),
      command: message.querySelector('.markdown-view__code pre[data-command="true"] code')?.textContent.trim(),
      copyLabel: message.querySelector('.markdown-view__copy')?.getAttribute('aria-label'),
      copyButtons: message.querySelectorAll('.markdown-view__copy').length,
    };
  }, '[data-assistant-panel]');
  assert.equal(answer.heading, 'Failure evidence');
  for (const value of [runs.a, failedTaskId, `Exit code ${exitCode}`, verifyCommand]) {
    assert(answer.text.includes(value), `The answer cites ${value}`);
  }
  assert.equal(answer.command, verifyCommand);
  assert.equal(answer.copyButtons, 1);
  assert.equal(answer.copyLabel, strings.copyCode);
  const answerCopy = '[data-assistant-panel] .assistant-panel__message[data-role="assistant"] .markdown-view__copy';
  await page.activate(answerCopy);
  const copyConfirmed = () => page.read(
    (button) => document.querySelector(button)?.getAttribute('data-copied') === 'true', answerCopy);
  await until(copyConfirmed, 'the code copy confirmation', 3000);
  const copied = await page.read((button) => ({
    text: document.querySelector(button)?.innerText.trim(),
    label: document.querySelector(button)?.getAttribute('aria-label'),
  }), answerCopy);
  assert.deepEqual(copied, { text: strings.copied, label: strings.copied });
  page.result.answer = {
    runId: runs.a, taskId: failedTaskId, exitCode, command: answer.command,
    heading: answer.heading, copyLabel: answer.copyLabel, copyConfirmed: true,
  };
  await page.capture('01-receipt-answer', out);

  await page.focus('.assistant-panel__input');
  await page.send('Input.insertText', { text: stopPrompt });
  await page.activate('.assistant-panel__actions button');
  await until(() => page.read(() => Boolean(document.querySelector(
    '[data-active-answer="true"] .markdown-view'))), 'the streaming stop-test answer');
  assert.equal((await page.text('.assistant-panel__actions button')).trim(), strings.stop);
  await page.activate('.assistant-panel__actions button');
  await page.wait('[data-assistant-panel] .assistant-panel__stopped');
  assert.equal((await page.text('.assistant-panel__stopped')).trim(), strings.stopped);
  await until(() => page.read(() => !document.querySelector('[data-active-answer="true"]')), 'the stopped answer');
  assert.equal((await page.text('.assistant-panel__actions button')).trim(), strings.send);
  page.result.stop = { label: strings.stopped, streamingStopped: true };
  await page.capture('02-stopped', out);

  assert.equal((await page.text('.assistant-panel__new')).trim(), strings.newConversation);
  await page.activate('.assistant-panel__new');
  await until(() => page.read(() => document.querySelectorAll('[data-assistant-panel] [data-role]').length === 0),
    'the new conversation to clear the transcript');
  assert.equal(await page.read(() => document.querySelector('.assistant-panel__input').value), '');
  page.result.newConversation = { cleared: true };
  await page.capture('03-new-conversation', out);

  if (page.result.touch) await page.activate('[data-assistant-launcher]');
  else await page.key('Escape');
  await until(() => page.read(() => !document.querySelector('[data-assistant-panel]')), 'the assistant to close');

  await page.send('Page.navigate', { url: `${origin}/#/settings/preferences` });
  await page.wait('dialog[data-settings-centre][open]');
  // showModal may focus its first control (the close button); make the settings nav the opener.
  await page.read(() => document.querySelector('[data-settings-nav="preferences"]')?.focus());
  await until(() => page.read(() => document.activeElement?.getAttribute?.('data-settings-nav') === 'preferences'),
    'the settings navigation to take focus');
  const settingsShortcutOpened = await probeShortcut(page, page.result, 'the settings dialog');
  await page.wait('[data-assistant-panel]');
  await until(() => page.read(() => Boolean(document.activeElement?.matches('.assistant-panel__input'))),
    'the settings composer focus');
  await page.send('Input.insertText', { text: strings.settingsQuestion });
  await until(() => page.read((question) => document.querySelector('.assistant-panel__input').value === question,
    strings.settingsQuestion), 'the typed settings question');
  await page.capture('04-settings-assistant', out);

  await page.key('Escape');
  await until(() => page.read(() => !document.querySelector('[data-assistant-panel]')
    && Boolean(document.querySelector('dialog[data-settings-centre][open]'))),
  'the first Escape to close only the assistant');
  await until(() => page.read(() => document.activeElement?.getAttribute?.('data-settings-nav') === 'preferences'),
    'focus to return to the settings navigation');
  await page.capture('05-settings-first-escape', out);
  await page.key('Escape');
  await until(() => page.read(() => !document.querySelector('dialog[data-settings-centre][open]')),
    'the second Escape to close settings');
  page.result.dialog = {
    shortcutOpened: settingsShortcutOpened,
    firstEscapeClosedAssistantOnly: true,
    focusRestoredTo: 'preferences',
    secondEscapeClosedDialog: true,
  };

  if (page.result.touch) await page.activate('[data-palette-trigger="true"]');
  else await page.key('KeyK', { ctrl: true });
  await page.wait('dialog[data-command-palette][open]');
  await until(() => page.read(() => Boolean(document.activeElement?.matches('.command-palette__input'))),
    'the palette search focus');
  await page.send('Input.insertText', { text: strings.paletteQuery });
  await page.wait('[data-palette-option="switch.assistant"]');
  if (page.result.touch) await page.activate('[data-palette-option="switch.assistant"]');
  else await page.key('Enter');
  await page.wait('[data-assistant-panel]');
  await until(() => page.read(() => !document.querySelector('dialog[data-command-palette]')),
    'the palette to close after its command');
  page.result.palette = { command: 'switch.assistant', filteredBy: strings.paletteQuery, opened: true };
  await page.capture('06-palette-assistant', out);
  if (page.result.touch) await page.activate('[data-assistant-launcher]');
  else await page.key('Escape');
  await until(() => page.read(() => !document.querySelector('[data-assistant-panel]')), 'the palette assistant to close');
  await collectLayout(page, page.result, 'online walkthrough');

  server.stdin.write('offline\n');
  await until(async () => {
    try {
      const response = await fetch(`${origin}/api/assistant/config`, { signal: AbortSignal.timeout(3000) });
      if (!response.ok) return null;
      const config = await response.json();
      return config.mode === 'default' && Object.keys(config.probes ?? {}).length === 0 ? config : null;
    } catch {
      return null;
    }
  }, 'the fixture to switch the assistant offline');

  await page.send('Page.navigate', { url: `${origin}/?offline=1#/blueprint` });
  // The inbox only appears once App's health check has switched the client to local mode.
  await page.wait('.decision-inbox');
  await page.wait('[data-assistant-launcher]');
  await delay(300);
  await probeShortcut(page, page.result, 'the offline guide');
  await page.wait('.offline-guide');
  await page.wait('.offline-guide input[type="search"]');
  await page.focus('.offline-guide input[type="search"]');
  await page.send('Input.insertText', { text: strings.glossary });
  await page.wait('.offline-guide__results li');
  await page.wait('.offline-guide__definition');
  await page.wait(`.offline-guide__check[data-provider="${fixture.readyProvider}"]`);

  const offline = await page.read((ready, missing) => ({
    search: document.querySelector('.offline-guide input[type="search"]')?.getAttribute('aria-label'),
    results: document.querySelectorAll('.offline-guide__results li').length,
    definition: document.querySelector('.offline-guide__definition')?.innerText.trim() ?? '',
    readinessLabel: document.querySelector('.offline-guide__readiness h3')?.innerText.trim(),
    readyText: document.querySelector(ready)?.innerText.trim() ?? '',
    readyState: document.querySelector(ready)?.getAttribute('data-ready'),
    missingText: document.querySelector(missing)?.innerText.trim() ?? '',
    missingState: document.querySelector(missing)?.getAttribute('data-ready'),
    hasComposer: Boolean(document.querySelector('[data-assistant-panel] textarea')),
    settingsHref: document.querySelector('.offline-guide__settings')?.getAttribute('href'),
    settingsText: document.querySelector('.offline-guide__settings')?.innerText.trim(),
    title: document.querySelector('.offline-guide__title')?.innerText.trim(),
  }), `[data-provider="${fixture.readyProvider}"]`, `[data-provider="${fixture.missingProvider}"]`);
  assert.equal(offline.title, strings.offline);
  assert.equal(offline.search, strings.search);
  assert(offline.results > 0, 'Glossary search returned terms');
  assert(offline.definition.includes(strings.glossaryDefinition), 'The glossary definition is localized');
  assert.equal(offline.readinessLabel, strings.readiness);
  assert.equal(offline.readyState, 'true');
  assert(offline.readyText.includes(strings.ready), 'The ready provider is marked ready');
  assert.equal(offline.missingState, 'false');
  assert(offline.missingText.includes(strings.apiKey), 'The unconfigured provider needs an API key');
  assert.equal(offline.hasComposer, false);
  assert.equal(offline.settingsHref, '#/settings/assistant');
  assert.equal(offline.settingsText, strings.setUp);
  page.result.offline = { ...offline, query: strings.glossary };
  await page.capture('07-offline-search', out, '.offline-guide__definition');
  await page.capture('08-offline-readiness', out, '.offline-guide__checklist');
  if (page.result.touch) await page.activate('[data-assistant-launcher]');
  else await page.key('Escape');
  await until(() => page.read(() => !document.querySelector('.offline-guide')), 'the offline guide to close');
  await collectLayout(page, page.result, 'offline walkthrough');
}

await walkthrough({
  phase: 13, PageClass: StudioPage, walk,
  monitor: { boxes: surfaces },
  initial: () => ({
    answer: null, stop: null, newConversation: null, dialog: null, palette: null,
    shortcut: null, shortcuts: [], offline: null, focus: [], taps: [], widths: {}, layoutSamples: 0,
  }),
  async verify(page, result, scenario) {
    result.viewport = await viewport(page, scenario);
    result.layout = { samples: result.layoutSamples, widths: result.widths };
    for (const selector of ['html', '[data-assistant-panel]', '.offline-guide', 'dialog[data-settings-centre]',
      'dialog[data-command-palette]', '.context-drawer', '.markdown-view']) {
      assert(Object.hasOwn(result.widths, selector), `The layout sampler never saw ${selector}`);
    }
    const overflowing = Object.entries(result.widths).filter(([, value]) => value !== 0);
    assert.deepEqual(overflowing, [], `Zero horizontal overflow: ${JSON.stringify(overflowing)}`);
  },
});
