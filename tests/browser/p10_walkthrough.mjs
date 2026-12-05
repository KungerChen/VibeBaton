// Build Studio first, then run: node tests/browser/p10_walkthrough.mjs DIST OUTPUT [CASE]
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const [distArg, outputArg, only] = process.argv.slice(2);
assert(distArg && outputArg, 'Usage: node tests/browser/p10_walkthrough.mjs DIST OUTPUT [en-light-1280x860]');
const repo = fileURLToPath(new URL('../../', import.meta.url));
const outputDir = resolve(outputArg);
const dist = resolve(distArg);
const cases = ['en', 'zh'].flatMap(locale => ['light', 'dark'].flatMap(theme => [1280, 375].map(width => ({
  locale, theme, width, height: width === 375 ? 812 : 860, touch: width === 375,
})))).map(test => ({ ...test, name: `${test.locale}-${test.theme}-${test.width}x${test.height}` }));
assert(!only || cases.some(test => test.name === only), `Unknown fixture case ${only}`);
const gateKeys = ['task_scope_amendment', 'milestone_amendment', 'milestone_signoff', 'final_merge'];
const select = {
  settings: 'button[data-settings-trigger]', project: '[data-settings-nav="project"]', closeSettings: '[data-settings-close]',
  projectPolicy: 'fieldset[data-approval-policy]',
  editor: '.guided-brainstorm__paste .rfc-step__markdown',
  launchPolicy: '.guided-launch-bar__policy', launch: '.guided-launch-bar__launch',
  confirm: '.guided-launch-bar__confirm-start',
  changeRunPolicy: '.context-drawer__policy > button', runPolicy: '.context-drawer__policy-editor',
  runDecision: '.run-decision', taskDecision: '.guided-decision',
  sameKind: '.guided-decision__auto-approve input',
  inbox: '.decision-inbox > button', briefingEntry: '[data-briefing-entry]', briefing: 'dialog[data-briefing-dialog][open]',
  signoff: '.guided-sign-off',
};

function json(path) {
  return JSON.parse(readFileSync(path, 'utf8'));
}

async function until(check, label, timeout = 20000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await delay(100);
  }
  throw new Error(`Timed out waiting for ${label}`);
}

const expression = (fn, ...args) => `(${fn.toString()})(${args.map(value => JSON.stringify(value)).join(',')})`;

function element(selector) {
  return Array.from(document.querySelectorAll(selector)).find(node =>
    node.getClientRects().length && getComputedStyle(node).visibility === 'visible' && !node.closest('[hidden]'));
}

function readFocus() {
  const node = document.activeElement;
  const style = getComputedStyle(node);
  const box = node.getBoundingClientRect();
  const x = (Math.max(0, box.left) + Math.min(innerWidth, box.right)) / 2;
  const y = (Math.max(0, box.top) + Math.min(innerHeight, box.bottom)) / 2;
  const outline = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0
    && !['transparent', 'rgba(0, 0, 0, 0)'].includes(style.outlineColor);
  const shadowRing = style.boxShadow.split(/,(?![^()]*\))/).some(shadow =>
    /0px 0px 0px [1-9]\d*(?:\.\d+)?px/.test(shadow) && !/rgba\([^)]*,\s*0\)/.test(shadow));
  return {
    visible: node.matches(':focus-visible') && (outline || shadowRing) && node.contains(document.elementFromPoint(x, y)),
    name: (node.getAttribute('aria-label') || node.labels?.[0]?.textContent || node.textContent).trim().slice(0, 100),
    outline: [style.outlineStyle, style.outlineWidth, style.outlineColor], shadow: style.boxShadow,
  };
}

function pointForTouch(selector) {
  const node = Array.from(document.querySelectorAll(selector)).find(el => el.getClientRects().length);
  node.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
  const box = node.getBoundingClientRect();
  const x = (Math.max(0, box.left) + Math.min(innerWidth, box.right)) / 2;
  const y = (Math.max(0, box.top) + Math.min(innerHeight, box.bottom)) / 2;
  if (!node.contains(document.elementFromPoint(x, y))) throw new Error(`Touch target is occluded: ${selector}`);
  return { x, y };
}

