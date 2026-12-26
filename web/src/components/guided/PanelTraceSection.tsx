import './PanelTraceSection.css';
import { useLayoutEffect, useRef } from 'react';
import type {
  ArtifactText,
  PanelTrace,
  PanelTraceDecision,
  PanelTraceInvalidReference,
  PanelTraceMember,
  PanelTraceProposal,
  RunPanelTraceResponse,
} from '../../api/client';
import { PANEL_SYNTHESIZER_NODE_ID } from '../../engine/liveRunGraph';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Badge } from '../ui/badge';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownDocument } from '../ui/MarkdownDocument';
import { MarkdownInline } from '../ui/MarkdownView';
import {
  orderDecisions,
  orderProposalsForDrawer,
  proposalOutcomes,
  proposalOwner,
  proposalsByKind,
  specialistMemberId,
  unverifiedCodeDiagnostics,
  validPeerReviews,
  type ProposalOutcome,
} from './panelTrace';

export interface PanelTraceLoadState {
  status: 'loading' | 'ready' | 'error';
  data?: RunPanelTraceResponse;
}

interface PanelTraceSectionProps {
  nodeId: string;
  locale: Locale;
  panelTrace: PanelTraceLoadState;
  focusProposalId?: string | null;
  onSelectProposal?: (memberId: string, proposalId: string) => void;
}

type PanelTraceCopy = (typeof MESSAGES)[Locale]['guided']['relay']['panelTrace'];
type CrossReviewCopy = (typeof MESSAGES)[Locale]['guided']['crossReview'];

const PROPOSAL_KINDS = ['finding', 'recommendation', 'risk'] as const;

function TruncationNote({ artifact, copy }: { artifact: ArtifactText; copy: PanelTraceCopy }) {
  return artifact.truncated ? <p className="panel-trace__meta">{copy.truncated(artifact.bytes)}</p> : null;
}

function OutcomeLine({ outcome, copy, locale }: { outcome: ProposalOutcome; copy: PanelTraceCopy; locale: Locale }) {
  if (outcome.kind === 'adopted') {
    return <li><span>{copy.byline}</span>{' '}<Badge variant="secondary">{copy.adoptedIn(outcome.topic)}</Badge></li>;
  }
  if (outcome.kind === 'conflict') {
    return <li><span>{copy.byline}</span>{' '}<Badge variant="outline">{copy.conflictIn(outcome.topic)}</Badge></li>;
  }
  return (
    <li>
      <span>{copy.byline}</span>{' '}
      <Badge variant="outline">{copy.turnedDownIn(outcome.topic)}</Badge>{' '}
      <span>{copy.reasonLabel} {outcome.reason ? <MarkdownInline text={outcome.reason} locale={locale} /> : copy.noReason}</span>
    </li>
  );
}

