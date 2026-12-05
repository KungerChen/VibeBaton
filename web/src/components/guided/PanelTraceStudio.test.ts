/** Red-first Studio contract tests for Phase 8 — Milestone 2: The Trace in the Studio (V1–V19). */
import { act, Children, createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
import {
  BatonApiClient,
  type GuidedSession,
  type GuidedSessionPatch,
  type PanelTrace,
  type PanelTraceCrossReviewDiagnostic,
  type PanelTraceMember,
  type PanelTracePeerReview,
  type PanelTraceProposal,
  type RunPanelTraceResponse,
} from '../../api/client';
import { buildLiveRunGraph } from '../../engine/liveRunGraph';
import { MESSAGES } from '../../i18n/messages';
import { TestDocument, TestElement, collectElements, propsOf } from '../../testSupport/reactDom';
import type { LiveRunSnapshot, WorkflowNode } from '../../types/graph';
import { RelayNodePanel } from './ContextDrawer';
import { useGuidedWorkbenchView, type RelaySelection } from './GuidedWorkbench';
import {
  hasValidChallenge,
  isPanelNodeId,
  orderDecisions,
  orderProposalsForDrawer,
  proposalOutcomes,
  proposalOwner,
  proposalsByKind,
  readPanelTraceResponse,
  specialistMemberId,
  unverifiedCodeDiagnostics,
  validPeerReviews,
} from './panelTrace';

function memoryStorage(initial: Record<string, string> = {}) {
  const values = new Map(Object.entries(initial));
  return {
    values,
    getItem: vi.fn((key: string) => values.get(key) ?? null),
    setItem: vi.fn((key: string, value: string) => {
      values.set(key, value);
    }),
  };
}

function unescapeSelectorValue(raw: string): string {
  return raw.replace(/\\(.)/g, '$1');
}

function matchSimpleAttributeSelector(el: TestElement, selector: string): boolean {
  const trimmed = selector.trim();
  const presenceMatch = /^\[([a-zA-Z0-9_-]+)\]$/.exec(trimmed);
  if (presenceMatch) {
    return presenceMatch[1] in el.attributes;
  }
  const attrMatch = /^\[([a-zA-Z0-9_-]+)=(?:"([^"]*)"|'([^']*)'|([^\]]+))\]$/.exec(trimmed);
  if (attrMatch) {
    const attrName = attrMatch[1];
    const expected = unescapeSelectorValue(attrMatch[2] ?? attrMatch[3] ?? attrMatch[4] ?? '');
    return el.attributes[attrName] === expected;
  }
  if (trimmed.startsWith('.')) {
    const className = trimmed.slice(1);
    return el.className.split(/\s+/).includes(className);
  }
  return false;
}

class FocusTestDocument extends TestDocument {
  override createElement(tag: string): TestElement {
    const el = super.createElement(tag);
    const enhanced = el as TestElement & {
      scrollIntoView?: (opts?: ScrollIntoViewOptions) => void;
      querySelector?: (selector: string) => TestElement | null;
      querySelectorAll?: (selector: string) => TestElement[];
    };
    enhanced.scrollIntoView = vi.fn();
    enhanced.querySelectorAll = (selector: string) =>
      collectElements(el, (candidate) => matchSimpleAttributeSelector(candidate, selector));
    enhanced.querySelector = (selector: string) => enhanced.querySelectorAll!(selector)[0] ?? null;
    return el;
  }
}

function setupDom(initialStorage: Record<string, string> = {}) {
  const doc = new FocusTestDocument();
  const storage = memoryStorage(initialStorage);
  const cssStub = {
    escape: (value: string) => value.replace(/([^\w-])/g, '\\$1'),
  };
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', doc);
  vi.stubGlobal('CSS', cssStub);
  vi.stubGlobal('window', {
    HTMLIFrameElement: class HTMLIFrameElement {},
    localStorage: storage,
    document: doc,
    CSS: cssStub,
  });
  return { doc, storage };
}

function elements(node: ReactNode): ReactElement<Record<string, unknown>>[] {
  return Children.toArray(node).flatMap((child) =>
    isValidElement<Record<string, unknown>>(child)
      ? [child, ...elements(child.props.children as ReactNode)]
      : [],
  );
}

function makeSpecialistNode(
  memberId: string,
  perspective: string,
  provider = 'claude_sub',
  model = 'sonnet@high',
): WorkflowNode {
  return {
    id: `live-panel-specialist-${memberId}`,
    type: 'worker_node',
    label: `Specialist · ${perspective}`,
    position: { x: -600, y: 120 },
    config: { provider, model, duration_sec: 12 },
  };
}

const SYNTHESIZER_NODE: WorkflowNode = {
  id: 'live-panel-synthesizer',
  type: 'merge_node',
  label: 'Synthesizer',
  position: { x: -300, y: 120 },
  config: { duration_sec: 8 },
};

const PLANNER_NODE: WorkflowNode = {
  id: 'live-planner',
  type: 'planner_node',
  label: '01_PLAN · Tactical Plan',
  role: 'tactical_planner',
  position: { x: 0, y: 120 },
  config: { provider: 'claude_sub', model: 'sonnet', duration_sec: 5 },
};

function makeStructuredFixture(): RunPanelTraceResponse {
  const uxMember: PanelTraceMember = {
    member_id: 'ux-copy',
    perspective: 'UX & Copy',
    provider: 'claude_sub',
    model: 'sonnet@high',
    ok: true,
    error: '',
    structured: true,
    report_file: 'ux-copy.md',
    proposals: [
      {
        id: 'ux-copy-F1',
        kind: 'finding',
        text: 'Inline banner lacks actionable wording.',
        citations: [
          { raw: 'src/app.py:1', path: 'src/app.py', found: true },
          { raw: 'src/missing.py', path: 'src/missing.py', found: false },
        ],
      },
      {
        id: 'ux-copy-R1',
        kind: 'recommendation',
        text: 'Keep drawer copy concise and clear.',
        citations: [{ raw: 'README.md', path: 'README.md', found: true }],
      },
    ],
  };

  const safetyMember: PanelTraceMember = {
    member_id: 'safety',
    perspective: 'Source & Safety',
    provider: 'codex_sub',
    model: 'gpt-6.2-sol@high',
    ok: true,
    error: '',
    structured: true,
    report_file: 'safety.md',
    proposals: [
      {
        id: 'safety-F1',
        kind: 'finding',
        text: 'Allow only server-derived run ids.',
        citations: [{ raw: 'src/web_server.py:54', path: 'src/web_server.py', found: true }],
      },
    ],
  };

  const trace: PanelTrace = {
    version: 1,
    decisions_status: 'valid',
    decisions_valid: true,
    decisions_error: '',
    members: [uxMember, safetyMember],
    decisions: [
      {
        id: 'D1',
        topic: 'Non-disputed spacing',
        decision: 'Use compact drawer layout.',
        rule: 'simplicity',
        rule_text: '',
        adopted: ['ux-copy-F1'],
        turned_down: [],
        invalid_references: [],
        disagreement: false,
      },
      {
        id: 'D2',
        topic: 'Error handling copy',
        decision: 'Adopt concise banner wording over long trace dump.',
        rule: 'ux_refinement',
        rule_text: 'Keep user errors actionable',
        adopted: ['ux-copy-F1'],
        turned_down: [{ proposal_id: 'safety-F1', reason: 'Too verbose for inline banner' }],
        invalid_references: [],
        disagreement: true,
      },
    ],
    proposal_count: 3,
    decision_count: 2,
    disagreement_count: 1,
  };

  return {
    run_id: 'run-panel-1',
    has_panel: true,
    has_trace: true,
    trace,
    reports: {
      'ux-copy': {
        text: 'FULL_UX_REPORT_TEXT\nLine 2 of report.',
        truncated: false,
        bytes: 40,
      },
      safety: {
        text: 'FULL_SAFETY_REPORT_TEXT',
        truncated: false,
        bytes: 23,
      },
    },
    master_spec: {
      text: '# Master Spec\n\nFinal combined spec.',
      truncated: false,
      bytes: 36,
    },
  };
}

function makeCrossReviewDrawerFixture(): {
  data: RunPanelTraceResponse;
  challengedId: string;
  unreviewedId: string;
  endorsedId: string;
} {
  const base = makeStructuredFixture();
  const member = base.trace!.members[0];
  const [finding, recommendation] = member.proposals;
  const risk: PanelTraceProposal = {
    id: 'ux-copy-Q1',
    kind: 'risk',
    text: 'Drawer copy may grow too long.',
    citations: [],
  };
  const challenge: PanelTracePeerReview = {
    reviewer_member_id: 'safety',
    reviewer_model: 'gpt-6.2-sol',
    proposal_id: recommendation.id,
    verdict: 'challenge',
    reason: 'The drawer must keep the full explanation.',
    evidence: [{ source: 'rfc', quote: 'Keep the full explanation in the drawer.' }],
  };
  const endorse: PanelTracePeerReview = {
    reviewer_member_id: 'neon',
    reviewer_model: 'gemini-4-neon',
    proposal_id: risk.id,
    verdict: 'endorse',
    reason: 'Long copy risks overflow.',
    evidence: [{ source: 'report', quote: 'Long copy already overflows.' }],
  };
  const invalid: PanelTracePeerReview = {
    ...challenge,
    reviewer_model: 'invalid-reviewer',
    proposal_id: finding.id,
    evidence: [],
  };
  const diagnostic: PanelTraceCrossReviewDiagnostic = {
    reviewer_member_id: 'safety',
    reviewer_model: 'gpt-6.2-sol',
    proposal_id: finding.id,
    code: 'code_content_unverified',
    text: 'Path-only claim about src/app.py',
  };
  return {
    data: {
      ...base,
      trace: {
        ...base.trace!,
        cross_review: { enabled: true },
        members: [
          {
            ...member,
            proposals: [
              { ...finding, peer_reviews: [invalid], cross_review_diagnostics: [diagnostic] },
              { ...recommendation, peer_reviews: [challenge] },
              { ...risk, peer_reviews: [endorse] },
            ],
          },
          ...base.trace!.members.slice(1),
        ],
      },
    },
    challengedId: recommendation.id,
    unreviewedId: finding.id,
    endorsedId: risk.id,
  };
}

let root: Root | undefined;
afterEach(async () => {
  await act(async () => {
    root?.unmount();
  });
  root = undefined;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('Phase 8 M2 pure helpers (panelTrace.ts)', () => {
  test('V1: proposalOutcomes derives adopted, turned_down, conflict and none only from decisions', () => {
    expect(isPanelNodeId('live-panel-synthesizer')).toBe(true);
    expect(isPanelNodeId('live-panel-specialist-ux_copy')).toBe(true);
    expect(isPanelNodeId('live-planner')).toBe(false);
    expect(specialistMemberId('live-panel-specialist-ux-copy')).toBe('ux-copy');
    expect(specialistMemberId('live-panel-synthesizer')).toBeNull();
    expect(specialistMemberId('live-planner')).toBeNull();

    const trace: PanelTrace = {
      version: 1,
      decisions_status: 'invalid_references',
      decisions_valid: false,
      decisions_error: '',
      members: [
        {
          member_id: 'm1',
          perspective: 'M1',
          provider: 'claude_sub',
          model: 'sonnet',
          ok: true,
          error: '',
          structured: true,
          report_file: 'm1.md',
          proposals: [
            { id: 'm1-F1', kind: 'finding', text: 'F1', citations: [] },
            { id: 'm1-R1', kind: 'recommendation', text: 'R1', citations: [] },
            { id: 'm1-Q1', kind: 'risk', text: 'Q1', citations: [] },
          ],
        },
      ],
      decisions: [
        {
          id: 'D1',
          topic: 'Topic One',
          decision: 'Pick F1',
          rule: 'simplicity',
          rule_text: '',
          adopted: ['m1-F1'],
          turned_down: [],
          invalid_references: [{ proposal_id: 'm1-R1', role: 'conflict' }],
          disagreement: false,
        },
        {
          id: 'D2',
          topic: 'Topic Two',
          decision: 'Reject F1',
          rule: 'code_truth_and_security',
          rule_text: '',
          adopted: [],
          turned_down: [{ proposal_id: 'm1-F1', reason: 'Too risky' }],
          invalid_references: [{ proposal_id: 'ghost-R9', role: 'adopted' }],
          disagreement: true,
        },
      ],
      proposal_count: 3,
      decision_count: 2,
      disagreement_count: 1,
    };

    const grouped = proposalsByKind(trace.members[0]);
    expect(grouped.finding.map((p) => p.id)).toEqual(['m1-F1']);
    expect(grouped.recommendation.map((p) => p.id)).toEqual(['m1-R1']);
    expect(grouped.risk.map((p) => p.id)).toEqual(['m1-Q1']);

    const outcomes = proposalOutcomes(trace);
    expect(outcomes.get('m1-F1')).toEqual([
      { kind: 'adopted', decisionId: 'D1', topic: 'Topic One' },
      { kind: 'turned_down', decisionId: 'D2', topic: 'Topic Two', reason: 'Too risky' },
    ]);
    expect(outcomes.get('m1-R1')).toEqual([
      { kind: 'conflict', decisionId: 'D1', topic: 'Topic One' },
    ]);
    expect(outcomes.get('m1-Q1')).toEqual([]);
    expect(outcomes.get('ghost-R9') ?? []).toEqual([]);

    expect(readPanelTraceResponse(null, 'r1')).toEqual({
      run_id: 'r1',
      has_panel: false,
      has_trace: false,
      trace: null,
      reports: {},
      master_spec: null,
    });
    expect(readPanelTraceResponse({ has_panel: true, has_trace: true, trace: { version: 1, members: 'bad' } }, 'r1').has_trace).toBe(false);
    const parsedValid = readPanelTraceResponse(makeStructuredFixture(), 'run-panel-1');
    expect(parsedValid.has_trace).toBe(true);
    expect(parsedValid.trace?.decisions_status).toBe('valid');
  });

  test('V2: orderDecisions puts disagreements first and preserves stable order inside each group', () => {
    const base = makeStructuredFixture().trace!;
    const trace: PanelTrace = {
      ...base,
      decisions: [
        { ...base.decisions[0], id: 'D1', disagreement: false },
        { ...base.decisions[1], id: 'D2', disagreement: true },
        { ...base.decisions[0], id: 'D3', disagreement: false },
        { ...base.decisions[1], id: 'D4', disagreement: true },
      ],
    };

    const ordered = orderDecisions(trace);
    expect(ordered.disagreements.map((d) => d.id)).toEqual(['D2', 'D4']);
    expect(ordered.others.map((d) => d.id)).toEqual(['D1', 'D3']);
  });

  test('V3: proposalOwner looks up owner by membership, even with hyphens in member_id', () => {
    const trace: PanelTrace = {
      version: 1,
      decisions_status: 'valid',
      decisions_valid: true,
      decisions_error: '',
      members: [
        {
          member_id: 'ux-copy-lead',
          perspective: 'UX Lead',
          provider: 'claude_sub',
          model: 'sonnet',
          ok: true,
          error: '',
          structured: true,
          report_file: 'ux-copy-lead.md',
          proposals: [
            { id: 'ux-copy-lead-R1', kind: 'recommendation', text: 'Use clear wording', citations: [] },
            { id: 'custom-unprefixed-id', kind: 'finding', text: 'No prefix', citations: [] },
          ],
        },
        {
          member_id: 'safety',
          perspective: 'Safety',
          provider: 'codex_sub',
          model: 'gpt',
          ok: true,
          error: '',
          structured: true,
          report_file: 'safety.md',
          proposals: [{ id: 'safety-F1', kind: 'finding', text: 'Check path', citations: [] }],
        },
      ],
      decisions: [],
      proposal_count: 3,
      decision_count: 0,
      disagreement_count: 0,
    };

    expect(proposalOwner(trace, 'ux-copy-lead-R1')?.member_id).toBe('ux-copy-lead');
    expect(proposalOwner(trace, 'custom-unprefixed-id')?.member_id).toBe('ux-copy-lead');
    expect(proposalOwner(trace, 'safety-F1')?.member_id).toBe('safety');
    expect(proposalOwner(trace, 'ux-copy-lead-F99')).toBeNull();
  });

  test('only reviews with a matching target, verdict, and evidence can affect proposal order', () => {
    const base = makeStructuredFixture();
    const trace = base.trace!;
    const member = trace.members[0];
    const [finding, recommendation] = member.proposals;
    const challenge: PanelTracePeerReview = {
      reviewer_member_id: 'safety', reviewer_model: 'gpt-6.2-sol', proposal_id: recommendation.id,
      verdict: 'challenge', reason: 'The proposal conflicts with the required prompt.',
      evidence: [{ source: 'rfc', quote: 'Keep the full explanation in the drawer.' }],
    };
    const endorse: PanelTracePeerReview = {
      ...challenge, proposal_id: finding.id, verdict: 'endorse', reason: 'The finding flags a missing action.',
      evidence: [{ source: 'rfc', quote: 'Each banner includes an action.' }],
    };
    const parsed = readPanelTraceResponse({
      ...base,
      trace: {
        ...trace,
        members: [{
          ...member,
          proposals: [
            { ...finding, peer_reviews: [
              endorse,
              challenge,
              { ...challenge, proposal_id: finding.id, verdict: 'unknown' },
              { ...challenge, proposal_id: finding.id, evidence: [{ source: 'repo', location: 'src/app.py', quote: '' }] },
            ] },
            { ...recommendation, peer_reviews: [challenge] },
          ],
        }, ...trace.members.slice(1)],
      },
    }, base.run_id);
    assert(parsed.trace);
    const firstMember = parsed.trace.members[0];
    const [endorsed, challenged] = firstMember.proposals;
    expect(validPeerReviews(endorsed)).toEqual([endorse]);
    expect(validPeerReviews(challenged)).toEqual([challenge]);
    expect(hasValidChallenge(endorsed)).toBe(false);
    expect(hasValidChallenge(challenged)).toBe(true);
    expect(orderProposalsForDrawer(firstMember)).toEqual([challenged, endorsed]);
  });

  test('the wire trace associates path-only diagnostics by proposal ID without affecting order', () => {
    const base = makeStructuredFixture();
    const trace = base.trace!;
    const member = trace.members[0];
    const [finding, recommendation] = member.proposals;
    const diagnostic: PanelTraceCrossReviewDiagnostic = {
      reviewer_member_id: 'safety', reviewer_model: 'gpt-6.2-sol', proposal_id: recommendation.id,
      code: 'code_content_unverified', text: 'Path-only claim about src/app.py',
    };
    const diagnostics: PanelTraceCrossReviewDiagnostic[] = [
      diagnostic,
      { ...diagnostic, code: 'missing_evidence' },
      { ...diagnostic, proposal_id: 'unknown-F1' },
    ];
    const parsed = readPanelTraceResponse({ ...base, trace: { ...trace, cross_review_diagnostics: diagnostics } }, base.run_id);
    assert(parsed.trace);
    const firstMember = parsed.trace.members[0];
    const [withoutDiagnostic, withDiagnostic] = firstMember.proposals;
    expect(unverifiedCodeDiagnostics(withoutDiagnostic)).toEqual([]);
    expect(unverifiedCodeDiagnostics(withDiagnostic)).toEqual([diagnostic]);
    expect(hasValidChallenge(withDiagnostic)).toBe(false);
    expect(orderProposalsForDrawer(firstMember).map(({ id }) => id)).toEqual([finding.id, recommendation.id]);
    expect(parsed.trace.cross_review_diagnostics).toEqual(diagnostics);
  });

  test('isolates reports map from Object.prototype keys (__proto__, toString, constructor) in readPanelTraceResponse and PanelTraceSection', () => {
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const base = makeStructuredFixture();
    const rawReports = JSON.parse(
      '{"__proto__":{"text":"PROTO_REPORT_BODY","truncated":false,"bytes":17}}',
    ) as Record<string, unknown>;
    const rawPayload = {
      ...base,
      trace: {
        ...base.trace!,
        members: [
          { ...base.trace!.members[0], member_id: '__proto__', structured: false, proposals: [] },
          { ...base.trace!.members[1], member_id: 'toString', structured: false, proposals: [] },
          { ...base.trace!.members[1], member_id: 'constructor', structured: true, proposals: [] },
        ],
      },
      reports: rawReports,
    };
    const parsed = readPanelTraceResponse(rawPayload, 'run-proto');
    expect(Object.getPrototypeOf(parsed.reports)).toBeNull();
    expect(parsed.reports['__proto__']).toEqual({ text: 'PROTO_REPORT_BODY', truncated: false, bytes: 17 });
    expect(parsed.reports.toString).toBeUndefined();
    expect(parsed.reports.constructor).toBeUndefined();

    // Also guard PanelTraceSection / PanelTraceDetails when passed a plain-object reports map directly.
    const plainFixture: RunPanelTraceResponse = {
      ...parsed,
      reports: {},
    };
    const unstructuredHtml = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: makeSpecialistNode('toString', 'Proto Check'),
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data: plainFixture },
      }),
    );
    expect(unstructuredHtml).toContain(copy.reportUnavailable);
    expect(unstructuredHtml).not.toContain('function toString');

    const structuredHtml = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: makeSpecialistNode('constructor', 'Constructor Check'),
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data: plainFixture },
      }),
    );
    expect(structuredHtml).toContain(copy.reportUnavailable);
  });
});

