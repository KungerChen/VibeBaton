// Use the question verbatim from AssistantStub.routes in p16_fixture.py.
// A rejected proposal uses accepted: false and gives the expected parent in fallbackRoute.
// Prefetch and CLI fences offer links. Tool calls can request the countdown.
/** @type {import('./p16_helpers.mjs').AssistantCase[]} */
const cases = [
  {
    question: '跳到正在跑的施工',
    tier: 'tools',
    expect: { accepted: true, autoOpen: true },
  },
  {
    question: '打开失败诊断',
    tier: 'tools',
    expect: { accepted: true, autoOpen: true },
  },
  {
    question: '看 M2-T3 的门禁日志',
    tier: 'tools',
    expect: { accepted: true, autoOpen: true },
  },
  {
    question: '打开术语表的门禁词条',
    tier: 'tools',
    expect: { accepted: true, autoOpen: true },
  },
  {
    question: '去设置里改角色模型',
    tier: 'tools',
    expect: { accepted: true, autoOpen: true },
  },
  {
    question: '打开验收页的证据矩阵第 3 条',
    tier: 'tools',
    expect: { accepted: true, autoOpen: true },
  },
  {
    question: '打开记忆抽屉',
    tier: 'tools',
    expect: { accepted: true, autoOpen: true },
  },
  {
    question: '看终端',
    tier: 'tools',
    expect: {
      accepted: false,
      autoOpen: false,
      fallbackRoute: ({ runs }) => `#/run/${runs.running}/build`,
    },
  },
  {
    question: '打开模型单价',
    tier: 'prefetch',
    expect: { accepted: true, autoOpen: false },
  },
  {
    question: '打开实验室导入',
    tier: 'cli',
    expect: { accepted: true, autoOpen: false },
  },
];

export default cases;
