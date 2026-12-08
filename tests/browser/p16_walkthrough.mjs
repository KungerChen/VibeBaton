// Usage: node tests/browser/p16_walkthrough.mjs DIST [OUTPUT] [only]
// "only" selects a matrix cell, for example zh-dark-375x812.
// P16_PYTHON and P16_CHROME select executables. P16_CHROME_NO_SANDBOX=1
// supports a runner whose own sandbox prevents Chrome from starting subprocesses.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, delimiter, dirname, join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import locations from './p16_locations.mjs';
import questions from './p16_assistant.mjs';
import { assertViewport } from './p15_viewport.mjs';
import { generateMatrix, hasPositionParams, isAllowedLandingRequest } from './p16_helpers.mjs';

export { extractLocationRegistry, generateMatrix, isAllowedLandingRequest } from './p16_helpers.mjs';

const repo = fileURLToPath(new URL('../../', import.meta.url));
const highlight = '[data-location-highlight="true"]';
const note = '.toast-host__item--err';
const launcher = '[data-assistant-launcher]';
const input = '.assistant-panel__input';
const send = '.assistant-panel__actions button';
const link = 'a.assistant-navigate-link';
const countdown = '[data-navigate-countdown="true"]';
const tiers = { tools: 'query_on_demand_stream', prefetch: 'page_only', cli: 'cli_page_only' };
const notePrefix = { zh: '这个位置现在打不开：', en: 'This place cannot be opened right now: ' };
const reasons = {
  needs_local: { zh: '需要连接本机 Studio', en: 'Needs a local Studio connection' },
  not_in_lab: { zh: '工作流实验室内不可用', en: 'Unavailable in Workflow Lab' },
  stage_mismatch: { zh: '运行阶段已变化', en: 'Run stage has changed' },
  no_decision: { zh: '当前没有待处理的决策', en: 'No decision is waiting' },
  section_missing: { zh: '找不到对应的区块', en: 'Section is unavailable' },
  item_missing: { zh: '找不到指定的条目', en: 'Item could not be found' },
  timeout: { zh: '加载超时', en: 'Loading timed out' },
  invalid_params: { zh: '参数无效', en: 'Invalid parameters' },
  only_latest_failure: { zh: '仅可查看最近一次失败', en: 'Only the latest failure is available' },
};

