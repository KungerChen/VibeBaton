// Phase 9 CDP browser walkthrough. Run once per locale, theme and viewport.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const [runDir, locale, theme, viewport] = process.argv.slice(2);
const dimensions = { '1280x860': [1280, 860], '375x812': [375, 812] };
assert(runDir && ['en', 'zh'].includes(locale) && ['light', 'dark'].includes(theme) && dimensions[viewport],
  'Usage: node tests/browser/p9_walkthrough.mjs RUN_DIR en|zh light|dark 1280x860|375x812');
const [width, height] = dimensions[viewport];
const touch = width === 375;
const caseName = [locale, theme, viewport].join('-');
const fixture = readJson('server.json');
assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/);

const copy = locale === 'en' ? {
  append: 'Append missing sections', adopt: 'Adopt', download: 'Download .md', restore: 'Restore original',
  challenge: 'Challenge', diagnostic: 'Code content unverified',
  modal: 'Enable cross-review',
} : {
  append: '补齐缺失章节', adopt: '采用', download: '下载 .md', restore: '恢复原稿',
  challenge: '质疑', diagnostic: '代码内容未核实',
  modal: '开启交叉复核',
};

const select = {
  editor: '.guided-brainstorm__paste .rfc-step__markdown',
  actions: '.guided-brainstorm__paste .rfc-step__draft-tools',
  score: '.guided-brainstorm__paste .rfc-step__readiness-score',
  preview: '.guided-brainstorm__paste .rfc-step__preview-text',
  previewActions: '.guided-brainstorm__paste .rfc-step__preview .rfc-step__action',
  format: '.guided-brainstorm__paste .rfc-step__actions > button[aria-expanded]:first-child',
  formatStart: '.guided-brainstorm__paste .rfc-step__format-row button',
  formatModel: '.guided-brainstorm__paste .rfc-step__format-select',
  panel: '.guided-launch-bar__panel > label input[role="switch"]',
  cross: '.guided-launch-bar__cross-review [role="switch"]',
  modal: 'dialog[open] .cross-review-confirm',
  confirm: 'dialog[open] .cross-review-confirm__actions [data-primary="true"]',
  cancel: 'dialog[open] .cross-review-confirm__actions button:first-child',
  trace: '[data-panel="node"]:not([hidden]) .panel-trace',
  edge: '.guided-workbench__canvas .react-flow__edge[tabindex="0"]',
  specialist: '.guided-workbench__canvas .react-flow__node[data-id="live-panel-specialist-seat_2"]',
  synthesizer: '.guided-workbench__canvas .react-flow__node[data-id="live-panel-synthesizer"]',
};

const keyCodes = { Tab: 9, Enter: 13, Escape: 27, Space: 32 };
const downloads = mkdtempSync(resolve(runDir, 'downloads-'));
const output = new URL('../../docs/assets/p9/', import.meta.url);
const result = { caseName, checkpoints: [], focus: [], requests: [], screenshots: [], errors: [] };
mkdirSync(output, { recursive: true });

function readJson(name) {
  return JSON.parse(readFileSync(join(runDir, name), 'utf8'));
}

async function until(check, label, limit = 10000) {
  const deadline = Date.now() + limit;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await delay(100);
  }
  throw new Error('Timed out waiting for ' + label);
}

function target(selector, label) {
  return 'Array.from(document.querySelectorAll(' + JSON.stringify(selector) + ')).find(el => ' +
    'el.getClientRects().length && getComputedStyle(el).visibility === "visible"' +
    (label ? ' && el.textContent.trim() === ' + JSON.stringify(label) : '') + ')';
}

function textOf(selector) {
  return '(' + target(selector) + ')?.textContent.trim()';
}

class Cdp {
  constructor(socket) {
    this.socket = socket;
    this.next = 1;
    this.pending = new Map();
    this.events = new Map();
    socket.addEventListener('message', ({ data }) => {
      const message = JSON.parse(data);
      if (message.id) {
        const pending = this.pending.get(message.id);
        if (!pending) return;
        this.pending.delete(message.id);
        clearTimeout(pending.timer);
        if (message.error) pending.reject(new Error(message.error.message));
        else pending.resolve(message.result);
      } else {
        this.events.get(message.method)?.(message.params);
      }
    });
  }

