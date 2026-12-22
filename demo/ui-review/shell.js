const $ = (id) => document.getElementById(id);
const SAVE = 'vb-ui-review-2';
const saved = JSON.parse(localStorage.getItem(SAVE) ?? '{}');
const view = { version: 'new', width: 'desk', theme: saved.theme ?? 'dark', locale: 'zh', scene: 'running', item: saved.item ?? ITEMS[0].id, fail: false, off: false, dirty: false };
const verdicts = saved.verdicts ?? {};
const SIZES = { desk: [1440, 900], tab: [900, 760], phone: [375, 812] };
const NAMES = { new: '优化后', old: '目前项目' };
const item = () => ITEMS.find((entry) => entry.id === view.item);
const keep = () => localStorage.setItem(SAVE, JSON.stringify({ verdicts, item: view.item, theme: view.theme }));
async function act(action, version, scene = view.scene) {
  const response = await fetch('/act', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, version, scene }) });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error);
  return body;
}
const versions = () => (view.version === 'both' ? ['old', 'new'] : [view.version]);
const hashes = {};  // 每个版本停留的位置，切主题和宽度时不丢

function seg(id, options, key, after) {
  const box = $(id);
  const paint = () => box.replaceChildren(...options.map(([value, label]) => {
    const button = Object.assign(document.createElement('button'), { textContent: label, onclick: () => { view[key] = value; paint(); after(); } });
    button.setAttribute('aria-pressed', view[key] === value);
    return button;
  }));
  paint();
  return paint;
}
const paints = [
  seg('version', [['new', '优化后'], ['old', '目前项目'], ['both', '并排']], 'version', show),
  seg('width', [['desk', '桌面 1440'], ['tab', '窄窗 900'], ['phone', '手机 375']], 'width', show),
  seg('theme', [['dark', '深色'], ['light', '浅色']], 'theme', () => { document.documentElement.dataset.theme = view.theme; keep(); send({ theme: view.theme }); }),
  seg('locale', [['zh', '中文'], ['en', 'English']], 'locale', show),
];
document.documentElement.dataset.theme = view.theme;
$('scene').append(...Object.entries(SCENES).map(([value, label]) => new Option(label, value)));
$('scene').onchange = () => { view.scene = $('scene').value; clear(hashes); view.fail = view.off = view.dirty = false; card(); show(); };
const clear = (object) => Object.keys(object).forEach((key) => delete object[key]);
const send = (message) => document.querySelectorAll('iframe').forEach((frame) => frame.contentWindow.postMessage({ type: 'vb-demo', ...message }, '*'));
addEventListener('message', (event) => {
  const frame = [...document.querySelectorAll('iframe')].find((entry) => entry.contentWindow === event.source);
  if (frame && event.data?.type === 'vb-demo-at') hashes[frame.dataset.version] = event.data.hash;
});

let turn = 0;
async function show() {
  const mine = ++turn;
  $('scene').value = view.scene;
  const panes = versions().map((version) => {
    const pane = document.createElement('div'); pane.className = 'pane';
    pane.innerHTML = `<span><b>${NAMES[version]}</b> <small></small></span><div class="box"><div class="wait">正在启动真实后端…</div></div>`;
    return [version, pane];
  });
  $('stage').replaceChildren(...panes.map(([, pane]) => pane));
  await Promise.all(panes.map(async ([version, pane]) => {
    try {
      const { origin, runs } = await act('open', version);
      if (mine !== turn) return;
      const here = item();
      const start = here.scene === view.scene ? here.at?.(runs) ?? '' : runs[view.scene] ? `#/run/${runs[view.scene]}/${['ready', 'paused'].includes(view.scene) ? 'signoff' : 'build'}` : '';
      const state = encodeURIComponent(JSON.stringify({ theme: view.theme, locale: view.locale, fail: view.fail ? here.fail : [] }));
      const frame = document.createElement('iframe');
      frame.dataset.version = version; frame.title = NAMES[version]; frame.allow = 'clipboard-write';
      frame.src = `${origin}/?demo=${state}${hashes[version] ?? start}`;
      pane.querySelector('.box').replaceChildren(frame);
      fit();
    } catch (error) { pane.querySelector('.wait').textContent = error.message; }
  }));
}
function fit() {
  document.querySelectorAll('.box').forEach((box) => {
    const frame = box.querySelector('iframe'); if (!frame) return;
    const [w, h] = SIZES[view.width];
    const scale = Math.min(1, box.clientWidth / w, view.width === 'phone' ? box.clientHeight / h : 1);
    const height = Math.max(view.width === 'phone' ? h : 640, Math.floor(box.clientHeight / scale));
    const fitted = Math.min(scale, box.clientHeight / height);
    Object.assign(frame.style, { width: `${w}px`, height: `${height}px`, transform: `scale(${fitted})`, marginLeft: `${-w * fitted / 2}px` });
    box.previousElementSibling.querySelector('small').textContent = `${w} 宽${fitted < 1 ? `，缩放到 ${Math.round(fitted * 100)}%` : ''}`;
  });
}
addEventListener('resize', fit); new ResizeObserver(fit).observe($('stage'));

