import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, delimiter, dirname, join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const repo = fileURLToPath(new URL('../../', import.meta.url));
export const cases = ['en', 'zh'].flatMap(locale => ['light', 'dark'].flatMap(theme =>
  [{ width: 1280, height: 860, touch: false }, { width: 375, height: 812, touch: true }]
    .map(viewport => ({ locale, theme, ...viewport, name: `${locale}-${theme}-${viewport.width}x${viewport.height}` }))));
const expression = (fn, ...args) => `(${fn.toString()})(${args.map(value => JSON.stringify(value)).join(',')})`;
export const readJson = file => JSON.parse(readFileSync(file, 'utf8'));

export function poller(phase) {
  const legacy = phase < 14;
  return async function until(check, label, timeout = legacy ? 20000 : 15000) {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      const value = await check();
      if (value) return value;
      await delay(legacy ? 100 : 50);
    }
    throw new Error(`Timed out waiting for ${label}`);
  };
}

function monitorPage(locale, theme, { phase, boxes, surfaces, overview, panel, primary }) {
  localStorage.setItem('vibebaton.locale', locale);
  localStorage.setItem('vibebaton.theme', theme);
  const widths = {};
  const layout = window[`p${phase}Layout`] = phase < 14 ? { samples: 0, widths } : { samples: 0, overflow: widths };
  if (phase !== 13) layout.maxPrimary = phase === 15 ? {} : 0;
  if (phase === 13) {
    const shortcut = window.p13Shortcut = { seen: 0, prevented: false };
    window.addEventListener('keydown', (event) => {
      if (event.key === '/' && (event.ctrlKey || event.metaKey) && !event.altKey) {
        shortcut.seen += 1;
        // The app handles Ctrl+/ in the same capture phase, so read the final state afterwards.
        setTimeout(() => { shortcut.prevented = event.defaultPrevented; }, 0);
      }
    }, true);
  }
  const visible = node => node.getClientRects().length && getComputedStyle(node).visibility === 'visible';
  function sample() {
    layout.samples += 1;
    for (const selector of boxes) {
      for (const node of document.querySelectorAll(selector)) {
        if (!node.clientWidth || !(phase === 15 ? visible(node) : node.getClientRects().length)) continue;
        widths[selector] = Math.max(widths[selector] ?? 0, node.scrollWidth - node.clientWidth);
      }
    }
    if (phase === 11) {
      const root = document.querySelector(overview);
      if (root?.getClientRects().length) {
        layout.maxPrimary = Math.max(layout.maxPrimary, root.querySelectorAll('[data-primary="true"]').length);
      }
    } else if (phase === 14) {
      const count = document.querySelectorAll(`${panel} ${primary}`).length;
      layout.maxPrimary = Math.max(layout.maxPrimary, count);
    } else if (phase === 15) {
      for (const selector of surfaces) {
        for (const node of document.querySelectorAll(selector)) {
          if (!visible(node)) continue;
          const primary = Array.from(node.querySelectorAll('[data-primary="true"]')).filter(visible);
          layout.maxPrimary[selector] = Math.max(layout.maxPrimary[selector] ?? 0, primary.length);
        }
      }
    }
    requestAnimationFrame(sample);
  }
  requestAnimationFrame(sample);
}

export function focusState(selector, auto) {
  const node = document.querySelector(selector);
  if (document.activeElement !== node) return null;
  const style = getComputedStyle(node);
  const outline = style.outlineStyle !== 'none'
    && ((auto && style.outlineStyle === 'auto') || parseFloat(style.outlineWidth) > 0)
    && !['transparent', 'rgba(0, 0, 0, 0)'].includes(style.outlineColor);
  const shadow = /0px 0px 0px [1-9]\d*(?:\.\d+)?px/.test(style.boxShadow);
  const box = node.getBoundingClientRect();
  const x = (Math.max(0, box.left) + Math.min(innerWidth, box.right)) / 2;
  const y = (Math.max(0, box.top) + Math.min(innerHeight, box.bottom)) / 2;
  return {
    visible: node.matches(':focus-visible') && (outline || shadow) && node.contains(document.elementFromPoint(x, y)),
    label: (node.getAttribute('aria-label') || (auto ? node.innerText || '' : node.innerText)).trim(),
  };
}