  static async connect(url) {
    const socket = new WebSocket(url);
    const cdp = new Cdp(socket);
    await until(() => socket.readyState !== WebSocket.CONNECTING, 'DevTools WebSocket', 5000);
    assert.equal(socket.readyState, WebSocket.OPEN, 'DevTools WebSocket failed to open');
    return cdp;
  }

  send(method, params = {}) {
    const id = this.next++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error('DevTools timeout: ' + method));
      }, 12000);
      this.pending.set(id, { timer, resolve, reject });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }

  async eval(expression) {
    const { result: value, exceptionDetails } = await this.send('Runtime.evaluate', {
      expression, returnByValue: true, awaitPromise: true,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
    return value.value;
  }

  wait(expression, label = expression, limit) {
    return until(() => this.eval(expression), label, limit);
  }

  async key(code, modifiers = 0) {
    const key = code === 'Space' ? ' ' : code;
    const event = { key, code, modifiers, windowsVirtualKeyCode: keyCodes[code] };
    const character = code === 'Enter' ? '\r' : code === 'Space' ? ' ' : '';
    await this.send('Input.dispatchKeyEvent', {
      ...event, type: character ? 'keyDown' : 'rawKeyDown', text: character,
    });
    await this.send('Input.dispatchKeyEvent', { ...event, type: 'keyUp' });
  }

  async recordFocus(step) {
    const focused = await this.eval('(' + readFocus.toString() + ')()');
    if (!focused) return;
    const unfocusedStroke = result.unfocusedEdges?.[focused.id];
    if (unfocusedStroke && focused.edgeStroke) {
      const [color, width, dash] = focused.edgeStroke;
      const [baseColor, baseWidth, baseDash] = unfocusedStroke;
      focused.visible ||= focused.focusVisible && focused.onScreen && focused.unobscured
        && color !== 'none' && parseFloat(width) >= 3 && dash === baseDash
        && (color !== baseColor || parseFloat(width) > parseFloat(baseWidth));
    }
    result.focus.push({ step, ...focused });
    return focused;
  }

  async focus(selector, label) {
    const element = target(selector, label);
    const description = label ?? selector;
    await this.wait('Boolean((' + element + ') && !(' + element + ').disabled)', description);
    if (touch) {
      let point;
      try {
        point = await this.eval('(' + pointForTouch.toString() + ')(' + element + ')');
      } catch (error) {
        throw new Error('Cannot reach ' + description + ' by touch: ' + error.message);
      }
      await this.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
      await this.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      return;
    }
    for (let count = 0; count < 125; count++) {
      if (await this.eval('document.activeElement === (' + element + ')')) {
        await this.recordFocus(description);
        return;
      }
      await this.key('Tab');
      await this.recordFocus(description);
    }
    throw new Error('Tab could not reach ' + description);
  }

  async activate(selector, label, key = 'Enter') {
    await this.focus(selector, label);
    if (!touch) await this.key(key);
  }

  async screenshot(flow, focusedEdge) {
    const name = [flow, caseName].join('-') + '.png';
    await delay(200);
    if (focusedEdge) await this.focus(focusedEdge);
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    if (focusedEdge) {
      const selector = JSON.stringify(`${focusedEdge}:focus-visible`);
      assert(await this.eval(`document.activeElement.matches(${selector})`), `${name} lost focus during capture`);
    }
    const png = Buffer.from(data, 'base64');
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [width, height], name);
    writeFileSync(new URL(name, output), png);
    result.screenshots.push(name);
  }

  async check(step) {
    const sizes = await this.eval('(' + readWidths.toString() + ')()');
    assert.equal(sizes.locale, locale);
    assert.equal(sizes.theme, theme);
    assert.deepEqual(sizes.viewport, [width, height]);
    if (touch) assert(sizes.touchPoints > 0, 'touch emulation');
    result.checkpoints.push({ step, ...sizes });
  }
}

