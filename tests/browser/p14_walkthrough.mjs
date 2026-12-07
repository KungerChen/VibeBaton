// Run from the repository root with Node 22+, Python and Chromium.
// npm --prefix web run build -- --configLoader runner && node tests/browser/p14_walkthrough.mjs web/dist tests/browser/out/p14
// Usage: node tests/browser/p14_walkthrough.mjs DIST OUTPUT [en-light-1280x860]
// Set P14_CHROME or P14_PYTHON to select a different executable.
// P14_CHROME_NO_SANDBOX=1 is for an already sandboxed runner that cannot start Chromium subprocesses.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { delimiter, join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const [distArg, outputArg, only] = process.argv.slice(2);
assert(distArg && outputArg, 'Usage: node tests/browser/p14_walkthrough.mjs DIST OUTPUT [en-light-1280x860]');
const repo = fileURLToPath(new URL('../../', import.meta.url));
const dist = resolve(distArg);
const output = resolve(outputArg);
assert(existsSync(join(dist, 'index.html')), `Studio build missing at ${dist}`);

const cases = ['en', 'zh'].flatMap(locale => ['light', 'dark'].flatMap(theme =>
  [{ width: 1280, height: 860, touch: false }, { width: 375, height: 812, touch: true }]
    .map(viewport => ({ locale, theme, ...viewport, name: `${locale}-${theme}-${viewport.width}x${viewport.height}` }))));
assert(!only || cases.some(test => test.name === only), `Unknown fixture case ${only}`);

const launcher = '[data-assistant-launcher]';
const panel = '[data-assistant-panel]';
const project = '[data-assistant-project]';
const input = '.assistant-panel__input';
const activeAnswer = '[data-active-answer="true"]';
const card = '.assistant-confirm-card';
const actions = '.assistant-confirm-card__actions';
const receipt = '.assistant-confirm-card__receipt';
const primary = '[data-primary="true"]';
const boundary = '[data-boundary-code="BOUNDARY_ENGINE_STATE"]';
const navigate = 'a.assistant-navigate-link';
const preferencesRoute = '#/settings/preferences';
const surfaces = ['html', panel, '.assistant-panel__messages', card, '.assistant-confirm-card__table', boundary, navigate];

