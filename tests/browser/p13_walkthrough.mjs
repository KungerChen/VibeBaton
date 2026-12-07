// Node 22+, Python and Chromium. Build Studio, then run with a fresh OUTPUT directory.
// Phase 13 manual acceptance evidence, not part of the automated gate:
// node tests/browser/p13_walkthrough.mjs DIST OUTPUT [en-light-1280x860]
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const [distArg, outputArg, only] = process.argv.slice(2);
assert(distArg && outputArg, 'Usage: node tests/browser/p13_walkthrough.mjs DIST OUTPUT [en-light-1280x860]');
const repo = fileURLToPath(new URL('../../', import.meta.url));
const dist = resolve(distArg);
const output = resolve(outputArg);
assert(existsSync(join(dist, 'index.html')), `Studio build missing at ${dist}`);
const cases = ['en', 'zh'].flatMap(locale => ['light', 'dark'].flatMap(theme => [1280, 375].map(width => {
  const touch = width === 375;
  const height = touch ? 812 : 860;
  return { locale, theme, width, height, touch, name: `${locale}-${theme}-${width}x${height}` };
})));
assert(!only || cases.some(({ name }) => name === only), `Unknown fixture case ${only}`);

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

async function until(check, label, timeout = 20000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await delay(100);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

const json = path => JSON.parse(readFileSync(path, 'utf8'));
const expression = (fn, ...args) => `(${fn.toString()})(${args.map(value => JSON.stringify(value)).join(',')})`;

function monitorPage(locale, theme, scopes) {
  localStorage.setItem('vibebaton.locale', locale);
  localStorage.setItem('vibebaton.theme', theme);
  const layout = window.p13Layout = { widths: {}, samples: 0 };
  const shortcut = window.p13Shortcut = { seen: 0, prevented: false };
  window.addEventListener('keydown', (event) => {
    if (event.key === '/' && (event.ctrlKey || event.metaKey) && !event.altKey) {
      shortcut.seen += 1;
      // The app handles Ctrl+/ in the same capture phase, so read the final state afterwards.
      setTimeout(() => { shortcut.prevented = event.defaultPrevented; }, 0);
    }
  }, true);
  function sample() {
    layout.samples += 1;
    for (const selector of scopes) {
      for (const node of document.querySelectorAll(selector)) {
        if (node.clientWidth && node.getClientRects().length) {
          layout.widths[selector] = Math.max(layout.widths[selector] ?? 0, node.scrollWidth - node.clientWidth);
        }
      }
    }
    requestAnimationFrame(sample);
  }
  requestAnimationFrame(sample);
}

function focusState(selector) {
  const node = document.querySelector(selector);
  if (document.activeElement !== node) return null;
  const style = getComputedStyle(node);
  const outline = style.outlineStyle !== 'none'
    && (style.outlineStyle === 'auto' || parseFloat(style.outlineWidth) > 0)
    && !['transparent', 'rgba(0, 0, 0, 0)'].includes(style.outlineColor);
  const shadow = /0px 0px 0px [1-9]\d*(?:\.\d+)?px/.test(style.boxShadow);
  const box = node.getBoundingClientRect();
  const x = (Math.max(0, box.left) + Math.min(innerWidth, box.right)) / 2;
  const y = (Math.max(0, box.top) + Math.min(innerHeight, box.bottom)) / 2;
  return {
    visible: node.matches(':focus-visible') && (outline || shadow) && node.contains(document.elementFromPoint(x, y)),
    label: (node.getAttribute('aria-label') || node.innerText || '').trim(),
  };
}

class Page {
  constructor(socket, result) {
    this.socket = socket;
    this.result = result;
    this.pending = new Map();
    this.nextId = 0;
    socket.addEventListener('message', ({ data }) => {
      const message = JSON.parse(data);
      this.pending.get(message.id)?.(message);
      if (message.method === 'Runtime.exceptionThrown') {
        const { exceptionDetails } = message.params;
        result.errors.push(exceptionDetails.exception?.description ?? exceptionDetails.text);
      }
    });
  }

  send(method, params = {}) {
    const id = ++this.nextId;
    return new Promise((done, fail) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        fail(new Error(`DevTools timed out: ${method}`));
      }, 15000);
      this.pending.set(id, response => {
        clearTimeout(timer);
        this.pending.delete(id);
        if (response.error) fail(new Error(response.error.message));
        else done(response.result);
      });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }

  async read(fn, ...args) {
    const { result, exceptionDetails } = await this.send('Runtime.evaluate', {
      expression: expression(fn, ...args), returnByValue: true, awaitPromise: true,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
    return result.value;
  }

  text(selector) {
    return this.read((value) => document.querySelector(value)?.innerText.trim(), selector);
  }

  wait(selector) {
    return until(() => this.read(value => {
      const node = document.querySelector(value);
      return Boolean(node?.getClientRects().length && !node.disabled);
    }, selector), selector);
  }

  async key(code, { ctrl = false, alt = false, shift = false, meta = false, text } = {}) {
    const virtual = { Tab: 9, Enter: 13, Escape: 27, Slash: 191, KeyK: 75, ArrowDown: 40 }[code];
    assert(virtual, `Unsupported key ${code}`);
    const key = code === 'Slash' ? '/' : code === 'KeyK' ? 'k' : code;
    const modifiers = (alt ? 1 : 0) | (ctrl ? 2 : 0) | (meta ? 4 : 0) | (shift ? 8 : 0);
    const fields = { key, code, modifiers, windowsVirtualKeyCode: virtual, nativeVirtualKeyCode: virtual };
    const character = text ?? (code === 'Enter' ? '\r' : undefined);
    await this.send('Input.dispatchKeyEvent', character === undefined
      ? { ...fields, type: 'rawKeyDown' }
      : { ...fields, type: 'keyDown', text: character });
    await this.send('Input.dispatchKeyEvent', { ...fields, type: 'keyUp' });
  }

  async focus(selector, attempts = 300) {
    await this.wait(selector);
    if (this.result.touch) {
      const point = await this.read(value => {
        const node = document.querySelector(value);
        node.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
        const box = node.getBoundingClientRect();
        const x = (Math.max(0, box.left) + Math.min(innerWidth, box.right)) / 2;
        const y = (Math.max(0, box.top) + Math.min(innerHeight, box.bottom)) / 2;
        if (!node.contains(document.elementFromPoint(x, y))) throw new Error(`Touch target is occluded: ${value}`);
        return { x, y };
      }, selector);
      await this.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
      await this.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      this.result.taps.push(selector);
      return;
    }
    const initial = await this.read(focusState, selector);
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
        const state = await this.read(focusState, selector);
        if (state?.visible) {
          this.result.focus.push({ selector, label: state.label });
          return;
        }
        await this.key('Tab', { shift });
      }
    }
    throw new Error(`Cannot reach ${selector} with Tab`);
  }

  async activate(selector) {
    if (this.result.touch) {
      await this.focus(selector);
      return;
    }
    await this.focus(selector);
    await this.key('Enter');
  }

  async capture(name, out, scrollTarget) {
    if (scrollTarget) {
      await this.read(selector => document.querySelector(selector)?.scrollIntoView({
        block: 'center', inline: 'nearest', behavior: 'instant',
      }), scrollTarget);
    }
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    const png = Buffer.from(data, 'base64');
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [this.result.width, this.result.height]);
    const file = `${name}.png`;
    writeFileSync(join(out, file), png);
    this.result.screenshots.push(file);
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

async function viewport(page, scenario) {
  const { touches, ...actual } = await page.read(() => ({
    width: innerWidth, height: innerHeight, locale: document.documentElement.lang,
    theme: document.documentElement.dataset.theme, touches: navigator.maxTouchPoints,
  }));
  assert.deepEqual(actual, {
    width: scenario.width, height: scenario.height, locale: scenario.locale, theme: scenario.theme,
  });
  if (scenario.touch) assert.equal(touches, 5, 'Chromium emulated touch input');
  return { ...actual, touches };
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

function start(exe, args, out, { env = process.env, stdin = 'ignore' } = {}) {
  const child = spawn(exe, args, { cwd: repo, env, stdio: [stdin, 'pipe', 'pipe'], windowsHide: true });
  child.stdout.pipe(createWriteStream(`${out}.stdout`));
  child.stderr.pipe(createWriteStream(`${out}.stderr`));
  child.on('error', error => { child.failure = error; });
  child.stdin?.on('error', error => { child.failure = error; });
  return child;
}

function processReady(child, check, label) {
  return until(() => {
    if (child.failure || child.exitCode !== null || child.signalCode !== null) {
      throw child.failure ?? new Error(`${label} process exited (${child.exitCode ?? child.signalCode})`);
    }
    return check();
  }, label);
}

async function devtoolsJson(port, path) {
  const response = await fetch(`http://127.0.0.1:${port}${path}`, { signal: AbortSignal.timeout(5000) });
  assert(response.ok, `DevTools ${path}: ${response.status}`);
  return response.json();
}

async function run(scenario) {
  const caseDir = join(output, scenario.name);
  const out = join(caseDir, 'out');
  mkdirSync(caseDir);
  mkdirSync(out);
  const result = {
    ...scenario, answer: null, stop: null, newConversation: null, dialog: null, palette: null,
    shortcut: null, shortcuts: [], offline: null, screenshots: [], focus: [], taps: [], errors: [],
    widths: {}, layoutSamples: 0, passed: false,
  };
  const pathSeparator = process.platform === 'win32' ? ';' : ':';
  const server = start(process.env.P13_PYTHON ?? 'python',
    ['-B', '-m', 'tests.browser.p13_fixture', dist, caseDir], join(out, 'studio'), {
      env: {
        ...process.env,
        PYTHONPATH: [join(repo, 'src'), repo].join(pathSeparator),
        VIBEBATON_DISABLE_MODEL_SYNC: '1',
      },
      stdin: 'pipe',
    });
  let chrome;
  let socket;
  let page;
  try {
    const manifest = join(caseDir, 'server.json');
    const fixture = await processReady(server, () => existsSync(manifest) && json(manifest), 'the loopback Studio fixture');
    assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    const profile = join(caseDir, 'chromium');
    const flags = ['--headless=new', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
      '--disable-sync', '--no-first-run', '--no-default-browser-check', '--remote-debugging-port=0', `--user-data-dir=${profile}`];
    if (process.env.P13_CHROME_NO_SANDBOX === '1') flags.push('--no-sandbox', '--in-process-gpu');
    const executable = process.env.P13_CHROME ?? (process.platform === 'win32'
      ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'chromium');
    chrome = start(executable, [...flags, 'about:blank'], join(out, 'chromium'));
    const portFile = join(profile, 'DevToolsActivePort');
    const port = await processReady(chrome, () => existsSync(portFile) && readFileSync(portFile, 'utf8').split('\n')[0].trim(),
      'the isolated Chromium DevTools port');
    assert.match(port, /^\d+$/);
    result.browser = (await devtoolsJson(port, '/json/version')).Browser;
    const tabs = await devtoolsJson(port, '/json/list');
    socket = new WebSocket(tabs.find(tab => tab.type === 'page').webSocketDebuggerUrl);
    await until(() => socket.readyState === WebSocket.OPEN, 'the browser connection');
    page = new Page(socket, result);
    await page.send('Page.enable');
    await page.send('Runtime.enable');
    await page.send('Page.bringToFront');
    await page.send('Browser.grantPermissions', {
      origin: fixture.origin, permissions: ['clipboardReadWrite', 'clipboardSanitizedWrite'],
    }).catch(() => {});
    const { locale, theme, width, height, touch } = scenario;
    await page.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: touch });
    await page.send('Emulation.setTouchEmulationEnabled', { enabled: touch, maxTouchPoints: touch ? 5 : 1 });
    await page.send('Emulation.setEmulatedMedia', { features: [
      { name: 'prefers-color-scheme', value: theme }, { name: 'prefers-reduced-motion', value: 'reduce' },
    ] });
    await page.send('Page.addScriptToEvaluateOnNewDocument', { source: expression(monitorPage, locale, theme, surfaces) });
    await walk(page, fixture, server, out);
    result.viewport = await viewport(page, scenario);
    result.layout = { samples: result.layoutSamples, widths: result.widths };
    for (const selector of ['html', '[data-assistant-panel]', '.offline-guide', 'dialog[data-settings-centre]',
      'dialog[data-command-palette]', '.context-drawer', '.markdown-view']) {
      assert(Object.hasOwn(result.widths, selector), `The layout sampler never saw ${selector}`);
    }
    const overflowing = Object.entries(result.widths).filter(([, value]) => value !== 0);
    assert.deepEqual(overflowing, [], `Zero horizontal overflow: ${JSON.stringify(overflowing)}`);
    assert.deepEqual(result.errors, []);
    result.passed = true;
  } catch (error) {
    result.failure = error.stack;
    if (page && socket.readyState === WebSocket.OPEN) {
      result.debug = await page.read(() => ({
        url: location.href, focus: document.activeElement?.outerHTML.slice(0, 400),
        text: document.body?.innerText.slice(-3000), layout: window.p13Layout,
      })).catch(() => null);
    }
    process.exitCode = 1;
  } finally {
    socket?.close();
    chrome?.kill();
    server.kill();
    writeFileSync(join(out, 'result.json'), JSON.stringify(result, null, 2));
    console.log(`${scenario.name} ${result.passed ? 'PASS' : 'FAIL'}, ${result.screenshots.length} screenshots in ${out}`);
    if (result.failure) console.error(result.failure);
  }
  return result;
}

mkdirSync(output, { recursive: true });
const matrix = [];
for (const scenario of cases.filter(test => !only || test.name === only)) matrix.push(await run(scenario));
writeFileSync(join(output, 'matrix.json'), JSON.stringify(matrix, null, 2));
