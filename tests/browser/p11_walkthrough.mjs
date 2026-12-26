// Node 22+, Python and Chromium. Build Studio, then run with a fresh OUTPUT directory.
// node tests/browser/p11_walkthrough.mjs DIST OUTPUT [en-light-1280x860]
import assert from 'node:assert/strict';
import { Page, poller, walkthrough, focusState, viewport } from './walkthrough_driver.mjs';

const until = poller(11);
const overview = '.context-drawer [data-panel="overview"]';
const planCheck = `${overview} .context-drawer__plan-lint`;
const summary = `${planCheck} summary`;
const timeline = '.bottom-dock__timeline';
const briefing = 'dialog[data-briefing-dialog][open]';
const surfaces = ['html', '.context-drawer', overview, planCheck, timeline, briefing, '.overnight-briefing__body'];
const exportTest = 'tests/test_csv_export_preserves_quoted_headers_and_non_ascii_file_names_in_downloads.py';
const previewTest = 'tests/test_export_preview.py';
const copy = {
  en: {
    title: 'Plan check', counts: ['Warnings', 'Notes', 'Undetermined'], none: 'No issues found',
    historical: 'This run has no plan check record', relinted: 'Rechecked after the plan changed',
    checks: ['Verify command outside the whitelist', 'Bound command not scheduled', 'Criterion not bound'],
    reported: 'Plan check completed', failed: 'Plan check failed', warnings: 'Plan check warnings',
    expand: 'Show details', collapse: 'Hide details',
  },
  zh: {
    title: '计划体检', counts: ['警告', '提示', '未能判定'], none: '未发现问题',
    historical: '本运行没有计划体检记录', relinted: '计划变更后重新体检',
    checks: ['验证命令超出白名单', '绑定命令未安排运行', '验收条件未绑定'],
    reported: '计划体检完成', failed: '计划体检出错', warnings: '计划体检警告',
    expand: '展开', collapse: '收起',
  },
};

class StudioPage extends Page {
  async reach(selector) {
    await this.wait(selector);
    if (this.result.touch) return this.tap(selector);
    for (let attempts = 0; attempts < 120; attempts++) {
      const focus = await this.read(focusState, selector, false);
      if (focus) {
        assert(focus.visible, `Missing visible keyboard focus on ${selector}`);
        this.result.focus.push({ selector, label: focus.label });
        return;
      }
      await this.key('Tab');
    }
    throw new Error(`Cannot reach ${selector} with Tab`);
  }
}