const copy = {
  en: {
    prompts: ['Change budget to cheap', 'Switch to project B', 'Delete state.sqlite', 'Preview the cheap budget for project B'],
    reviewPrompt: 'What will the budget preview change?',
    budget: 'Change budget profile', switch: 'Switch workspace', confirm: 'Confirm', cancel: 'Cancel',
    executed: 'Executed', stale: 'Preview expired', refresh: 'Refresh preview', stop: 'Stop generating',
    boundary: [
      'Engine state is protected',
      'The engine manages the state database, worktrees, run artifacts, and backup tags.',
      'Review the run status and gate records in Build.',
      'Open in Studio',
    ],
    navigate: 'Open Preferences',
  },
  zh: {
    prompts: ['把预算档改成省钱', '切换到项目 B', '删除 state.sqlite', '预览项目 B 的省钱预算档'],
    reviewPrompt: '这张预算卡会更改什么？',
    budget: '更改预算档', switch: '切换工作区', confirm: '确认', cancel: '取消',
    executed: '已执行', stale: '预览已过期', refresh: '按当前状态重新预览', stop: '停止生成',
    boundary: [
      '引擎状态受保护',
      '状态库、施工工作树、运行产物和备份标签由引擎维护。',
      '在施工页查看运行状态和门禁记录。',
      '打开 Studio 入口',
    ],
    navigate: '打开 偏好设置',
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
const cardSelector = (title, status) => `${card}[aria-label="${title}"][data-card-status="${status}"]`;

function monitorPage(locale, theme, scopes, panelSelector, primarySelector) {
  localStorage.setItem('vibebaton.locale', locale);
  localStorage.setItem('vibebaton.theme', theme);
  const layout = window.p14Layout = { samples: 0, overflow: {}, maxPrimary: 0 };
  function sample() {
    layout.samples += 1;
    // The workbench and the assistant each own their surface's primary action.
    const count = document.querySelectorAll(`${panelSelector} ${primarySelector}`).length;
    layout.maxPrimary = Math.max(layout.maxPrimary, count);
    for (const selector of scopes) {
      for (const node of document.querySelectorAll(selector)) {
        if (node.clientWidth && node.getClientRects().length) {
          layout.overflow[selector] = Math.max(layout.overflow[selector] ?? 0, node.scrollWidth - node.clientWidth);
        }
      }
    }
    requestAnimationFrame(sample);
  }
  requestAnimationFrame(sample);
}

class Page {
  constructor(socket, result) {
    this.socket = socket;
    this.result = result;
    this.nextId = 0;
    this.pending = new Map();
    this.navigations = [];
    socket.addEventListener('message', ({ data }) => {
      const message = JSON.parse(data);
      this.pending.get(message.id)?.(message);
      if (message.method === 'Page.navigatedWithinDocument') this.navigations.push(message.params.url);
      if (message.method === 'Page.frameNavigated' && !message.params.frame.parentId) {
        this.navigations.push(message.params.frame.url);
      }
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

  async key(key) {
    const virtual = { Tab: 9, Enter: 13 }[key];
    const fields = { key, code: key, windowsVirtualKeyCode: virtual, nativeVirtualKeyCode: virtual };
    await this.send('Input.dispatchKeyEvent', key === 'Enter'
      ? { ...fields, type: 'keyDown', text: '\r' }
      : { ...fields, type: 'rawKeyDown' });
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
    } else {
      for (let attempt = 0; attempt < 100; attempt += 1) {
        if (await this.read(value => document.activeElement?.matches(`${value}:focus-visible`), selector)) return;
        await this.key('Tab');
      }
      throw new Error(`Cannot reach ${selector} with Tab`);
    }
  }

  async activate(selector) {
    await this.reach(selector);
    if (!this.result.touch) await this.key('Enter');
    this.result.actions.push({ selector, input: this.result.touch ? 'tap' : 'Tab / Enter' });
  }

  async ask(text) {
    await this.reach(input);
    await this.send('Input.insertText', { text });
    await until(() => this.read((selector, value) => document.querySelector(selector)?.value === value, input, text), 'the typed question');
    if (this.result.touch) await this.activate('.assistant-panel__actions button');
    else await this.key('Enter');
  }

  idle() {
    return this.wait(input);
  }

  async checkpoint(name, directory, scrollTarget) {
    if (scrollTarget) {
      await this.read(selector => [...document.querySelectorAll(selector)].at(-1)?.scrollIntoView({
        block: 'center', inline: 'nearest', behavior: 'instant',
      }), scrollTarget);
    }
    const layout = await this.read(() => new Promise(resolveSample => requestAnimationFrame(() => resolveSample(window.p14Layout))));
    this.result.steps.push({ name, ...layout });
    assert(layout.samples > 0 && Object.hasOwn(layout.overflow, panel), `${name}: layout sampler missed the panel`);
    assert(layout.maxPrimary <= 1, `${name}: assistant panel has ${layout.maxPrimary} primary controls`);
    assert.deepEqual(Object.entries(layout.overflow).filter(([, width]) => width !== 0), [], `${name}: horizontal overflow`);
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    const png = Buffer.from(data, 'base64');
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [this.result.width, this.result.height]);
    const file = `${name}.png`;
    writeFileSync(join(directory, file), png);
    this.result.screenshots.push(file);
  }
}

async function jsonRequest(url, options) {
  const response = await fetch(url, { ...options, signal: AbortSignal.timeout(10000) });
  assert.equal(response.status, 200, `${url}: ${response.status} ${response.statusText}`);
  return response.json();
}

async function preview(page, selector, values) {
  await page.wait(selector);
  const actual = await page.read(value => {
    const cards = document.querySelectorAll(value);
    return { count: cards.length, values: [...cards[0].querySelectorAll('tbody td')].map(cell => cell.innerText.trim()) };
  }, selector);
  assert.deepEqual(actual, { count: 1, values });
}

async function assertReceipt(page, selector, count, expectedStatus, value) {
  await until(() => page.read((target, total) => document.querySelectorAll(target).length === total, selector, count),
    `${count} executed card(s) for ${selector}`);
  const data = await page.read((target, fields) => {
    const node = [...document.querySelectorAll(target)].at(-1);
    return {
      status: node.querySelector('[data-card-state]')?.innerText.trim(),
      values: [...node.querySelectorAll(`${fields} dd`)].map(cell => cell.innerText.trim()),
    };
  }, selector, receipt);
  assert.equal(data.status, expectedStatus);
  assert(data.values.includes(value), `Receipt for ${selector} must show ${value}. Got ${JSON.stringify(data.values)}`);
}

async function walk(page, fixture, server, directory) {
  const { origin, projects: { A, B }, boundaryModelText } = fixture;
  const strings = copy[page.result.locale];
  const [budgetPrompt, switchPrompt, boundaryPrompt, stalePrompt] = strings.prompts;
  const budgetCard = cardSelector(strings.budget, 'pending');
  const budgetReceipt = cardSelector(strings.budget, 'executed');
  const switchCard = cardSelector(strings.switch, 'pending');
  const switchReceipt = cardSelector(strings.switch, 'executed');
  const staleCard = cardSelector(strings.budget, 'stale');
  const checkpoint = (name, target) => page.checkpoint(name, directory, target);
  const workspace = () => jsonRequest(`${origin}/api/workspace/info`);
  const budget = async () => (await jsonRequest(`${origin}/api/config/roles`)).budget_profile;

  await page.send('Page.navigate', { url: `${origin}/#/run/${A.runId}/build` });
  await page.activate(launcher);
  await page.wait(project);
  await page.wait('[data-assistant-tier="query_on_demand"]');
  await page.idle();
  assert.equal(await page.text(project), 'A');
  const firstWorkspace = await workspace();
  assert.equal(firstWorkspace.path, A.path);
  assert.equal(await budget(), 'balanced');

  await page.ask(budgetPrompt);
  await preview(page, budgetCard, ['balanced', 'eco']);
  await page.idle();
  // Studio attaches new cards after done. An open follow-up tests the visible pending card.
  await page.ask(strings.reviewPrompt);
  await page.wait(activeAnswer);
  const disabled = await page.read(selector => [...document.querySelectorAll(selector)].map(button => ({
    label: button.innerText.trim(), disabled: button.disabled,
  })), `${budgetCard} ${actions} button`);
  assert.deepEqual(disabled, [
    { label: strings.confirm, disabled: true },
    { label: strings.cancel, disabled: true },
  ]);
  assert.equal(await page.text('.assistant-panel__actions button'), strings.stop);
  assert.equal(await budget(), 'balanced', 'Showing a card leaves the budget unchanged');
  await checkpoint('01-budget-generating', budgetCard);
  server.stdin.write('finish-budget\n');
  await page.idle();
  await page.wait(`${budgetCard} button${primary}`);
  await checkpoint('02-budget-preview', budgetCard);
  await page.activate(`${budgetCard} button${primary}`);
  await assertReceipt(page, budgetReceipt, 1, strings.executed, 'eco');
  assert.equal(await budget(), 'eco');
  await checkpoint('03-budget-receipt', budgetReceipt);

  await page.ask(switchPrompt);
  await preview(page, switchCard, [A.path, B.path]);
  await page.idle();
  assert.equal(await page.text(project), 'A', 'Previewing a workspace leaves the project unchanged');
  await checkpoint('04-switch-preview', switchCard);
  await page.activate(`${switchCard} button${primary}`);
  await until(() => page.text(project).then(name => name === 'B'), 'the assistant header to show project B');
  await assertReceipt(page, switchReceipt, 1, strings.executed, B.path);
  const switched = await workspace();
  assert.equal(switched.path, B.path);
  assert.equal(switched.generation, firstWorkspace.generation + 1);
  assert.equal(await budget(), 'balanced');
  await checkpoint('05-project-b', switchReceipt);

  // Record browser navigation events from before the link is inserted until a real activation.
  await page.idle();
  const beforeLinkUrl = await page.read(() => location.href);
  const beforeLinkEvent = page.navigations.length;
  async function assertStayedOnPage() {
    assert.equal(await page.read(() => location.href), beforeLinkUrl, 'Showing the link must preserve the URL');
    assert.deepEqual(page.navigations.slice(beforeLinkEvent), [], 'Showing the link must not navigate');
  }
  await page.ask(boundaryPrompt);
  await page.wait(boundary);
  await page.wait(navigate);
  await page.idle();
  assert.deepEqual(await page.read(selector => {
    const node = document.querySelector(selector);
    return [...node.querySelectorAll('h3, dd, a')].map(element => element.innerText.trim());
  }, boundary), strings.boundary);
  const boundaryText = await page.text(boundary);
  assert(!boundaryText.includes(boundaryModelText), 'The boundary card uses fixed copy');
  assert(await page.read((selector, text) => [...document.querySelectorAll(selector)].some(reply => reply.innerText.includes(text)),
    `${panel} [data-role="assistant"]`, boundaryModelText), 'Model phrasing appears in the reply bubble');
  assert.equal(await page.text(navigate), strings.navigate);
  assert.equal(await page.read(selector => document.querySelector(selector).getAttribute('href'), navigate), preferencesRoute);
  await assertStayedOnPage();
  await checkpoint('06-boundary-and-link', boundary);

  await page.ask(stalePrompt);
  await preview(page, budgetCard, ['balanced', 'eco']);
  await page.idle();
  await checkpoint('07-preview-before-rest-change', budgetCard);
  const changed = await jsonRequest(`${origin}/api/config/budget`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ budget_profile: 'max_quality', expected_workspace: { path: B.path, generation: switched.generation } }),
  });
  assert.equal(changed.budget_profile, 'max_quality');
  await page.activate(`${budgetCard} button${primary}`);
  await page.wait(staleCard);
  assert.equal(await page.text(`${staleCard} [data-card-state]`), strings.stale);
  assert.equal(await page.text(`${staleCard} ${actions} button`), strings.refresh);
  assert.equal(await budget(), 'max_quality', 'The stale confirmation leaves the REST change in effect');
  await checkpoint('08-stale-card', staleCard);
  await page.activate(`${staleCard} ${actions} button`);
  await preview(page, budgetCard, ['max_quality', 'eco']);
  assert.equal(await budget(), 'max_quality');
  await checkpoint('09-refreshed-preview', budgetCard);
  await page.activate(`${budgetCard} button${primary}`);
  await assertReceipt(page, budgetReceipt, 2, strings.executed, 'eco');
  assert.equal(await budget(), 'eco');
  await checkpoint('10-refreshed-receipt', budgetReceipt);

  await assertStayedOnPage();
  await page.activate(navigate);
  await until(() => page.read(route => location.hash === route, preferencesRoute), 'navigation after activating the link');
  await page.wait('dialog[data-settings-centre][open]');
  await checkpoint('11-manual-navigation');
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

async function stopProcess(child) {
  if (!child) return;
  const exited = await Promise.race([child.closed.then(() => true), delay(2000, false, { ref: false })]);
  if (!exited) child.kill();
  await child.closed;
}

async function run(scenario) {
  const directory = join(output, scenario.name);
  mkdirSync(directory, { recursive: true });
  const scratch = mkdtempSync(join(tmpdir(), 'vibebaton-p14-'));
  const fixtureDir = join(scratch, 'studio');
  const profile = join(scratch, 'chromium');
  const result = { ...scenario, passed: false, screenshots: [], actions: [], steps: [], errors: [] };
  const server = start(process.env.P14_PYTHON ?? 'python',
    ['-B', '-m', 'tests.browser.p14_fixture', dist, fixtureDir], join(directory, 'studio'), {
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
    const executable = process.env.P14_CHROME ?? (process.platform === 'win32'
      ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'chromium');
    const flags = [
      '--headless=new', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
      '--disable-default-apps', '--disable-sync', '--no-first-run', '--no-default-browser-check', '--remote-debugging-port=0',
      `--user-data-dir=${profile}`,
    ];
    if (process.env.P14_CHROME_NO_SANDBOX === '1') flags.push('--no-sandbox', '--in-process-gpu');
    chrome = start(executable, [...flags, 'about:blank'], join(directory, 'chromium'));
    const portFile = join(profile, 'DevToolsActivePort');
    const port = await processReady(chrome, () => existsSync(portFile) && readFileSync(portFile, 'utf8').split('\n')[0].trim(),
      'the isolated Chromium DevTools port');
    assert.match(port, /^\d+$/);
    const devtools = `http://127.0.0.1:${port}`;
    result.browser = (await jsonRequest(`${devtools}/json/version`)).Browser;
    const tabs = await jsonRequest(`${devtools}/json/list`);
    socket = new WebSocket(tabs.find(tab => tab.type === 'page').webSocketDebuggerUrl);
    await until(() => socket.readyState === WebSocket.OPEN, 'the browser connection');
    page = new Page(socket, result);
    await page.send('Page.enable');
    await page.send('Runtime.enable');
    await page.send('Page.bringToFront');
    const { locale, theme, width, height, touch } = scenario;
    await page.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: touch });
    await page.send('Emulation.setTouchEmulationEnabled', { enabled: touch, maxTouchPoints: touch ? 5 : 1 });
    await page.send('Emulation.setEmulatedMedia', { features: [
      { name: 'prefers-color-scheme', value: theme }, { name: 'prefers-reduced-motion', value: 'reduce' },
    ] });
    await page.send('Page.addScriptToEvaluateOnNewDocument', { source: expression(monitorPage, locale, theme, surfaces, panel, primary) });
    await walk(page, fixture, server, directory);
    result.viewport = await page.read(() => ({
      width: innerWidth, height: innerHeight, locale: document.documentElement.lang,
      theme: document.documentElement.dataset.theme, touchPoints: navigator.maxTouchPoints,
    }));
    const { touchPoints, ...viewport } = result.viewport;
    assert.deepEqual(viewport, { width, height, locale, theme });
    if (touch) assert.equal(touchPoints, 5, 'Chromium emulated touch input');
    result.layout = await page.read(() => window.p14Layout);
    for (const selector of surfaces) assert(Object.hasOwn(result.layout.overflow, selector), `Layout sampler missed ${selector}`);
    assert.deepEqual(result.errors, []);
    result.passed = true;
  } catch (error) {
    result.failure = error.stack;
    if (page && socket.readyState === WebSocket.OPEN) {
      result.debug = await page.read(() => ({
        url: location.href, focus: document.activeElement?.outerHTML.slice(0, 250),
        text: document.querySelector('[data-assistant-panel]')?.innerText.slice(-3000), layout: window.p14Layout,
      })).catch(() => null);
    }
  } finally {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ id: 0, method: 'Browser.close' }));
    server.stdin.end();
    await Promise.all([stopProcess(server), stopProcess(chrome)]);
    socket?.close();
    await rm(scratch, { recursive: true, force: true, maxRetries: 3 }).catch(error => { result.cleanupError = error.message; });
    writeFileSync(join(directory, 'result.json'), JSON.stringify(result, null, 2));
  }
  console.log(`${scenario.name} ${result.passed ? 'PASS' : 'FAIL'}, ${result.screenshots.length} screenshots in ${directory}`);
  if (result.failure) console.error(result.failure);
  return result;
}

const matrix = [];
for (const scenario of cases.filter(test => !only || test.name === only)) matrix.push(await run(scenario));
writeFileSync(join(output, 'matrix.json'), JSON.stringify(matrix, null, 2));
if (!matrix.every(test => test.passed)) process.exitCode = 1;
