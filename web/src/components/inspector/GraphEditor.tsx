import { LoaderCircle } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import type { BatonApiClient, GraphValidateReviewSeparation } from '../../api/client';
import { useI18n } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import type { DoctorRoleRequest, DoctorRoleResult, WorkflowEdge, WorkflowNode } from '../../types/graph';
import { reviewSeparationForNode, type LabReviewSeparation } from '../lab/useLabState';
import { resolveDoctorTarget, serializeModelPin } from '../nodes/readiness';
import type { NodeDoctorProps, LabInspectorProps } from '../types';
import { Badge, type BadgeProps } from '../ui/badge';
import { Button } from '../ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '../ui/card';
import { Input, Label } from '../ui/input';
import { Switch } from '../ui/switch';

type EditableFieldProps = {
  name: string;
  label: string;
  placeholder?: string;
  list?: string;
} & (
  | { type?: 'text'; value: string | undefined; onCommit(value: string): void }
  | { type: 'number'; value: number | undefined; onCommit(value: number | undefined): void }
);

function EditableField(props: EditableFieldProps) {
  const { name, label, type = 'text', placeholder, list } = props;
  const inputId = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const savedValue = props.value?.toString() ?? '';

  return (
    <div className="right-inspector__field">
      <Label htmlFor={inputId}>{label}</Label>
      <Input
        id={inputId}
        name={name}
        type={type}
        value={draft ?? savedValue}
        placeholder={placeholder}
        list={list}
        onChange={(event) => setDraft(event.currentTarget.value)}
        onBlur={({ currentTarget: input }) => {
          setDraft(null);
          if (!input.validity.valid || input.value === savedValue) return;
          if (props.type === 'number') {
            props.onCommit(input.value === '' ? undefined : input.valueAsNumber);
          } else {
            props.onCommit(input.value);
          }
        }}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
            event.preventDefault();
            event.currentTarget.blur();
          }
        }}
      />
    </div>
  );
}

const DOCTOR_DEADLINE_MS = 5000;
let doctorSequence = 0;

export async function probeDoctorRole(
  client: Pick<BatonApiClient, 'doctorRole'>,
  request: DoctorRoleRequest,
): Promise<DoctorRoleResult | null> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const probe = client.doctorRole(request);
    void probe.catch(() => undefined);
    const deadline = new Promise<null>((resolve) => {
      timer = setTimeout(() => resolve(null), DOCTOR_DEADLINE_MS);
    });
    return await Promise.race([probe, deadline]);
  } finally {
    clearTimeout(timer);
  }
}

type DoctorFeedback =
  | { state: 'pending' }
  | { state: 'timeout' }
  | { state: 'error'; detail: string }
  | { state: 'result'; result: DoctorRoleResult };

function formatDoctorInstallHint(result: DoctorRoleResult, dshHint: string): string {
  if (result.provider === 'dsh_opencode' && (
    /opencode/i.test(result.install_hint)
    || result.install_hint === MESSAGES.en.nodeReadiness.dshInstallHint
    || result.install_hint === MESSAGES.zh.nodeReadiness.dshInstallHint
  )) {
    return dshHint;
  }
  return result.install_hint;
}

function DoctorControl({ mode, client, request, onDoctorResult }: Pick<NodeDoctorProps, 'onDoctorResult'> & Pick<LabInspectorProps, 'mode'> & {
  client: Pick<BatonApiClient, 'doctorRole'>;
  request: DoctorRoleRequest;
}) {
  const { messages: { nodeReadiness } } = useI18n();
  const [feedback, setFeedback] = useState<DoctorFeedback | null>(null);
  const requestSeqRef = useRef(0);
  const pending = feedback?.state === 'pending';
  const result = feedback?.state === 'result' ? feedback.result : null;
  const visibleInstallHint = result ? formatDoctorInstallHint(result, nodeReadiness.dshInstallHint) : '';

  useEffect(() => {
    requestSeqRef.current += 1;
    setFeedback(null);
    return () => {
      requestSeqRef.current += 1;
    };
  }, [client, request.provider, request.role, request.model]);

  async function runDoctor() {
    const requestSeq = ++requestSeqRef.current;
    const sequence = ++doctorSequence;
    setFeedback({ state: 'pending' });
    try {
      const result = await probeDoctorRole(client, request);
      if (requestSeqRef.current !== requestSeq) return;
      if (!result) {
        setFeedback({ state: 'timeout' });
        return;
      }
      const provider = result.provider || request.provider;
      const usesRoleProvider = !request.provider && !request.model?.includes(':');
      if (provider) onDoctorResult({ ...result, provider }, sequence, usesRoleProvider ? request.role : undefined);
      setFeedback({ state: 'result', result });
    } catch (error) {
      if (requestSeqRef.current !== requestSeq) return;
      setFeedback({ state: 'error', detail: error instanceof Error ? error.message : String(error) });
    }
  }

  return (
    <div className="grid gap-1.5">
      <Button
        type="button"
        className="justify-self-start"
        disabled={pending || (!request.provider && !request.role)}
        aria-busy={pending}
        onClick={() => void runDoctor()}
      >
        {pending && <LoaderCircle size={14} className="animate-spin" aria-hidden="true" />}
        {nodeReadiness.doctorButton}
      </Button>
      <div role="status" className="grid gap-1 break-words text-xs text-muted-foreground empty:hidden">
        {result && (
          <>
            {(result.ok || !visibleInstallHint) && (
              <strong className="text-foreground">{nodeReadiness.latency(result.latency_ms)}</strong>
            )}
            {result.detail && <span>{result.detail}</span>}
            {!result.ok && visibleInstallHint && (
              <span><strong className="text-foreground">{nodeReadiness.installHint}</strong> · {visibleInstallHint}</span>
            )}
            {mode === 'demo' && <span>{nodeReadiness.demoResultNote}</span>}
          </>
        )}
        {feedback?.state === 'timeout' && nodeReadiness.doctorTimeout}
        {feedback?.state === 'error' && feedback.detail}
      </div>
    </div>
  );
}

