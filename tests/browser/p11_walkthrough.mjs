// Node 22+, Python and Chromium. Build Studio, then run with a fresh OUTPUT directory.
// node tests/browser/p11_walkthrough.mjs DIST OUTPUT [en-light-1280x860]
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const [distArg, outputArg, only] = process.argv.slice(2);
assert(distArg && outputArg, 'Usage: node tests/browser/p11_walkthrough.mjs DIST OUTPUT [en-light-1280x860]');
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

const overview = '.context-drawer [data-panel="overview"]';
const planCheck = `${overview} .context-drawer__plan-lint`;
const summary = `${planCheck} summary`;
const timeline = '.bottom-dock__timeline';
const briefing = 'dialog[data-briefing-dialog][open]';
const surfaces = ['html', '.context-drawer', overview, planCheck, timeline, briefing, '.overnight-briefing__body'];
const exportTest = 'tests/test_csv_export_preserves_quoted_headers_and_non_ascii_file_names_in_downloads.py';
const previewTest = 'tests/test_export_preview.py';
const copy = {
  en: {
    title: 'Plan check', counts: ['Warnings', 'Notes', 'Undetermined'], none: 'No issues found',
    historical: 'This run has no plan check record', relinted: 'Rechecked after the plan changed',
    checks: ['Verify command outside the whitelist', 'Bound command not scheduled', 'Criterion not bound'],
    reported: 'Plan check completed', failed: 'Plan check failed', warnings: 'Plan check warnings',
    expand: 'Show details', collapse: 'Hide details',
  },
  zh: {
    title: '计划体检', counts: ['警告', '提示', '未能判定'], none: '未发现问题',
    historical: '本运行没有计划体检记录', relinted: '计划变更后重新体检',
    checks: ['验证命令超出白名单', '绑定命令未安排运行', '验收条件未绑定'],
    reported: '计划体检完成', failed: '计划体检出错', warnings: '计划体检警告',
    expand: '展开', collapse: '收起',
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

function monitorLayout(locale, theme, scopes, overviewSelector) {
  localStorage.setItem('vibebaton.locale', locale);
  localStorage.setItem('vibebaton.theme', theme);
  const layout = window.p11Layout = { widths: {}, samples: 0, maxPrimary: 0 };
  function sample() {
    layout.samples++;
    for (const selector of scopes) {
      for (const node of document.querySelectorAll(selector)) {
        if (node.clientWidth && node.getClientRects().length) {
          layout.widths[selector] = Math.max(layout.widths[selector] ?? 0, node.scrollWidth - node.clientWidth);
        }
      }
    }
    const panel = document.querySelector(overviewSelector);
    if (panel?.getClientRects().length) {
      layout.maxPrimary = Math.max(layout.maxPrimary, panel.querySelectorAll('[data-primary="true"]').length);
    }
    requestAnimationFrame(sample);
  }
  requestAnimationFrame(sample);
}

function focusState(selector) {
  const node = document.querySelector(selector);
  if (document.activeElement !== node) return null;
  const style = getComputedStyle(node);
  const outline = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0
    && !['transparent', 'rgba(0, 0, 0, 0)'].includes(style.outlineColor);
  const shadow = /0px 0px 0px [1-9]\d*(?:\.\d+)?px/.test(style.boxShadow);
  const box = node.getBoundingClientRect();
  const x = (Math.max(0, box.left) + Math.min(innerWidth, box.right)) / 2;
  const y = (Math.max(0, box.top) + Math.min(innerHeight, box.bottom)) / 2;
  return { visible: node.matches(':focus-visible') && (outline || shadow) && node.contains(document.elementFromPoint(x, y)),
    label: (node.getAttribute('aria-label') || node.innerText).trim() };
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
      if (message.method === 'Network.eventSourceMessageReceived' && message.params.eventName === 'event') {
        const { id, kind, run_id } = JSON.parse(message.params.data);
        if (kind === 'plan_lint_failed') result.streamFailure = { id, kind, runId: run_id };
      }
    });
  }

  send(method, params = {}) {
    const id = ++this.nextId;
    return new Promise((done, fail) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        fail(new Error(`DevTools timed out: ${method}`));
      }, 10000);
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
      expression: expression(fn, ...args), returnByValue: true,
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

  async key(code) {
    const enter = code === 'Enter';
    const fields = { key: code, code, windowsVirtualKeyCode: enter ? 13 : 9 };
    await this.send('Input.dispatchKeyEvent', enter ? { ...fields, type: 'keyDown', text: '\r' }
      : { ...fields, type: 'rawKeyDown' });
    await this.send('Input.dispatchKeyEvent', { ...fields, type: 'keyUp' });
  }

  async activate(selector) {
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
    for (let attempts = 0; attempts < 120; attempts++) {
      const focus = await this.read(focusState, selector);
      if (focus) {
        assert(focus.visible, `Missing visible keyboard focus on ${selector}`);
        this.result.focus.push({ selector, label: focus.label });
        await this.key('Enter');
        return;
      }
      await this.key('Tab');
    }
    throw new Error(`Cannot reach ${selector} with Tab`);
  }

  async capture(name, out, touchTarget) {
    if (this.result.touch && touchTarget) {
      await this.read(selector => document.querySelector(selector).scrollIntoView({
        block: 'center', inline: 'nearest', behavior: 'instant',
      }), touchTarget);
    }
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    const png = Buffer.from(data, 'base64');
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [this.result.width, this.result.height]);
    const file = `${name}.png`;
    writeFileSync(join(out, file), png);
    this.result.screenshots.push(file);
  }
}

