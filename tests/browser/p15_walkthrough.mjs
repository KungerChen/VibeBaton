// Build the Studio frontend from the repository root.
//   npm --prefix web run build -- --configLoader runner
// Run the walkthrough with Node 22+, Python and Chromium.
//   node tests/browser/p15_walkthrough.mjs DIST OUTPUT [en-light-1280x860]
// Use an empty OUTPUT directory for matrix.json, per-case screenshots, logs and downloads.
// P15_TIER selects tools (default), prefetch or cli. P15_CHROME and P15_PYTHON select executables.
// P15_CHROME_NO_SANDBOX=1 supports an already sandboxed runner that cannot start Chromium subprocesses.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, delimiter, dirname, join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { assertViewport } from './p15_viewport.mjs';

const [distArg, outputArg, only] = process.argv.slice(2);
assert(distArg && outputArg, 'Usage: node tests/browser/p15_walkthrough.mjs DIST OUTPUT [en-light-1280x860]');
const repo = fileURLToPath(new URL('../../', import.meta.url));
const dist = resolve(distArg);
const output = resolve(outputArg);
const tier = process.env.P15_TIER ?? 'tools';
assert(['tools', 'prefetch', 'cli'].includes(tier), `Unknown fixture tier: ${tier}`);
assert(existsSync(join(dist, 'index.html')), `Studio build missing at ${dist}`);

const cases = ['en', 'zh'].flatMap(locale => ['light', 'dark'].flatMap(theme =>
  [{ width: 1280, height: 860, touch: false }, { width: 375, height: 812, touch: true }]
    .map(viewport => ({ locale, theme, ...viewport, name: `${locale}-${theme}-${viewport.width}x${viewport.height}` }))));
assert(!only || cases.some(test => test.name === only), `Unknown fixture case: ${only}`);

const launcher = '[data-assistant-launcher]';
const panel = '[data-assistant-panel]';
const input = 'textarea.assistant-panel__input';
const title = '.assistant-panel__title';
const avatar = '.assistant-panel__title-row [role="img"]';
const messages = '.assistant-panel__messages';
const card = '.assistant-confirm-card';
const drawer = '[data-assistant-memory-drawer]';
const memoryRow = `${drawer} [data-memory-id]`;
const logs = `${drawer} .assistant-logs__sessions`;
const settings = '[data-settings-centre]';
const persona = '[data-persona-settings]';
const exportBar = '.assistant-export-bar';
const primarySurfaces = [panel, drawer, settings];
const layoutBoxes = ['html', ...primarySurfaces, '.assistant-panel__header', messages, card,
  '.assistant-confirm-card__table', '.assistant-memory-drawer__panel', '[role="tabpanel"]',
  '.assistant-memory__list', '.assistant-logs__sessions', exportBar, '.settings-content', persona];
const copy = {
  en: {
    title: 'Assistant', persona: 'Iris', card: 'Save memory', confirm: 'Confirm', cancel: 'Cancel',
    executed: 'Executed', dismissed: 'Cancelled', project: 'Project conversation', temporary: 'Temporary conversation',
    closeDrawer: 'Close memory and logs', question: 'Which project conventions do you remember?',
    edited: 'Use English for commits and release notes.',
    usage: (used, limit) => `Memory characters (${used} stored / ${limit} for injection)`,
  },
  zh: {
    title: '助手', persona: '鸢尾', card: '保存记忆', confirm: '确认', cancel: '取消',
    executed: '已执行', dismissed: '已取消', project: '项目对话', temporary: '临时对话',
    closeDrawer: '关闭记忆与日志', question: '你记得哪些项目约定？',
    edited: '提交信息和发布说明都用英文。',
    usage: (used, limit) => `记忆字数（已存 ${used} / 注入上限 ${limit}）`,
  },
};

