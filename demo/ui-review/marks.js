// 每条改动圈在哪里。old 是目前项目，new 是优化后；go 先把画面带到改动处（只看不改数据），shot 只在截对照图时做（会改演示数据）。
// 一条可以有几张对照图；两版地址不同时用 url；真实页面里用第一张的 go，圈出全部。
const node = (text) => `.baton-node >> ${text}`, stage = (n) => `.guided-workbench__step:nth-child(${n})`;
// 带 cap 的是另一个场景的对照图，不圈在真实页面上
const both = (at, more = {}) => { const live = { go: more.go, ...(more.cap ? { live: { at: [] } } : {}) }; return { ...more, old: { at: at.map(([target, old, , side]) => [target, old, side]), ...live }, new: { at: at.map(([target, , now, side]) => [target, now, side]), ...live } }; };
const OTHER = 'D:\\Projects\\VibeBaton-small-defects-run\\second-project';
const MARKS = {
  S1: [both([['.guided-setup__input', '填了新路径，还没打开', '填了新路径，还没打开'], ['.guided-setup__card .guided-setup__git', '没有提示', '写明当前项目'], ['.guided-setup__button >> 打开', '普通按钮', '变成主按钮']], { go: [['click', '.readiness-capsule__pill'], ['wait', 700], ['fill', '.guided-setup__input', OTHER]] }),
    both([['.guided-setup__team-actions', '仍然可点，用的是旧项目', '先停用']], { cap: '往下滚到「完成」', go: [['click', '.readiness-capsule__pill'], ['wait', 700], ['fill', '.guided-setup__input', OTHER], ['see', '.guided-setup__team-actions'], ['wait', 300]] })],
  S2: [{ ...both([['dt >> 施工起点', '', '新增一行'], ['[data-launch-start]', '', '起点和不包含的改动']], { go: [['click', '.guided-launch-bar__launch'], ['wait', 900]] }), old: { go: [['click', '.guided-launch-bar__launch'], ['wait', 900]], at: [['.guided-launch-bar__facts', '没有写从哪里开始']] } }],
  S3: [both([['all:.baton-edge__label', '标签压在卡片边上', '标签落在空处']], { theme: 'light', go: [['maybe', 'button >> 开始使用'], ['wait', 600]] })],
};