function trackWidths(locale, theme) {
  localStorage.setItem('vibebaton.locale', locale);
  localStorage.setItem('vibebaton.theme', theme);
  const scopes = [
    '[data-settings-centre]', '[data-approval-policy]', '.guided-launch-bar', '.guided-launch-bar__confirm',
    '.context-drawer', '.guided-decision', '[data-briefing-dialog][open]', '.overnight-briefing__body',
    '.guided-sign-off', '.approval-activity',
  ];
  window.p10Widths = { samples: 0, maxExcess: 0, bySurface: {} };
  function sample() {
    const root = document.documentElement;
    if (root?.clientWidth) {
      window.p10Widths.samples++;
      window.p10Widths.maxExcess = Math.max(window.p10Widths.maxExcess, root.scrollWidth - root.clientWidth);
      for (const selector of scopes) {
        for (const node of document.querySelectorAll(selector)) {
          if (!node.clientWidth || !node.getClientRects().length || node.closest('[hidden]')) continue;
          window.p10Widths.bySurface[selector] = Math.max(window.p10Widths.bySurface[selector] ?? 0,
            node.scrollWidth - node.clientWidth);
        }
      }
    }
    requestAnimationFrame(sample);
  }
  requestAnimationFrame(sample);
}

class BrowserPage {
  constructor(socket, scenario, result) {
    this.socket = socket;
    this.scenario = scenario;
    this.result = result;
    this.next = 0;
    this.pending = new Map();
    socket.addEventListener('message', ({ data }) => {
      const message = JSON.parse(data);
      const request = this.pending.get(message.id);
      if (request) request(message);
      else if (message.method === 'Runtime.exceptionThrown') {
        const { exceptionDetails } = message.params;
        result.errors.push(exceptionDetails.exception?.description ?? exceptionDetails.text);
      } else if (message.method === 'Network.requestWillBeSent') {
        const { request, requestId } = message.params;
        const path = new URL(request.url).pathname;
        if (request.method === 'POST' && /(?:\/runs\/start|\/resolve|\/approval-policy|\/config\/roles)$/.test(path)) {
          result.requests.push({ requestId, path, body: JSON.parse(request.postData) });
        }
      } else if (message.method === 'Network.responseReceived') {
        const request = result.requests.find(row => row.requestId === message.params.requestId);
        if (request) request.status = message.params.response.status;
      }
    });
  }