async function walk(page, fixture, server, out) {
  const { origin, runs, reportedEventId } = fixture;
  const strings = copy[page.result.locale];
  const results = page.result.overviews;

  async function show(name, expectedCounts) {
    const runId = runs[name];
    await page.send('Page.navigate', { url: `${origin}/#/run/${encodeURIComponent(runId)}/build` });
    await page.wait(`.bottom-dock[data-run="${runId}"]`);
    await page.wait(planCheck);
    const snapshot = await page.read((scope, panel) => {
      const check = document.querySelector(scope);
      return {
        title: check.querySelector('h3').innerText.trim(),
        counts: [...check.querySelectorAll('.context-drawer__plan-lint-counts li')].map(node => node.innerText.trim()),
        notes: [...check.querySelectorAll(':scope > p')].map(node => node.innerText.trim()),
        primary: document.querySelector(panel).querySelectorAll('[data-primary="true"]').length,
      };
    }, planCheck, overview);
    assert.equal(snapshot.title, strings.title);
    assert.deepEqual(snapshot.counts, expectedCounts.map((count, i) => `${strings.counts[i]} ${count}`), name);
    assert(snapshot.primary <= 1, `${name}: at most one primary action in the overview`);
    results[name] = snapshot;
  }

  async function findings(checks, subjects) {
    assert.equal(await page.text(summary), strings.expand);
    const summaryHeight = await page.read(selector => document.querySelector(selector).getBoundingClientRect().height, summary);
    assert(summaryHeight >= 44, 'Plan check disclosure has a 44px target');
    await page.activate(summary);
    await page.wait(`${planCheck} details[open] h4`);
    assert.equal(await page.text(summary), strings.collapse);
    const groups = await page.read((scope) => [...document.querySelectorAll(`${scope} .context-drawer__plan-lint-group`)]
      .map(group => [group.querySelector('h4').innerText, [...group.querySelectorAll('code')].map(node => node.innerText)]), planCheck);
    assert.deepEqual(groups, checks.map((check, i) => [check, subjects[i]]));
    return groups;
  }

  await show('mixed', [2, 1, 1]);
  assert.deepEqual(results.mixed.notes, []);
  results.mixed.groups = await findings(strings.checks, [
    ['M1 · M1-T01', exportTest], ['AC-1', `python -m unittest ${previewTest}`], ['AC-2'],
  ]);
  await page.capture('01-mixed-findings', out, planCheck);
  await page.activate(summary);
  assert.equal(await page.text(summary), strings.expand);

  const docket = `.bottom-dock[data-run="${runs.mixed}"]`;
  await page.activate(`${docket} .bottom-dock__toggle[aria-expanded="false"]`);
  const timelineTab = `${docket} button[data-tab="timeline"][aria-selected="false"]`;
  if (await page.read(selector => Boolean(document.querySelector(selector)), timelineTab)) await page.activate(timelineTab);
  const eventLabel = id => `${timeline} [data-event-id="${id}"] .bottom-dock__kind`;
  await page.wait(eventLabel(reportedEventId));
  assert.equal(await page.text(eventLabel(reportedEventId)), strings.reported);
  server.stdin.end('fail-plan-check\n');
  const failed = await until(() => page.result.streamFailure, 'plan_lint_failed arriving over SSE');
  assert.equal(failed.runId, runs.mixed);
  await page.wait(eventLabel(failed.id));
  assert.equal(await page.text(eventLabel(failed.id)), strings.failed);
  assert.doesNotMatch(await page.text(timeline), /plan_lint_(reported|failed)/);
  assert.match(await page.text(planCheck), new RegExp(strings.failed));
  page.result.labels = { plan_lint_reported: strings.reported, plan_lint_failed: strings.failed };
  await page.capture('02-live-events', out, eventLabel(failed.id));
  await page.activate(`${docket} .bottom-dock__toggle[aria-expanded="true"]`);

  await page.activate('.decision-inbox > button');
  await page.activate('[data-briefing-entry="true"]');
  for (const [name, warnings] of Object.entries({ mixed: 2, zero: 0, historical: 0, relinted: 1 })) {
    const row = `${briefing} [data-briefing-run="${runs[name]}"]`;
    const count = `${row} [data-briefing-count="plan_lint_warnings"]`;
    await page.wait(count);
    assert.equal(await page.text(`${count} dt`), strings.warnings, name);
    assert.equal(await page.text(`${count} dd`), String(warnings), name);
    assert.equal(await page.text(`${row} [data-briefing-count="other"] dd`), '0', name);
    page.result.briefing[name] = warnings;
  }
  await page.capture('03-briefing', out, `${briefing} [data-briefing-run="${runs.mixed}"] [data-briefing-count="plan_lint_warnings"]`);
  await page.activate(`${briefing} .overnight-briefing__header-actions button[aria-label]`);

  await show('zero', [0, 0, 0]);
  assert.deepEqual(results.zero.notes, [strings.none]);
  assert.equal(await page.text(summary), undefined);
  await page.capture('04-zero-findings', out, planCheck);

  await show('historical', []);
  assert.deepEqual(results.historical.notes, [strings.historical]);
  assert.equal(await page.text(summary), undefined);
  await page.capture('05-historical', out, planCheck);

  await show('relinted', [1, 0, 0]);
  assert.deepEqual(results.relinted.notes, [strings.relinted]);
  results.relinted.groups = await findings(strings.checks.slice(0, 1), [['M1 · M1-T01', previewTest]]);
  assert(!(await page.text(planCheck)).includes(exportTest), 'Earlier findings are absent from the latest overview');
  await page.capture('06-latest-report', out, planCheck);
}

await walkthrough({
  phase: 11, PageClass: StudioPage, walk,
  monitor: { boxes: surfaces, overview },
  initial: () => ({ overviews: {}, briefing: {}, focus: [], taps: [] }),
  async verify(page, result, scenario) {
    result.viewport = await viewport(page, scenario);
    result.layout = await page.read(() => window.p11Layout);
    assert(result.layout.samples > 0);
    for (const surface of surfaces) assert.equal(result.layout.widths[surface], 0, `${surface}: zero horizontal overflow`);
    assert(result.layout.maxPrimary <= 1, 'Overview: at most one primary action across the walkthrough');
  },
});