function list() {
  const nodes = [];
  for (const batch of [...new Set(ITEMS.map((entry) => entry.batch))]) {
    nodes.push(Object.assign(document.createElement('h2'), { textContent: batch }));
    for (const entry of ITEMS.filter((each) => each.batch === batch)) {
      const v = verdicts[entry.id]?.v ?? '';
      const button = document.createElement('button');
      button.dataset.v = v; button.setAttribute('aria-current', entry.id === view.item);
      button.innerHTML = `<i aria-hidden="true">${v === 'ok' ? '✓' : v === 'no' ? '✕' : '·'}</i><span></span>`;
      button.lastChild.textContent = entry.title;
      if (entry.since) button.append(Object.assign(document.createElement('em'), { textContent: '有变化' }));
      button.onclick = () => pick(entry.id);
      nodes.push(button);
    }
  }
  const top = $('list').scrollTop; $('list').replaceChildren(...nodes); $('list').scrollTop = top;
  const done = ITEMS.filter((entry) => verdicts[entry.id]?.v);
  $('progress').textContent = `共 ${ITEMS.length} 条，已审 ${done.length} 条`;
}
function pick(id) {
  view.item = id; const entry = item();
  view.scene = entry.scene; view.width = entry.width ?? 'desk'; if (view.version === 'both' && view.width === 'desk') view.version = 'new';
  view.off = false; view.dirty = false; view.fail = Boolean(entry.fail);
  clear(hashes); paints.forEach((paint) => paint()); keep(); list(); card(); show();
}
function control(label, on, run) {
  const button = Object.assign(document.createElement('button'), { textContent: label });
  if (on !== null) button.setAttribute('aria-pressed', on);
  button.onclick = async () => { button.disabled = true; try { await run(); } catch (error) { alert(error.message); } button.disabled = false; card(); };
  return button;
}
function card() {
  const entry = item(), mark = (verdicts[entry.id] ??= {});
  const left = document.createElement('div');
  left.innerHTML = '<h2></h2><p><b>目前</b> <span></span></p><p><b>优化后</b> <span></span></p><p class="since"><b>比上次示例</b> <span></span></p><ol></ol><div class="acts"></div>';
  left.querySelector('h2').textContent = `${entry.no} ${entry.title}`;
  const [before, after, since] = left.querySelectorAll('p span'); before.textContent = entry.before; after.textContent = entry.after;
  since.textContent = entry.since ?? ''; since.parentElement.hidden = !entry.since;
  left.querySelector('ol').append(...entry.steps.map((text) => Object.assign(document.createElement('li'), { textContent: text })));
  const acts = left.querySelector('.acts'), each = (action) => Promise.all(versions().map((version) => act(action, version)));
  const can = entry.tools ?? [];
  if (can.includes('advance')) acts.append(control('推进一步施工', null, () => each('advance')));
  if (can.includes('offline')) acts.append(control(view.off ? '恢复连接' : '断开连接', view.off, async () => { await each(view.off ? 'open' : 'disconnect'); view.off = !view.off; }));
  if (can.includes('dirty')) acts.append(control(view.dirty ? '清掉未提交改动' : '制造未提交改动', view.dirty, async () => { await each(view.dirty ? 'clean' : 'dirty'); view.dirty = !view.dirty; }));
  if (entry.fail) acts.append(control(view.fail ? '让接口恢复正常' : '让接口加载失败', view.fail, async () => { view.fail = !view.fail; send({ fail: view.fail ? entry.fail : [] }); }));
  const right = document.createElement('div'); right.className = 'say';
  const row = document.createElement('div'); row.className = 'acts'; row.style.marginTop = 0;
  for (const [value, label] of [['ok', '通过'], ['no', '要改']]) {
    const button = control(label, mark.v === value, async () => { mark.v = mark.v === value ? '' : value; keep(); list(); }); button.dataset.v = value; row.append(button);
  }
  row.append(control('下一条', null, async () => { pick(ITEMS[(ITEMS.indexOf(entry) + 1) % ITEMS.length].id); }));
  const note = Object.assign(document.createElement('textarea'), { value: mark.note ?? '', placeholder: '写下要怎么改（可不填）', oninput: () => { mark.note = note.value; keep(); } });
  note.setAttribute('aria-label', '审核意见');
  right.append(row, note); $('card').replaceChildren(left, right);
}
$('reset').onclick = async () => { $('reset').disabled = true; clear(hashes); view.off = view.dirty = false; try { await Promise.all(versions().map((version) => act('reset', version))); } catch (error) { alert(error.message); } $('reset').disabled = false; card(); show(); };
$('pop').onclick = () => { const frame = document.querySelector('iframe'); if (frame) open(frame.src.split('#')[0] + (hashes[frame.dataset.version] ?? '')); };
$('copy').onclick = async () => {
  const line = (entry) => `- ${entry.no} ${entry.title}${verdicts[entry.id]?.note ? `：${verdicts[entry.id].note}` : ''}`;
  const part = (label, test) => { const found = ITEMS.filter((entry) => test(verdicts[entry.id]?.v)); return found.length ? `${label}（${found.length}）\n${found.map(line).join('\n')}` : ''; };
  const text = ['UI 审核意见', part('要改', (v) => v === 'no'), part('通过', (v) => v === 'ok'), part('还没审', (v) => !v)].filter(Boolean).join('\n\n');
  try { await navigator.clipboard.writeText(text); $('copied').textContent = '已复制，粘贴给我即可'; } catch { prompt('复制下面的内容', text); }
};
pick(view.item);
