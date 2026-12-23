const $ = (id) => document.getElementById(id);
const SAVE = 'vb-ui-distinct', ROUND = 2;
const saved = JSON.parse(localStorage.getItem(SAVE) ?? '{}');
const view = { version: 'new', marks: true, width: 'desk', theme: saved.theme ?? 'dark', locale: 'zh', scene: 'running', item: saved.item ?? ITEMS[0].id, fail: false, off: false, dirty: false };
let chosen = view.theme;  // 你选的主题；个别条目会临时换成浅色
const verdicts = saved.verdicts ?? {};
// 按意见改过的条目重新审：上次写的意见留着对照
if (saved.round !== ROUND) for (const { id, redo } of ITEMS) if (redo && verdicts[id]) verdicts[id] = { asked: verdicts[id].note };
// 第 1 轮（2026-12-23）贴回来的结论
for (const id of ['D1', 'D2', 'D4', 'D5', 'D6', 'D7', 'D8', 'D9', 'D10']) verdicts[id] = { v: 'ok', ...verdicts[id] };
verdicts.D3 = { asked: '在跑 M2-T1 和 M2-T2，为什么 M2 里程碑的评审卡片也显示运行中？', ...verdicts.D3 };
const SIZES = { desk: [1440, 900], tab: [900, 760], phone: [375, 812] };
const NAMES = { new: '优化后', old: '目前项目' };
const frames = () => MARKS[view.item] ?? [];
const item = () => ITEMS.find((entry) => entry.id === view.item);
const keep = () => localStorage.setItem(SAVE, JSON.stringify({ round: ROUND, verdicts, item: view.item, theme: chosen }));
async function act(action, version, scene = view.scene) {
  const response = await fetch('/act', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, version, scene }) });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error);
  return body;
}
const versions = () => (['both', 'shots'].includes(view.version) ? ['old', 'new'] : [view.version]);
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
  seg('version', [['new', '优化后'], ['old', '目前项目'], ['both', '并排'], ['shots', '新旧对照图']], 'version', () => { card(); show(); }),
  seg('width', [['desk', '桌面 1440'], ['tab', '窄窗 900'], ['phone', '手机 375']], 'width', () => show()),
  seg('theme', [['dark', '深色'], ['light', '浅色']], 'theme', () => { chosen = view.theme; document.documentElement.dataset.theme = view.theme; keep(); send({ theme: view.theme }); }),
  seg('locale', [['zh', '中文'], ['en', 'English']], 'locale', () => show()),
];
document.documentElement.dataset.theme = view.theme;
$('scene').append(...Object.entries(SCENES).map(([value, label]) => new Option(label, value)));
$('scene').onchange = () => { view.scene = $('scene').value; clear(hashes); view.fail = view.off = view.dirty = false; card(); show(); };
const clear = (object) => Object.keys(object).forEach((key) => delete object[key]);
const send = (message) => document.querySelectorAll('iframe').forEach((frame) => frame.contentWindow.postMessage({ type: 'vb-demo', ...message }, '*'));
addEventListener('message', (event) => {
  const frame = [...document.querySelectorAll('iframe')].find((entry) => entry.contentWindow === event.source);
  if (frame && event.data?.type === 'vb-demo-found') {
    const { rings, lost } = event.data; frame.dataset.rings = rings;
    frame.closest('.pane').querySelector('em').textContent = rings ? `已定位，圈出 ${rings} 处` : lost ? `没能自动定位（${lost}），请按上面的步骤看` : '这一版没有这一处';
  }
  if (!frame || event.data?.type !== 'vb-demo-at') return;
  hashes[frame.dataset.version] = event.data.hash;
  if (!frame.dataset.marked) { frame.dataset.marked = 1; mark(frame, true); }
});