async function until(check, label, timeout = 15000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await delay(50);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

const expression = (fn, ...args) => `(${fn.toString()})(${args.map(value => JSON.stringify(value)).join(',')})`;
const readJson = file => JSON.parse(readFileSync(file, 'utf8'));
const bytes = file => readFileSync(file).toString('base64');

function monitorPage(locale, theme, boxes, surfaces) {
  localStorage.setItem('vibebaton.locale', locale);
  localStorage.setItem('vibebaton.theme', theme);
  const layout = window.p15Layout = { samples: 0, overflow: {}, maxPrimary: {} };
  const visible = node => node.getClientRects().length && getComputedStyle(node).visibility === 'visible';
  function sample() {
    layout.samples += 1;
    for (const selector of boxes) {
      for (const node of document.querySelectorAll(selector)) {
        if (!visible(node) || !node.clientWidth) continue;
        layout.overflow[selector] = Math.max(layout.overflow[selector] ?? 0, node.scrollWidth - node.clientWidth);
      }
    }
    for (const selector of surfaces) {
      for (const node of document.querySelectorAll(selector)) {
        if (!visible(node)) continue;
        const primary = Array.from(node.querySelectorAll('[data-primary="true"]')).filter(visible);
        layout.maxPrimary[selector] = Math.max(layout.maxPrimary[selector] ?? 0, primary.length);
      }
    }
    requestAnimationFrame(sample);
  }
  requestAnimationFrame(sample);
}

class Page {
  constructor(socket, result, directory) {
    this.socket = socket;
    this.result = result;
    this.directory = directory;
    this.nextId = 0;
    this.pending = new Map();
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
    return new Promise((resolveResponse, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`DevTools timed out: ${method}`));
      }, 5000);
      this.pending.set(id, response => {
        clearTimeout(timer);
        this.pending.delete(id);
        if (response.error) reject(new Error(`${method}: ${response.error.message}`));
        else resolveResponse(response.result);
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

  wait(selector) {
    return until(() => this.read(value => {
      const node = document.querySelector(value);
      return Boolean(node?.getClientRects().length && !node.matches(':disabled'));
    }, selector), selector);
  }

  text(selector) {
    return this.read(value => document.querySelector(value)?.innerText.trim(), selector);
  }

  attribute(selector, name) {
    return this.read((value, attribute) => document.querySelector(value)?.getAttribute(attribute), selector, name);
  }

  async key(key, modifiers = 0) {
    const codes = { Tab: 9, Enter: 13, ArrowRight: 39, a: 65 };
    const fields = { key, code: key === 'a' ? 'KeyA' : key, modifiers,
      windowsVirtualKeyCode: codes[key], nativeVirtualKeyCode: codes[key] };
    const press = key === 'Enter' ? { type: 'keyDown', text: '\r' } : { type: 'rawKeyDown' };
    await this.send('Input.dispatchKeyEvent', { ...fields, ...press });
    await this.send('Input.dispatchKeyEvent', { ...fields, type: 'keyUp' });
  }

  async reach(selector) {
    await this.wait(selector);
    if (this.result.touch) {
      const point = await this.read(value => {
        const node = document.querySelector(value);
        node.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
        const rect = node.getBoundingClientRect();
        const x = (Math.max(0, rect.left) + Math.min(innerWidth, rect.right)) / 2;
        const y = (Math.max(0, rect.top) + Math.min(innerHeight, rect.bottom)) / 2;
        if (!node.contains(document.elementFromPoint(x, y))) throw new Error(`Touch target is occluded: ${value}`);
        return { x, y };
      }, selector);
      await this.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
      await this.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      return;
    }
    for (let attempt = 0; attempt < 100; attempt += 1) {
      if (await this.read(value => document.activeElement?.matches(value), selector)) return;
      await this.key('Tab');
    }
    throw new Error(`Cannot reach ${selector} with Tab`);
  }

  async activate(selector) {
    await this.reach(selector);
    if (!this.result.touch) await this.key('Enter');
    this.result.actions.push({ selector, input: this.result.touch ? 'tap' : 'Tab / Enter' });
  }

  async fill(selector, text) {
    await this.reach(selector);
    assert(await this.read(value => document.activeElement?.matches(value), selector), `Field not focused: ${selector}`);
    await this.key('a', process.platform === 'darwin' ? 4 : 2);
    await this.send('Input.insertText', { text });
    await until(() => this.read((value, expected) => document.querySelector(value)?.value === expected,
      selector, text), `the typed value in ${selector}`);
  }

  async ask(text) {
    await this.fill(input, text);
    if (this.result.touch) await this.activate('.assistant-panel__actions button');
    else await this.key('Enter');
  }

  async screenshot(name) {
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    const png = Buffer.from(data, 'base64');
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [this.result.width, this.result.height]);
    const file = `${name}.png`;
    writeFileSync(join(this.directory, file), png);
    this.result.screenshots.push(file);
  }

  async checkpoint(name, { target, pause = false } = {}) {
    if (target) {
      await this.read(selector => document.querySelector(selector)?.scrollIntoView({
        block: 'center', inline: 'nearest', behavior: 'instant',
      }), target);
    }
    const layout = await this.read(() => new Promise(done => requestAnimationFrame(() => done(window.p15Layout))));
    this.result.steps.push({ name, ...layout });
    await this.screenshot(name);
    assert(layout.samples > 0 && Object.hasOwn(layout.overflow, 'html'), `${name}: no page layout samples`);
    assert.deepEqual(Object.entries(layout.overflow).filter(([, width]) => width > 0), [], `${name}: horizontal overflow`);
    assert.deepEqual(Object.entries(layout.maxPrimary).filter(([, count]) => count > 1), [], `${name}: multiple primary controls`);
    if (pause) await delay(2500);
  }
}

async function expectText(page, selector, text) {
  await until(async () => (await page.text(selector)) === text, `${selector} to show ${JSON.stringify(text)}`);
}

async function memoryRows(page) {
  return page.read(selector => Array.from(document.querySelectorAll(selector), row => ({
    id: row.dataset.memoryId, content: row.querySelector('.assistant-memory__content')?.textContent,
  })), memoryRow);
}

async function showLogs(page) {
  const tab = `${drawer} [role="tab"]`;
  const logsTab = `${tab}[id$="-logs-tab"]`;
  if (page.result.touch) await page.activate(logsTab);
  else {
    await page.reach(`${tab}[aria-selected="true"]`);
    await page.key('ArrowRight');
  }
  await page.wait(`${logsTab}[aria-selected="true"]`);
  await page.wait(logs);
  return page.read(selector => Array.from(document.querySelectorAll(`${selector} [data-session-row]`), row => ({
    id: row.dataset.sessionRow, text: row.innerText.trim(),
  })), logs);
}

async function walk(page, fixture, downloadDir) {
  const { projects: { A, B }, echoPrefix, memoryLimit, profilePath, privateEmail } = fixture;
  const { locale } = page.result;
  const strings = copy[locale];
  const { question: remember, content } = fixture.remember[locale];
  const memoryFile = project => join(project.path, '.baton', 'assistant', 'memory.json');
  const memoryA = memoryFile(A);
  const beforeSave = bytes(memoryA);
  const memoryB = bytes(memoryFile(B));
  assert.deepEqual(readJson(memoryFile(B)).items.map(item => item.content), [B.memory]);
  const logDir = join(A.path, '.baton', 'assistant', 'logs');
  const logFiles = () => readdirSync(logDir).sort().map(file => [file, bytes(join(logDir, file))]);
  const saveCard = `${card}[aria-label="${strings.card}"]`;
  const pending = `${saveCard}[data-card-status="pending"]`;
  const confirm = `${pending} .assistant-confirm-card__actions button:first-of-type`;
  const cancel = `${pending} .assistant-confirm-card__actions button:last-of-type`;
  const memoryText = `${pending} .assistant-confirm-card__memory-text`;
  const reply = `${messages} [data-role="assistant"]:not([data-active-answer])`;
  const openDrawer = () => page.activate(`${panel} button[aria-haspopup="dialog"]`);
  const closeDrawer = () => page.activate(`${drawer} button[aria-label="${strings.closeDrawer}"]`);
  const modeButton = index => `.assistant-mode-toggle button:nth-of-type(${index})`;

  await page.send('Page.navigate', { url: `${fixture.origin}/#/run/${A.runId}/build` });
  await page.activate(launcher);
  await expectText(page, '[data-assistant-project]', 'A');
  await expectText(page, title, strings.title);
  await page.wait(`[data-assistant-tier="${tier === 'tools' ? 'query_on_demand' : 'page_only'}"]`);
  await expectText(page, `${modeButton(1)}[aria-pressed="true"]`, strings.project);
  await page.wait(input);
  await page.checkpoint('01-project-conversation');

  await page.ask(remember);
  await page.wait(confirm);
  await expectText(page, memoryText, content);
  assert.equal(await page.text(confirm), strings.confirm);
  assert.equal(await page.text(cancel), strings.cancel);
  const originalCardCopy = await page.text(pending);
  assert.equal(bytes(memoryA), beforeSave, 'A pending card must leave stored memory untouched');
  await page.checkpoint('02-save-preview', { target: pending, pause: true });

  await page.activate(confirm);
  const executed = `${saveCard}[data-card-status="executed"]`;
  await expectText(page, `${executed} [data-card-state]`, strings.executed);
  assert.deepEqual(readJson(memoryA).items.map(item => item.content).sort(), [A.memory, content].sort());
  await page.checkpoint('03-save-executed', { target: executed, pause: true });

  await openDrawer();
  await until(async () => (await memoryRows(page)).length === 2, 'the two visible memory entries');
  const contents = await memoryRows(page);
  assert.deepEqual(contents.map(item => item.content).sort(), [A.memory, content].sort());
  const used = [...A.memory].length + [...content].length;
  const meter = `${drawer} [role="progressbar"]`;
  assert.equal(await page.attribute(meter, 'aria-valuenow'), String(used));
  assert.equal(await page.attribute(meter, 'aria-valuemax'), String(memoryLimit));
  assert.equal(await page.attribute(meter, 'aria-valuetext'), strings.usage(used, memoryLimit));
  await page.checkpoint('04-memory-and-usage');
  await closeDrawer();

  await page.activate('.assistant-panel__new');
  await until(async () => (await page.text(messages)) === '', 'an empty new project conversation');
  await page.ask(strings.question);
  const projectEcho = `${echoPrefix}${content} | ${A.memory}`;
  await expectText(page, reply, projectEcho);
  await page.checkpoint('05-new-project-memory-echo', { target: reply });

  await openDrawer();
  const beforeLogs = await showLogs(page);
  assert.equal(beforeLogs.length, 2);
  assert(beforeLogs.some(row => row.text.includes(remember)), 'The save conversation appears in the log list');
  assert(beforeLogs.some(row => row.text.includes(strings.question)), 'The new project conversation appears in the log list');
  const beforeLogFiles = logFiles();
  assert.deepEqual(beforeLogFiles.map(([file]) => file), beforeLogs.map(row => `${row.id}.jsonl`).sort());
  await page.checkpoint('06-log-list-before-temporary');
  await closeDrawer();

  await page.activate(modeButton(2));
  await expectText(page, `${modeButton(2)}[aria-pressed="true"]`, strings.temporary);
  await expectText(page, '[data-assistant-temporary]', strings.temporary);
  await page.ask(strings.question);
  await expectText(page, reply, `${echoPrefix}(none)`);
  await page.checkpoint('07-temporary-no-memory', { target: reply });

  await openDrawer();
  const afterLogs = await showLogs(page);
  assert.deepEqual(afterLogs, beforeLogs, 'Temporary conversation must not change the visible log list');
  assert.deepEqual(logFiles(), beforeLogFiles, 'Temporary conversation must not change any log file');
  await page.checkpoint('08-log-list-after-temporary');
  await closeDrawer();

  await openDrawer();
  const rememberedRow = `${memoryRow}[data-memory-id="${contents.find(item => item.content === content).id}"]`;
  const rowActions = `${rememberedRow} .assistant-memory__row-actions`;
  await page.activate(`${rowActions} button:first-of-type`);
  await page.fill(`${rememberedRow} textarea`, strings.edited);
  await page.checkpoint('09-memory-edit', { target: rememberedRow, pause: true });
  await page.activate(`${rowActions} button:first-of-type`);
  await expectText(page, `${rememberedRow} .assistant-memory__content`, strings.edited);
  assert(readJson(memoryA).items.some(item => item.content === strings.edited), 'The edit reached the memory file');
  await page.checkpoint('10-memory-edit-saved', { target: rememberedRow, pause: true });

  await page.activate(`${rowActions} button:last-of-type`);
  await until(async () => (await memoryRows(page)).length === 1, 'the deleted memory to leave the list');
  assert.deepEqual((await memoryRows(page)).map(item => item.content), [A.memory]);
  assert.deepEqual(readJson(memoryA).items.map(item => item.content), [A.memory]);
  await page.checkpoint('11-memory-deleted', { pause: true });

  assert.equal(await page.attribute(`${exportBar} [role="switch"]`, 'aria-checked'), 'true');
  await page.activate(`${exportBar} .assistant-export-bar__download`);
  const filename = await until(() => readdirSync(downloadDir).find(file => /^assistant-export-.*\.md$/.test(file)),
    'the redacted Markdown download');
  const exported = readFileSync(join(downloadDir, filename), 'utf8');
  assert(exported.includes('Redacted: yes') && exported.includes('[REDACTED_EMAIL]'), 'Export must apply redaction');
  assert(exported.includes('P15 workspace A: release contact [REDACTED_EMAIL]'), 'The seeded memory must be present');
  assert(exported.includes(content) && exported.includes(strings.question), 'Export must include the project chat logs');
  assert(!exported.includes(privateEmail) && !exported.includes(B.memory), 'Export must exclude the raw email and B memory');
  page.result.download = `downloads/${filename}`;
  await page.checkpoint('12-redacted-export', { target: exportBar });
  await closeDrawer();

  const originalAvatar = await page.read(selector => document.querySelector(selector).innerHTML, avatar);
  await page.activate(`${launcher}[aria-expanded="true"]`);
  await page.activate('[data-settings-trigger]');
  await page.activate(`${settings} [data-settings-nav="assistant"]`);
  await page.fill(`${persona} [data-persona-name]`, strings.persona);
  const robot = `${persona} input[data-persona-builtin-avatar="robot"]`;
  if (page.result.touch) await page.activate(`${persona} label:has(input[data-persona-builtin-avatar="robot"])`);
  else {
    await page.reach(`${persona} input[data-persona-builtin-avatar]:checked`);
    await page.key('ArrowRight');
  }
  await page.wait(`${robot}:checked`);
  await page.activate(`${persona} [data-persona-save]`);
  await page.wait(`${persona} [data-persona-saved]`);
  const profile = readJson(profilePath);
  assert.deepEqual([profile.name, profile.avatar], [strings.persona, 'robot']);
  await page.checkpoint('13-persona-settings-saved', { target: `${persona} [data-persona-saved]`, pause: true });
  await page.activate(`${settings} [data-settings-close]`);

  await page.activate(`${launcher}[aria-expanded="false"]`);
  await expectText(page, title, strings.persona);
  assert.equal(await page.attribute(avatar, 'aria-label'), strings.persona);
  assert.notEqual(await page.read(selector => document.querySelector(selector).innerHTML, avatar), originalAvatar);
  await page.activate(modeButton(1));
  await expectText(page, `${modeButton(1)}[aria-pressed="true"]`, strings.project);
  const beforeCancel = bytes(memoryA);
  await page.ask(remember);
  await page.wait(cancel);
  assert.equal(await page.text(pending), originalCardCopy, 'The same save card copy survives the persona change');
  await page.checkpoint('14-persona-and-fixed-card-copy', { target: pending, pause: true });

  await page.activate(cancel);
  const dismissed = `${saveCard}[data-card-status="dismissed"]`;
  await expectText(page, `${dismissed} [data-card-state]`, strings.dismissed);
  assert.equal(bytes(memoryA), beforeCancel, 'Cancelling the card must keep A memory byte-for-byte');
  assert.equal(bytes(memoryFile(B)), memoryB, 'Workspace B memory must remain isolated');
  await page.checkpoint('15-save-cancelled', { target: dismissed, pause: true });
}

function start(executable, args, log, options = {}) {
  const child = spawn(executable, args, { cwd: repo, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true, ...options });
  child.stdout.pipe(createWriteStream(`${log}.stdout`));
  child.stderr.pipe(createWriteStream(`${log}.stderr`));
  child.on('error', error => { child.failure = error; });
  child.stdin?.on('error', error => { child.failure = error; });
  child.closed = new Promise(done => child.once('close', done));
  return child;
}

function processReady(child, check, label) {
  return until(() => {
    if (child.failure || child.exitCode !== null || child.signalCode !== null) {
      throw child.failure ?? new Error(`${label} exited (${child.exitCode ?? child.signalCode})`);
    }
    return check();
  }, label);
}

async function stop(child) {
  if (!child) return;
  const closed = await Promise.race([child.closed.then(() => true), delay(2000, false, { ref: false })]);
  if (!closed) child.kill();
  await child.closed;
}

async function jsonRequest(url) {
  const response = await fetch(url, { signal: AbortSignal.timeout(5000) });
  assert(response.ok, `${url} returned ${response.status}`);
  return response.json();
}

async function run(scenario) {
  const directory = join(output, scenario.name);
  const downloadDir = join(directory, 'downloads');
  mkdirSync(downloadDir, { recursive: true });
  const temp = realpathSync(tmpdir());
  const scratch = realpathSync(mkdtempSync(join(temp, 'vibebaton-p15-')));
  assert(dirname(scratch) === temp && basename(scratch).startsWith('vibebaton-p15-'), 'Expected fixture-owned scratch directory');
  const fixtureDir = join(scratch, 'studio');
  const chromeProfile = join(scratch, 'chromium');
  const result = { ...scenario, tier, passed: false, screenshots: [], actions: [], steps: [], errors: [] };
  const server = start(process.env.P15_PYTHON ?? 'python',
    ['-B', '-m', 'tests.browser.p15_fixture', dist, fixtureDir, '--tier', tier], join(directory, 'studio'), {
      env: { ...process.env, PYTHONPATH: [join(repo, 'src'), repo].join(delimiter) },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
  let chrome;
  let socket;
  let page;
  try {
    const manifest = join(fixtureDir, 'server.json');
    const fixture = await processReady(server, () => existsSync(manifest) && readJson(manifest), 'the loopback Studio fixture');
    assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    assert.equal(fixture.tier, tier);
    const executable = process.env.P15_CHROME ?? (process.platform === 'win32'
      ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'chromium');
    const flags = [
      '--headless=new', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
      '--disable-default-apps', '--disable-sync', '--no-first-run', '--no-default-browser-check',
      '--remote-debugging-port=0', `--user-data-dir=${chromeProfile}`,
    ];
    if (process.env.P15_CHROME_NO_SANDBOX === '1') flags.push('--no-sandbox', '--in-process-gpu');
    chrome = start(executable, [...flags, 'about:blank'], join(directory, 'chromium'));
    const portFile = join(chromeProfile, 'DevToolsActivePort');
    const port = await processReady(chrome, () => existsSync(portFile) && readFileSync(portFile, 'utf8').split('\n')[0].trim(),
      'the isolated Chromium DevTools port');
    assert.match(port, /^\d+$/);
    const devtools = `http://127.0.0.1:${port}`;
    result.browser = (await jsonRequest(`${devtools}/json/version`)).Browser;
    const tabs = await jsonRequest(`${devtools}/json/list`);
    socket = new WebSocket(tabs.find(tab => tab.type === 'page').webSocketDebuggerUrl);
    await until(() => socket.readyState === WebSocket.OPEN, 'the browser connection');
    page = new Page(socket, result, directory);
    await page.send('Page.enable');
    await page.send('Runtime.enable');
    await page.send('Page.bringToFront');
    await page.send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: downloadDir });
    const { locale, theme, width, height, touch } = scenario;
    await page.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: touch });
    await page.send('Emulation.setTouchEmulationEnabled', { enabled: touch, maxTouchPoints: touch ? 5 : 1 });
    await page.send('Emulation.setEmulatedMedia', { features: [
      { name: 'prefers-color-scheme', value: theme }, { name: 'prefers-reduced-motion', value: 'reduce' },
    ] });
    await page.send('Page.addScriptToEvaluateOnNewDocument', {
      source: expression(monitorPage, locale, theme, layoutBoxes, primarySurfaces),
    });
    await walk(page, fixture, downloadDir);
    result.viewport = await page.read(() => ({
      width: innerWidth, height: innerHeight, locale: document.documentElement.lang,
      theme: document.documentElement.dataset.theme, touchPoints: navigator.maxTouchPoints,
    }));
    assertViewport(result.viewport, scenario);
    for (const surface of primarySurfaces) {
      assert(Object.hasOwn(result.steps.at(-1).maxPrimary, surface), `Layout sampler missed ${surface}`);
    }
    assert.deepEqual(result.errors, []);
    result.passed = true;
  } catch (error) {
    result.failure = error.stack;
    if (page && socket.readyState === WebSocket.OPEN) {
      await page.screenshot('failure').catch(() => {});
      result.debug = await page.read(() => ({
        url: location.href, focus: document.activeElement?.outerHTML.slice(0, 250),
        text: document.body.innerText.slice(-3000), layout: window.p15Layout,
      })).catch(() => null);
    }
  } finally {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ id: 0, method: 'Browser.close' }));
    server.stdin.end();
    await Promise.all([stop(server), stop(chrome)]);
    socket?.close();
    await rm(scratch, { recursive: true, force: true, maxRetries: 3 }).catch(error => { result.cleanupError = error.message; });
    writeFileSync(join(directory, 'result.json'), JSON.stringify(result, null, 2));
  }
  console.log(`${scenario.name} [${tier}] ${result.passed ? 'PASS' : 'FAIL'}, ${result.screenshots.length} screenshots in ${directory}`);
  if (result.failure) console.error(result.failure);
  return result;
}

mkdirSync(output, { recursive: true });
assert.equal(readdirSync(output).length, 0, `Use an empty evidence directory: ${output}`);
const matrix = [];
for (const scenario of cases.filter(test => !only || test.name === only)) matrix.push(await run(scenario));
writeFileSync(join(output, 'matrix.json'), JSON.stringify(matrix, null, 2));
if (!matrix.every(test => test.passed)) process.exitCode = 1;
