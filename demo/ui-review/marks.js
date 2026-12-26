// 每条改动圈在哪里。old 是目前项目，new 是优化后；go 先把画面带到改动处（只看不改数据），shot 只在截对照图时做（会改演示数据）。
// 一条可以有几张对照图；两版地址不同时用 url；真实页面里用第一张的 go，圈出全部。
const node = (text) => `.baton-node >> ${text}`, stage = (n) => `.guided-workbench__step:nth-child(${n})`;
// 带 cap 的是另一个场景的对照图，不圈在真实页面上
const both = (at, more = {}) => { const live = { go: more.go, ...(more.cap ? { live: { at: [] } } : {}) }; return { ...more, old: { at: at.map(([target, old, , side]) => [target, old, side]).filter(([, label]) => label), ...live }, new: { at: at.map(([target, , now, side]) => [target, now, side]).filter(([, label]) => label), ...live } }; };
// 上次审核的样子和这次的对照。真实页面里只圈这次的，目前项目那一版不圈
const again = (at, more) => { const all = both(at, more); return { ...all, prev: true, names: { old: '上次审核', new: '这次' }, old: { ...all.old, live: { go: more.go, at: [] } } }; };
const reviewer = '.settings-role:has([data-role-summary=milestone_reviewer])';
const flip = ['on_waiting_human', 'on_ready_for_final_gate', 'on_failed'].flatMap((key) => [['click', `[data-notif-pref=${key}]`], ['wait', 350]]);
const toggles = [['wait', 1200], ['see', '[data-notif-pref=on_waiting_human]']];
const MARKS = {
  L1: [{ ...again([], { go: toggles }), url: '#/settings/notifications',
    old: { go: toggles, shot: flip, live: { go: toggles, at: [['[data-notif-pref=on_waiting_human]', '连续切几个，只剩最后一条提示']] }, at: [['.toast-host li[data-sonner-toast]', '连续切三个开关，只剩最后一条']] },
    new: { go: toggles, shot: [...flip, ['hover', '.toast-host li[data-front=true]'], ['wait', 700]], live: { go: toggles, at: [['[data-notif-pref=on_waiting_human]', '从这里往下连续切几个开关']] }, at: [['all:.toast-host li[data-sonner-toast]', '叠成一摞，鼠标停在上面就展开']] } },
    { cap: '归档后可以撤销', url: '#/blueprint',
    old: { go: [['wait', 1200], ['click', '.decision-inbox button'], ['wait', 500]], shot: [['click', '.decision-inbox__archive'], ['wait', 900]], live: { at: [] }, at: [['.toast-host__item', '没有运行编号，也不能撤销']] },
    new: { go: [['wait', 1200], ['click', '.decision-inbox button'], ['wait', 500]], shot: [['click', '.decision-inbox__archive'], ['wait', 900]], live: { at: [] }, at: [['.toast-host li[data-sonner-toast]', '带编号和「撤销」']] } }],
  L2: [both([['.command-palette__input', '同样的词，搜不到', '不输冒号也能搜到'], ['.command-palette__empty', '0 条', ''], ['[data-palette-option]', '', '设置：通知']], { go: [['click', 'button[data-palette-trigger]'], ['wait', 500], ['fill', '.command-palette__input', '设置通知'], ['wait', 300]] })],
  L3: [both([['.model-picker__popover', '搜索框跟着往下跳了 200 多像素', '搜索框停在原处']], { go: [['wait', 1500], ['see', '.settings-content .settings-item .model-picker', null, 'end'], ['click', '.settings-content .settings-item .model-picker', null, 'stay'], ['wait', 300], ['fill', '.model-picker__search', 'astra', 'stay'], ['wait', 300]] })],
  L4: [again([['.transfer-import-preview', '同一个意思写了两行', '只留具体原因']], { go: [['maybe', 'button >> 开始使用'], ['wait', 500], ['click', '.sidebar-transfer-card >> 导入'], ['wait', 500], ['fill', '.transfer-import-textarea', 'hello'], ['wait', 300]] }),
    both([['.transfer-import-drop', '只有这个按钮能接文件，拖上去没变化', '拖到弹窗里任何位置都行，会高亮'], ['.transfer-import-paste', '拖到这里会被浏览器打开', '这里也能接']], { go: [['maybe', 'button >> 开始使用'], ['wait', 500], ['click', '.sidebar-transfer-card >> 导入'], ['wait', 500]] })],
  L5: [again([['.pricing-modal__table thead th:last-child', '和「编辑」错开', '和「编辑」对齐', 4]], { go: [['wait', 1500], ['click', '[data-open-pricing]'], ['wait', 1500]] }),
    both([['.pricing-modal__pagination', '一百多页，只能一页页翻', ''], ['.pricing-modal__table thead', '不能排序', '点表头排序'], ['.pricing-modal__table-wrap', '每页 32 行', '五千多行连续滚动']], { go: [['wait', 1500], ['click', '[data-open-pricing]'], ['wait', 1500]] })],
  L6: [{ ...again([['.usage-calendar', '往前翻远了，只能一个月一个月翻回来', ''], ['.usage-calendar__foot button', '', '回到本月并选中今天']], { go: [['wait', 1500], ['see', '.usage-totals'], ['click', '.usage-period__dates'], ['wait', 900]] }) },
    both([['.usage-head [role=radiogroup]', '只有三档', '固定时段照旧'], ['.usage-period__dates', '', '选任意一段日期'], ['.usage-totals', '数字直接换掉', '数字滚动到新值']], { go: [['wait', 1500], ['see', '.usage-totals']] })],
  L7: [both([[reviewer, '看不到备用，要手改 baton.toml', ''], [`${reviewer} .order-list`, '', '按住手柄拖动，拖到第一位就是主用', 8]], { go: [['wait', 1500], ['click', '[data-role-summary=milestone_reviewer]'], ['wait', 900]] }),
    (({ old, ...rest }) => ({ ...rest, old, new: { ...rest.new, live: { at: [] } } }))(again([[`${reviewer} [data-role-restore]`, '主用一换就多出这一行', '放在标题右侧'], [`${reviewer} .order-list`, '列表被推下去', '列表停在原处']], { cap: '换过主用以后', go: [['wait', 1500], ['click', '[data-role-summary=milestone_reviewer]'], ['wait', 900], ['fill', `${reviewer} select[name=effort]`, 'low'], ['wait', 400]] })),
    both([['.launch-policy__fallbacks', '只读', '备用顺序也能拖，松手就保存']], { cap: '发车确认里的服务商备用顺序', url: '#/blueprint', go: [['wait', 1500], ['click', '.guided-launch-bar__launch'], ['wait', 1200], ['see', '.launch-policy__fallbacks']] })],
  L8: [both([['[data-quiet-hours-timezone]', '按 Tab 后弹层留着不关', '按 Tab 或点别处就收起'], ['.zone-picker', '', '搜索和外观不变']], { go: [['wait', 1200], ['see', '[data-quiet-hours-timezone]'], ['click', '[data-quiet-hours-timezone]'], ['wait', 900]] })],
  L9: [both([['.remote-login__input', '一行小字，输完要点按钮', '12 格，输满自动提交']], { go: [['wait', 1200]] })],
  L10: [both([['[data-field=tasks-done]', '数字直接换掉', '变化的那位滚动'], ['[data-field=cost]', '', '费用逐位滚到新值']], { go: [['wait', 1500]] })],
  L11: [both([['.quick-start__tutorial-grid', '三张纵向排开，要一直往下滚', ''], ['.tutorial-pager__view', '', '一次一张，按住空白处拖动'], ['.tutorial-pager__nav', '', '圆点上是自动翻页的进度，最右边可以暂停']], { go: [['wait', 800], ['click', '.quick-start [role=tab] >> 详细教程'], ['wait', 700], ['blur']] })],
  L12: [both([['.assistant-root pre >> #total', '颜色值被当成注释', '选择器、属性、颜色值各有颜色'], ['.assistant-root pre >> #include', '整行灰掉', '按 C 的规则着色']], { go: [['click', '.header-bar__assistant'], ['wait', 900], ['fill', '.assistant-root textarea', '运行为什么失败'], ['click', '.assistant-root button >> 发送'], ['wait', 5000], ['see', '.assistant-root pre >> #include']] })],
  L13: [both([['.signoff-diff__line >> unit_price: float', '整行标红，看不出改了哪个词', '删掉的词加深'], ['.signoff-diff__line >> unit_price: Decimal', '整行标底色', '换上的词加深']], { go: [['click', '[data-diff-file="src/invoice/schema.py"] [data-action=toggle]'], ['wait', 500], ['see', '.signoff-diff__line >> unit_price: float']] })],
};