// 在真实页面里圈出改动；第一次打开时先把画面带到改动处
function mark(frame, lead) {
  const version = frame.dataset.version, spec = (each) => each[version]?.live ?? each[version], first = frames()[0] && spec(frames()[0]);
  const same = item().scene === view.scene && view.marks;
  frame.contentWindow.postMessage({ type: 'vb-demo', old: version === 'old', marks: same ? frames().flatMap((each) => spec(each)?.at ?? []) : [], go: lead && same ? first?.go ?? [] : [] }, '*');
}
$('marks').onclick = () => { view.marks = !view.marks; $('marks').setAttribute('aria-pressed', view.marks); document.querySelectorAll('iframe').forEach((frame) => mark(frame, false)); };
// 对照图：左边目前项目，右边优化后
function pictures(entry) {
  return (MARKS[entry.id] ?? []).map((each, n) => {
    const row = Object.assign(document.createElement('div'), { className: 'pair' });
    if (each.cap) row.append(Object.assign(document.createElement('h3'), { textContent: each.cap }));
    for (const version of ['old', 'new']) {
      const cell = document.createElement('figure'); cell.dataset.version = version;
      cell.append(Object.assign(document.createElement('figcaption'), { textContent: NAMES[version] }));
      if (each[version]) {
        const image = Object.assign(new Image(), { src: `/shots/${entry.id}-${n}-${version}.webp`, loading: 'lazy', alt: each[version].at.map((mark) => mark[1]).join('；') });
        const link = Object.assign(document.createElement('a'), { href: image.src, target: '_blank', title: '在新标签页看大图' }); link.append(image); cell.append(link);
      } else cell.append(Object.assign(document.createElement('p'), { textContent: '目前项目没有这一处。' }));
      row.append(cell);
    }
    return row;
  });
}
let turn = 0, queue = Promise.resolve();
async function show(fresh = false) {
  const mine = ++turn;
  $('scene').value = view.scene;
  document.body.dataset.view = view.version === 'shots' ? 'shots' : 'live';
  if (view.version === 'shots') { $('stage').replaceChildren(...pictures(item())); $('stage').scrollTop = 0; return; }
  const panes = versions().map((version) => {
    const pane = document.createElement('div'); pane.className = 'pane';
    pane.innerHTML = `<span><b>${NAMES[version]}</b> <small></small> <em></em></span><div class="box"><div class="wait">${fresh ? '正在恢复到起点…' : '正在启动真实后端…'}</div></div>`;
    return [version, pane];
  });
  $('stage').replaceChildren(...panes.map(([, pane]) => pane));
  await Promise.all(panes.map(async ([version, pane]) => {
    try {
      // 连着点几条时，只恢复最后点的那一条
      const ready = queue.then(() => mine === turn ? act(fresh ? 'reset' : 'open', version) : null); queue = ready.catch(() => {});
      const opened = await ready;
      if (mine !== turn) return;
      const { origin, runs } = opened;
      const here = item();
      const start = here.scene === view.scene ? frames()[0]?.[version]?.url ?? here.at?.(runs) ?? '' : runs[view.scene] ? `#/run/${runs[view.scene]}/${['ready', 'paused'].includes(view.scene) ? 'signoff' : 'build'}` : '';
      const state = encodeURIComponent(JSON.stringify({ fresh, theme: view.theme, locale: view.locale, fail: view.fail ? here.fail : [] }));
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
      if (entry.redo || entry.since) button.append(Object.assign(document.createElement('em'), { textContent: entry.redo ? '按意见改了' : entry.batch.startsWith('设置') ? '新加' : '有变化' }));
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
  view.off = false; view.dirty = false; view.fail = Boolean(entry.fail && !entry.late);
  view.theme = entry.theme ?? chosen;
  document.documentElement.dataset.theme = view.theme;
  clear(hashes); paints.forEach((paint) => paint()); keep(); list(); card(); show(true);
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
  left.innerHTML = '<h2></h2><p><b>目前</b> <span></span></p><p><b>优化后</b> <span></span></p><p class="since"><b>比上次示例</b> <span></span></p><p class="asked"><b>你上次的意见</b> <span></span></p><p class="redo"><b>这次怎么改的</b> <span></span></p><ol></ol><div class="acts"></div>';
  left.querySelector('h2').textContent = `${entry.no} ${entry.title}`;
  const [before, after, since, asked, redo] = left.querySelectorAll('p span'); before.textContent = entry.before; after.textContent = entry.after;
  since.textContent = entry.since ?? ''; since.parentElement.hidden = !entry.since || Boolean(entry.redo);
  asked.textContent = mark.asked ?? ''; asked.parentElement.hidden = !mark.asked; redo.textContent = entry.redo ?? ''; redo.parentElement.hidden = !entry.redo;
  left.querySelector('ol').hidden = view.version === 'shots';
  left.querySelector('ol').append(...entry.steps.map((text) => Object.assign(document.createElement('li'), { textContent: text })));
  const acts = left.querySelector('.acts'), each = (action) => Promise.all(versions().map((version) => act(action, version)));
  const can = entry.tools ?? [];
  if (view.version === 'shots') acts.append(control('打开真实页面试一试', null, async () => { view.version = 'new'; pick(view.item); }));
  else acts.append(control('回到起点', null, async () => pick(view.item)));
  if (view.version !== 'shots' && can.includes('advance')) acts.append(control('推进一步施工', null, () => each('advance')));
  if (view.version !== 'shots' && can.includes('offline')) acts.append(control(view.off ? '恢复连接' : '断开连接', view.off, async () => { await each(view.off ? 'open' : 'disconnect'); view.off = !view.off; }));
  if (view.version !== 'shots' && can.includes('dirty')) acts.append(control(view.dirty ? '清掉未提交改动' : '制造未提交改动', view.dirty, async () => { await each(view.dirty ? 'clean' : 'dirty'); view.dirty = !view.dirty; }));
  if (view.version !== 'shots' && entry.fail) acts.append(control(view.fail ? '让接口恢复正常' : '让接口加载失败', view.fail, async () => { view.fail = !view.fail; send({ fail: view.fail ? entry.fail : [] }); }));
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
$('reset').onclick = () => pick(view.item);
$('pop').onclick = () => { const frame = document.querySelector('iframe'); if (frame) open(frame.src.split('#')[0] + (hashes[frame.dataset.version] ?? '')); };
$('copy').onclick = async () => {
  const line = (entry) => `- ${entry.no} ${entry.title}${verdicts[entry.id]?.note ? `：${verdicts[entry.id].note}` : ''}`;
  const part = (label, test) => { const found = ITEMS.filter((entry) => test(verdicts[entry.id]?.v)); return found.length ? `${label}（${found.length}）\n${found.map(line).join('\n')}` : ''; };
  const text = ['UI 审核意见', part('要改', (v) => v === 'no'), part('通过', (v) => v === 'ok'), part('还没审', (v) => !v)].filter(Boolean).join('\n\n');
  try { await navigator.clipboard.writeText(text); $('copied').textContent = '已复制，粘贴给我即可'; } catch { prompt('复制下面的内容', text); }
};
if (location.pathname === '/all') {
  const nodes = ITEMS.flatMap((entry) => [Object.assign(document.createElement('h2'), { textContent: `${entry.no} ${entry.title}` }), Object.assign(document.createElement('p'), { textContent: entry.after }), ...pictures(entry)]);
  document.body.dataset.view = 'all'; document.body.replaceChildren(Object.assign(document.createElement('h1'), { textContent: `全部改动，共 ${ITEMS.length} 条` }), ...nodes);
} else pick(view.item);
