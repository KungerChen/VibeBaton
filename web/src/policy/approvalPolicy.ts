/** The canonical approval gates, in the order shown to users and persisted. */
export const APPROVAL_GATES = [
  'task_scope_amendment',
  'milestone_amendment',
  'milestone_signoff',
  'final_merge',
] as const;

export type ApprovalGate = (typeof APPROVAL_GATES)[number];

export const KNOWN_DISABLED_PRESETS = ['full_auto'] as const;

export const APPROVAL_PRESETS = {
  step_by_step: APPROVAL_GATES,
  smart_guard: ['milestone_amendment', 'final_merge'],
  final_gate_only: ['final_merge'],
} as const satisfies Record<string, readonly ApprovalGate[]>;

export type ApprovalPreset = 'step_by_step' | 'smart_guard' | 'final_gate_only' | 'custom';

type EnabledPreset = keyof typeof APPROVAL_PRESETS;

const FINAL_MERGE_REQUIRED = 'final_merge is mandatory this phase.';
const POLICY_GATE_KINDS: ReadonlySet<string> = new Set([
  'task_scope_amendment',
  'milestone_amendment',
  'milestone_signoff',
]);

function disabledPresetError(name: string): Error {
  return new Error(`Approval preset '${name}' is disabled. ${FINAL_MERGE_REQUIRED}`);
}

function isApprovalGate(value: string): value is ApprovalGate {
  return (APPROVAL_GATES as readonly string[]).includes(value);
}

/** Validate an approval gate array and return its gates in canonical order. */
export function normalizeGates(raw: unknown): ApprovalGate[] {
  if (typeof raw === 'string' && (KNOWN_DISABLED_PRESETS as readonly string[]).includes(raw)) {
    throw disabledPresetError(raw);
  }
  if (!Array.isArray(raw) || raw.some((gate) => typeof gate !== 'string')) {
    throw new Error('Approval gates must be a list of strings.');
  }

  const gates = new Set<string>(raw as string[]);
  if (gates.delete('rfc_signoff')) {
    console.warn("Approval gate 'rfc_signoff' is deprecated and has been ignored.");
  }
  if (gates.delete('plan_amendment')) {
    gates.add('task_scope_amendment');
    gates.add('milestone_amendment');
  }

  const unknown = [...gates].filter((gate) => !isApprovalGate(gate)).sort();
  if (unknown.length) {
    throw new Error(`Unknown approval gates [${unknown.map((gate) => `'${gate}'`).join(', ')}].`);
  }
  if (!gates.has('final_merge')) throw new Error(FINAL_MERGE_REQUIRED);
  return APPROVAL_GATES.filter((gate) => gates.has(gate));
}

/** Resolve the gates of an enabled preset by exact name. */
export function gatesForPreset(name: string): ApprovalGate[] {
  if ((KNOWN_DISABLED_PRESETS as readonly string[]).includes(name)) throw disabledPresetError(name);
  if (!Object.hasOwn(APPROVAL_PRESETS, name)) throw new Error(`Unknown approval preset '${name}'.`);
  return [...APPROVAL_PRESETS[name as EnabledPreset]];
}

/** Return the preset matching the gate set, or custom. */
export function derivePreset(gates: Iterable<string>): ApprovalPreset {
  const selected = new Set(gates);
  for (const name of Object.keys(APPROVAL_PRESETS) as EnabledPreset[]) {
    const preset: readonly ApprovalGate[] = APPROVAL_PRESETS[name];
    if (selected.size === preset.length && preset.every((gate) => selected.has(gate))) return name;
  }
  return 'custom';
}

/** Whether a decision kind is one of the three adjustable policy gates. */
export function isPolicyGateKind(decisionKind: string | null | undefined): boolean {
  return decisionKind != null && POLICY_GATE_KINDS.has(decisionKind);
}