async function walk(page, fixture, server, out) {
  const { origin, runs, reportedEventId } = fixture;
  const strings = copy[page.result.locale];
  const results = page.result.overviews;

  async function show(name, expectedCounts) {
    const runId = runs[name];
    await page.send('Page.navigate', { url: `${origin}/#/run/${encodeURIComponent(runId)}/build` });
    await page.wait(`.bottom-dock[data-run="${runId}"]`);
    await page.wait(planCheck);
    const snapshot = await page.read((scope, panel) => {
      const check = document.querySelector(scope);
      return {
        title: check.querySelector('h3').innerText.trim(),
        counts: [...check.querySelectorAll('.context-drawer__plan-lint-counts li')].map(node => node.innerText.trim()),
        notes: [...check.querySelectorAll(':scope > p')].map(node => node.innerText.trim()),
        primary: document.querySelector(panel).querySelectorAll('[data-primary="true"]').length,
      };
    }, planCheck, overview);
    assert.equal(snapshot.title, strings.title);
    assert.deepEqual(snapshot.counts, expectedCounts.map((count, i) => `${strings.counts[i]} ${count}`), name);
    assert(snapshot.primary <= 1, `${name}: at most one primary action in the overview`);
    results[name] = snapshot;
  }

  async function findings(checks, subjects) {
    assert.equal(await page.text(summary), strings.expand);
    const summaryHeight = await page.read(selector => document.querySelector(selector).getBoundingClientRect().height, summary);
    assert(summaryHeight >= 44, 'Plan check disclosure has a 44px target');
    await page.activate(summary);
    await page.wait(`${planCheck} details[open] h4`);
    assert.equal(await page.text(summary), strings.collapse);
    const groups = await page.read((scope) => [...document.querySelectorAll(`${scope} .context-drawer__plan-lint-group`)]
      .map(group => [group.querySelector('h4').innerText, [...group.querySelectorAll('code')].map(node => node.innerText)]), planCheck);
    assert.deepEqual(groups, checks.map((check, i) => [check, subjects[i]]));
    return groups;
  }

  await show('mixed', [2, 1, 1]);
  assert.deepEqual(results.mixed.notes, []);
  results.mixed.groups = await findings(strings.checks, [
    ['M1 · M1-T01', exportTest], ['AC-1', `python -m unittest ${previewTest}`], ['AC-2'],
  ]);
  await page.capture('01-mixed-findings', out, planCheck);
  await page.activate(summary);
  assert.equal(await page.text(summary), strings.expand);

  const docket = `.bottom-dock[data-run="${runs.mixed}"]`;
  await page.activate(`${docket} .bottom-dock__toggle[aria-expanded="false"]`);
  const timelineTab = `${docket} button[data-tab="timeline"][aria-selected="false"]`;
  if (await page.read(selector => Boolean(document.querySelector(selector)), timelineTab)) await page.activate(timelineTab);
  const eventLabel = id => `${timeline} [data-event-id="${id}"] .bottom-dock__kind`;
  await page.wait(eventLabel(reportedEventId));
  assert.equal(await page.text(eventLabel(reportedEventId)), strings.reported);
  server.stdin.end('fail-plan-check\n');
  const failed = await until(() => page.result.streamFailure, 'plan_lint_failed arriving over SSE');
  assert.equal(failed.runId, runs.mixed);
  await page.wait(eventLabel(failed.id));
  assert.equal(await page.text(eventLabel(failed.id)), strings.failed);
  assert.doesNotMatch(await page.text(timeline), /plan_lint_(reported|failed)/);
  assert.match(await page.text(planCheck), new RegExp(strings.failed));
  page.result.labels = { plan_lint_reported: strings.reported, plan_lint_failed: strings.failed };
  await page.capture('02-live-events', out, eventLabel(failed.id));
  await page.activate(`${docket} .bottom-dock__toggle[aria-expanded="true"]`);

  await page.activate('.decision-inbox > button');
  await page.activate('[data-briefing-entry="true"]');
  for (const [name, warnings] of Object.entries({ mixed: 2, zero: 0, historical: 0, relinted: 1 })) {
    const row = `${briefing} [data-briefing-run="${runs[name]}"]`;
    const count = `${row} [data-briefing-count="plan_lint_warnings"]`;
    await page.wait(count);
    assert.equal(await page.text(`${count} dt`), strings.warnings, name);
    assert.equal(await page.text(`${count} dd`), String(warnings), name);
    assert.equal(await page.text(`${row} [data-briefing-count="other"] dd`), '0', name);
    page.result.briefing[name] = warnings;
  }
  await page.capture('03-briefing', out, `${briefing} [data-briefing-run="${runs.mixed}"] [data-briefing-count="plan_lint_warnings"]`);
  await page.activate(`${briefing} .overnight-briefing__header-actions button[aria-label]`);

  await show('zero', [0, 0, 0]);
  assert.deepEqual(results.zero.notes, [strings.none]);
  assert.equal(await page.text(summary), undefined);
  await page.capture('04-zero-findings', out, planCheck);

  await show('historical', []);
  assert.deepEqual(results.historical.notes, [strings.historical]);
  assert.equal(await page.text(summary), undefined);
  await page.capture('05-historical', out, planCheck);

  await show('relinted', [1, 0, 0]);
  assert.deepEqual(results.relinted.notes, [strings.relinted]);
  results.relinted.groups = await findings(strings.checks.slice(0, 1), [['M1 · M1-T01', previewTest]]);
  assert(!(await page.text(planCheck)).includes(exportTest), 'Earlier findings are absent from the latest overview');
  await page.capture('06-latest-report', out, planCheck);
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
  const result = { ...scenario, overviews: {}, briefing: {}, screenshots: [], focus: [], taps: [], errors: [], passed: false };
  const server = start(process.env.P11_PYTHON ?? 'python', ['-B', '-m', 'tests.browser.p11_fixture', dist, caseDir],
    join(out, 'studio'), { env: { ...process.env, PYTHONPATH: join(repo, 'src') }, stdin: 'pipe' });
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
    if (process.env.P11_CHROME_NO_SANDBOX === '1') flags.push('--no-sandbox', '--in-process-gpu');
    const executable = process.env.P11_CHROME ?? (process.platform === 'win32'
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
    await page.send('Network.enable');
    await page.send('Page.bringToFront');
    const { locale, theme, width, height, touch } = scenario;
    await page.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: touch });
    await page.send('Emulation.setTouchEmulationEnabled', { enabled: touch, maxTouchPoints: touch ? 5 : 1 });
    await page.send('Emulation.setEmulatedMedia', { features: [
      { name: 'prefers-color-scheme', value: theme }, { name: 'prefers-reduced-motion', value: 'reduce' },
    ] });
    await page.send('Page.addScriptToEvaluateOnNewDocument', { source: expression(monitorLayout, locale, theme, surfaces, overview) });
    await walk(page, fixture, server, out);
    const { touches, ...viewport } = await page.read(() => ({ width: innerWidth, height: innerHeight,
      locale: document.documentElement.lang, theme: document.documentElement.dataset.theme, touches: navigator.maxTouchPoints }));
    assert.deepEqual(viewport, { width, height, locale, theme });
    if (touch) assert.equal(touches, 5, 'Chromium emulated touch input');
    result.viewport = { ...viewport, touches };
    result.layout = await page.read(() => window.p11Layout);
    assert(result.layout.samples > 0);
    for (const surface of surfaces) assert.equal(result.layout.widths[surface], 0, `${surface}: zero horizontal overflow`);
    assert(result.layout.maxPrimary <= 1, 'Overview: at most one primary action across the walkthrough');
    assert.deepEqual(result.errors, []);
    result.passed = true;
  } catch (error) {
    result.failure = error.stack;
    if (page && socket.readyState === WebSocket.OPEN) {
      result.debug = await page.read(() => ({ url: location.href, focus: document.activeElement?.outerHTML.slice(0, 400),
        text: document.body?.innerText.slice(-3000), layout: window.p11Layout })).catch(() => null);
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