export async function viewport(page, scenario) {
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

export class Page {
  constructor(socket, result, directory, phase) {
    this.phase = phase;
    this.until = poller(phase);
    this.navigations = [];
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
      if (phase === 14) {
        if (message.method === 'Page.navigatedWithinDocument') this.navigations.push(message.params.url);
        if (message.method === 'Page.frameNavigated' && !message.params.frame.parentId) {
          this.navigations.push(message.params.frame.url);
        }
      }
      if (phase === 11 && message.method === 'Network.eventSourceMessageReceived' && message.params.eventName === 'event') {
        const { id, kind, run_id } = JSON.parse(message.params.data);
        if (kind === 'plan_lint_failed') result.streamFailure = { id, kind, runId: run_id };
      }
    });
  }

  send(method, params = {}) {
    const id = ++this.nextId;
    return new Promise((resolveResponse, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`DevTools timed out: ${method}`));
      }, { 11: 10000, 13: 15000 }[this.phase] ?? 5000);
      this.pending.set(id, response => {
        clearTimeout(timer);
        this.pending.delete(id);
        if (response.error) reject(new Error(this.phase < 14 ? response.error.message : `${method}: ${response.error.message}`));
        else resolveResponse(response.result);
      });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }

  async read(fn, ...args) {
    const { result, exceptionDetails } = await this.send('Runtime.evaluate', {
      expression: expression(fn, ...args), returnByValue: true, awaitPromise: this.phase !== 11,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
    return result.value;
  }

  wait(selector) {
    return this.until(() => this.read((value, legacy) => {
      const node = document.querySelector(value);
      return Boolean(node?.getClientRects().length && !(legacy ? node.disabled : node.matches(':disabled')));
    }, selector, this.phase < 14), selector);
  }

  text(selector) {
    return this.read(value => document.querySelector(value)?.innerText.trim(), selector);
  }

  async key(code, options = {}) {
    const { ctrl, alt, shift, meta, text } = options;
    const virtual = { Tab: 9, Enter: 13, Escape: 27, Slash: 191, KeyK: 75, ArrowDown: 40, ArrowRight: 39, a: 65 }[code];
    assert(virtual, `Unsupported key ${code}`);
    const key = code === 'Slash' ? '/' : code === 'KeyK' ? 'k' : code;
    const fields = { key, code: key === 'a' ? 'KeyA' : code, windowsVirtualKeyCode: virtual };
    if (this.phase !== 11) fields.nativeVirtualKeyCode = virtual;
    if (this.phase === 13) {
      fields.modifiers = (alt ? 1 : 0) | (ctrl ? 2 : 0) | (meta ? 4 : 0) | (shift ? 8 : 0);
    }
    if (this.phase === 15) fields.modifiers = typeof options === 'number' ? options : 0;
    const character = text ?? (code === 'Enter' ? '\r' : undefined);
    await this.send('Input.dispatchKeyEvent', character === undefined
      ? { ...fields, type: 'rawKeyDown' }
      : { ...fields, type: 'keyDown', text: character });
    await this.send('Input.dispatchKeyEvent', { ...fields, type: 'keyUp' });
  }

  async tap(selector) {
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
    this.result.taps?.push(selector);
  }

  async reach(selector) {
    await this.wait(selector);
    if (this.result.touch) return this.tap(selector);
    const target = this.phase === 14 ? `${selector}:focus-visible` : selector;
    for (let attempt = 0; attempt < 100; attempt += 1) {
      if (await this.read(value => document.activeElement?.matches(value), target)) return;
      await this.key('Tab');
    }
    throw new Error(`Cannot reach ${selector} with Tab`);
  }

  async activate(selector) {
    await this.reach(selector);
    if (!this.result.touch) await this.key('Enter');
    this.result.actions?.push({ selector, input: this.result.touch ? 'tap' : 'Tab / Enter' });
  }

  async capture(name, out, target) {
    if (target && (this.phase === 13 || this.result.touch)) {
      await this.read((selector, optional) => {
        const node = document.querySelector(selector);
        if (optional && !node) return;
        node.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
      }, target, this.phase === 13);
    }
    await this.screenshot(name, out);
  }

  async screenshot(name, directory = this.directory) {
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    const png = Buffer.from(data, 'base64');
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [this.result.width, this.result.height]);
    const file = `${name}.png`;
    writeFileSync(join(directory, file), png);
    this.result.screenshots.push(file);
  }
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

function processReady(child, check, label, phase) {
  return poller(phase)(() => {
    if (child.failure || child.exitCode !== null || child.signalCode !== null) {
      throw child.failure ?? new Error(`${label}${phase < 14 ? " process" : ""} exited (${child.exitCode ?? child.signalCode})`);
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

async function devtoolsJson(port, path) {
  const response = await fetch(`http://127.0.0.1:${port}${path}`, { signal: AbortSignal.timeout(5000) });
  assert(response.ok, `DevTools ${path}: ${response.status}`);
  return response.json();
}

function paths(phase, root) {
  if (phase < 14) {
    mkdirSync(root);
    mkdirSync(join(root, 'out'));
    return { directory: join(root, 'out'), fixtureDir: root, profile: join(root, 'chromium') };
  }
  if (phase === 14) {
    mkdirSync(root, { recursive: true });
    const scratch = mkdtempSync(join(tmpdir(), 'vibebaton-p14-'));
    return { directory: root, scratch, fixtureDir: join(scratch, 'studio'), profile: join(scratch, 'chromium') };
  }
  const downloadDir = join(root, 'downloads');
  mkdirSync(downloadDir, { recursive: true });
  const temp = realpathSync(tmpdir());
  const scratch = realpathSync(mkdtempSync(join(temp, 'vibebaton-p15-')));
  assert(dirname(scratch) === temp && basename(scratch).startsWith('vibebaton-p15-'), 'Expected fixture-owned scratch directory');
  return { directory: root, scratch, downloadDir, fixtureDir: join(scratch, 'studio'), profile: join(scratch, 'chromium') };
}

async function run(spec, scenario, dist, output) {
  const { phase, tier, PageClass, monitor, walk, verify, jsonRequest } = spec;
  const legacy = phase < 14;
  const option = name => process.env[`P${phase}_${name}`];
  const { directory, scratch, profile, fixtureDir, downloadDir } = paths(phase, join(output, scenario.name));
  const result = { ...scenario, passed: false, screenshots: [], errors: [], ...spec.initial() };
  const env = { ...process.env, PYTHONPATH: join(repo, 'src') };
  if (phase !== 11) env.PYTHONPATH += delimiter + repo;
  if (phase === 13) env.VIBEBATON_DISABLE_MODEL_SYNC = '1';
  const args = ['-B', '-m', `tests.browser.p${phase}_fixture`, dist, fixtureDir];
  if (tier) args.push('--tier', tier);
  const server = start(option('PYTHON') ?? 'python', args, join(directory, 'studio'), {
    env, stdio: ['pipe', 'pipe', 'pipe'],
  });
  let chrome;
  let socket;
  let page;
  try {
    const manifest = join(fixtureDir, 'server.json');
    const fixture = await processReady(server, () => existsSync(manifest) && readJson(manifest), 'the loopback Studio fixture', phase);
    assert.match(fixture.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    if (tier) assert.equal(fixture.tier, tier);
    const executable = option('CHROME') ?? (process.platform === 'win32'
      ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'chromium');
    const flags = [
      '--headless=new', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
      ...(legacy ? [] : ['--disable-default-apps']),
      '--disable-sync', '--no-first-run', '--no-default-browser-check', '--remote-debugging-port=0',
      `--user-data-dir=${profile}`,
    ];
    if (option('CHROME_NO_SANDBOX') === '1') flags.push('--no-sandbox', '--in-process-gpu');
    chrome = start(executable, [...flags, 'about:blank'], join(directory, 'chromium'));
    const portFile = join(profile, 'DevToolsActivePort');
    const port = await processReady(chrome, () => existsSync(portFile) && readFileSync(portFile, 'utf8').split('\n')[0].trim(),
      'the isolated Chromium DevTools port', phase);
    assert.match(port, /^\d+$/);
    const devtools = `http://127.0.0.1:${port}`;
    const request = path => legacy ? devtoolsJson(port, path) : jsonRequest(devtools + path);
    result.browser = (await request('/json/version')).Browser;
    const tabs = await request('/json/list');
    socket = new WebSocket(tabs.find(tab => tab.type === 'page').webSocketDebuggerUrl);
    await poller(phase)(() => socket.readyState === WebSocket.OPEN, 'the browser connection');
    page = new PageClass(socket, result, directory, phase);
    await page.send('Page.enable');
    await page.send('Runtime.enable');
    if (phase === 11) await page.send('Network.enable');
    await page.send('Page.bringToFront');
    if (phase === 13) await page.send('Browser.grantPermissions', {
      origin: fixture.origin, permissions: ['clipboardReadWrite', 'clipboardSanitizedWrite'],
    }).catch(() => {});
    if (downloadDir) await page.send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: downloadDir });
    const { locale, theme, width, height, touch } = scenario;
    await page.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: touch });
    await page.send('Emulation.setTouchEmulationEnabled', { enabled: touch, maxTouchPoints: touch ? 5 : 1 });
    await page.send('Emulation.setEmulatedMedia', { features: [
      { name: 'prefers-color-scheme', value: theme }, { name: 'prefers-reduced-motion', value: 'reduce' },
    ] });
    await page.send('Page.addScriptToEvaluateOnNewDocument', {
      source: expression(monitorPage, locale, theme, { phase, ...monitor }),
    });
    await walk(page, fixture, downloadDir ?? server, directory);
    await verify(page, result, scenario);
    assert.deepEqual(result.errors, []);
    result.passed = true;
  } catch (error) {
    result.failure = error.stack;
    if (page && socket.readyState === WebSocket.OPEN) {
      if (phase === 15) await page.screenshot('failure').catch(() => {});
      result.debug = await page.read(n => {
        const body = n === 14 ? document.querySelector('[data-assistant-panel]') : document.body;
        return {
          url: location.href, focus: document.activeElement?.outerHTML.slice(0, n < 14 ? 400 : 250),
          text: body?.innerText.slice(-3000), layout: window[`p${n}Layout`],
        };
      }, phase).catch(() => null);
    }
    if (legacy) process.exitCode = 1;
  } finally {
    if (legacy) {
      socket?.close();
      chrome?.kill();
      server.kill();
    } else {
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ id: 0, method: 'Browser.close' }));
      server.stdin.end();
      await Promise.all([stop(server), stop(chrome)]);
      socket?.close();
      await rm(scratch, { recursive: true, force: true, maxRetries: 3 }).catch(error => { result.cleanupError = error.message; });
    }
    writeFileSync(join(directory, 'result.json'), JSON.stringify(result, null, 2));
  }
  const label = tier ? `${scenario.name} [${tier}]` : scenario.name;
  console.log(`${label} ${result.passed ? 'PASS' : 'FAIL'}, ${result.screenshots.length} screenshots in ${directory}`);
  if (result.failure) console.error(result.failure);
  return result;
}

export async function walkthrough(spec) {
  const { phase, tier } = spec;
  const [distArg, outputArg, only] = process.argv.slice(2);
  assert(distArg && outputArg, `Usage: node tests/browser/p${phase}_walkthrough.mjs DIST OUTPUT [en-light-1280x860]`);
  const dist = resolve(distArg);
  const output = resolve(outputArg);
  if (phase === 15) assert(['tools', 'prefetch', 'cli'].includes(tier), `Unknown fixture tier: ${tier}`);
  assert(existsSync(join(dist, 'index.html')), `Studio build missing at ${dist}`);
  const selected = cases.filter(test => !only || test.name === only);
  assert(selected.length, `Unknown fixture case${phase === 15 ? ':' : ''} ${only}`);
  if (phase !== 14) mkdirSync(output, { recursive: true });
  if (phase === 15) assert.equal(readdirSync(output).length, 0, `Use an empty evidence directory: ${output}`);
  const matrix = [];
  for (const scenario of selected) matrix.push(await run(spec, scenario, dist, output));
  writeFileSync(join(output, 'matrix.json'), JSON.stringify(matrix, null, 2));
  if (phase >= 14 && !matrix.every(test => test.passed)) process.exitCode = 1;
}
