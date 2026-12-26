// 每条改动圈在哪里。old 是目前项目，new 是优化后；go 先把画面带到改动处（只看不改数据），shot 只在截对照图时做（会改演示数据）。
// 一条可以有几张对照图；两版地址不同时用 url；真实页面里用第一张的 go，圈出全部。
const node = (text) => `.baton-node >> ${text}`, stage = (n) => `.guided-workbench__step:nth-child(${n})`;
// 带 cap 的是另一个场景的对照图，不圈在真实页面上
const both = (at, more = {}) => { const live = { go: more.go, ...(more.cap ? { live: { at: [] } } : {}) }; return { ...more, old: { at: at.map(([target, old, , side]) => [target, old, side]).filter(([, label]) => label), ...live }, new: { at: at.map(([target, , now, side]) => [target, now, side]).filter(([, label]) => label), ...live } }; };
// 上次审核的样子和这次的对照。真实页面里只圈这次的，目前项目那一版不圈
const again = (at, more) => { const all = both(at, more); return { ...all, prev: true, names: { old: '上次审核', new: '这次' }, old: { ...all.old, live: { go: more.go, at: [] } } }; };
const MARKS = {
  F1: [both([['[data-field=run-level]', '全部铺开，往下还有很长', '收起，写明条数和没通过的'], ['.evidence-matrix > .evidence-matrix__run-level:last-child', '', '这一块也能收起']], { go: [['wait', 1500], ['see', '[data-field=run-level]', null, 'start']] })],
  F2: [both([['.guided-sign-off__files', '清单一直展开', '收起，写明文件数']], { go: [['wait', 1500], ['see', '.guided-sign-off__files', null, 'start']] })],
};