type NodeEditorProps = Pick<LabInspectorProps, 'mode' | 'onUpdateNode' | 'onToast'> & NodeDoctorProps & {
  client: Pick<BatonApiClient, 'doctorRole'>;
  node: WorkflowNode;
  providerListId: string;
  reviewSeparation?: LabReviewSeparation | null;
};

type ReviewSeparationStatus = GraphValidateReviewSeparation['nodes'][number]['status'];
const REVIEW_NODE_TYPES = new Set(['gate_node', 'merge_node', 'router_node', 'reviewer_node']);
const REVIEW_STATUS_VARIANT: Record<ReviewSeparationStatus, BadgeProps['variant']> = {
  unrestricted: 'outline',
  unknown: 'waiting',
  conflict: 'failed',
  ok: 'passed',
};

function ReviewSeparationPanel({ nodeId, reviewSeparation }: {
  nodeId: string;
  reviewSeparation: LabReviewSeparation;
}) {
  const { messages } = useI18n();
  const copy = messages.lab.reviewSeparation;
  const entry = reviewSeparation.evaluated
    ? reviewSeparation.nodes.find(({ node_id }) => node_id === nodeId)
    : undefined;
  return (
    <div className="grid gap-1.5 rounded-xl border border-border bg-muted/30 p-3" data-review-separation>
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-text-strong">{copy.title}</span>
        <Badge variant={!reviewSeparation.evaluated ? 'outline' : entry ? REVIEW_STATUS_VARIANT[entry.status] : 'outline'}>
          {!reviewSeparation.evaluated ? copy.notEvaluated : entry ? copy[entry.status] : copy.unknown}
        </Badge>
      </div>
      {reviewSeparation.evaluated && (
        <div className="grid gap-1">
          <span className="text-xs text-muted-foreground">{copy.upstreamWriters}</span>
          {entry && entry.upstream_writers.length > 0 ? (
            <ul className="m-0 flex list-none flex-wrap gap-1 p-0">
              {entry.upstream_writers.map((writer) => (
                <li key={writer} className="rounded bg-muted px-1.5 py-0.5 text-xs text-text-strong">
                  {writer}
                </li>
              ))}
            </ul>
          ) : (
            <span className="text-xs text-muted-foreground">—</span>
          )}
        </div>
      )}
    </div>
  );
}