function ProposalReviews({ proposal, copy, locale }: { proposal: PanelTraceProposal; copy: CrossReviewCopy; locale: Locale }) {
  const reviews = validPeerReviews(proposal);
  const diagnostics = unverifiedCodeDiagnostics(proposal);
  return (
    <>
      {reviews.length > 0 ? (
        <ul className="panel-trace__reviews">
          {reviews.map((review, index) => (
            <li className="panel-trace__review" key={`${proposal.id}-review-${index}`}>
              <code>{review.reviewer_model}</code>{' '}
              <span className="panel-trace__review-verdict">
                {review.verdict === 'challenge' ? copy.challenge : copy.endorse}
              </span>{' '}
              <span className="panel-trace__review-evidence">
                <MarkdownInline text={review.evidence.map((evidence) => evidence.quote).join(' ')} locale={locale} />
              </span>
            </li>
          ))}
        </ul>
      ) : <p className="panel-trace__reviews-empty">{copy.notReviewed}</p>}
      {diagnostics.length > 0 ? (
        <ul className="panel-trace__diagnostics">
          {diagnostics.map((_diagnostic, index) => (
            <li className="panel-trace__diagnostic" key={`${proposal.id}-diagnostic-${index}`}>
              <span className="panel-trace__label">{copy.codeContentUnverified}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

function ProposalItem({ proposal, outcomes, copy, crossCopy, locale }: {
  proposal: PanelTraceProposal;
  outcomes: ProposalOutcome[];
  copy: PanelTraceCopy;
  crossCopy?: CrossReviewCopy;
  locale: Locale;
}) {
  return (
    <div className="panel-trace__proposal-block">
      <ul className="panel-trace__proposal-card">
        <li className="panel-trace__proposal" data-proposal-id={proposal.id} tabIndex={-1}>
          <code>[{proposal.id}]</code>
          <MarkdownAuto className="panel-trace__proposal-text" text={proposal.text} locale={locale} />
          {proposal.citations.length > 0 ? (
            <div className="panel-trace__citations">
              <h4>{copy.citedPaths}</h4>
              <ul>
                {proposal.citations.map((citation, index) => (
                  <li key={`${proposal.id}-citation-${index}`}>
                    <code>{citation.raw}</code>{' '}
                    {!citation.found ? <Badge variant="outline">{copy.notFound}</Badge> : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {crossCopy && <ProposalReviews proposal={proposal} copy={crossCopy} locale={locale} />}
        </li>
      </ul>
      <ul className="panel-trace__outcomes">
        {outcomes.length > 0
          ? outcomes.map((outcome, index) => (
            <OutcomeLine key={`${outcome.decisionId}-${outcome.kind}-${index}`} outcome={outcome} copy={copy} locale={locale} />
          ))
          : <li><span>{copy.byline}</span>{' '}<Badge variant="outline">{copy.notReferenced}</Badge></li>}
      </ul>
    </div>
  );
}

function groupProposalsForDrawer(member: PanelTraceMember, crossReviewEnabled: boolean) {
  if (!crossReviewEnabled) {
    const grouped = proposalsByKind(member);
    return PROPOSAL_KINDS.map((kind) => ({ kind, proposals: grouped[kind] }));
  }

  const groups: { kind: PanelTraceProposal['kind']; proposals: PanelTraceProposal[] }[] = [];
  for (const proposal of orderProposalsForDrawer(member)) {
    if (proposal.kind !== 'finding' && proposal.kind !== 'recommendation' && proposal.kind !== 'risk') continue;
    const previous = groups[groups.length - 1];
    if (previous && previous.kind === proposal.kind) previous.proposals.push(proposal);
    else groups.push({ kind: proposal.kind, proposals: [proposal] });
  }
  for (const kind of PROPOSAL_KINDS) {
    if (!groups.some((group) => group.kind === kind)) groups.push({ kind, proposals: [] });
  }
  return groups;
}

function SpecialistTrace({ nodeId, data, copy, crossCopy, locale }: {
  nodeId: string;
  data: RunPanelTraceResponse;
  copy: PanelTraceCopy;
  crossCopy: CrossReviewCopy;
  locale: Locale;
}) {
  const trace = data.trace!;
  const memberId = specialistMemberId(nodeId);
  const member = trace.members.find((entry) => entry.member_id === memberId);
  if (!member) return <p>{copy.noRecordForMember}</p>;
  if (!member.ok) {
    return <p><span>{copy.failedTitle}</span>{' '}<code>{member.error || copy.noErrorRecorded}</code></p>;
  }
  const report = Object.hasOwn(data.reports, member.member_id) ? data.reports[member.member_id] ?? null : null;
  if (!member.structured) {
    return (
      <>
        <p>{copy.unstructured}</p>
        {report ? (
          <>
            <MarkdownDocument
              text={report.text}
              locale={locale}
              className="panel-trace__report"
              rawClassName="panel-trace__report"
            />
            <TruncationNote artifact={report} copy={copy} />
          </>
        ) : <p>{copy.reportUnavailable}</p>}
      </>
    );
  }

  const crossReviewEnabled = trace.cross_review?.enabled === true;
  const groups = groupProposalsForDrawer(member, crossReviewEnabled);
  const outcomes = proposalOutcomes(trace);
  return (
    <>
      {groups.map((group, index) => (
        <section className="panel-trace__proposal-group" key={`${group.kind}-${index}`}>
          <h3>{copy.headings[group.kind]}</h3>
          {group.proposals.length > 0 ? (
            <div className="panel-trace__proposal-list">
              {group.proposals.map((proposal) => (
                <ProposalItem
                  key={proposal.id}
                  proposal={proposal}
                  outcomes={outcomes.get(proposal.id) ?? []}
                  copy={copy}
                  crossCopy={crossReviewEnabled ? crossCopy : undefined}
                  locale={locale}
                />
              ))}
            </div>
          ) : <p>{copy.noneUnderHeading}</p>}
        </section>
      ))}
    </>
  );
}

function ruleDescription(decision: PanelTraceDecision, copy: PanelTraceCopy, locale: Locale): string {
  const rule = (copy.rules as Record<string, string>)[decision.rule] ?? String(decision.rule);
  if (!decision.rule_text) return rule;
  return `${rule}${locale === 'en' ? ': ' : ' — '}${decision.rule_text}`;
}

function ProposalReference({ trace, proposalId, copy, onSelectProposal }: {
  trace: PanelTrace;
  proposalId: string;
  copy: PanelTraceCopy;
  onSelectProposal?: (memberId: string, proposalId: string) => void;
}) {
  const owner = proposalOwner(trace, proposalId);
  if (!owner) return <code>{proposalId}</code>;
  return (
    <button
      type="button"
      className="panel-trace__proposal-link"
      aria-label={copy.openProposal(proposalId, owner.perspective)}
      onClick={() => onSelectProposal?.(owner.member_id, proposalId)}
    >
      <code>[{proposalId}]</code>{' '}{owner.perspective} <span>({owner.member_id})</span>
    </button>
  );
}

function InvalidReferences({ entries, copy }: {
  entries: PanelTraceInvalidReference[];
  copy: PanelTraceCopy;
}) {
  if (entries.length === 0) return null;
  const roles = copy.invalidRole as Record<string, string>;
  return (
    <div className="panel-trace__invalid-refs">
      <h5>{copy.invalidRefsTitle}</h5>
      <ul>
        {entries.map((entry, index) => (
          <li key={`${entry.proposal_id}-${entry.role}-${index}`}>
            <code>{entry.proposal_id}</code>{' '}{roles[entry.role] ?? entry.role}
          </li>
        ))}
      </ul>
    </div>
  );
}

function DecisionFacts({ decision, copy, locale }: {
  decision: PanelTraceDecision;
  copy: PanelTraceCopy;
  locale: Locale;
}) {
  return (
    <>
      <h4><MarkdownInline text={decision.topic} locale={locale} /></h4>
      <p><span className="panel-trace__label">{copy.decisionLabel}</span> <MarkdownInline text={decision.decision} locale={locale} /></p>
      <p><span className="panel-trace__label">{copy.ruleLabel}</span> <MarkdownInline text={ruleDescription(decision, copy, locale)} locale={locale} /></p>
    </>
  );
}

function DisagreementDecision({ decision, trace, copy, locale, onSelectProposal }: {
  decision: PanelTraceDecision;
  trace: PanelTrace;
  copy: PanelTraceCopy;
  locale: Locale;
  onSelectProposal?: (memberId: string, proposalId: string) => void;
}) {
  return (
    <article className="panel-trace__decision" data-disagreement="true">
      <DecisionFacts decision={decision} copy={copy} locale={locale} />
      <div className="panel-trace__sides">
        <section className="panel-trace__side">
          <h5>{copy.sideAdopted}</h5>
          {decision.adopted.length > 0 ? (
            <ul>
              {decision.adopted.map((proposalId) => (
                <li key={proposalId}>
                  <ProposalReference trace={trace} proposalId={proposalId} copy={copy} onSelectProposal={onSelectProposal} />
                </li>
              ))}
            </ul>
          ) : <p>{copy.noneAdopted}</p>}
        </section>
        <section className="panel-trace__side">
          <h5>{copy.sideTurnedDown}</h5>
          <ul>
            {decision.turned_down.map((entry, index) => (
              <li key={`${entry.proposal_id}-${index}`}>
                <ProposalReference trace={trace} proposalId={entry.proposal_id} copy={copy} onSelectProposal={onSelectProposal} />
                {' '}<span>{copy.reasonLabel} {entry.reason ? <MarkdownInline text={entry.reason} locale={locale} /> : copy.noReason}</span>
              </li>
            ))}
          </ul>
        </section>
      </div>
      <InvalidReferences entries={decision.invalid_references} copy={copy} />
    </article>
  );
}

function OtherDecision({ decision, trace, copy, locale, onSelectProposal }: {
  decision: PanelTraceDecision;
  trace: PanelTrace;
  copy: PanelTraceCopy;
  locale: Locale;
  onSelectProposal?: (memberId: string, proposalId: string) => void;
}) {
  return (
    <li className="panel-trace__other-decision">
      <DecisionFacts decision={decision} copy={copy} locale={locale} />
      {decision.adopted.length > 0 ? (
        <ul className="panel-trace__references">
          {decision.adopted.map((proposalId) => (
            <li key={proposalId}>
              <ProposalReference trace={trace} proposalId={proposalId} copy={copy} onSelectProposal={onSelectProposal} />
            </li>
          ))}
        </ul>
      ) : null}
      <InvalidReferences entries={decision.invalid_references} copy={copy} />
    </li>
  );
}

function SynthesizerTrace({ data, copy, locale, onSelectProposal }: {
  data: RunPanelTraceResponse;
  copy: PanelTraceCopy;
  locale: Locale;
  onSelectProposal?: (memberId: string, proposalId: string) => void;
}) {
  const trace = data.trace!;
  if (trace.decisions_status === 'missing') return <p>{copy.decisionsMissing}</p>;
  if (trace.decisions_status === 'malformed') return <p>{copy.decisionsMalformed}</p>;
  const ordered = orderDecisions(trace);
  return (
    <>
      {trace.decisions_status === 'invalid_references' ? <p>{copy.decisionsHaveInvalid}</p> : null}
      {ordered.disagreements.length === 0 ? (
        <p data-field="no-disagreement">{copy.noDisagreement}</p>
      ) : (
        <section className="panel-trace__decision-group">
          <h3>{copy.disagreementsTitle}</h3>
          {ordered.disagreements.map((decision) => (
            <DisagreementDecision
              key={decision.id}
              decision={decision}
              trace={trace}
              copy={copy}
              locale={locale}
              onSelectProposal={onSelectProposal}
            />
          ))}
        </section>
      )}
      {ordered.others.length > 0 ? (
        <section className="panel-trace__decision-group">
          <h3>{copy.otherDecisionsTitle}</h3>
          <ul className="panel-trace__other-decisions">
            {ordered.others.map((decision) => (
              <OtherDecision
                key={decision.id}
                decision={decision}
                trace={trace}
                copy={copy}
                locale={locale}
                onSelectProposal={onSelectProposal}
              />
            ))}
          </ul>
        </section>
      ) : null}
    </>
  );
}

export function PanelTraceSection({
  nodeId,
  locale,
  panelTrace,
  focusProposalId,
  onSelectProposal,
}: PanelTraceSectionProps) {
  const sectionRoot = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const root = sectionRoot.current;
    if (!root || panelTrace.status !== 'ready' || !focusProposalId) return;
    const candidates = Array.from(root.querySelectorAll('[data-proposal-id]'));
    const target = candidates.find(
      (element) => element.getAttribute('data-proposal-id') === focusProposalId,
    );
    if (!target) return;
    target.setAttribute('data-focused', 'true');
    (target as HTMLElement).focus?.();
    (target as HTMLElement).scrollIntoView?.({ block: 'nearest' });
    return () => { target.removeAttribute('data-focused'); };
  }, [focusProposalId, nodeId, panelTrace.data, panelTrace.status]);

  const copy = MESSAGES[locale].guided.relay.panelTrace;
  const crossCopy = MESSAGES[locale].guided.crossReview;
  if (panelTrace.status === 'loading') {
    return <section ref={sectionRoot} className="panel-trace"><p>{copy.loading}</p></section>;
  }
  if (panelTrace.status === 'error') {
    return <section ref={sectionRoot} className="panel-trace"><p>{copy.loadFailed}</p></section>;
  }
  const data = panelTrace.data;
  if (!data || !data.has_panel) return null;
  if (!data.has_trace || !data.trace) {
    return (
      <section ref={sectionRoot} className="panel-trace">
        <p data-field="panel-trace-none">{copy.noRecord}</p>
      </section>
    );
  }
  return (
    <section ref={sectionRoot} className="panel-trace">
      {nodeId === PANEL_SYNTHESIZER_NODE_ID
        ? <SynthesizerTrace data={data} copy={copy} locale={locale} onSelectProposal={onSelectProposal} />
        : <SpecialistTrace nodeId={nodeId} data={data} copy={copy} crossCopy={crossCopy} locale={locale} />}
    </section>
  );
}

export function PanelTraceDetails({ nodeId, locale, panelTrace }: Omit<PanelTraceSectionProps, 'focusProposalId' | 'onSelectProposal'>) {
  if (panelTrace.status !== 'ready' || !panelTrace.data?.has_panel || !panelTrace.data.has_trace) {
    return null;
  }
  const data = panelTrace.data;
  const trace = data.trace;
  if (!trace) return null;
  const copy = MESSAGES[locale].guided.relay.panelTrace;
  if (nodeId === PANEL_SYNTHESIZER_NODE_ID) {
    const masterSpec = data.master_spec;
    return (
      <section className="panel-trace__technical">
        {trace.decisions_status === 'malformed' ? (
          <p><span className="panel-trace__label">{copy.decisionsErrorLabel}:</span>{' '}<code>{trace.decisions_error}</code></p>
        ) : null}
        <h3>{copy.masterSpecTitle}</h3>
        {masterSpec ? (
          <>
            <MarkdownDocument
              text={masterSpec.text}
              locale={locale}
              className="panel-trace__report"
              rawClassName="panel-trace__report"
            />
            <TruncationNote artifact={masterSpec} copy={copy} />
          </>
        ) : <p>{copy.masterSpecUnavailable}</p>}
        <p className="panel-trace__meta">
          {copy.countsLine(trace.proposal_count, trace.decision_count, trace.disagreement_count)}
        </p>
      </section>
    );
  }

  const memberId = specialistMemberId(nodeId);
  const member = trace.members.find((entry) => entry.member_id === memberId);
  if (!member?.ok || !member.structured) return null;
  const report = Object.hasOwn(data.reports, member.member_id) ? data.reports[member.member_id] ?? null : null;
  return (
    <section className="panel-trace__technical">
      <h3>{copy.fullReport}</h3>
      {report ? (
        <>
          <MarkdownDocument
            text={report.text}
            locale={locale}
            className="panel-trace__report"
            rawClassName="panel-trace__report"
          />
          <TruncationNote artifact={report} copy={copy} />
        </>
      ) : <p>{copy.reportUnavailable}</p>}
    </section>
  );
}