describe('Phase 8 M2 drawer views (PanelTraceSection via RelayNodePanel)', () => {
  test('V4: structured specialist renders headings in order, citations, Synthesizer outcomes, and full report in details', async () => {
    const { doc } = setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const fixture = makeStructuredFixture();
    const node = makeSpecialistNode('ux-copy', 'UX & Copy');

    const html = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data: fixture },
      }),
    );

    const idxFinding = html.indexOf(copy.headings.finding);
    const idxRec = html.indexOf(copy.headings.recommendation);
    const idxRisk = html.indexOf(copy.headings.risk);
    expect(idxFinding).toBeGreaterThan(-1);
    expect(idxFinding).toBeLessThan(idxRec);
    expect(idxRec).toBeLessThan(idxRisk);

    expect(html).toContain('ux-copy-F1');
    expect(html).toContain('Inline banner lacks actionable wording.');
    expect(html).toContain('src/app.py:1');
    expect(html).toContain('src/missing.py');
    expect(html.split(copy.notFound)).toHaveLength(2);
    expect(html).toContain(copy.noneUnderHeading);
    expect(html).toContain(copy.notReferenced);
    expect(html).toContain(`${copy.byline}`);
    expect(html).toContain(copy.adoptedIn('Non-disputed spacing'));

    const container = doc.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(
        createElement(RelayNodePanel, {
          node,
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data: fixture },
        }),
      );
    });

    const outcomeItems = collectElements(container, (el) =>
      el.tagName === 'LI' && el.textContent.includes(copy.byline),
    );
    expect(outcomeItems.length).toBeGreaterThanOrEqual(2);
    for (const item of outcomeItems) {
      expect(item.textContent.trim().startsWith(copy.byline)).toBe(true);
    }

    const detailsBody = collectElements(container, (el) =>
      el.className.split(/\s+/).includes('context-drawer__details-body'),
    )[0];
    assert(detailsBody, 'Missing .context-drawer__details-body');
    expect(detailsBody.textContent).toContain(copy.fullReport);
    expect(detailsBody.textContent).toContain('FULL_UX_REPORT_TEXT');
  });

  test.each([
    ['Phase 8', undefined],
    ['Cross-review disabled', { enabled: false }],
  ] as const)('%s: specialist keeps the original proposal markup and heading order', (_, crossReview) => {
    const fixture = makeStructuredFixture();
    const trace = fixture.trace!;
    if (crossReview) trace.cross_review = crossReview;
    trace.members[0].proposals[1] = {
      id: 'ux-copy-Q1',
      kind: 'risk',
      text: 'Drawer copy may grow too long.',
      citations: [],
    };

    const html = renderToStaticMarkup(createElement(RelayNodePanel, {
      node: makeSpecialistNode('ux-copy', 'UX & Copy'),
      state: 'passed',
      locale: 'en',
      panelTrace: { status: 'ready', data: fixture },
    }));

    expect(html).not.toContain(MESSAGES.en.guided.crossReview.notReviewed);
    expect(html).not.toContain('class="panel-trace__reviews"');
    expect(html).toContain(
      '<li class="panel-trace__proposal" data-proposal-id="ux-copy-Q1" tabindex="-1">'
      + '<code>[ux-copy-Q1]</code><p class="panel-trace__proposal-text">Drawer copy may grow too long.</p></li>',
    );
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const headings = Array.from(
      html.matchAll(/<section class="panel-trace__proposal-group"><h3>([^<]+)<\/h3>/g),
      ([, heading]) => heading,
    );
    expect(headings).toEqual([copy.headings.finding, copy.headings.recommendation, copy.headings.risk]);
  });

  test('V4b: specialist drawer shows valid reviews under proposals, challenged first, with diagnostics and a separate synthesizer verdict', async () => {
    const { doc } = setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const crossCopy = MESSAGES.en.guided.crossReview;
    const fixture = makeCrossReviewDrawerFixture();
    const node = makeSpecialistNode('ux-copy', 'UX & Copy');

    const html = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data: fixture.data },
      }),
    );
    expect(html).not.toContain('invalid-reviewer');
    expect(html).toContain('gpt-6.2-sol');
    expect(html).toContain('Keep the full explanation in the drawer.');
    expect(html).toContain('Long copy already overflows.');
    expect(html).toContain(crossCopy.challenge);
    expect(html).toContain(crossCopy.endorse);
    expect(html).toContain(crossCopy.notReviewed);
    expect(html).toContain(crossCopy.codeContentUnverified);

    const container = doc.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(
        createElement(RelayNodePanel, {
          node,
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data: fixture.data },
        }),
      );
    });

    const proposalElements = collectElements(container, (el) => 'data-proposal-id' in el.attributes);
    expect(proposalElements.map((el) => el.attributes['data-proposal-id']))
      .toEqual([fixture.challengedId, fixture.unreviewedId, fixture.endorsedId]);

    const proposalsById = new Map(
      proposalElements.map((el) => [el.attributes['data-proposal-id'], el] as const),
    );
    const challenged = proposalsById.get(fixture.challengedId);
    const unreviewed = proposalsById.get(fixture.unreviewedId);
    const endorsed = proposalsById.get(fixture.endorsedId);
    assert(challenged, 'Missing challenged proposal');
    assert(unreviewed, 'Missing unreviewed proposal');
    assert(endorsed, 'Missing endorsed proposal');

    expect(challenged.textContent).toContain('gpt-6.2-sol');
    expect(challenged.textContent).toContain(crossCopy.challenge);
    expect(challenged.textContent).toContain('Keep the full explanation in the drawer.');
    expect(challenged.textContent).not.toContain(crossCopy.codeContentUnverified);

    expect(unreviewed.textContent).toContain(crossCopy.notReviewed);
    expect(unreviewed.textContent).toContain(crossCopy.codeContentUnverified);
    expect(unreviewed.textContent).not.toContain(crossCopy.challenge);

    expect(endorsed.textContent).toContain('gemini-4-neon');
    expect(endorsed.textContent).toContain(crossCopy.endorse);
    expect(endorsed.textContent).toContain('Long copy already overflows.');

    const reviewLists = collectElements(
      container,
      (el) => el.className.split(/\s+/).includes('panel-trace__reviews'),
    );
    const outcomeLists = collectElements(
      container,
      (el) => el.className.split(/\s+/).includes('panel-trace__outcomes'),
    );
    expect(reviewLists).toHaveLength(2);
    expect(outcomeLists.some((el) => el.textContent.includes(copy.adoptedIn('Non-disputed spacing')))).toBe(true);
    for (const list of reviewLists) expect(list.textContent).not.toContain(copy.byline);

    const synthesizerHtml = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: SYNTHESIZER_NODE,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data: fixture.data },
      }),
    );
    expect(synthesizerHtml).toContain('Error handling copy');
    expect(synthesizerHtml).not.toContain('gpt-6.2-sol');
    expect(synthesizerHtml).not.toContain('Keep the full explanation in the drawer.');
    expect(synthesizerHtml).not.toContain(crossCopy.challenge);
  });

  test('V4d: mixed-kind proposals keep the challenge-first order across headings, and a path-only diagnostic never reorders', async () => {
    const { doc } = setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const crossCopy = MESSAGES.en.guided.crossReview;
    const base = makeStructuredFixture();
    const member = base.trace!.members[0];
    const [firstFinding] = member.proposals;
    const secondFinding: PanelTraceProposal = {
      id: 'ux-copy-F2',
      kind: 'finding',
      text: 'Second finding without peer review.',
      citations: [],
    };
    const risk: PanelTraceProposal = {
      id: 'ux-copy-Q1',
      kind: 'risk',
      text: 'Drawer copy may grow too long.',
      citations: [],
    };
    const challengeFor = (proposalId: string): PanelTracePeerReview => ({
      reviewer_member_id: 'safety',
      reviewer_model: 'gpt-6.2-sol',
      proposal_id: proposalId,
      verdict: 'challenge',
      reason: 'The proposal conflicts with the required prompt.',
      evidence: [{ source: 'rfc', quote: 'Keep the full explanation in the drawer.' }],
    });
    const diagnostic: PanelTraceCrossReviewDiagnostic = {
      reviewer_member_id: 'safety',
      reviewer_model: 'gpt-6.2-sol',
      proposal_id: secondFinding.id,
      code: 'code_content_unverified',
      text: 'Path-only claim about src/app.py',
    };
    const proposalsWithReviews: PanelTraceProposal[] = [
      { ...firstFinding, peer_reviews: [challengeFor(firstFinding.id)] },
      secondFinding,
      { ...risk, peer_reviews: [challengeFor(risk.id)] },
    ];
    const fixtureWith = (diagnosed: boolean): RunPanelTraceResponse => ({
      ...base,
      trace: {
        ...base.trace!,
        cross_review: { enabled: true },
        members: [
          {
            ...member,
            proposals: proposalsWithReviews.map((proposal) =>
              diagnosed && proposal.id === secondFinding.id
                ? { ...proposal, cross_review_diagnostics: [diagnostic] }
                : proposal),
          },
          ...base.trace!.members.slice(1),
        ],
      },
    });

    const container = doc.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    const render = (diagnosed: boolean) => act(async () => {
      root!.render(
        createElement(RelayNodePanel, {
          node: makeSpecialistNode('ux-copy', 'UX & Copy'),
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data: fixtureWith(diagnosed) },
        }),
      );
    });
    const renderedIds = () => collectElements(container, (el) => 'data-proposal-id' in el.attributes)
      .map((el) => el.attributes['data-proposal-id']);

    await render(false);
    expect(renderedIds()).toEqual([firstFinding.id, risk.id, secondFinding.id]);
    const headings = collectElements(container, (el) => el.tagName === 'H3').map((el) => el.textContent);
    expect(headings.slice(0, 3)).toEqual([copy.headings.finding, copy.headings.risk, copy.headings.finding]);

    await render(true);
    expect(renderedIds()).toEqual([firstFinding.id, risk.id, secondFinding.id]);

    const secondFindingElement = collectElements(
      container,
      (el) => el.attributes['data-proposal-id'] === secondFinding.id,
    )[0];
    assert(secondFindingElement, 'Missing unreviewed mixed-kind proposal');
    expect(secondFindingElement.textContent).toContain(crossCopy.notReviewed);
    expect(secondFindingElement.textContent).toContain(crossCopy.codeContentUnverified);
  });

  test('V4c: the cross-review drawer class list and stylesheet contain no green tokens', async () => {
    const { doc } = setupDom();
    const fixture = makeCrossReviewDrawerFixture();
    const container = doc.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(
        createElement(RelayNodePanel, {
          node: makeSpecialistNode('ux-copy', 'UX & Copy'),
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data: fixture.data },
        }),
      );
    });

    const classList = [
      ...new Set(collectElements(container, () => true).flatMap((el) => el.className.split(/\s+/)).filter(Boolean)),
    ].join(' ');
    const forbiddenStrings = [
      '--status-passed',
      '--status-waiting',
      '--status-failed',
      'status-passed',
      'variant-passed',
      'green',
      'emerald',
    ];
    for (const token of forbiddenStrings) {
      expect(classList.toLowerCase(), `rendered class token ${token}`).not.toContain(token);
    }

    const css = readFileSync(new URL('./PanelTraceSection.css', import.meta.url), 'utf8');
    for (const token of forbiddenStrings) {
      expect(css.toLowerCase(), `stylesheet token ${token}`).not.toContain(token);
    }
    expect(css, 'stylesheet must not contain hex colours').not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    expect(css, 'stylesheet must not contain rgb( colours').not.toMatch(/\brgba?\(/i);
  });

  test('V5: failed specialist shows recorded error, no data-proposal-id, and no report section', () => {
    setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const base = makeStructuredFixture();
    const failedMember: PanelTraceMember = {
      member_id: 'broken',
      perspective: 'Broken Specialist',
      provider: 'claude_sub',
      model: 'haiku',
      ok: false,
      error: 'CLI timed out after 30s',
      structured: false,
      report_file: '',
      proposals: [],
    };
    const data: RunPanelTraceResponse = {
      ...base,
      trace: { ...base.trace!, members: [...base.trace!.members, failedMember] },
      reports: { ...base.reports, broken: { text: 'SHOULD_NOT_APPEAR', truncated: false, bytes: 17 } },
    };

    const html = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: makeSpecialistNode('broken', 'Broken Specialist'),
        state: 'failed',
        locale: 'en',
        panelTrace: { status: 'ready', data },
      }),
    );

    expect(html).toContain(copy.failedTitle);
    expect(html).toContain('CLI timed out after 30s');
    expect(html).not.toContain('data-proposal-id');
    expect(html).not.toContain('panel-trace__report');
    expect(html).not.toContain(copy.fullReport);
    expect(html).not.toContain('SHOULD_NOT_APPEAR');
  });

  test('V6: unstructured report shows unstructured note and full text with no headings or data-proposal-id', () => {
    setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const base = makeStructuredFixture();
    const unstructuredMember: PanelTraceMember = {
      member_id: 'freeform',
      perspective: 'Freeform Reviewer',
      provider: 'codex_sub',
      model: 'gpt',
      ok: true,
      error: '',
      structured: false,
      report_file: 'freeform.md',
      proposals: [],
    };
    const data: RunPanelTraceResponse = {
      ...base,
      trace: { ...base.trace!, members: [...base.trace!.members, unstructuredMember] },
      reports: {
        ...base.reports,
        freeform: { text: 'Unstructured prose report body.', truncated: false, bytes: 31 },
      },
    };

    const html = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: makeSpecialistNode('freeform', 'Freeform Reviewer'),
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data },
      }),
    );

    expect(html).toContain(copy.unstructured);
    expect(html).toContain('Unstructured prose report body.');
    expect(html).not.toContain(copy.headings.finding);
    expect(html).not.toContain(copy.headings.recommendation);
    expect(html).not.toContain(copy.headings.risk);
    expect(html).not.toContain('data-proposal-id');
  });

  test('V7: synthesizer with disagreements renders disagreements first with both sides, perspectives, rule, rule_text, and reason', () => {
    setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const data = makeStructuredFixture();

    const html = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: SYNTHESIZER_NODE,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data },
      }),
    );

    const firstDecisionTag = /<article[^>]*class="[^"]*panel-trace__decision[^"]*"[^>]*>/.exec(html)?.[0] ?? '';
    expect(firstDecisionTag).toContain('data-disagreement="true"');
    expect(html.indexOf('Error handling copy')).toBeLessThan(html.indexOf('Non-disputed spacing'));

    expect(html).toContain(copy.disagreementsTitle);
    expect(html).toContain(copy.otherDecisionsTitle);
    expect(html).toContain(copy.sideAdopted);
    expect(html).toContain(copy.sideTurnedDown);
    expect(html).toContain('UX &amp; Copy');
    expect(html).toContain('Source &amp; Safety');
    expect(html).toContain(copy.ruleLabel);
    expect(html).toContain(copy.rules.ux_refinement);
    expect(html).toContain('Keep user errors actionable');
    expect(html).toContain(copy.reasonLabel);
    expect(html).toContain('Too verbose for inline banner');
  });

  test('V8: clicking turned-down proposal button calls onSelectProposal and focusProposalId focuses target element', async () => {
    const { doc } = setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const data = makeStructuredFixture();
    const onSelectProposal = vi.fn();

    const container = doc.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(
        createElement(RelayNodePanel, {
          node: SYNTHESIZER_NODE,
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data },
          onSelectProposal,
        }),
      );
    });

    const expectedAria = copy.openProposal('safety-F1', 'Source & Safety');
    const followButton = collectElements(
      container,
      (el) =>
        el.tagName === 'BUTTON' &&
        (el.attributes['aria-label'] === expectedAria || el.textContent.includes('safety-F1')),
    )[0];
    assert(followButton, 'Expected follow button for safety-F1');
    expect(followButton.attributes.type).toBe('button');
    expect(followButton.disabled).toBe(false);
    expect(followButton.attributes['aria-label']).toBe(expectedAria);

    await act(async () => {
      (propsOf(followButton).onClick as () => void)();
    });
    expect(onSelectProposal).toHaveBeenCalledWith('safety', 'safety-F1');

    // Now follow to the specialist view with focusProposalId set.
    await act(async () => {
      root!.render(
        createElement(RelayNodePanel, {
          node: makeSpecialistNode('safety', 'Source & Safety'),
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data },
          focusProposalId: 'safety-F1',
        }),
      );
    });

    const focusedEl = doc.activeElement;
    assert(focusedEl, 'Expected document.activeElement to be set');
    expect(focusedEl.getAttribute('data-proposal-id')).toBe('safety-F1');
    expect(focusedEl.getAttribute('data-focused')).toBe('true');
  });

  test('V8b: jumping to a second proposal in the same specialist clears the previous data-focused', async () => {
    const { doc } = setupDom();
    const data = makeStructuredFixture();
    const node = makeSpecialistNode('ux-copy', 'UX & Copy');
    const container = doc.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    const render = (focusProposalId: string) => act(async () => {
      root!.render(
        createElement(RelayNodePanel, {
          node,
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data },
          focusProposalId,
        }),
      );
    });
    const proposal = (proposalId: string) => collectElements(
      container,
      (el) => el.attributes['data-proposal-id'] === proposalId,
    )[0];

    await render('ux-copy-F1');
    const firstProposal = proposal('ux-copy-F1');
    expect(firstProposal?.attributes['data-focused']).toBe('true');

    await render('ux-copy-R1');
    expect(proposal('ux-copy-R1')?.attributes['data-focused']).toBe('true');
    expect(firstProposal?.attributes['data-focused']).toBeUndefined();
  });

  test('V9: zero disagreements renders exactly one [data-field="no-disagreement"], no sides, and no data-disagreement="true"', () => {
    setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const base = makeStructuredFixture();
    const data: RunPanelTraceResponse = {
      ...base,
      trace: {
        ...base.trace!,
        decisions: [{ ...base.trace!.decisions[0], id: 'D1', disagreement: false }],
        decision_count: 1,
        disagreement_count: 0,
      },
    };

    const html = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: SYNTHESIZER_NODE,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data },
      }),
    );

    expect(html.match(/data-field="no-disagreement"/g)).toHaveLength(1);
    expect(html).toContain(copy.noDisagreement);
    expect(html).not.toContain('panel-trace__sides');
    expect(html).not.toContain('data-disagreement="true"');
  });

  test('V10: missing and malformed decisions_status render their status line without decision list, and malformed puts error in details', async () => {
    const { doc } = setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const base = makeStructuredFixture();

    const missingData: RunPanelTraceResponse = {
      ...base,
      trace: {
        ...base.trace!,
        decisions_status: 'missing',
        decisions_valid: false,
        decisions_error: '',
        decisions: [],
        decision_count: 0,
        disagreement_count: 0,
      },
    };
    const missingHtml = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: SYNTHESIZER_NODE,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data: missingData },
      }),
    );
    expect(missingHtml).toContain(copy.decisionsMissing);
    expect(missingHtml).not.toContain('panel-trace__decision');
    expect(missingHtml).not.toContain(copy.disagreementsTitle);
    expect(missingHtml).not.toContain(copy.otherDecisionsTitle);

    const malformedData: RunPanelTraceResponse = {
      ...base,
      trace: {
        ...base.trace!,
        decisions_status: 'malformed',
        decisions_valid: false,
        decisions_error: 'bad_entry:1',
        decisions: [],
        decision_count: 0,
        disagreement_count: 0,
      },
    };
    const container = doc.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(
        createElement(RelayNodePanel, {
          node: SYNTHESIZER_NODE,
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data: malformedData },
        }),
      );
    });

    const malformedHtml = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: SYNTHESIZER_NODE,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data: malformedData },
      }),
    );
    expect(malformedHtml).toContain(copy.decisionsMalformed);
    expect(malformedHtml).not.toContain('panel-trace__decision');

    const detailsBody = collectElements(container, (el) =>
      el.className.split(/\s+/).includes('context-drawer__details-body'),
    )[0];
    assert(detailsBody, 'Missing .context-drawer__details-body');
    expect(detailsBody.textContent).toContain(copy.decisionsErrorLabel);
    expect(detailsBody.textContent).toContain('bad_entry:1');
  });

  test('V11: invalid_references renders invalid id under invalidRefsTitle, not as a button, and never inside adopted side', async () => {
    const { doc } = setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const base = makeStructuredFixture();
    const data: RunPanelTraceResponse = {
      ...base,
      trace: {
        ...base.trace!,
        decisions_status: 'invalid_references',
        decisions_valid: false,
        decisions: [
          {
            id: 'D1',
            topic: 'Disputed choice',
            decision: 'Pick UX over Safety',
            rule: 'ux_refinement',
            rule_text: '',
            adopted: ['ux-copy-R1'],
            turned_down: [{ proposal_id: 'safety-F1', reason: 'Too complex' }],
            invalid_references: [{ proposal_id: 'ghost-R9', role: 'adopted' }],
            disagreement: true,
          },
        ],
        decision_count: 1,
        disagreement_count: 1,
      },
    };

    const html = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: SYNTHESIZER_NODE,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data },
      }),
    );

    expect(html).toContain(copy.decisionsHaveInvalid);
    expect(html).toContain(copy.invalidRefsTitle);
    expect(html).toContain('ghost-R9');
    expect(html.indexOf(copy.invalidRefsTitle)).toBeLessThan(html.indexOf('ghost-R9'));

    const adoptedIdx = html.indexOf(copy.sideAdopted);
    const turnedDownIdx = html.indexOf(copy.sideTurnedDown);
    const adoptedSection = html.slice(adoptedIdx, turnedDownIdx);
    expect(adoptedSection).not.toContain('ghost-R9');

    const container = doc.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(
        createElement(RelayNodePanel, {
          node: SYNTHESIZER_NODE,
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data },
        }),
      );
    });

    const buttonsWithGhost = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent.includes('ghost-R9'),
    );
    expect(buttonsWithGhost).toHaveLength(0);
  });

  test('V12: old run (has_trace: false) on both node types shows noRecord plus existing facts and nothing else', () => {
    setupDom();
    const copy = MESSAGES.en.guided.relay.panelTrace;
    const oldData: RunPanelTraceResponse = {
      run_id: 'run-old',
      has_panel: true,
      has_trace: false,
      trace: null,
      reports: {},
      master_spec: null,
    };

    for (const node of [makeSpecialistNode('ux-copy', 'UX & Copy'), SYNTHESIZER_NODE]) {
      const html = renderToStaticMarkup(
        createElement(RelayNodePanel, {
          node,
          state: 'passed',
          locale: 'en',
          panelTrace: { status: 'ready', data: oldData },
        }),
      );
      expect(html).toContain('data-field="panel-trace-none"');
      expect(html).toContain(copy.noRecord);
      expect(html).toContain('data-field="state"');
      expect(html).toContain('data-field="role"');
      expect(html).toContain('data-field="model"');
      expect(html).not.toContain(copy.disagreementsTitle);
      expect(html).not.toContain(copy.headings.finding);
      expect(html).not.toContain(copy.masterSpecTitle);
      expect(html).not.toContain(copy.fullReport);
    }
  });

  test('V13: has_panel: false and non-panel nodes render no .panel-trace element', () => {
    setupDom();
    const nonPanelData: RunPanelTraceResponse = {
      run_id: 'run-no-panel',
      has_panel: false,
      has_trace: false,
      trace: null,
      reports: {},
      master_spec: null,
    };
    const validData = makeStructuredFixture();

    const htmlNoPanel = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: SYNTHESIZER_NODE,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data: nonPanelData },
      }),
    );
    expect(htmlNoPanel).not.toContain('panel-trace');

    const htmlPlanner = renderToStaticMarkup(
      createElement(RelayNodePanel, {
        node: PLANNER_NODE,
        state: 'passed',
        locale: 'en',
        panelTrace: { status: 'ready', data: validData },
      }),
    );
    expect(htmlPlanner).not.toContain('panel-trace');
  });

  test('V14: RelayNodePanel without panelTrace prop renders unchanged markup', () => {
    setupDom();
    for (const node of [PLANNER_NODE, SYNTHESIZER_NODE]) {
      const html = renderToStaticMarkup(
        createElement(RelayNodePanel, {
          node,
          state: 'passed',
          locale: 'en',
        }),
      );
      expect(html).not.toContain('panel-trace');
      expect(html).toContain('context-drawer__head');
      expect(html).toContain('context-drawer__upper');
      expect(html).toContain('data-field="state"');
      expect(html).toContain('context-drawer__details');
      expect(html).toContain('data-field="role"');
      expect(html).toContain('data-field="model"');
      expect(html).toContain('data-field="cost"');
      expect(html).toContain('data-field="elapsed"');
    }
  });
});

