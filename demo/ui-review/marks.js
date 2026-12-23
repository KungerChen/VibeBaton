// 每条改动圈在哪里。old 是目前项目，new 是优化后；go 先把画面带到改动处（只看不改数据），shot 只在截对照图时做（会改演示数据）。
// 一条可以有几张对照图；两版地址不同时用 url；真实页面里用第一张的 go，圈出全部。
const node = (text) => `.baton-node >> ${text}`, stage = (n) => `.guided-workbench__step:nth-child(${n})`;
// 带 cap 的是另一个场景的对照图，不圈在真实页面上
const both = (at, more = {}) => { const live = { go: more.go, ...(more.cap ? { live: { at: [] } } : {}) }; return { ...more, old: { at: at.map(([target, old, , side]) => [target, old, side]), ...live }, new: { at: at.map(([target, , now, side]) => [target, now, side]), ...live } }; };
const MARKS = {
  D1: [both([['.guided-workbench__rail', '左栏是白色', '左栏最深', 9], ['.inspector-panel', '面板也是白色', '面板最亮', 8]], { theme: 'light' }),
    both([['.guided-workbench__rail', '和面板同色', '左栏最深', 9], ['.inspector-panel', '和左栏同色', '面板最亮', 8]], { cap: '深色', theme: 'dark' })],
  D2: [both([[stage(1), '只有一个描边数字', '走过：铜色圆点和实线'], [stage(3), '只加一层灰底', '当前：凸起的卡片']]),
    both([[stage(3), '灰字', '没到：虚线和空圈']], { cap: '施工中', scene: 'running' })],
  D3: [both([[node('M2 ·'), '任务还在跑，评审却显示运行中', '没开始：等任务全部通过']], { go: [['click', node('M2 ·')], ['wait', 900]] }),
    both([[node('M2-T3'), '只有细红边', '失败：红色卡头']], { cap: '运行失败', scene: 'failed' })],
  D15: [both([[node('M2 ·'), '没跑过，却标成失败', '没开始'], ['.react-flow__minimap', '三格红', '只有失败的那格是红的']], { go: [['click', node('M2 ·')], ['wait', 900]] }),
    both([[node('L0 验收'), '还没轮到，却显示运行中', '没开始']], { cap: '等你决定', scene: 'waiting', go: [['click', node('L0 验收')], ['wait', 900]] })],
  D4: [both([[node('M2-T1'), '正在跑门禁，却没有状态', '显示「运行中」'], ['[data-field=holder]', '没列出 M2-T1', '列出了 M2-T1']])],
  D5: [both([['all:.baton-edge__label', '标签压在卡片边上', '标签落在空处'], ['.react-flow__minimap', '走过的是灰色', '走过的是铜色']])],
  D6: [both([['[data-field=tasks-done]', '和其他几行一样大', '进度放大，下面每个任务一格'], ['.context-drawer__actions', '按钮长得一样', '次要按钮不带框']])],
  D7: [both([['.guided-decision__context', '和选项同一种灰底', '要决定的事：黄底'], [node('M1 ·'), '只有黄边', '对应的卡片：黄色卡头']])],
  D8: [both([['.guided-sign-off__title', '三层标题一样大', '一级标题'], ['#signoff-verdict-title', '同样大小', '二级标题，带铜色短条'], ['.guided-sign-off__outcome-group:nth-child(2)', '和已完成的混在一起', '没做完的：黄底'], ['#signoff-kpis', '数字偏小', '数字加大']])],
  D9: [{ old: { go: [['click', '.sheet[open] .sheet__close'], ['wait', 600]], at: [['.guided-workbench__start', '几行字浮在空白里']] }, new: { go: [['click', '.sheet[open] .sheet__close'], ['wait', 600]], at: [['.guided-workbench__start', '一张准备清单']] } }],
  D10: [both([['.settings-centre nav', '白底', '更深的底色', 9], ['.settings-card', '灰卡片放在白底上', '白卡片放在浅底上'], ['.settings-group__head', '比设置项还淡', '分组标题加粗']], { theme: 'light' })],
  D11: [both([['.guided-brainstorm__turn--user >> 财务同事', '和回复同色', '你说的：深底'], ['.guided-brainstorm__turn--assistant >> 做到什么程度', '和你说的同色', '模型回的：白底描边'], ['.guided-brainstorm__item-edit', '和正文一样', '小字加下划线'], ['.l0-model-switcher__select', '灰底，像不能点', '白底']], { theme: 'light', go: [['wait', 1200], ['see', '.guided-brainstorm__turn--user >> 财务同事']] })],
  D12: [both([['.guided-launch-bar__recommendation', '两行一样大，外面多一层框', '结论加大，少一层框']], { theme: 'light', go: [['see', '.guided-launch-bar__recommendation'], ['wait', 900], ['see', '.guided-launch-bar__recommendation']] })],
  D13: [both([[stage(1), '看不出已经开工', '已交棒：铜色实线'], ['.blueprint-review__rfc', '直接铺在底色上', '放进白卡片']], { theme: 'light', go: [['click', `${stage(1)} .guided-workbench__step-button`], ['wait', 900]] })],
  D14: [both([[node('方案拆解'), '铜条', '通过：铜条'], [node('自动测试门禁'), '也是铜条', '没开始：灰条'], ['.react-flow__minimap', '一律深灰', '跟着变色'], ['.left-sidebar', '白底', '深底，和工作台一致', 9]], { theme: 'light', go: [['click', 'button >> 开始使用'], ['click', 'button >> 播放'], ['wait', 1800], ['click', 'button >> 暂停']] })],
};