function readFocus() {
  const node = document.activeElement;
  if (!node || node === document.body || node === document.documentElement) return null;
  const css = getComputedStyle(node);
  const bounds = node.getBoundingClientRect();
  const name = node.getAttribute('aria-label') ?? node.getAttribute('title') ??
    node.labels?.[0]?.textContent ?? node.textContent;
  const outline = !['none', 'hidden'].includes(css.outlineStyle) && parseFloat(css.outlineWidth) > 0
    && !['transparent', 'rgba(0, 0, 0, 0)'].includes(css.outlineColor);
  const ring = css.boxShadow.split(/,(?![^()]*\))/).some(shadow =>
    /\s0px 0px 0px [1-9]\d*(?:\.\d+)?px/.test(shadow) &&
    !/^\s*rgba?\([^)]*,\s*0\)/.test(shadow) && !shadow.includes('transparent'),
  );
  const path = node.matches('.react-flow__edge') && node.querySelector('.react-flow__edge-path');
  const onScreen = (path || (bounds.width > 0 && bounds.height > 0)) &&
    bounds.right > 0 && bounds.bottom > 0 && bounds.left < innerWidth && bounds.top < innerHeight;
  const transform = path && path.getScreenCTM();
  const length = transform ? path.getTotalLength() : 0;
  // Sample along the curve so a dash gap cannot hide the indicator from the hit test.
  const points = transform ? Array.from({ length: 36 }, (_, i) => (i + 1) / 37) : [0.2, 0.5, 0.8];
  const unobscured = points.some(ratio => {
    if (transform) {
      const point = path.getPointAtLength(length * ratio).matrixTransform(transform);
      // Adjacent edges have wide, transparent hit areas that can overlap the painted stroke.
      const painted = document.elementsFromPoint(point.x, point.y).find(
        element => !element.classList.contains('react-flow__edge-interaction'),
      );
      return Boolean(painted && node.contains(painted));
    }
    if (node instanceof SVGElement) return !path;
    const x = bounds.left + bounds.width * ratio;
    const y = bounds.top + bounds.height * ratio;
    return node.contains(document.elementFromPoint(x, y));
  });
  const stroke = path && getComputedStyle(path);
  return {
    name: (name ?? '').trim().replace(/\s+/g, ' ').slice(0, 95),
    tag: node.tagName, className: node.getAttribute('class') ?? '', id: node.getAttribute('data-id'),
    focusVisible: node.matches(':focus-visible'), outline: [css.outlineStyle, css.outlineWidth, css.outlineColor],
    boxShadow: css.boxShadow, onScreen, unobscured,
    edgeStroke: stroke ? [stroke.stroke, stroke.strokeWidth, stroke.strokeDasharray] : null,
    visible: node.matches(':focus-visible') && onScreen && unobscured && (outline || ring),
  };
}

function pointForTouch(element) {
  element.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
  const box = element.getBoundingClientRect();
  const x = (Math.max(0, box.left) + Math.min(box.right, innerWidth)) / 2;
  const y = (Math.max(0, box.top) + Math.min(box.bottom, innerHeight)) / 2;
  if (!element.contains(document.elementFromPoint(x, y))) {
    throw new Error('target is occluded at ' + x + ', ' + y);
  }
  return { x, y };
}

function trackWidths(localeValue, themeValue) {
  localStorage.setItem('vibebaton.locale', localeValue);
  localStorage.setItem('vibebaton.theme', themeValue);
  window.p9Widths = { samples: 0, maxExcess: 0, firstExcess: null };
  function sample() {
    const root = document.documentElement;
    if (root?.clientWidth) {
      window.p9Widths.samples++;
      const excess = root.scrollWidth - root.clientWidth;
      window.p9Widths.maxExcess = Math.max(excess, window.p9Widths.maxExcess);
      if (excess > 0 && !window.p9Widths.firstExcess) {
        window.p9Widths.firstExcess = [root.scrollWidth, root.clientWidth];
      }
    }
    requestAnimationFrame(sample);
  }
  requestAnimationFrame(sample);
}

