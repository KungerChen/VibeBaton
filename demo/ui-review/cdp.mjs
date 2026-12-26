import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
export { delay };
export async function chrome(port = 7889) {
  const dir = join(tmpdir(), `vb-review-chrome-${port}`);  // 放在仓库里会挡住测试工具
  try { rmSync(dir, { recursive: true, force: true }); } catch {}
  const p = spawn('C:/Program Files/Google/Chrome/Application/chrome.exe', ['--headless=new', `--remote-debugging-port=${port}`, '--remote-allow-origins=*', `--user-data-dir=${dir}`, '--no-first-run', '--hide-scrollbars=false', '--disable-extensions', '--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows', 'about:blank'], { stdio: 'ignore' });
  for (let i = 0; i < 80; i++) { try { await (await fetch(`http://127.0.0.1:${port}/json/version`)).json(); break; } catch { await delay(150); } }
  return { p, port, close: () => p.kill() };
}
export async function page(b, { w = 1440, h = 900, theme = 'dark', locale = 'zh', touch = false, init = '' } = {}) {
  // 每个页面独立浏览器上下文，互不共享 localStorage
  const v = await (await fetch(`http://127.0.0.1:${b.port}/json/version`)).json();
  const root = await sock(v.webSocketDebuggerUrl);
  const { browserContextId } = await root.send('Target.createBrowserContext');
  const { targetId } = await root.send('Target.createTarget', { url: 'about:blank', browserContextId });
  const s = await sock(`ws://127.0.0.1:${b.port}/devtools/page/${targetId}`);
  const logs = []; const reqs = [];
  s.on('Runtime.exceptionThrown', (e) => logs.push('EXC ' + (e.exceptionDetails.exception?.description ?? e.exceptionDetails.text).slice(0, 300)));
  s.on('Runtime.consoleAPICalled', (e) => { if (e.type === 'error' || e.type === 'warning') logs.push(e.type + ' ' + e.args.map((a) => a.value ?? a.description).join(' ').slice(0, 300)); });
  s.on('Network.requestWillBeSent', (e) => reqs.push({ t: e.timestamp, m: e.request.method, u: e.request.url.replace(/^http:\/\/[^/]+/, '') }));
  await Promise.all([s.send('Page.enable'), s.send('Runtime.enable'), s.send('Network.enable'), s.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: touch }), touch && s.send('Emulation.setTouchEmulationEnabled', { enabled: true })]);
  await s.send('Page.addScriptToEvaluateOnNewDocument', { source: `if(location.protocol!=='about:'){localStorage.setItem('vibebaton.locale','${locale}');localStorage.setItem('vibebaton.theme','${theme}');${init}}` });
  const ev = async (fn, ...a) => { const r = await s.send('Runtime.evaluate', { expression: typeof fn === 'string' ? fn : `(${fn})(...${JSON.stringify(a)})`, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text); return r.result.value; };
  const pg = { s, ev, logs, reqs, w, h,
    goto: async (u, wait = 1800) => { await s.send('Page.navigate', { url: 'about:blank' }); await s.send('Page.navigate', { url: u }); await delay(wait); },
    shot: async (name, full = false) => { const r = await s.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: full }); writeFileSync(new URL(`./shots/${name}.png`, import.meta.url), Buffer.from(r.data, 'base64')); },
    // 按可见文字或无障碍名点击
    click: async (text, sel = 'button,a,[role=button],[role=tab],[role=option],summary,label') => { const ok = await ev((t, q) => { const vis = (e) => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'; const name = (e) => (e.getAttribute('aria-label') || '') + '|' + e.innerText; const all = [...document.querySelectorAll(q)].filter(vis); const e = all.find((x) => x.innerText?.trim() === t || x.getAttribute('aria-label') === t) ?? all.find((x) => name(x).includes(t)); if (!e) return false; e.scrollIntoView({ block: 'center' }); e.click(); return true; }, text, sel); await delay(500); return ok; },
    key: async (key, code = key, mods = 0) => { for (const type of ['keyDown', 'keyUp']) await s.send('Input.dispatchKeyEvent', { type, key, code, modifiers: mods, windowsVirtualKeyCode: { Tab: 9, Escape: 27, Enter: 13, ArrowDown: 40, k: 75, '/': 191 }[key] ?? 0 }); await delay(60); },
    close: () => root.send('Target.disposeBrowserContext', { browserContextId }) };
  return pg;
}
function sock(url) { return new Promise((res, rej) => { const ws = new WebSocket(url); let id = 0; const wait = new Map(); const hs = new Map();
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id) { const [a, b] = wait.get(d.id); wait.delete(d.id); d.error ? b(new Error(d.error.message)) : a(d.result); } else hs.get(d.method)?.(d.params); };
  ws.onopen = () => res({ send: (method, params = {}) => new Promise((a, b) => { wait.set(++id, [a, b]); ws.send(JSON.stringify({ id, method, params })); }), on: (n, f) => hs.set(n, f) }); ws.onerror = rej; }); }