describe('Phase 8 M2 color, client, i18n, and guardrails', () => {
  test('V15: rendered markup across all fixtures contains no status-passed, variant-passed, green, or emerald', () => {
    setupDom();
    const base = makeStructuredFixture();
    const fixtures: Array<{ node: WorkflowNode; panelTrace: { status: 'loading' | 'ready' | 'error'; data?: RunPanelTraceResponse } }> = [
      { node: makeSpecialistNode('ux-copy', 'UX & Copy'), panelTrace: { status: 'ready', data: base } },
      {
        node: makeSpecialistNode('broken', 'Broken'),
        panelTrace: {
          status: 'ready',
          data: {
            ...base,
            trace: {
              ...base.trace!,
              members: [
                ...base.trace!.members,
                {
                  member_id: 'broken',
                  perspective: 'Broken',
                  provider: 'claude_sub',
                  model: 'haiku',
                  ok: false,
                  error: 'Failed call',
                  structured: false,
                  report_file: '',
                  proposals: [],
                },
              ],
            },
          },
        },
      },
      {
        node: makeSpecialistNode('raw', 'Raw'),
        panelTrace: {
          status: 'ready',
          data: {
            ...base,
            trace: {
              ...base.trace!,
              members: [
                ...base.trace!.members,
                {
                  member_id: 'raw',
                  perspective: 'Raw',
                  provider: 'claude_sub',
                  model: 'sonnet',
                  ok: true,
                  error: '',
                  structured: false,
                  report_file: 'raw.md',
                  proposals: [],
                },
              ],
            },
            reports: { ...base.reports, raw: { text: 'Plain report', truncated: false, bytes: 12 } },
          },
        },
      },
      { node: SYNTHESIZER_NODE, panelTrace: { status: 'ready', data: base } },
      {
        node: SYNTHESIZER_NODE,
        panelTrace: {
          status: 'ready',
          data: {
            ...base,
            trace: { ...base.trace!, decisions: [], decision_count: 0, disagreement_count: 0 },
          },
        },
      },
      {
        node: SYNTHESIZER_NODE,
        panelTrace: {
          status: 'ready',
          data: {
            ...base,
            trace: { ...base.trace!, decisions_status: 'missing', decisions_valid: false, decisions: [] },
          },
        },
      },
      {
        node: SYNTHESIZER_NODE,
        panelTrace: {
          status: 'ready',
          data: {
            ...base,
            trace: {
              ...base.trace!,
              decisions_status: 'malformed',
              decisions_valid: false,
              decisions_error: 'not_json',
              decisions: [],
            },
          },
        },
      },
      {
        node: SYNTHESIZER_NODE,
        panelTrace: {
          status: 'ready',
          data: { run_id: 'r1', has_panel: true, has_trace: false, trace: null, reports: {}, master_spec: null },
        },
      },
      { node: SYNTHESIZER_NODE, panelTrace: { status: 'loading' } },
      { node: SYNTHESIZER_NODE, panelTrace: { status: 'error' } },
    ];

    const forbidden = ['status-passed', 'variant-passed', 'green', 'emerald'];
    for (const item of fixtures) {
      const html = renderToStaticMarkup(
        createElement(RelayNodePanel, {
          node: item.node,
          state: 'passed',
          locale: 'en',
          panelTrace: item.panelTrace,
        }),
      );
      for (const word of forbidden) {
        expect(html.toLowerCase()).not.toContain(word);
      }
    }
  });

  test('V16: static sources of PanelTraceSection.tsx, PanelTraceSection.css, and panelTrace.ts forbid status/green/hex/rgb tokens', () => {
    const files = [
      ['PanelTraceSection.tsx', readFileSync(new URL('./PanelTraceSection.tsx', import.meta.url), 'utf8')],
      ['PanelTraceSection.css', readFileSync(new URL('./PanelTraceSection.css', import.meta.url), 'utf8')],
      ['panelTrace.ts', readFileSync(new URL('./panelTrace.ts', import.meta.url), 'utf8')],
    ] as const;

    const forbiddenStrings = [
      '--status-passed',
      '--status-waiting',
      '--status-failed',
      "'passed'",
      '"passed"',
      'variant="passed"',
      "variant='passed'",
      'green',
      'emerald',
    ];
    for (const [name, source] of files) {
      expect(source.length, `${name} must not be empty`).toBeGreaterThan(0);
      for (const token of forbiddenStrings) {
        expect(source, `${name} must not contain ${token}`).not.toContain(token);
      }
      expect(source, `${name} must not contain hex colors`).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
      expect(source, `${name} must not contain rgb( colors`).not.toMatch(/\brgba?\(/i);
    }
  });

  test('V17: BatonApiClient.getRunPanelTrace encodes runId without query in local mode and returns shape (c) in demo mode', async () => {
    const expectedLocal: RunPanelTraceResponse = makeStructuredFixture();
    const localFetch = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ status: 'ok', version: 'test' }))
      .mockResolvedValueOnce(Response.json(expectedLocal));

    const localClient = new BatonApiClient('', localFetch);
    await localClient.init();
    const localRes = await localClient.getRunPanelTrace('a b');
    expect(localRes).toEqual(expectedLocal);
    expect(localFetch.mock.calls.slice(1)).toEqual([['/api/runs/a%20b/panel-trace', undefined]]);

    const demoFetch = vi.fn<typeof fetch>();
    const demoClient = new BatonApiClient('', demoFetch);
    const demoRes = await demoClient.getRunPanelTrace('a b');
    expect(demoRes).toEqual({
      run_id: 'a b',
      has_panel: false,
      has_trace: false,
      trace: null,
      reports: {},
      master_spec: null,
    });
    expect(demoFetch).not.toHaveBeenCalled();
  });

  test('V18: MESSAGES.en/zh.guided.relay.panelTrace share identical keys and EN copy is pure ASCII', () => {
    function keyPaths(node: unknown, prefix = ''): string[] {
      if (typeof node === 'string' || typeof node === 'function') return [prefix];
      if (!node || typeof node !== 'object') return [];
      const paths: string[] = [];
      for (const [key, value] of Object.entries(node)) {
        const next = prefix ? `${prefix}.${key}` : key;
        paths.push(...keyPaths(value, next));
      }
      return paths.sort();
    }

    function collectEnStrings(node: unknown, out: string[] = []): string[] {
      if (typeof node === 'string') {
        out.push(node);
      } else if (typeof node === 'function') {
        if (node.length >= 3) {
          out.push(String((node as (a: number, b: number, c: number) => string)(4, 2, 1)));
        } else if (node.length === 2) {
          out.push(String((node as (a: string, b: string) => string)('ux-R1', 'UX & Copy')));
        } else if (node.length === 1) {
          out.push(String((node as (a: unknown) => string)('Topic')));
          out.push(String((node as (a: unknown) => string)(250000)));
        } else {
          out.push(String((node as () => string)()));
        }
      } else if (node && typeof node === 'object') {
        for (const value of Object.values(node)) {
          collectEnStrings(value, out);
        }
      }
      return out;
    }

    const enTrace = MESSAGES.en.guided.relay.panelTrace;
    const zhTrace = MESSAGES.zh.guided.relay.panelTrace;
    expect(enTrace).toBeDefined();
    expect(zhTrace).toBeDefined();
    expect(keyPaths(enTrace)).toEqual(keyPaths(zhTrace));

    const enStrings = collectEnStrings(enTrace);
    expect(enStrings.length).toBeGreaterThan(20);
    for (const text of enStrings) {
      expect(text, `Non-ASCII EN string: ${text}`).toMatch(/^[\x00-\x7F]*$/);
    }
  });

  test('V19: GuidedWorkbench with a client lacking getRunPanelTrace and a selected panel node does not throw', async () => {
    vi.useFakeTimers();
    const { doc } = setupDom();

    let stored: GuidedSession = {
      schema_version: 1,
      active_stage: 'build',
      workspace_path: '/repo',
      brainstorm: {
        messages: [],
        checklist: [],
        latest_rfc_draft: '# RFC',
        selected_l0_model: null,
        has_online_draft: true,
      },
      workflow: {
        mode: 'overnight',
        lineup: { roles: { brainstorm_and_final_gate: 'codex' }, model_overrides: {} },
        preset: null,
        panel_enabled: true,
        launch_request_id: null,
        guided_selected_lineup: null,
      },
      active_run_id: 'r1',
      open_human_gate: null,
      open_drawer: null,
    };

    const panelSnapshot: LiveRunSnapshot = {
      run: { id: 'r1', status: 'RUNNING' },
      milestones: [],
      tasks: [],
      events: [
        { id: 1, kind: 'panel_started', message: 'Panel started' },
        {
          id: 2,
          kind: 'panel_member_completed',
          payload_json: JSON.stringify({
            member_id: 'ux',
            perspective: 'UX',
            provider: 'claude_sub',
            model: 'sonnet',
            ok: true,
          }),
        },
        { id: 3, kind: 'panel_synthesized', message: 'Synthesized' },
      ],
      quotas: [],
    };
    // Verify buildLiveRunGraph produces the expected synthesizer node id.
    expect(buildLiveRunGraph(panelSnapshot, 'en').graph.nodes.some((n) => n.id === 'live-panel-synthesizer')).toBe(true);

    const legacyClient = {
      getGuidedSession: vi.fn(async () => structuredClone(stored)),
      saveGuidedSession: vi.fn(async (patch: GuidedSessionPatch) => {
        stored = { ...stored, ...patch } as GuidedSession;
        return structuredClone(stored);
      }),
      resetGuidedSession: vi.fn(),
      getWorkspaceInfo: vi.fn(async () => ({ path: '/repo' })),
      getRun: vi.fn(async () => panelSnapshot),
      getLatestRun: vi.fn(async () => panelSnapshot),
      getRelayTimeline: vi.fn(async (id: string) => ({ run_id: id, calls: 0, lanes: [], range: null })),
      getRunHandoffs: vi.fn(async (id: string) => ({ run_id: id, handoffs: [], receipts: [] })),
      brainstormChat: vi.fn(async () => ({})),
      brainstormConfirm: vi.fn(),
      startRun: vi.fn(),
      resolveRunTask: vi.fn(),
    } as unknown as BatonApiClient;

    let view: ReactNode;
    const container = doc.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    function Probe() {
      view = useGuidedWorkbenchView({
        locale: 'en',
        client: legacyClient,
        liveSnapshot: panelSnapshot,
        onFollowRun: vi.fn(),
        onResetSession: vi.fn(),
      });
      return null;
    }

    await act(async () => {
      root!.render(createElement(Probe));
    });

    const canvas = elements(view).find((node) => typeof node.type === 'function' && node.type.name === 'GuidedLiveCanvas');
    assert(canvas, 'Expected GuidedLiveCanvas element');

    await act(async () => {
      (canvas.props.onSelect as (selection: RelaySelection) => void)({
        kind: 'node',
        id: 'live-panel-synthesizer',
      });
      vi.advanceTimersByTime(400);
    });

    const nodePanel = elements(view).find((node) => node.type === RelayNodePanel);
    assert(nodePanel, 'Expected RelayNodePanel for selected synthesizer node');
    expect((nodePanel.props.node as WorkflowNode).id).toBe('live-panel-synthesizer');
  });

  test('V20 — focused .react-flow__node activates on Enter and Space without intercepting inner buttons', async () => {
    const { resolveActivatedNodeId } = await import('../CanvasWorkspace');
    const doc = new FocusTestDocument();
    const nodeDiv = doc.createElement('div');
    nodeDiv.className = 'react-flow__node react-flow__node-baton';
    nodeDiv.setAttribute('data-id', 'live-panel-synthesizer');
    const innerBtn = doc.createElement('button');
    nodeDiv.appendChild(innerBtn);

    expect(resolveActivatedNodeId({ key: 'Enter', target: nodeDiv })).toBe('live-panel-synthesizer');
    expect(resolveActivatedNodeId({ key: ' ', target: nodeDiv })).toBe('live-panel-synthesizer');
    expect(resolveActivatedNodeId({ key: 'Tab', target: nodeDiv })).toBeNull();
    expect(resolveActivatedNodeId({ key: 'Enter', ctrlKey: true, target: nodeDiv })).toBeNull();
    expect(resolveActivatedNodeId({ key: 'Enter', target: innerBtn })).toBeNull();
  });
});