  send(method, params = {}) {
    const id = ++this.next;
    return new Promise((done, fail) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        fail(new Error(`DevTools timed out: ${method}`));
      }, 15000);
      this.pending.set(id, message => {
        clearTimeout(timer);
        this.pending.delete(id);
        if (message.error) fail(new Error(message.error.message));
        else done(message.result);
      });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }

  async eval(source) {
    const { result, exceptionDetails } = await this.send('Runtime.evaluate', { expression: source, returnByValue: true });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
    return result.value;
  }

  target(selector) { return expression(element, selector); }

  wait(selector) {
    const target = this.target(selector);
    return until(() => this.eval(`Boolean((${target}) && !(${target}).disabled)`), selector);
  }

  async key(code) {
    const codes = { Tab: 9, Enter: 13, Space: 32, ArrowRight: 39 };
    const key = code === 'Space' ? ' ' : code;
    const text = code === 'Enter' ? '\r' : code === 'Space' ? ' ' : '';
    const fields = { key, code, windowsVirtualKeyCode: codes[code] };
    await this.send('Input.dispatchKeyEvent', { ...fields, type: text ? 'keyDown' : 'rawKeyDown', text });
    await this.send('Input.dispatchKeyEvent', { ...fields, type: 'keyUp' });
  }

  async focus(selector) {
    await this.wait(selector);
    const target = this.target(selector);
    for (let attempt = 0; attempt < 160; attempt++) {
      if (await this.eval(`document.activeElement === (${target})`)) {
        const state = await this.eval(expression(readFocus));
        if (state.visible) {
          this.result.focus.push({ selector, ...state });
          return;
        }
        // A previous tap can leave a control focused without keyboard focus-visible styling.
        if (!this.scenario.touch) assert.fail(`Missing focus ring on ${selector}: ${JSON.stringify(state)}`);
      }
      await this.key('Tab');
    }
    throw new Error(`Cannot reach ${selector} with a visible keyboard focus ring`);
  }

  async tap(selector) {
    await this.wait(selector);
    const point = await this.eval(expression(pointForTouch, selector));
    await this.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
    await this.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  }

  async activate(selector, key = 'Enter') {
    if (this.scenario.touch) await this.tap(selector);
    else {
      await this.focus(selector);
      await this.key(key);
    }
  }

  async preset(scope, name) {
    const group = `${scope} input[type="radio"]`;
    const selected = `${group}[value="${name}"]`;
    await this.wait(selected);
    if (this.scenario.touch) await this.tap(selected);
    else {
      await this.focus(`${group}:checked`);
      for (let turn = 0; turn < 3 && !await this.eval(`(${this.target(selected)}).checked`); turn++) {
        await this.key('ArrowRight');
      }
    }
    assert(await this.eval(`(${this.target(selected)}).checked`), `Preset ${name} was not selected`);
  }

  async checkpoint(name, out, focus, primarySurface) {
    if (focus) await this.focus(focus);
    if (primarySurface) {
      const primary = await this.eval(`(${this.target(primarySurface)}).querySelectorAll('button[data-primary="true"]').length`);
      assert.equal(primary, 1, `${name}: one primary action`);
    }
    const { width, height } = this.scenario;
    await delay(60);
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    if (focus) assert(await this.eval(`document.activeElement === (${this.target(focus)}) && (${expression(readFocus)}).visible`),
      `${name}: focus ring survived screenshot capture`);
    const png = Buffer.from(data, 'base64');
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [width, height]);
    const image = `${name}.png`;
    writeFileSync(join(out, image), png);
    this.result.screenshots.push(image);
    this.result.checkpoints.push(name);
  }
}

async function readApi(origin, path, method = 'GET') {
  const response = await fetch(origin + path, { method, signal: AbortSignal.timeout(5000) });
  assert(response.ok, `${method} ${path}: ${response.status}`);
  return response.json();
}