async function until(check, label, timeout = 15000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await delay(25);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

const expression = (fn, ...args) => `(${fn.toString()})(${args.map(arg => JSON.stringify(arg)).join(',')})`;
const readJson = file => JSON.parse(readFileSync(file, 'utf8'));

function installProbe(locale, theme) {
  if (location.protocol !== 'http:') return;
  localStorage.setItem('vibebaton.locale', locale);
  localStorage.setItem('vibebaton.theme', theme);
  const probe = window.p16 = { hashes: [], chat: null };

  // Record the history length at each hash change, even when the landing strips
  // its parameters before DevTools can evaluate the page.
  function recordHash() {
    const hash = location.hash;
    if (probe.hashes.at(-1)?.hash !== hash) {
      probe.hashes.push({ hash, length: history.length, at: performance.timeOrigin + performance.now() });
    }
  }
  recordHash();
  window.addEventListener('popstate', recordHash, true);
  window.addEventListener('hashchange', recordHash, true);
  for (const method of ['pushState', 'replaceState']) {
    const original = history[method];
    history[method] = function (...args) {
      recordHash();
      const result = original.apply(this, args);
      recordHash();
      return result;
    };
  }

  // Keep a copy of the real SSE response while Studio reads the original stream.
  const fetch = window.fetch;
  window.fetch = async function (...args) {
    const response = await fetch.apply(this, args);
    if (new URL(response.url, location.href).pathname === '/api/assistant/chat') {
      response.clone().text().then(
        text => { probe.chat = { status: response.status, text }; },
        error => { probe.chat = { status: response.status, text: String(error) }; },
      );
    }
    return response;
  };
}

class Page {
  constructor(socket) {
    this.socket = socket;
    this.nextId = 0;
    this.pending = new Map();
    this.loaded = new Set();
    this.requests = [];
    socket.addEventListener('message', ({ data }) => {
      const message = JSON.parse(data);
      this.pending.get(message.id)?.(message);
      if (message.method === 'Page.lifecycleEvent' && message.params.name === 'DOMContentLoaded') {
        this.loaded.add(message.params.loaderId);
      }
      if (message.method === 'Network.requestWillBeSent') {
        const { wallTime, request: { method, url, postData } } = message.params;
        this.requests.push({ at: wallTime * 1000, method, url, body: postData });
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
      expression: expression(fn, ...args), returnByValue: true,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
    return result.value;
  }

  async load(url, record) {
    if (record) record.from = Date.now();
    const { loaderId, errorText } = await this.send('Page.navigate', { url });
    assert(!errorText && loaderId, `Could not load ${url}: ${errorText ?? 'missing document'}`);
    await until(() => this.loaded.has(loaderId), `the document at ${url}`);
  }

  wait(selector) {
    return until(() => this.read(selector => {
      const node = document.querySelector(selector);
      return Boolean(node?.getClientRects().length && !node.matches(':disabled'));
    }, selector), selector);
  }

  async click(selector) {
    await this.wait(selector);
    await this.read(selector => document.querySelector(selector).click(), selector);
  }

  async screenshot(record) {
    const { scenario, file, result } = record;
    const viewport = await this.read(() => ({
      width: innerWidth, height: innerHeight, locale: document.documentElement.lang,
      theme: document.documentElement.dataset.theme, touchPoints: navigator.maxTouchPoints,
      overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
    }));
    const { overflow, ...actual } = viewport;
    result.overflow = overflow;
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    const png = Buffer.from(data, 'base64');
    writeFileSync(file, png);
    result.screenshot = basename(file);
    assertViewport(actual, scenario);
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [scenario.width, scenario.height]);
    assert.equal(overflow, false, 'The page has horizontal overflow');
  }
}

function windowRequests(page, record) {
  return page.requests.filter(({ at }) => at >= record.from && at <= (record.to ?? Infinity));
}

async function landingAppearance(page, prefix, expectNote) {
  return until(() => page.read((highlight, note, prefix, expectNote) => {
    const candidates = [...document.querySelectorAll(note)].filter(node => node.getClientRects().length);
    const notice = candidates.find(node => node.textContent.startsWith(prefix))?.textContent;
    const marked = [...document.querySelectorAll(highlight)].some(node => node.getClientRects().length);
    if (notice || marked && !expectNote) return { notice, marked };
  }, highlight, note, prefix, expectNote), expectNote ? 'the landing note' : 'a location highlight or landing note');
}

async function checkLanding(page, record, hash, expected, afterIndex = 0) {
  const { scenario: { locale }, result } = record;
  result.address = hash;
  const start = await until(() => page.read((hash, afterIndex) => {
    const index = window.p16.hashes.findIndex((entry, index) => index >= afterIndex && entry.hash === hash);
    if (index !== -1) return { ...window.p16.hashes[index], index };
  }, hash, afterIndex), `navigation to ${hash}`);
  if (!hasPositionParams(hash)) {
    // A page-only link has no position to strip.
    const path = hash.split('?')[0];
    const surface = path.startsWith('#/run/') ? `[data-step="${path.endsWith('/signoff') ? 'signoff' : 'live'}"]`
      : path.startsWith('#/settings') ? '[data-settings-centre]' : '#root > *';
    await page.wait(surface);
    await page.screenshot(record);
    return;
  }
  record.from ??= start.at;
  async function readStripped() {
    const changes = await page.read(index => window.p16.hashes.slice(index + 1), start.index);
    return changes.find(entry => !hasPositionParams(entry.hash));
  }

  let observed;
  let stripped;
  try {
    observed = await landingAppearance(page, notePrefix[locale], expected.expect === 'note');
    result.note = observed.notice;
    await page.screenshot(record);
  } finally {
    // Preserve the actual hash and traffic even when the wrong surface appeared.
    stripped = observed
      ? await until(readStripped, `position parameters to be removed from ${hash}`)
      : await readStripped();
    if (stripped) {
      record.to = stripped.at;
      result.history = { before: start.length, after: stripped.length, stripped: stripped.hash };
    }
    result.requests = windowRequests(page, record);
  }
  assert.equal(stripped.length, start.length, 'Stripping the position must use the same history entry');
  const workspace = value => new URLSearchParams(value.split('?')[1]).get('workspace');
  assert.equal(workspace(stripped.hash), workspace(hash), 'Stripping the position must preserve the workspace');
  const violations = result.requests.filter(request => !isAllowedLandingRequest(request));
  assert(violations.length === 0, `Landing sent a non-GET request: ${violations
    .map(({ method, url }) => method + ' ' + new URL(url).pathname).join(', ')}`);
  if (expected.expect === 'note') {
    const reason = expected.noteReason === undefined ? '' : reasons[expected.noteReason]?.[locale];
    assert(reason !== undefined, `Unknown landing reason: ${expected.noteReason}`);
    assert(observed.notice?.startsWith(notePrefix[locale] + reason), `Expected the landing note ${reason || '(any reason)'}`);
  } else {
    assert(observed.marked && !observed.notice, observed.notice ?? 'Expected a visible location highlight');
  }
}

function chatEvents(text) {
  return text.trim().split(/\r?\n\r?\n/).map(frame => {
    const lines = frame.split(/\r?\n/);
    const event = lines.find(line => line.startsWith('event: '))?.slice(7);
    const data = lines.filter(line => line.startsWith('data: ')).map(line => line.slice(6));
    return { event, data: JSON.parse(data.join('\n')) };
  });
}

function workspaceLink(hash, workspace) {
  if (!hash.startsWith('#/run/')) return hash;
  const [path, query] = hash.split('?');
  return `${path}?${new URLSearchParams([['workspace', workspace], ...new URLSearchParams(query)])}`;
}

async function checkAssistant(page, record, fixture, test) {
  const { question, tier, expect } = test;
  record.result.question = question;
  const answerRoute = fixture.assistant_routes[question];
  assert(answerRoute, `No assistant fixture answer for ${question}`);
  await page.load(`${fixture.origin}/#/blueprint`);
  await page.click(launcher);
  await page.wait(input);
  await page.read(selector => document.querySelector(selector).focus(), input);
  await page.send('Input.insertText', { text: question });
  const before = await page.read(() => window.p16.hashes.length);
  await page.click(send);

  const response = await until(() => page.read(() => window.p16.chat), 'the assistant SSE answer');
  assert.equal(response.status, 200, response.text);
  const events = chatEvents(response.text);
  const done = events.at(-1);
  assert.equal(done.event, 'done', response.text);
  assert.equal(done.data.tier, tiers[tier]);
  const proposals = events.filter(({ event, data }) => event === 'tool' && data.name === 'open_view');
  const links = events.filter(({ event }) => event === 'navigate').map(({ data }) => data);
  if (tier === 'tools') assert.deepEqual(proposals.map(({ data }) => data.ok), [expect.accepted]);

  const fallback = typeof expect.fallbackRoute === 'function' ? expect.fallbackRoute(fixture) : expect.fallbackRoute;
  if (!expect.accepted) {
    assert(fallback && !expect.autoOpen, `Specify a link-only fallback for ${question}`);
    record.result.fallbackRoute = fallback;
  }
  await page.wait(input);
  if (!expect.accepted && tier === 'tools') {
    assert.deepEqual(links, []);
    assert(done.data.text.endsWith(fallback), response.text);
    assert.equal(await page.read(selector => Boolean(document.querySelector(selector)), link), false);
    assert.equal(await page.read(() => window.p16.hashes.length), before);
    await page.screenshot(record);
    return;
  }

  const expectedRoute = expect.accepted ? answerRoute : fallback;
  assert.equal(links.length, 1, response.text);
  assert.equal(links[0].route, expectedRoute, response.text);
  assert.equal(links[0].navigate_now === true, expect.autoOpen, response.text);
  await page.wait(link);
  const hash = await page.read(selector => document.querySelector(selector).getAttribute('href'), link);
  assert.equal(hash, workspaceLink(expectedRoute, fixture.workspace));
  assert.equal(await page.read(selector => Boolean(document.querySelector(selector)), countdown), expect.autoOpen);
  if (!expect.autoOpen) {
    assert.equal(await page.read(() => window.p16.hashes.length), before, 'A link-only reply opened a view');
    if (hasPositionParams(hash)) record.from = Date.now();
    await page.click(link);
  }
  await checkLanding(page, record, hash, { expect: hasPositionParams(hash) ? 'highlight' : 'page' }, before);
}

function startProcess(executable, args, log, options = {}) {
  const child = spawn(executable, args, { cwd: repo, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true, ...options });
  child.stdout.pipe(createWriteStream(`${log}.stdout`));
  child.stderr.pipe(createWriteStream(`${log}.stderr`));
  child.on('error', error => { child.failure = error; });
  child.stdin?.on('error', error => { child.failure = error; });
  child.closed = new Promise(done => child.once('close', done));
  return child;
}

function ready(child, check, label) {
  return until(() => {
    if (child.failure || child.exitCode !== null || child.signalCode !== null) {
      throw child.failure ?? new Error(`${label} exited (${child.exitCode ?? child.signalCode})`);
    }
    return check();
  }, label);
}

async function stop(child) {
  if (!child) return;
  child.stdin?.end();
  const closed = await Promise.race([child.closed.then(() => true), delay(2000, false, { ref: false })]);
  if (!closed) child.kill();
  await child.closed;
}

function matrixCases(scenario) {
  return [
    ...locations.map((test, index) => {
      const repeated = locations.findIndex(location => location.id === test.id) < index;
      return {
        name: `${scenario.name}-${test.id}${repeated ? `-${index + 1}` : ''}`,
        tier: test.stub ?? 'tools',
        async walk(page, record, fixture) {
          const hash = test.buildHash(fixture);
          assert(hash.startsWith('#/') && hasPositionParams(hash), `Expected a position address for ${test.id}`);
          const url = new URL(hash, fixture.origin);
          await page.load(url.href, record);
          await checkLanding(page, record, url.hash, test);
        },
      };
    }),
    ...questions.map((test, index) => ({
      name: `${scenario.name}-assistant-${index + 1}-${test.tier}`, tier: test.tier,
      walk: (page, record, fixture) => checkAssistant(page, record, fixture, test),
    })),
  ];
}

async function devtoolsRequest(url, method = 'GET') {
  const response = await fetch(url, { method, signal: AbortSignal.timeout(5000) });
  assert(response.ok, `DevTools ${method} ${url} returned ${response.status}`);
  return response;
}

async function connect(url) {
  const socket = new WebSocket(url);
  await until(() => socket.readyState === WebSocket.OPEN, 'the DevTools connection');
  return socket;
}

async function preparePage(page, { locale, theme, width, height, touch }) {
  await page.send('Page.enable');
  await page.send('Page.setLifecycleEventsEnabled', { enabled: true });
  await page.send('Network.enable', { maxPostDataSize: 64 * 1024 });
  await page.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: touch });
  await page.send('Emulation.setTouchEmulationEnabled', { enabled: touch, maxTouchPoints: touch ? 5 : 1 });
  await page.send('Emulation.setEmulatedMedia', { features: [
    { name: 'prefers-color-scheme', value: theme }, { name: 'prefers-reduced-motion', value: 'reduce' },
  ] });
  await page.send('Page.addScriptToEvaluateOnNewDocument', { source: expression(installProbe, locale, theme) });
}

async function runCell(scenario, dist, output, results) {
  const temp = realpathSync(tmpdir());
  const scratch = realpathSync(mkdtempSync(join(temp, 'vibebaton-p16-')));
  assert(dirname(scratch) === temp && basename(scratch).startsWith('vibebaton-p16-'), 'Expected fixture-owned scratch directory');
  const log = join(output, scenario.name);
  const servers = new Map();
  async function getFixture(tier) {
    if (!servers.has(tier)) {
      const fixtureDir = join(scratch, tier);
      const server = startProcess(process.env.P16_PYTHON ?? 'python',
        ['-B', '-m', 'tests.browser.p16_fixture', dist, fixtureDir, '--assistant-stub', tier], `${log}-studio-${tier}`, {
          env: { ...process.env, PYTHONPATH: [join(repo, 'src'), repo].join(delimiter) },
          stdio: ['pipe', 'pipe', 'pipe'],
        });
      servers.set(tier, server);
    }
    const manifest = join(scratch, tier, 'server.json');
    const fixture = await ready(servers.get(tier), () => existsSync(manifest) && readJson(manifest), `the ${tier} fixture`);
    assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    assert.equal(fixture.assistant_stub, tier);
    return fixture;
  }

  let chrome;
  let browser;
  try {
    const profile = join(scratch, 'chromium');
    const executable = process.env.P16_CHROME ?? (process.platform === 'win32'
      ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'chromium');
    const flags = [
      '--headless=new', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
      '--disable-default-apps', '--disable-sync', '--no-first-run', '--no-default-browser-check',
      '--remote-debugging-port=0', `--user-data-dir=${profile}`,
    ];
    if (process.env.P16_CHROME_NO_SANDBOX === '1') flags.push('--no-sandbox', '--in-process-gpu');
    chrome = startProcess(executable, [...flags, 'about:blank'], `${log}-chromium`);
    const portFile = join(profile, 'DevToolsActivePort');
    const port = await ready(chrome, () => existsSync(portFile) && readFileSync(portFile, 'utf8').split('\n')[0].trim(),
      'the isolated Chromium DevTools port');
    assert.match(port, /^\d+$/);
    const devtools = `http://127.0.0.1:${port}/json`;
    const version = await (await devtoolsRequest(devtools + '/version')).json();
    browser = await connect(version.webSocketDebuggerUrl);

    for (const test of matrixCases(scenario)) {
      const result = { case: test.name, ok: false, overflow: null, requests: [] };
      const record = { result, scenario, file: join(output, `${test.name}.png`) };
      let tab;
      let page;
      try {
        const fixture = await getFixture(test.tier);
        // Each address starts in a fresh tab with its own document and history.
        tab = await (await devtoolsRequest(devtools + '/new?about:blank', 'PUT')).json();
        page = new Page(await connect(tab.webSocketDebuggerUrl));
        await preparePage(page, scenario);
        await test.walk(page, record, fixture);
        result.ok = true;
      } catch (error) {
        result.error = error.stack;
        if (page) {
          result.requests = windowRequests(page, record);
          if (!result.screenshot) await page.screenshot(record).catch(() => {});
        }
        console.error(`${test.name}: ${result.error}`);
      } finally {
        if (tab) await (await devtoolsRequest(devtools + '/close/' + tab.id)).text();
        page?.socket.close();
        results.push(result);
      }
    }
    const cell = results.filter(result => result.case.startsWith(`${scenario.name}-`));
    console.log(`${scenario.name}: ${cell.filter(result => result.ok).length}/${cell.length} passed`);
  } finally {
    if (browser?.readyState === WebSocket.OPEN) browser.send(JSON.stringify({ id: 0, method: 'Browser.close' }));
    await Promise.all([...servers.values(), chrome].map(stop));
    browser?.close();
    await rm(scratch, { recursive: true, force: true, maxRetries: 3 });
  }
}

async function main([distArg, outputArg, only]) {
  assert(distArg, 'Usage: node tests/browser/p16_walkthrough.mjs DIST [OUTPUT] [only]');
  const dist = resolve(distArg);
  assert(existsSync(join(dist, 'index.html')), `Studio build missing at ${dist}`);
  const matrix = generateMatrix().filter(scenario => !only || scenario.name === only);
  assert(matrix.length > 0, `Unknown matrix cell: ${only}`);
  const stamp = new Date().toISOString().replace(/[:.]/g, '-');
  const output = outputArg ? resolve(outputArg) : mkdtempSync(join(tmpdir(), `vibebaton-p16-${stamp}-`));
  mkdirSync(output, { recursive: true });
  console.log(output);
  const results = [];
  try {
    for (const scenario of matrix) await runCell(scenario, dist, output, results);
  } finally {
    writeFileSync(join(output, 'result.json'), JSON.stringify(results, null, 2) + '\n');
  }
  if (results.some(result => !result.ok)) process.exitCode = 1;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await main(process.argv.slice(2));
}
