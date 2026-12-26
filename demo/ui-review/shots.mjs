// 给每条改动截新旧对照图，圈出改动处。用法：先开着 review.py，再运行 node shots.mjs [编号…]
// 「上次审核」那几张要另开一个上次的版本，用 PREV=http://127.0.0.1:端口 指给它；不给就保留已有的图
import { chrome, page, delay } from './cdp.mjs';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
const read = (name) => readFileSync(new URL(name, import.meta.url), 'utf8');
const { ITEMS, MARKS } = new Function(`${read('items.js')}${read('marks.js')};return { ITEMS, MARKS };`)();
const OUT = 'D:/Projects/VibeBaton-ui-libraries-run/shots/'; mkdirSync(OUT, { recursive: true });
const act = async (action, version, scene) => { const r = await fetch('http://127.0.0.1:7880/act', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action, version, scene }) }); const b = await r.json(); if (!r.ok) throw new Error(b.error); return b; };
const only = process.argv.slice(2), queues = {}, PREV = process.env.PREV;
for (const item of ITEMS.filter((each) => !only.length || only.includes(each.id))) (MARKS[item.id] ?? []).forEach((frame, n) => {
  for (const version of ['old', 'new']) {
    const source = frame.prev && version === 'old' ? 'prev' : version;
    if (frame[version] && (source !== 'prev' || PREV)) (queues[`${source} ${frame.scene ?? item.scene}`] ??= []).push({ item, frame, n, version, spec: frame[version] });
  }
});
const b = await chrome(7995); let bad = 0, free = 12; const waiting = [];
const slot = async (run) => { if (free > 0) free--; else await new Promise((go) => waiting.push(go)); try { await run(); } finally { const next = waiting.shift(); if (next) next(); else free++; } };
const changes = ({ spec }) => Boolean(spec.shot || spec.server);
await Promise.all(Object.entries(queues).map(async ([key, jobs]) => {
  const [version, scene] = key.split(' '), prev = version === 'prev'; if (!prev) await act('reset', version, scene);
  const take = async ({ item, frame, n, spec, version: side }) => {
    const name = `${item.id}-${n}-${side}`; let p;
    try {
      const { origin, runs } = prev ? { origin: PREV, runs: {} } : await act('open', version, scene);
      const phone = item.width === 'phone', [w, h] = phone ? [375, 812] : [1440, 900];
      p = await page(b, { w, h, theme: frame.theme ?? 'dark' });
      await p.s.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1.5, mobile: false });
      if (frame.key) await fetch(`${origin}/api/credentials`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ OPENAI_API_KEY: 'fake-key-for-demo' }) }).then(async (r) => { if (!r.ok) throw new Error(`密钥 ${r.status} ${await r.text()}`); });
      const state = encodeURIComponent(JSON.stringify({ theme: frame.theme ?? 'dark', locale: 'zh', fail: item.fail && !item.late ? item.fail : [], pair: item.pair }));
      await p.goto(`${origin}/?demo=${state}${spec.url ?? frame.url ?? (typeof frame.at === 'function' ? frame.at(runs) : frame.at ?? (frame.scene ? `#/run/${runs[scene]}/build` : item.at(runs)))}`, 2600);
      for (const action of spec.server ?? []) await act(action, version, scene);
      for (const each of [...spec.go ?? [], ...spec.shot ?? []]) await (each[0] === 'fail' ? p.ev((fail) => postMessage({ type: 'vb-demo', fail }, '*'), item.fail) : p.ev((s) => vbDemo.step(s), each));
      await delay(500); await p.ev((marks, old) => vbDemo.begin({ marks, old }), spec.at, side === 'old'); await delay(350);
      const boxes = await p.ev(() => vbDemo.drawn());
      if (boxes.length < spec.at.length * 2) { bad++; console.log('少圈', name, `${boxes.length / 2}/${spec.at.length}`); }
      // 裁到圈的周围；手机保留整屏宽
      const all = boxes.length ? boxes : [[0, 0, w, h]], pad = 48;
      let x0 = Math.min(...all.map((r) => r[0])) - pad, y0 = Math.min(...all.map((r) => r[1])) - pad, x1 = Math.max(...all.map((r) => r[2])) + pad, y1 = Math.max(...all.map((r) => r[3])) + pad;
      const grow = (a, z, min, max) => { const more = Math.max(0, min - (z - a)) / 2; a -= more; z += more; if (a < 0) { z -= a; a = 0; } if (z > max) { a -= z - max; z = max; } return [Math.max(0, a), z]; };
      [x0, x1] = phone ? [0, w] : grow(x0, x1, 760, w); [y0, y1] = phone ? grow(y0, y1, 560, h) : grow(y0, y1, 440, h);
      const [sx, sy] = await p.ev(() => [scrollX, scrollY]);
      const { data } = await p.s.send('Page.captureScreenshot', { format: 'webp', quality: 86, clip: { x: x0 + sx, y: y0 + sy, width: x1 - x0, height: y1 - y0, scale: 1 } });
      writeFileSync(`${OUT}${name}.webp`, Buffer.from(data, 'base64'));
    } catch (error) { bad++; console.log('出错', name, String(error).slice(0, 160)); if (p) await p.s.send('Page.captureScreenshot', { format: 'webp', quality: 60 }).then(({ data }) => writeFileSync(`${OUT}err-${name}.webp`, Buffer.from(data, 'base64'))); }
    await p?.close();
  };
  // 只看不改的一起截，会改数据的排在后面逐个截，最后恢复数据
  const calm = jobs.filter((job) => !changes(job));  // 旧版后端同时只接几个连接，多了会拒连，所以分两路
  await Promise.all(Array.from({ length: version === 'old' ? 2 : 4 }, async () => { while (calm.length) { const job = calm.shift(); await slot(() => take(job)); } }));
  for (const job of jobs.filter(changes)) await slot(() => take(job));
  if (!prev && jobs.some(changes)) await act('reset', version, scene);
}));
b.close(); console.log(`完成，${bad} 处有问题`); process.exit(bad ? 1 : 0);