async function walk(page, fixture, out) {
  const { origin } = fixture;
  await readApi(origin, '/api/briefing/seen', 'POST');
  await page.send('Page.navigate', { url: `${origin}/#/blueprint` });

  await page.activate(select.settings);
  await page.activate(select.project);
  await page.preset(select.projectPolicy, 'final_gate_only');
  await page.activate(`${select.projectPolicy} button`);
  await until(async () => (await readApi(origin, '/api/config/roles')).policies.approval_policy.preset === 'final_gate_only',
    'the saved project policy');
  await page.checkpoint('01-project-default', out, `${select.projectPolicy} input:checked`);
  await page.activate(select.closeSettings);

  if (page.scenario.touch) await page.tap(select.editor);
  else await page.focus(select.editor);
  await page.send('Input.insertText', { text: fixture.rfc });
  await page.wait(`${select.launchPolicy}[data-approval-policy="final_gate_only"]`);
  await page.activate(`${select.launchPolicy} summary`);
  await page.preset(select.launchPolicy, 'step_by_step');
  await page.activate(select.launch);
  await page.wait('[data-approval-confirm-preset="step_by_step"]');
  assert.equal(await page.eval('document.querySelectorAll(".guided-launch-bar__confirm-gates li").length'), 4);
  await page.checkpoint('02-confirm-launch', out, select.confirm, '.guided-launch-bar');
  await page.activate(select.confirm);

  const waiting = await until(async () => {
    const value = await readApi(origin, '/api/runs/latest');
    return value.open_decisions.length === 3 && value;
  }, 'three typed decisions');
  const runId = waiting.run.id;
  const path = `/api/runs/${runId}`;
  const taskDecisions = fixture.sampleTasks.map(id => waiting.open_decisions.find(item => item.task_id === id));
  const milestone = waiting.open_decisions.find(item => item.task_id === null);
  assert.deepEqual(waiting.approval_policy, { gates: gateKeys, version: 1, preset: 'step_by_step' });
  assert.equal((await readApi(origin, '/api/config/roles')).policies.approval_policy.preset, 'final_gate_only');
  await page.checkpoint('03-task-decision', out, select.sameKind, '.context-drawer');

  await page.activate(select.changeRunPolicy);
  await page.activate(`${select.runPolicy} details > summary`);
  await page.activate(`${select.runPolicy} input[value="milestone_amendment"]`, 'Space');
  await page.activate(`${select.runPolicy} > button`);
  const apply = `${select.runDecision}[data-decision-kind="milestone_amendment"] button[data-primary="true"]`;
  await page.wait(apply);
  const switched = await readApi(origin, path);
  assert.equal(switched.run.status, 'WAITING_HUMAN');
  assert.deepEqual(switched.open_decisions, waiting.open_decisions);
  assert.equal(switched.approval_policy.version, 2);
  assert.deepEqual(switched.approval_policy.gates, gateKeys.filter(gate => gate !== 'milestone_amendment'));
  const applyText = page.scenario.locale === 'zh' ? /按新策略放行 1 项/ : /Apply new policy to 1 item/;
  assert.match(await page.eval(`(${page.target(apply)}).textContent`), applyText);
  await page.checkpoint('04-apply-run-policy', out, apply, '.context-drawer');
  await page.activate(apply);
  await page.wait(`${select.taskDecision}[data-decision-kind="task_scope_amendment"]`);
  await page.activate(`${select.taskDecision} input[value="approve"]`, 'Space');
  await page.activate(select.sameKind, 'Space');
  assert(await page.eval(`(${page.target(select.sameKind)}).checked`));
  await page.activate(`${select.taskDecision} button[data-primary="true"]`);

  await page.wait(select.signoff);
  const finished = await readApi(origin, path);
  assert.equal(finished.run.status, 'READY_FOR_FINAL_GATE');
  assert.deepEqual(finished.open_decisions, []);
  assert.deepEqual(finished.approval_policy.gates, ['milestone_signoff', 'final_merge']);
  const events = finished.events.map(event => ({ ...event, payload: JSON.parse(event.payload_json) }));
  const applied = events.find(event => event.payload.decision_id === milestone.decision_id && event.kind === 'human_decision');
  const human = events.find(event => event.payload.decision_id === taskDecisions[0].decision_id && event.kind === 'human_decision');
  const automatic = events.find(event => event.payload.decision_id === taskDecisions[1].decision_id && event.kind === 'auto_approved');
  assert.equal(applied.actor, 'engine');
  assert.equal(applied.payload.source, 'policy_apply');
  assert.equal(human.actor, 'human');
  assert.equal(automatic.actor, 'engine');
  const { scope_deferrals: deferrals } = await readApi(origin, `/api/briefing?run_id=${runId}`);
  const [deferral] = deferrals;
  assert.equal(deferrals.length, 1);
  assert.equal(deferral.source_task_id, fixture.workbookTask);
  assert.deepEqual(deferral.criterion_refs, ['2']);
  const receipt = events.find(event => event.id === deferral.gate_receipt_event_id);
  assert.equal(receipt.payload.command, fixture.workbookGate);
  assert.equal(receipt.payload.exit_code, 0);
  assert.equal(receipt.payload.scope, 'milestone');
  assert.equal(events.find(event => event.id === deferral.resolved_event_id).kind, 'scope_deferred_resolved');
  const { resolved_event_id, gate_receipt_event_id } = deferral;
  page.result.evidence = { runId, human: human.id, policyApplied: applied.id, autoApproved: automatic.id,
    deferralId: deferral.deferral_id, resolvedEventId: resolved_event_id, gateReceiptEventId: gate_receipt_event_id };

  const writes = page.result.requests;
  const launch = writes.filter(request => request.path === '/api/runs/start');
  assert.equal(launch.length, 1);
  assert.equal(launch[0].status, 201);
  assert.deepEqual(launch[0].body.approval_policy, gateKeys);
  assert.equal(writes.find(request => request.path.endsWith('/approval-policy')).body.expected_policy_version, 1);
  const resolutions = writes.filter(request => request.path.endsWith('/resolve'));
  assert.deepEqual(resolutions.map(({ body }) => body.decision_id), [milestone.decision_id, taskDecisions[0].decision_id]);
  assert(resolutions.every(({ body, status }) => body.expected_policy_version === 2 && body.idempotency_key && status === 200));
  assert.equal(resolutions[0].body.source, 'policy_apply');
  assert.equal(resolutions[1].body.auto_approve_same_kind, true);

  async function verifyProjection(scope, prefix) {
    const link = `${scope} [data-deferral-receipt="${gate_receipt_event_id}"]`;
    const row = `${scope} [data-scope-deferral][data-deferral-status="closed"]`;
    const details = `${scope} [data-milestone-receipt="${gate_receipt_event_id}"][open]`;
    const baseUrl = await page.eval('location.href');
    await page.wait(link);
    const counts = { human_approvals: 1, policy_auto_handled: 3, policy_updated: 3,
      auto_approved: 1, scope_deferred: 1, scope_deferred_resolved: 1, open_scope_deferrals: 0 };
    for (const [key, value] of Object.entries(counts)) {
      const selector = `${scope} [data-policy-count="${key}"] dd`;
      await page.wait(selector);
      assert.equal(await page.eval(`Number((${page.target(selector)}).textContent)`), value, `${scope} ${key}`);
    }
    assert.match(await page.eval(`(${page.target(row)}).textContent`), new RegExp(fixture.workbookTask));
    await page.checkpoint(`${prefix}-deferral`, out, link);
    await page.activate(link);
    await page.wait(details);
    assert.equal(await page.eval('location.href'), baseUrl);
    assert((await page.eval(`(${page.target(details)}).textContent`)).includes(fixture.workbookGate));
    await page.checkpoint(`${prefix}-receipt`, out, `${details} > summary`);
  }

  await page.activate(select.inbox);
  await page.activate(select.briefingEntry);
  await verifyProjection(select.briefing, '05-briefing');
  await page.activate(`${select.briefing} [data-briefing-open]`);
  await verifyProjection(select.signoff, '06-signoff');
}