export function NodeEditor({
  node, mode, client, providerListId, onUpdateNode, doctorTargets, onDoctorResult, reviewSeparation,
}: NodeEditorProps) {
  const { messages } = useI18n();
  const pinId = useId();
  const { id, type, label, role, config } = node;
  const { provider, model, max_loops: maxLoops, pinned, assigned_model } = config ?? {};
  const modelFields = {
    role,
    provider: typeof provider === 'string' ? provider : undefined,
    model: typeof model === 'string' ? model : undefined,
  };
  const isPinned = pinned === true;
  const assignedModel = typeof assigned_model === 'string' ? assigned_model.trim() || undefined : undefined;
  const target = resolveDoctorTarget({ ...modelFields, pinned: isPinned, assigned_model: assignedModel }, doctorTargets);
  const { request } = target;
  const hasLoopField = type === 'gate_node' || type === 'reviewer_node' || maxLoops !== undefined;
  const showsReviewSeparation = REVIEW_NODE_TYPES.has(type) || role === 'milestone_reviewer';
  const resolvedReviewSeparation = reviewSeparation ?? reviewSeparationForNode(node) ?? { evaluated: false };

  function updateModel(patch: Pick<DoctorRoleRequest, 'provider' | 'model'>) {
    const next = resolveDoctorTarget({
      ...modelFields,
      model: isPinned ? request.model : modelFields.model,
      ...patch,
    }, doctorTargets);
    const pin = isPinned ? serializeModelPin(true, { provider: next.provider, model: next.request.model }) : {};
    onUpdateNode(id, { ...patch, ...pin });
  }

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-1.5 flex-wrap">
          <span>{messages.inspector.nodeHeadingPrefix}</span>
          <span className="rounded bg-muted px-1.5 py-0.5 text-xs text-primary">{id}</span>
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="right-inspector__section">
          <EditableField
            name="label"
            label={messages.inspector.fields.label}
            value={label}
            onCommit={(value) => onUpdateNode(id, { label: value })}
          />
          <EditableField
            name="role"
            label={messages.inspector.fields.role}
            value={role}
            onCommit={(value) => onUpdateNode(id, { role: value })}
          />
          <EditableField
            name="provider"
            label={messages.inspector.fields.provider}
            value={modelFields.provider}
            list={mode === 'local' ? providerListId : undefined}
            onCommit={(value) => updateModel({ provider: value })}
          />
          <EditableField
            name="model"
            label={messages.inspector.fields.model}
            value={modelFields.model}
            placeholder="deepseek-v4.1-flash@max"
            onCommit={(value) => updateModel({ model: value })}
          />
          <div className="flex items-center justify-between gap-2">
            <div className="grid min-w-0 gap-0.5">
              <Label htmlFor={pinId}>{messages.nodeReadiness.pinModelOverride}</Label>
              {isPinned && assignedModel && (
                <span className="truncate text-xs text-muted-foreground" title={assignedModel}>
                  {assignedModel}
                </span>
              )}
            </div>
            <Switch
              id={pinId}
              checked={isPinned}
              disabled={!isPinned && !request.model}
              onCheckedChange={(checked) => onUpdateNode(id, serializeModelPin(checked, {
                provider: target.provider,
                model: request.model,
              }))}
            />
          </div>
          <DoctorControl
            mode={mode}
            client={client}
            request={request}
            onDoctorResult={onDoctorResult}
          />
          {hasLoopField && (
            <EditableField
              name="max_loops"
              label={messages.inspector.fields.maxLoops}
              type="number"
              value={typeof maxLoops === 'number' ? maxLoops : undefined}
              onCommit={(value) => onUpdateNode(id, { max_loops: value })}
            />
          )}
          {showsReviewSeparation && (
            <ReviewSeparationPanel
              nodeId={id}
              reviewSeparation={resolvedReviewSeparation}
            />
          )}
          <p className="m-0 text-xs leading-snug text-muted-foreground">
            {messages.inspector.canvasImmediateNote}
          </p>
        </div>
      </CardContent>
    </Card>
  );
}

export function EdgeEditor({ edge, onUpdateEdge }: Pick<LabInspectorProps, 'onUpdateEdge'> & { edge: WorkflowEdge }) {
  const { messages } = useI18n();
  const { id, sourceHandle, targetHandle, max_loops: maxLoops } = edge;
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-1.5 flex-wrap">
          <span>{messages.inspector.edgeHeadingPrefix}</span>
          <span className="rounded bg-muted px-1.5 py-0.5 text-xs text-primary">{id}</span>
        </CardTitle>
      </CardHeader>
      <CardContent>
        <div className="right-inspector__section">
          <EditableField
            name="sourceHandle"
            label={messages.inspector.fields.sourceHandle}
            placeholder={messages.inspector.fields.sourceHandlePlaceholder}
            value={sourceHandle}
            onCommit={(value) => onUpdateEdge(id, { sourceHandle: value || undefined })}
          />
          <EditableField
            name="targetHandle"
            label={messages.inspector.fields.targetHandle}
            placeholder={messages.inspector.fields.targetHandlePlaceholder}
            value={targetHandle}
            onCommit={(value) => onUpdateEdge(id, { targetHandle: value || undefined })}
          />
          <EditableField
            name="max_loops"
            label={messages.inspector.fields.maxLoops}
            type="number"
            value={maxLoops}
            onCommit={(value) => onUpdateEdge(id, { max_loops: value })}
          />
        </div>
      </CardContent>
    </Card>
  );
}