function readWidths() {
  const root = document.documentElement;
  return {
    clientWidth: root.clientWidth, scrollWidth: root.scrollWidth,
    viewport: [innerWidth, innerHeight], touchPoints: navigator.maxTouchPoints,
    locale: root.lang, theme: root.dataset.theme, ...window.p9Widths,
  };
}

async function walkDraft(cdp) {
  console.log(caseName, 'draft');
  await cdp.wait('document.readyState === "complete" && Boolean((' + target(select.editor) +
    ') && !(' + target(select.editor) + ').readOnly)', 'Guided Blueprint editor', 18000);
  await cdp.check('Blueprint');
  await cdp.focus(select.editor);
  await cdp.send('Input.insertText', { text: fixture.draft });
  const text = '(' + target(select.editor) + ')?.value';
  assert.equal(await cdp.eval(text), fixture.draft);
  await cdp.wait('Boolean(' + target(select.score) + ') && Boolean(' + target(select.actions) + ')',
    'low readiness');
  await cdp.check('Low readiness');

  await cdp.activate(select.actions + ' button', copy.append);
  const original = await cdp.wait('(' + text + '?.length > ' + fixture.draft.length + ') && ' + text,
    'appended missing sections');
  assert(original.startsWith(fixture.draft));
  assert.match(original, /## Architecture & Deliverables[\s\S]+## Verification & Acceptance Criteria/);
  await cdp.wait('Boolean(' + target(select.actions) + ')', 'draft remains below readiness');
  await cdp.check('Missing sections appended');

  await cdp.activate(select.format);
  if (!touch) await cdp.focus(select.formatModel);
  assert.match(await cdp.wait('(' + target(select.formatModel) + ')?.value', 'default model'), /^gemini_http:/);
  await cdp.activate(select.formatStart);
  await cdp.wait('Boolean(' + target('.rfc-step__format-elapsed') + ')', 'formatting timer');
  await cdp.check('Formatting');
  const preview = await cdp.wait('(' + target(select.preview) + ')?.textContent', 'model preview');
  assert.equal(await cdp.eval(text), original);
  const format = result.requests.find(({ path }) => path === '/api/rfc/format');
  assert.equal(format.body.markdown, original);
  assert.equal(format.body.locale, locale);
  await cdp.check('Model preview');

  async function adopt() {
    await cdp.activate(select.previewActions, copy.adopt);
    await cdp.wait(text + ' === ' + JSON.stringify(preview) + ' && !(' + target(select.actions) + ') && (' +
      textOf(select.score) + ')?.endsWith("100/100")', 'adopted ready draft');
  }
  await adopt();
  if (touch) {
    // Show the model preview, its actions, and the readiness receipt beneath the sticky header.
    await cdp.eval('(' + target(select.score) + ').scrollIntoView({block:"end", behavior:"instant"})');
  } else {
    await cdp.focus(select.previewActions, copy.download);
  }
  await cdp.check('Ready after adoption');
  await cdp.screenshot('draft-format');
  await cdp.activate(select.previewActions, copy.download);
  const download = await until(() => readdirSync(downloads).find(name => name.endsWith('.md')), 'Markdown download');
  assert.deepEqual(readFileSync(join(downloads, download)), Buffer.from(preview, 'utf8'));
  result.downloadBytes = Buffer.byteLength(preview, 'utf8');
  await cdp.check('Markdown downloaded');

  await cdp.activate(select.previewActions, copy.restore);
  await cdp.wait(text + ' === ' + JSON.stringify(original) + ' && Boolean(' + target(select.actions) + ')',
    'pre-adoption draft restored');
  await cdp.check('Original restored');
  await adopt();
  await cdp.check('Ready after re-adoption');
  assert.equal(result.requests.filter(({ path }) => path === '/api/rfc/format').length, 1);
  return preview;
}

async function walkPanel(cdp, preview) {
  console.log(caseName, 'panel');
  const reviewDraft = await cdp.eval('Boolean(' + target('.guided-brainstorm__review-draft') + ')');
  if (reviewDraft) await cdp.activate('.guided-brainstorm__review-draft');
  await cdp.wait('Boolean(' + target(select.panel) + ')', 'expert switch');
  const panelEnabled = await cdp.eval('(' + target(select.panel) + ').checked');
  if (panelEnabled !== true) await cdp.activate(select.panel, undefined, 'Space');
  const state = '(' + target(select.cross) + ')?.getAttribute("aria-checked")';
  const open = 'Boolean(' + target(select.modal) + ')';
  await cdp.wait(state + ' === "false"', 'cross-review initially off');
  await cdp.check('Panel launch card');

  await cdp.activate(select.cross, undefined, 'Space');
  await cdp.wait(open, 'cross-review confirmation dialog');
  if (!touch) await cdp.recordFocus('Cross-review dialog initial focus');
  assert.equal(await cdp.eval(textOf('dialog[open] h2')), copy.modal);
  assert.equal(await cdp.eval(state), 'false');
  assert.equal(result.requests.filter(({ path }) => path === '/api/runs/start').length, 0);
  const shown = await cdp.eval('Array.from(document.querySelectorAll("[data-cross-review-seat]"), ' +
    'e => [e.dataset.crossReviewSeat, e.querySelector("code").textContent])');
  const expected = fixture.expectedSnapshot;
  assert.deepEqual(shown, expected.seats.map(s => [s.id, s.provider + ':' + s.model + '@' + s.effort]));
  assert.equal(await cdp.eval(textOf('[data-cross-review-synthesizer]')),
    expected.synthesizer.provider + ':' + expected.synthesizer.model);
  assert.match(await cdp.eval(textOf('[data-cross-review-calls]')), /4\s*(?:->|→)\s*7/);
  await cdp.check('Cross-review confirmation');
  if (touch) await cdp.activate(select.cancel);
  else await cdp.key('Escape');
  await cdp.wait('!' + open + ' && ' + state + ' === "false"', 'cancel leaves cross-review off');
  await cdp.wait('document.activeElement === (' + target(select.cross) + ')', 'switch regains focus');
  if (!touch) await cdp.recordFocus('Cross-review focus restored on Escape');
  await cdp.check('Cross-review cancelled');
  await delay(2500);

  await cdp.activate(select.cross, undefined, 'Space');
  await cdp.wait(open, 'reopened cross-review confirmation dialog');
  if (!touch) await cdp.recordFocus('Reopened cross-review dialog initial focus');
  if (!touch) await cdp.focus(select.confirm);
  await cdp.screenshot('cross-confirm');
  await cdp.activate(select.confirm);
  await cdp.wait('!' + open + ' && ' + state + ' === "true"', 'cross-review confirmed');
  await cdp.wait('document.activeElement === (' + target(select.cross) + ')', 'switch regains focus on confirmation');
  if (!touch) await cdp.recordFocus('Cross-review focus restored on confirm');
  await cdp.check('Cross-review enabled');
  await delay(2500);

  await cdp.activate('.guided-launch-bar__launch');
  await cdp.wait('Boolean(' + target('.guided-launch-bar__confirm-start') + ')', 'build confirmation');
  await cdp.check('Build confirmation');
  await cdp.activate('.guided-launch-bar__confirm-start');
  await delay(2200);
  const panel = await until(() => existsSync(join(runDir, 'panel.json')) && readJson('panel.json'), 'panel dispatch', 16000);
  assert(!panel.error, panel.error);
  assert.equal(panel.enabled, true);
  assert.equal(panel.formatCalls, 1);
  assert.deepEqual(panel.snapshot, expected);
  assert.deepEqual(panel.dispatches.slice(0, 3).sort(), ['panel_seat_1', 'panel_seat_2', 'panel_seat_3']);
  assert.deepEqual(panel.dispatches.slice(3, 6).sort(),
    ['panel-cross-review-1', 'panel-cross-review-2', 'panel-cross-review-3']);
  assert.deepEqual(panel.dispatches.slice(6), ['panel_synthesizer']);
  const launch = result.requests.filter(({ path }) => path === '/api/runs/start');
  assert.equal(launch.length, 1);
  assert.equal(launch[0].body.mode, 'panel');
  assert.equal(launch[0].body.cross_review, true);
  assert.equal(launch[0].body.rfc_markdown, preview);
  assert.deepEqual(launch[0].body.cross_review_snapshot, expected);
  result.panel = panel;
  await cdp.check('Panel dispatched');
  await cdp.wait('Boolean(' + target(select.specialist) + ')', 'live panel nodes');
  if (!touch) {
    result.unfocusedEdges = await cdp.eval(`Object.fromEntries(
      Array.from(document.querySelectorAll(${JSON.stringify(select.edge)}), element => {
        const path = getComputedStyle(element.querySelector('.react-flow__edge-path'));
        return [element.dataset.id, [path.stroke, path.strokeWidth, path.strokeDasharray]];
      })
    )`);
    const ids = Object.keys(result.unfocusedEdges);
    assert.equal(ids.length, 5, 'live panel fixture must have five focusable edges');
    for (const [index, id] of ids.entries()) {
      const edge = `${select.edge}[data-id=${JSON.stringify(id)}]`;
      if (index === 2) await cdp.screenshot('canvas-edge-focus', edge);
      else await cdp.focus(edge);
    }
  }

  await cdp.activate(select.specialist);
  const challenged = select.trace + ' [data-proposal-id="seat_2-R2"]';
  const pathOnly = select.trace + ' [data-proposal-id="seat_2-R1"]';
  await cdp.wait('Boolean(' + target(challenged + ' .panel-trace__review-evidence') + ')', 'specialist challenge');
  assert.equal(await cdp.eval(textOf(challenged + ' .panel-trace__review-verdict')), copy.challenge);
  assert.match(await cdp.eval(textOf(challenged + ' .panel-trace__review')), /gemini-4-carbon/i);
  assert((await cdp.eval(textOf(challenged + ' .panel-trace__review-evidence'))).includes(fixture.clause));
  assert((await cdp.eval(textOf(pathOnly + ' .panel-trace__diagnostics'))).includes(copy.diagnostic));
  assert.deepEqual(await cdp.eval('Array.from(document.querySelectorAll(' +
    JSON.stringify(select.trace + ' [data-proposal-id]') + '), e => e.dataset.proposalId)'),
  ['seat_2-R2', 'seat_2-R1']);
  const outcome = '(()=> { const proposal = ' + target(challenged) +
    '; return proposal.closest(".panel-trace__proposal-block").querySelector(".panel-trace__outcomes").textContent; })()';
  assert((await cdp.eval(outcome)).includes(fixture.reason));
  await cdp.check('Specialist challenge, evidence and separate verdict');
  if (touch) {
    // Bring the drawer into the viewport after selecting its canvas node.
    await cdp.eval('(' + target(challenged) + ').scrollIntoView({block:"center", behavior:"instant"})');
  }
  await cdp.screenshot('cross-review');

  await cdp.activate(select.synthesizer);
  await cdp.wait('(' + textOf(select.trace) + ')?.includes(' + JSON.stringify(fixture.verdict) + ')',
    'synthesizer verdict in its own drawer');
  await cdp.check('Synthesizer drawer');
}

const profile = mkdtempSync(resolve(runDir, 'chrome-'));
const args = [
  '--headless=new', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
  '--no-first-run', '--no-default-browser-check', '--disable-sync', '--remote-debugging-port=0',
  '--user-data-dir=' + profile, 'about:blank',
];
// This opt-in is for the isolated loopback fixture on restricted Windows hosts.
if (process.env.P9_CHROME_NO_SANDBOX === '1') args.unshift('--no-sandbox', '--in-process-gpu');
const browserPath = process.env.P9_CHROME ?? 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const chrome = spawn(browserPath, args, { windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'] });
let stderr = '';
chrome.stderr.setEncoding('utf8').on('data', chunk => { stderr = (stderr + chunk).slice(-12000); });
chrome.on('error', error => { stderr += '\n' + error.message; });
let page, browser;

try {
  const portFile = join(profile, 'DevToolsActivePort');
  const port = await until(() => existsSync(portFile) && readFileSync(portFile, 'utf8').split('\n')[0].trim(),
    'isolated Chromium DevTools port');
  const devtools = 'http://127.0.0.1:' + port;
  const browserInfo = await (await fetch(devtools + '/json/version', { signal: AbortSignal.timeout(3000) })).json();
  result.browser = browserInfo.Browser;
  browser = await Cdp.connect(browserInfo.webSocketDebuggerUrl);
  await browser.send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: downloads });
  const tabs = await (await fetch(devtools + '/json/list', { signal: AbortSignal.timeout(3000) })).json();
  page = await Cdp.connect(tabs.find(tab => tab.type === 'page').webSocketDebuggerUrl);
  page.events.set('Runtime.exceptionThrown', ({ exceptionDetails }) => {
    result.errors.push(exceptionDetails.exception?.description ?? exceptionDetails.text);
  });
  page.events.set('Network.requestWillBeSent', ({ request }) => {
    const path = new URL(request.url).pathname;
    if (request.method === 'POST' && ['/api/rfc/format', '/api/runs/start'].includes(path)) {
      result.requests.push({ path, body: JSON.parse(request.postData) });
    }
  });

  await page.send('Page.enable');
  await page.send('Runtime.enable');
  await page.send('Network.enable');
  await page.send('Page.bringToFront');
  await page.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: touch });
  await page.send('Emulation.setTouchEmulationEnabled', { enabled: touch, maxTouchPoints: touch ? 5 : 1 });
  await page.send('Emulation.setEmulatedMedia', { features: [
    { name: 'prefers-color-scheme', value: theme }, { name: 'prefers-reduced-motion', value: 'reduce' },
  ] });
  await page.send('Page.addScriptToEvaluateOnNewDocument', {
    source: '(' + trackWidths.toString() + ')(' + [locale, theme].map(x => JSON.stringify(x)).join(',') + ')',
  });
  await page.send('Page.navigate', { url: fixture.origin + '/#/blueprint' });
  const preview = await walkDraft(page);
  await walkPanel(page, preview);
  result.flowComplete = true;
  result.widths = await page.eval('(' + readWidths.toString() + ')()');
  assert.equal(result.widths.maxExcess, 0, 'horizontal root overflow');
  const missingFocus = result.focus.filter(record => !record.visible).map(record => record.id ?? record.name);
  assert.deepEqual(missingFocus, [], 'keyboard focus indicator not visible on every tab stop');
  assert.deepEqual(result.errors, []);
} catch (error) {
  result.failure = error.stack;
  if (page?.socket.readyState === WebSocket.OPEN) {
    try {
      result.debug = await page.eval('({url: location.href, active: document.activeElement?.outerHTML.slice(0, 400), text: document.body.innerText.slice(-4400)})');
      result.widths = await page.eval('(' + readWidths.toString() + ')()');
    } catch { /* Keep the original browser failure. */ }
  }
  console.error(error.message);
  console.error(stderr.split('\n').filter(line => /FATAL|exited unexpectedly/i.test(line)).slice(-5).join('\n'));
  process.exitCode = 1;
} finally {
  writeFileSync(join(runDir, 'result.json'), JSON.stringify(result, null, 2));
  console.log(caseName, result.checkpoints.length + ' checkpoints,', result.focus.length + ' focus observations,',
    result.screenshots.length + ' screenshots; evidence in ' + runDir);
  page?.socket.close();
  browser?.socket.close();
  chrome.kill();
}
