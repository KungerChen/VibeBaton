// 只在审核页里用：先于应用运行，按地址里的 ?demo= 设好主题和语言，并按需让指定接口失败。
(() => {
  const given = new URLSearchParams(location.search).get('demo');
  const state = given ? JSON.parse(given) : {};
  if (state.fresh) { localStorage.clear(); sessionStorage.clear(); }  // 点了清单里的一条：连浏览器里记住的也回到起点
  if (state.theme) localStorage.setItem('vibebaton.theme', state.theme);
  if (state.locale) localStorage.setItem('vibebaton.locale', state.locale);
  let failing = state.fail ?? [];
  // 配对页只在手机从别处访问时出现。模拟一次：只认下面这个配对码，输错和限流的规则与服务端相同。
  let paired = !state.pair, misses = 0, blocked = 0;
  const reply = (status, body) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
  async function login(init) {
    await new Promise((done) => setTimeout(done, 600));
    const wait = (code_rejected) => reply(429, { error: 'too many attempts', code: 'AUTH_RATE_LIMITED', retry_after_sec: Math.max(1, Math.ceil((blocked - Date.now()) / 1000)), code_rejected });
    if (Date.now() < blocked) return wait(false);
    if (JSON.parse(init.body).code.replace(/[^a-z0-9]/gi, '').toUpperCase() === state.pair) { paired = true; return reply(200, { authenticated: true }); }
    if (++misses < 3) return reply(401, { error: 'invalid pairing code', code: 'INVALID_PAIRING_CODE' });
    blocked = Date.now() + Math.min(300, 2 ** Math.min(misses - 3, 9)) * 1000;
    return wait(true);
  }
  const realFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = new URL(typeof input === 'string' ? input : input.url ?? input, location.href);
    if (!paired && url.pathname === '/api/health') return reply(401, { auth_required: true });
    if (!paired && url.pathname === '/api/remote-auth/login') return login(init);
    if (failing.some((path) => url.pathname === path)) {
      return reply(500, { error: '审核页模拟的加载失败' });
    }
    return realFetch(input, init);
  };
  addEventListener('message', (event) => {
    if (event.source !== parent || event.data?.type !== 'vb-demo') return;
    if (event.data.fail) failing = event.data.fail;
    if (event.data.theme) {
      localStorage.setItem('vibebaton.theme', event.data.theme);
      document.documentElement.dataset.theme = event.data.theme;
    }
    if (event.data.hash !== undefined) location.hash = event.data.hash;
    if (event.data.marks) begin(event.data);
  });
  // ---- 在真实界面上圈出改动 ----
  // 目标写法：'css'、'css >> 文字'（取最里层）、'css >> 文字 >>> css'（再取里面的元素）、'all:css'（圈住全部）、'focus'（键盘焦点所在）
  const seen = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  function find(target) {
    if (target === 'focus') return [document.activeElement];
    if (target.startsWith('all:')) return [...document.querySelectorAll(target.slice(4))].filter(seen);
    if (target.includes(' >>> ')) { const [outer, inside] = target.split(' >>> '); return [find(outer)[0]?.querySelector(inside)].filter(Boolean); }
    const [css, text] = target.split(' >> ');
    const all = [...document.querySelectorAll(css)].filter((e) => seen(e) && !e.closest('#vb-marks')
      && (!text || `${e.innerText ?? ''}\n${e.getAttribute('aria-label') ?? ''}`.includes(text)));
    const inner = all.filter((e) => !all.some((other) => other !== e && e.contains(other)));
    return inner.slice(0, 1);
  }
  const rest = (ms) => new Promise((done) => setTimeout(done, ms));
  // 第四个参数是停在哪里：stay 不滚动，end 贴着底边
  async function step([kind, target, value, block = value === 'top' ? 'start' : 'center']) {
    if (kind === 'wait') return rest(target);
    if (kind === 'maybe') { find(target)[0]?.click(); return rest(400); }
    if (kind === 'blur') { document.activeElement?.blur(); return rest(50); }  // 脚本点开的会留下键盘焦点，真的用鼠标点不会
    let element;
    for (let i = 0; i < 60 && !(element = find(target)[0]); i++) await rest(100);
    if (!element) throw new Error(`没找到：${target}`);
    if (block !== 'stay') element.scrollIntoView({ block });
    await rest(150);
    if (kind === 'click') element.click();
    if (kind === 'on' && element.getAttribute('aria-checked') !== 'true') { element.click(); await rest(900); }
    if (kind === 'focus') element.focus();
    if (kind === 'hover') { const r = element.getBoundingClientRect(); element.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerType: 'mouse', clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 })); }
    if (kind === 'move') {
      const { left, top, width, height } = element.getBoundingClientRect(), x = left + width / 2, y = top + height / 2;
      element.setPointerCapture = () => {};
      for (const [type, dx, dy] of [['pointerdown', 0, 0], ['pointermove', ...value], ['pointerup', ...value]]) element.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, pointerId: 1, button: 0, clientX: x + dx, clientY: y + dy }));
    }
    if (kind === 'fill') {
      Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value').set.call(element, value);
      element.dispatchEvent(new Event('input', { bubbles: true })); element.dispatchEvent(new Event('change', { bubbles: true }));
    }
    return rest(350);
  }
  // 只取看得见的部分：滚动区外的不圈
  function area(element) {
    let { left, top, right, bottom } = element.getBoundingClientRect();
    for (let up = element.parentElement; up && up !== document.body; up = up.parentElement) {
      const style = getComputedStyle(up);
      if (style.position === 'fixed') break;
      if (style.overflowX === 'visible' && style.overflowY === 'visible') continue;
      const box = up.getBoundingClientRect();
      left = Math.max(left, box.left); right = Math.min(right, box.right); top = Math.max(top, box.top); bottom = Math.min(bottom, box.bottom);
    }
    return { left: Math.max(left, 2), top: Math.max(top, 2), right: Math.min(right, innerWidth - 2), bottom: Math.min(bottom, innerHeight - 2), below: top > innerHeight - 8 || bottom < top };
  }
  // 被后来打开的弹窗盖住的不圈
  function covered(element) {
    const { left, top, right, bottom } = area(element), over = document.elementFromPoint((left + right) / 2, (top + bottom) / 2)?.closest('dialog[open]');
    return over && !over.contains(element);
  }
  let marks = [], layer = null, tone = '#22c55e', modals = [];
  function draw() {
    if (!layer) return;
    // 按窗口本身比较，不按数量：按需加载的弹窗先出占位、再换成真的，数量不变
    const open = [location.hash, ...[...document.querySelectorAll('dialog[open],[popover]:popover-open')].filter((e) => e !== layer)];
    if (open.length !== modals.length || open.some((e, i) => e !== modals[i])) { modals = open; layer.hidePopover(); layer.showPopover(); }  // 保持在后打开的弹窗之上
    const parts = [], taken = [], placed = [];
    for (const [target, label, side] of marks) {
      const boxes = find(target).filter((e) => !covered(e)).map(area).filter((b) => b.right - b.left > 4 && b.bottom - b.top > 4);
      if (!boxes.length) continue;
      const left = Math.max(1, Math.min(...boxes.map((x) => x.left)) - 5), top = Math.max(1, Math.min(...boxes.map((x) => x.top)) - 5);
      const right = Math.min(innerWidth - 1, Math.max(...boxes.map((x) => x.right)) + 5), bottom = Math.min(innerHeight - 1, Math.max(...boxes.map((x) => x.bottom)) + 5);
      const ring = document.createElement('div'); ring.className = 'vb-ring';
      ring.style.cssText = `position:fixed;left:${left}px;top:${top}px;width:${right - left}px;height:${bottom - top}px;border:3px solid ${tone};border-radius:8px;box-sizing:border-box`;
      parts.push(ring); placed.push({ left, top, right, bottom, label, side }); taken.push({ left, top, right, bottom });
    }
    // 说明放在四周里压住文字最少的位置
    const written = (x, y) => document.elementsFromPoint(x, y).some((e) => !e.closest('#vb-marks') && (/^(BUTTON|INPUT|TEXTAREA|SELECT)$/.test(e.tagName)
      || [...e.childNodes].some((n) => { if (n.nodeType !== 3 || !n.nodeValue.trim()) return false; const range = document.createRange(); range.selectNode(n); return [...range.getClientRects()].some((r) => x >= r.left - 4 && x <= r.right + 4 && y >= r.top - 4 && y <= r.bottom + 4); })));
    for (const b of placed) {
      const tag = document.createElement('div'); tag.className = 'vb-tag'; tag.textContent = b.label;
      tag.style.cssText = `position:fixed;max-width:${Math.min(320, innerWidth - 16)}px;width:max-content;padding:4px 9px;border-radius:6px;background:${tone};color:#08120b;font:600 14px/1.45 "Microsoft YaHei",sans-serif;box-shadow:0 2px 10px rgba(0,0,0,.45)`;
      layer.append(tag); const w = tag.offsetWidth, h = tag.offsetHeight; tag.remove();
      const slide = (x) => Math.max(6, Math.min(x, innerWidth - w - 6));
      const spots = [[b.left, b.bottom + 5], [b.right + 7, b.top], [b.left - w - 7, b.top], [b.right - w, b.bottom + 5], [b.left, b.top - h - 5], [b.right - w, b.top - h - 5], [b.right + 7, b.bottom - h], [b.right - w - 8, b.top + 8], [b.right - w - 8, b.bottom - h - 8], [(b.left + b.right - w) / 2, (b.top + b.bottom - h) / 2]];
      const best = spots.map(([x, y], order) => {
        const at = [slide(x), Math.max(6, Math.min(y, innerHeight - h - 6))]; let cost = (order === b.side ? -500 : order * .3) + (Math.abs(at[0] - x) + Math.abs(at[1] - y)) * .1;
        for (const t of taken) if (at[0] < t.right && at[0] + w > t.left && at[1] < t.bottom && at[1] + h > t.top) cost += t.tag ? 200 : order > 6 ? 4 : 60;
        for (let i = 0; i <= 6; i++) for (const row of [.2, .8]) if (written(at[0] + w * i / 6, at[1] + h * row)) cost += 2;
        return { at, cost };
      }).sort((p, q) => p.cost - q.cost)[0].at;
      tag.style.left = `${best[0]}px`; tag.style.top = `${best[1]}px`; parts.push(tag);
      taken.push({ left: best[0], top: best[1], right: best[0] + w, bottom: best[1] + h, tag: true });
    }
    layer.replaceChildren(...parts);
  }
  async function begin({ marks: next, go = [], old }) {
    marks = next; tone = old ? '#ff7a85' : '#3ddc84';
    if (!layer) {
      layer = document.createElement('div'); layer.id = 'vb-marks'; layer.popover = 'manual';
      layer.style.cssText = 'position:fixed;inset:0;width:auto;height:auto;margin:0;padding:0;border:0;background:none;overflow:visible;pointer-events:none';
      document.body.append(layer); layer.showPopover(); setInterval(draw, 200); addEventListener('scroll', () => requestAnimationFrame(draw), true);
    }
    let lost = '';
    for (const each of go) { try { await step(each); } catch (error) { lost = error.message; break; } }
    for (let i = 0; i < 40 && !lost && !next.some(([target]) => find(target).length); i++) await rest(150);
    // 圈在画面外时带过去
    if (next.length && !next.some(([target]) => find(target).some((e) => !area(e).below))) find(next[0][0])[0]?.scrollIntoView({ block: 'center' });
    await rest(100); draw();
    parent.postMessage({ type: 'vb-demo-found', rings: layer.querySelectorAll('.vb-ring').length, lost }, '*');
  }
  // 截图脚本用：圈和说明占的范围
  window.vbDemo = { step, begin, draw, drawn: () => [...document.querySelectorAll('.vb-ring,.vb-tag')].map((e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }) };
  const tell = () => parent.postMessage({ type: 'vb-demo-at', hash: location.hash }, '*');
  addEventListener('hashchange', tell);
  addEventListener('load', tell);
})();