// 页面体检：对比度、小字号、截断、无名按钮、小触控目标、横向溢出、主按钮数
export function audit() {
  const vis = (e) => { const r = e.getBoundingClientRect(); const c = getComputedStyle(e); return r.width > 0 && r.height > 0 && c.visibility !== 'hidden' && c.opacity !== '0' && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth; };
  const cv = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  const rgba = (s) => { cv.clearRect(0, 0, 1, 1); cv.fillStyle = s; cv.fillRect(0, 0, 1, 1); const d = cv.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const over = (a, b) => [0, 1, 2].map((i) => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
  const bg = (e) => { const st = []; let img = false; for (let x = e; x; x = x.parentElement) { const c = getComputedStyle(x); if (c.backgroundImage !== 'none') img = true; const k = rgba(c.backgroundColor); if (k[3] > 0) st.push(k); if (k[3] === 1) break; } let o = [255, 255, 255, 1]; for (const k of st.reverse()) o = over(k, o); return [o, img]; };
  const L = (c) => { const f = c.slice(0, 3).map((v) => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * f[0] + .7152 * f[1] + .0722 * f[2]; };
  const id = (e) => e.tagName.toLowerCase() + (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
  const low = [], small = {}, cut = []; const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT); const seen = new Set(); let chars = 0;
  while (tw.nextNode()) { const t = tw.currentNode.nodeValue.trim(); const e = tw.currentNode.parentElement; if (!t || seen.has(e) || !vis(e)) continue; seen.add(e); chars += t.length; const c = getComputedStyle(e); const fs = parseFloat(c.fontSize); if (fs < 12) (small[fs] ??= []).push(t.slice(0, 16)); const [b, img] = bg(e); let op = 1; for (let x = e; x; x = x.parentElement) op *= +getComputedStyle(x).opacity; const f = rgba(c.color); f[3] *= op; const fo = over(f, b); const [x, y] = [L(fo), L(b)].sort((p, q) => q - p); const r = (x + .05) / (y + .05); const dis = e.closest(':disabled,[aria-disabled=true]'); if (r < 4.5 && !(fs >= 24 || fs >= 18.66 && +c.fontWeight >= 700) && !img) low.push(`${r.toFixed(2)} ${id(e)} "${t.slice(0, 24)}"${dis ? ' [禁用]' : ''}`);
    if (e.scrollWidth > e.clientWidth + 1 && c.overflowX !== 'visible' && c.textOverflow === 'ellipsis' && !e.title && !e.closest('[title],[aria-label],[data-tooltip]')) cut.push(`${id(e)} "${t.slice(0, 50)}"`); }
  const inter = [...document.querySelectorAll('button,a[href],input,select,textarea,[role=button],[role=tab],[role=switch]')].filter(vis);
  const nm = (e) => e.getAttribute('aria-label') || e.getAttribute('aria-labelledby') || e.innerText?.trim() || e.title || e.labels?.length || e.placeholder;
  const tiny = inter.map((e) => [e, e.getBoundingClientRect()]).filter(([e, r]) => (r.height < 24 || r.width < 24) && e.type !== 'checkbox' && e.type !== 'radio').map(([e, r]) => `${Math.round(r.width)}x${Math.round(r.height)} ${id(e)} "${(e.innerText || e.getAttribute('aria-label') || '').trim().slice(0, 20)}"`);
  const hs = {}; for (const e of inter.filter((x) => x.tagName === 'BUTTON')) { const h = Math.round(e.getBoundingClientRect().height); hs[h] = (hs[h] ?? 0) + 1; }
  const wide = [...document.querySelectorAll('body *')].filter((e) => vis(e) && e.getBoundingClientRect().right > innerWidth + 2 && !e.closest('.react-flow')).slice(0, 5).map(id);
  const bodyFs = {}; for (const e of seen) { const f = getComputedStyle(e).fontSize; bodyFs[f] = (bodyFs[f] ?? 0) + 1; }
  return { chars, buttons: inter.length, primary: [...document.querySelectorAll('[data-primary=true]')].filter(vis).map((e) => e.innerText.trim()), low: [...new Set(low)], small, cut: [...new Set(cut)], noname: inter.filter((e) => !nm(e)).map(id), tiny: [...new Set(tiny)], btnHeights: hs, fonts: bodyFs, docOverflow: document.documentElement.scrollWidth - innerWidth, wide, dom: document.querySelectorAll('*').length };
}
export async function pool(items, n, fn) { const q = [...items]; await Promise.all(Array.from({ length: n }, async () => { while (q.length) await fn(q.shift()); })); }