function startProcess(executable, args, path, options = {}) {
  const child = spawn(executable, args, { cwd: repo, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true, ...options });
  child.stdout.pipe(createWriteStream(`${path}.stdout`));
  child.stderr.pipe(createWriteStream(`${path}.stderr`));
  child.on('error', error => { child.failure = error; });
  return child;
}

async function run(scenario) {
  const caseDir = join(outputDir, scenario.name);
  const out = join(caseDir, 'out');
  mkdirSync(caseDir, { recursive: true });
  mkdirSync(out);
  const result = { ...scenario, checkpoints: [], focus: [], screenshots: [], requests: [], errors: [] };
  const server = startProcess(process.env.P10_PYTHON ?? 'python', ['-B', '-m', 'tests.browser.p10_fixture', dist, caseDir, scenario.locale],
    join(out, 'studio'), { env: { ...process.env, PYTHONPATH: join(repo, 'src') } });
  let chrome;
  let page;
  try {
    const serverJson = join(caseDir, 'server.json');
    const fixture = await until(() => {
      if (server.failure || server.exitCode !== null) throw server.failure ?? new Error('Studio fixture exited');
      return existsSync(serverJson) && json(serverJson);
    }, 'the loopback Studio fixture');
    assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    const profile = join(caseDir, 'chromium');
    const flags = ['--headless=new', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
      '--disable-sync', '--no-first-run', '--no-default-browser-check', '--remote-debugging-port=0', `--user-data-dir=${profile}`];
    if (process.env.P10_CHROME_NO_SANDBOX === '1') flags.push('--no-sandbox', '--in-process-gpu');
    const browser = process.env.P10_CHROME ?? (process.platform === 'win32'
      ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'chromium');
    chrome = startProcess(browser, [...flags, 'about:blank'], join(out, 'chromium'));
    const portFile = join(profile, 'DevToolsActivePort');
    const port = await until(() => {
      if (chrome.failure || chrome.exitCode !== null) throw chrome.failure ?? new Error('Chromium exited');
      return existsSync(portFile) && readFileSync(portFile, 'utf8').split('\n')[0].trim();
    }, 'the isolated Chromium DevTools port');
    const devtools = `http://127.0.0.1:${port}`;
    result.browser = (await readApi(devtools, '/json/version')).Browser;
    const tabs = await readApi(devtools, '/json/list');
    const socket = new WebSocket(tabs.find(item => item.type === 'page').webSocketDebuggerUrl);
    await until(() => socket.readyState === WebSocket.OPEN, 'the browser connection');
    page = new BrowserPage(socket, scenario, result);
    await page.send('Page.enable');
    await page.send('Runtime.enable');
    await page.send('Network.enable');
    await page.send('Page.bringToFront');
    await page.send('Emulation.setDeviceMetricsOverride', { width: scenario.width, height: scenario.height,
      deviceScaleFactor: 1, mobile: scenario.touch });
    await page.send('Emulation.setTouchEmulationEnabled', { enabled: scenario.touch, maxTouchPoints: scenario.touch ? 5 : 1 });
    await page.send('Emulation.setEmulatedMedia', { features: [
      { name: 'prefers-color-scheme', value: scenario.theme }, { name: 'prefers-reduced-motion', value: 'reduce' },
    ] });
    await page.send('Page.addScriptToEvaluateOnNewDocument', { source: expression(trackWidths, scenario.locale, scenario.theme) });
    await walk(page, fixture, out);
    const dimensions = await page.eval(`({ width: innerWidth, height: innerHeight,
      locale: document.documentElement.lang, theme: document.documentElement.dataset.theme })`);
    assert.deepEqual(dimensions, { width: scenario.width, height: scenario.height,
      locale: scenario.locale, theme: scenario.theme });
    const touches = await page.eval('navigator.maxTouchPoints');
    if (scenario.touch) assert.equal(touches, 5, 'Chromium emulated touch input');
    result.viewport = { ...dimensions, touches };
    result.widths = await page.eval('window.p10Widths');
    assert.equal(result.widths.maxExcess, 0, 'horizontal document overflow');
    assert.deepEqual(Object.entries(result.widths.bySurface).filter(([, excess]) => excess > 0), [], 'horizontal surface overflow');
    assert.deepEqual(result.errors, []);
    result.passed = true;
  } catch (error) {
    result.failure = error.stack;
    if (page?.socket.readyState === WebSocket.OPEN) {
      result.debug = await page.eval(`({ url: location.href, focus: document.activeElement?.outerHTML.slice(0, 400),
        text: document.body?.innerText.slice(-3800), widths: window.p10Widths })`).catch(() => null);
    }
    const engine = join(caseDir, 'engine.json');
    if (existsSync(engine)) result.engine = json(engine);
    process.exitCode = 1;
  } finally {
    page?.socket.close();
    chrome?.kill();
    server.kill();
    writeFileSync(join(out, 'result.json'), JSON.stringify(result, null, 2));
    console.log(`${scenario.name} ${result.passed ? 'PASS' : 'FAIL'}, ${result.screenshots.length} screenshots in ${out}`);
    if (result.failure) console.error(result.failure);
  }
  return result;
}

const matrix = [];
for (const scenario of cases.filter(test => !only || test.name === only)) matrix.push(await run(scenario));
writeFileSync(join(outputDir, 'matrix.json'), JSON.stringify(matrix, null, 2));
