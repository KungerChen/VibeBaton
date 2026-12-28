import { ApiError } from '../../api/client';
import type { Locale } from '../../i18n/messages';
import { parseHash } from '../../lib/hashRoute';
import { isWorkspaceIdentity } from '../../lib/workspaceEvents';
import { DEFAULT_MEMORY_INJECT_CHARS } from './types';
import type {
  AddMemoryRequest, AdvancedConfig, AssistantCompactResult, AssistantConfig, AssistantConfigUpdate, AssistantExportRequest,
  AssistantExportResponse, AssistantModelsResponse, AssistantProfile, AssistantProfileResponse, AssistantQuota,
  AssistantSessionTelemetry, AssistantUsage,
  CardError, CardReceipt, CardResult, CardView, ChatEvent, ChatRequest, ChatStopResponse,
  ConfirmCardResult, DismissCardResult, LogRecord, LogSession, MemoryItem, MemoryOverview, PatchMemoryRequest,
  ProbeResponse, QuestionItem, QuestionOption, QuestionView, RefreshCardResult, StudioDestination, WorkspaceDetails,
  WorkspaceIdentity,
} from './types';

const ROOT = '/api/assistant';
const JSON_HEADERS = { 'Content-Type': 'application/json' };

type ConfigPayload = Omit<AssistantConfig, 'advanced'> & {
  advanced: Omit<AdvancedConfig, 'memoryInjectChars'> & { memory_inject_chars?: number };
};

function configView({ advanced, show_thinking, ...config }: ConfigPayload): AssistantConfig {
  const { memory_inject_chars = DEFAULT_MEMORY_INJECT_CHARS, ...limits } = advanced;
  return {
    ...config,
    show_thinking: show_thinking === true,
    advanced: { ...limits, memoryInjectChars: memory_inject_chars },
  };
}

function workspaceRequestPath(path: string, expectedWorkspace?: WorkspaceIdentity): string {
  if (!expectedWorkspace) return path;
  const query = new URLSearchParams({ expected_workspace: JSON.stringify(expectedWorkspace) });
  return `${path}?${query}`;
}

export interface AssistantChat {
  /** Resolves on a terminal event or successful local stop. HTTP and stream failures reject. */
  readonly finished: Promise<void>;
  /** Aborts the local stream immediately. Sends a server stop for an accepted turn. */
  stop(): Promise<ChatStopResponse | null>;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

async function requireOk(response: Response): Promise<void> {
  if (response.ok) return;
  const body: unknown = await response.json().catch(() => null);
  const data = isRecord(body) ? body : undefined;
  const message = typeof data?.error === 'string' ? data.error : response.statusText || `HTTP ${response.status}`;
  throw new ApiError(response.status, message, data);
}

type CardPayload = Omit<CardView, 'cardId' | 'workspacePath' | 'workspaceGeneration' | 'afterRepoRead' | 'createdAt' | 'receipt' | 'reason'> & {
  card_id: string;
  workspace_path: string;
  workspace_generation: number;
  after_repo_read: boolean;
  created_at?: number;
  receipt?: CardReceipt | null;
  reason?: string | null;
};

function cardView(payload: unknown): CardView {
  if (!isRecord(payload) || typeof payload.card_id !== 'string' || !payload.card_id) {
    throw new ApiError(502, 'The assistant card is missing a card ID');
  }
  const card = payload as unknown as CardPayload;
  return {
    cardId: card.card_id, action: card.action, scope: card.scope, rows: card.rows, notes: card.notes,
    workspacePath: card.workspace_path, workspaceGeneration: card.workspace_generation,
    afterRepoRead: card.after_repo_read, relaxing: card.relaxing, status: card.status,
    ...(Number.isFinite(card.created_at) ? { createdAt: card.created_at } : {}),
    receipt: card.receipt ?? undefined, reason: card.reason ?? undefined, replayed: card.replayed,
  };
}

function cardError(cause: unknown): CardError | undefined {
  if (!(cause instanceof ApiError)) return;
  if (cause.status === 404) {
    return { ok: false, status: 404, code: 'CARD_NOT_FOUND', message: cause.message };
  }
  if (cause.status === 403 && cause.code === 'LOCAL_DESKTOP_ONLY') {
    return { ok: false, status: 403, code: 'LOCAL_DESKTOP_ONLY' };
  }
  if (cause.status !== 409) return;

  const code = cause.code;
  const data: unknown = cause.data;
  const reason = isRecord(data) ? data.reason : undefined;
  switch (code) {
    case 'CARD_STALE':
      if (reason === 'workspace_changed' || reason === 'state_changed') {
        return { ok: false, status: 409, code, reason };
      }
      return;
    case 'CARD_FAILED':
      if (typeof reason === 'string') return { ok: false, status: 409, code, reason };
      return;
    case 'CARD_DISMISSED':
      return { ok: false, status: 409, code };
    case 'SESSION_BUSY':
      return { ok: false, status: 409, code, message: cause.message };
  }
}

function studioDestination(value: unknown): StudioDestination | undefined {
  if (typeof value !== 'string') return;
  const route = parseHash(value);
  if (route.view !== 'none') return route;
}

function text(value: unknown): value is string {
  return typeof value === 'string' && value.trim() !== '';
}

// Mirror of assistant_questions.py. Lengths count code points like Python len().
const QUESTION_FENCE = /`{3,}|~{3,}/;
const QUESTION_URL = new RegExp(String.raw`(?:[a-z][a-z0-9+.-]*://|(?<![a-z0-9])//[^\s/]+|www\.`
  + String.raw`|(?<![a-z0-9])(?:javascript|vbscript):\s*\S`
  + String.raw`|(?<![a-z0-9])(?:http|https|ftp|ftps|ws|wss|mailto|tel|sms|facetime|facetime-audio|skype|sip|sips|xmpp`
  + String.raw`|file|blob|about|urn|magnet|geo|callto|intent|news|irc|ircs):\S`
  + String.raw`|(?<![a-z0-9])[a-z][a-z0-9+.-]*-(?:call|phone|sms|tel):\+[0-9][0-9().-]*`
  + String.raw`|(?<![a-z0-9])[a-z][a-z0-9+.-]{1,20}:(?:[^\s@]+@[^\s@]+\.[^\s@]+|/\S|[^\s?]+\?[a-z0-9_.-]+=`
  + String.raw`|[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?::\d+)?(?:/\S*)?))`, 'i');
const DATA_PREFIX = /(?<![a-z0-9])data:/gi;
const MIME_TOKEN = "[!#$%&'*+\\-.^_`{|}~0-9A-Za-z]+";
const MEDIA_TYPE = new RegExp(`^${MIME_TOKEN}/${MIME_TOKEN}$`);
const DATA_PARAM = new RegExp(String.raw`^${MIME_TOKEN}=(?:${MIME_TOKEN}|"(?:\\.|[^"\\])*")$`);
const CONTROL = /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u;

function dataHeader(rest: string): string[] | undefined {
  const parts: string[] = [];
  let start = 0;
  let quoted = false;
  let escaped = false;
  for (let index = 0; index < rest.length; index += 1) {
    const char = rest[index];
    if (quoted) {
      if (escaped) escaped = false;
      else if (char === '\\') escaped = true;
      else if (char === '"') quoted = false;
    } else if (char === '"') quoted = true;
    else if (char === ';' || char === ',') {
      parts.push(rest.slice(start, index).trim());
      if (char === ',') return parts;
      start = index + 1;
    }
  }
}

function isDataUrlHeader([head, ...params]: string[]): boolean {
  if (!head && !params.length) return true;
  if (head && !MEDIA_TYPE.test(head)) return false;
  return params.every((param, index) => (param.toLowerCase() === 'base64' && index === params.length - 1)
    || DATA_PARAM.test(param));
}

function hasUrl(value: string): boolean {
  if (QUESTION_URL.test(value)) return true;
  for (const match of value.matchAll(DATA_PREFIX)) {
    const rest = value.slice(match.index + match[0].length);
    if (!rest) continue;
    if (!/^\s/.test(rest)) return true;
    const parts = dataHeader(rest);
    if (parts && isDataUrlHeader(parts)) return true;
  }
  return false;
}

function plainText(value: unknown, maximum: number, { multiline = false, required = true } = {}): value is string {
  if (typeof value !== 'string' || (required && !value.trim()) || [...value].length > maximum) return false;
  const checked = multiline ? value.replace(/[\n\t]/g, '') : value;
  return !CONTROL.test(checked) && !QUESTION_FENCE.test(value) && !hasUrl(value);
}

function onlyFields(value: Record<string, unknown>, allowed: readonly string[]): boolean {
  return Object.keys(value).every((key) => allowed.includes(key));
}

function questionOption(value: unknown, index: number): QuestionOption | undefined {
  if (!isRecord(value) || !onlyFields(value, ['id', 'label', 'description', 'recommended'])
    || value.id !== `opt_${index + 1}` || !plainText(value.label, 60)) return;
  const { label, description, recommended } = value;
  const id = `opt_${index + 1}`;
  if ((description !== undefined && !plainText(description, 120, { required: false }))
    || (recommended !== undefined && typeof recommended !== 'boolean')) return;
  return { id, label, ...(description ? { description } : {}), ...(recommended ? { recommended } : {}) };
}

function questionItem(value: unknown, index: number): QuestionItem | undefined {
  if (!isRecord(value) || !onlyFields(value, ['id', 'prompt', 'options', 'allow_custom'])
    || value.id !== `q_${index + 1}` || !plainText(value.prompt, 300, { multiline: true })
    || typeof value.allow_custom !== 'boolean'
    || !Array.isArray(value.options) || value.options.length < 2 || value.options.length > 6) return;
  const options = value.options.map(questionOption);
  if (!options.every((option) => option !== undefined)
    || options.filter((option) => option.recommended).length > 1) return;
  return { id: `q_${index + 1}`, prompt: value.prompt, options, allowCustom: value.allow_custom };
}

/** Mirror the server contract. Any malformed part drops the whole group. */
function questionView(payload: Record<string, unknown>): QuestionView | undefined {
  const { question_group_id: groupId, workspace_path: workspacePath, workspace_generation: workspaceGeneration } = payload;
  if (!onlyFields(payload, ['session_id', 'question_group_id', 'questions', 'workspace_path', 'workspace_generation'])
    || typeof groupId !== 'string' || !/^[0-9a-f]{12}$/.test(groupId)
    || !text(workspacePath) || !Number.isSafeInteger(workspaceGeneration)
    || !Array.isArray(payload.questions) || payload.questions.length < 1 || payload.questions.length > 4) return;
  const questions = payload.questions.map(questionItem);
  if (!questions.every((question) => question !== undefined)) return;
  return { groupId, questions, workspacePath, workspaceGeneration: workspaceGeneration as number, status: 'pending' };
}

/** The model listing error body still carries workspace choices and readiness. */
export function assistantModelsFromError(error: unknown): AssistantModelsResponse | null {
  const data = error instanceof ApiError ? error.data : undefined;
  if (!Array.isArray(data?.providers) || !Array.isArray(data.clis)) return null;
  return {
    ...(isWorkspaceIdentity(data.workspace) ? { workspace: data.workspace } : {}),
    source: typeof data.source === 'string' ? data.source : '',
    providers: data.providers as AssistantModelsResponse['providers'],
    clis: data.clis as AssistantModelsResponse['clis'],
    readiness: Array.isArray(data.readiness) ? data.readiness as AssistantModelsResponse['readiness'] : [],
    models: Array.isArray(data.models) ? data.models as AssistantModelsResponse['models'] : [],
    allow_manual: data.allow_manual === true,
  };
}

function chatEvent(frame: string): ChatEvent | undefined {
  let type = '';
  const data: string[] = [];
  for (const line of frame.split(/\r?\n/)) {
    if (line.startsWith('event:')) type = line.slice(6).replace(/^ /, '');
    if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
  }
  if (!data.length || !['status', 'delta', 'thinking_delta', 'tool', 'card', 'boundary', 'navigate', 'question', 'done',
    'error'].includes(type)) return;

  let payload: unknown;
  try {
    payload = JSON.parse(data.join('\n'));
  } catch {
    // A question is optional UI. A damaged one must not end the answer.
    if (type === 'question') return;
    throw new ApiError(502, 'The assistant sent invalid event data');
  }
  if (!isRecord(payload) || typeof payload.session_id !== 'string' || !payload.session_id) {
    if (type === 'question') return;
    throw new ApiError(502, 'The assistant event is missing a session ID');
  }
  const { session_id } = payload;
  if (type === 'card') return { type, session_id, card: cardView(payload) };
  if (type === 'boundary') {
    const { code, title, reason, alternative } = payload;
    const entryRoute = studioDestination(payload.entry_route);
    if (entryRoute && typeof code === 'string' && typeof title === 'string'
      && typeof reason === 'string' && typeof alternative === 'string') {
      return { type, session_id, boundary: { code, title, reason, alternative, entryRoute } };
    }
    return;
  }
  if (type === 'navigate') {
    const { label } = payload;
    const route = studioDestination(payload.route);
    if (route && typeof label === 'string') {
      const navigateNow = payload.navigate_now === true && payload.navigate_now_ignored !== 'dialog';
      return { type, session_id, navigate: { route: navigateNow ? { ...route, navigateNow: true } : route, label } };
    }
    return;
  }
  if (type === 'question') {
    const question = questionView(payload);
    return question && { type, session_id, question };
  }
  return { ...payload, type } as ChatEvent;
}

async function readChatEvents(
  body: ReadableStream<Uint8Array>, signal: AbortSignal, onEvent: (event: ChatEvent) => void,
): Promise<void> {
  const reader = body.getReader();
  const cancelReader = () => { void reader.cancel().catch(() => {}); };
  const decoder = new TextDecoder();
  const frameEnd = /\r?\n\r?\n/;
  let buffer = '';
  signal.addEventListener('abort', cancelReader, { once: true });
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (signal.aborted) return;
      if (done) throw new ApiError(502, 'The assistant stream ended before the answer finished');

      buffer += decoder.decode(value, { stream: true });
      let boundary: RegExpExecArray | null;
      while (!signal.aborted && (boundary = frameEnd.exec(buffer)) !== null) {
        const event = chatEvent(buffer.slice(0, boundary.index));
        buffer = buffer.slice(boundary.index + boundary[0].length);
        if (!event) continue;
        onEvent(event);
        if (event.type === 'done' || event.type === 'error') return;
      }
    }
  } finally {
    signal.removeEventListener('abort', cancelReader);
    cancelReader();
    reader.releaseLock();
  }
}

export class AssistantApiClient {
  constructor(private readonly fetchImpl: typeof fetch = (...args) => globalThis.fetch(...args)) {}

  async getConfig(): Promise<AssistantConfig> {
    return configView(await this.json<ConfigPayload>(`${ROOT}/config`));
  }

  async updateConfig(update: AssistantConfigUpdate): Promise<AssistantConfig> {
    const { memoryInjectChars, ...limits } = update.advanced ?? {};
    const body = update.advanced === undefined
      ? update
      : { ...update, advanced: { ...limits, memory_inject_chars: memoryInjectChars } };
    return configView(await this.json<ConfigPayload>(`${ROOT}/config`, 'PUT', body));
  }

  probe(api: Partial<AssistantConfig['api']> = {}): Promise<ProbeResponse> {
    return this.json(`${ROOT}/probe`, 'POST', { api });
  }

  getModels(): Promise<AssistantModelsResponse> {
    return this.json(`${ROOT}/models`);
  }

  /** Of the last days, from `since` until `until` in Unix seconds, or of the whole kept history. */
  getUsage(period?: number | { since: string; until: string }): Promise<AssistantUsage> {
    const query = typeof period === 'object' ? `?${new URLSearchParams(period)}` : period ? `?days=${period}` : '';
    return this.json(`${ROOT}/usage${query}`);
  }

  /** Which workspace Studio has open. The `key` read skips the git facts and returns at once. */
  fetchWorkspaceInfo(identity?: 'key'): Promise<WorkspaceIdentity & Partial<WorkspaceDetails>> {
    return this.json(`/api/workspace/info${identity ? `?identity=${identity}` : ''}`);
  }

  fetchMemory(expectedWorkspace?: WorkspaceIdentity): Promise<MemoryOverview> {
    return this.json(workspaceRequestPath(`${ROOT}/memory`, expectedWorkspace));
  }

  addMemory(input: AddMemoryRequest, expectedWorkspace?: WorkspaceIdentity): Promise<{ item: MemoryItem }> {
    return this.json(`${ROOT}/memory`, 'POST', { ...input, expected_workspace: expectedWorkspace });
  }

  patchMemory(id: string, patch: PatchMemoryRequest, expectedWorkspace?: WorkspaceIdentity): Promise<{ item: MemoryItem }> {
    return this.json(`${ROOT}/memory/${encodeURIComponent(id)}`, 'PATCH', { ...patch, expected_workspace: expectedWorkspace });
  }

  deleteMemory(id: string, expectedWorkspace?: WorkspaceIdentity): Promise<{ deleted: number }> {
    return this.json(workspaceRequestPath(`${ROOT}/memory/${encodeURIComponent(id)}`, expectedWorkspace), 'DELETE');
  }

  deleteMemories(ids: readonly string[], expectedWorkspace?: WorkspaceIdentity): Promise<{ deleted: number }> {
    return this.json(`${ROOT}/memory/delete`, 'POST', { ids, expected_workspace: expectedWorkspace });
  }

  clearMemory(expectedWorkspace?: WorkspaceIdentity): Promise<{ deleted: number }> {
    return this.json(`${ROOT}/memory/clear`, 'POST', { expected_workspace: expectedWorkspace });
  }

  fetchLogs(expectedWorkspace?: WorkspaceIdentity): Promise<LogSession[]> {
    return this.json(workspaceRequestPath(`${ROOT}/logs`, expectedWorkspace));
  }

  fetchLog(sessionId: string, expectedWorkspace?: WorkspaceIdentity): Promise<LogRecord[]> {
    return this.json(workspaceRequestPath(`${ROOT}/logs/${encodeURIComponent(sessionId)}`, expectedWorkspace));
  }

  deleteLog(sessionId: string, expectedWorkspace?: WorkspaceIdentity): Promise<{ deleted: boolean }> {
    return this.json(workspaceRequestPath(`${ROOT}/logs/${encodeURIComponent(sessionId)}`, expectedWorkspace), 'DELETE');
  }

  deleteLogRecord(sessionId: string, recordId: string, expectedWorkspace?: WorkspaceIdentity): Promise<{ deleted: boolean }> {
    const path = `${ROOT}/logs/${encodeURIComponent(sessionId)}/${encodeURIComponent(recordId)}`;
    return this.json(workspaceRequestPath(path, expectedWorkspace), 'DELETE');
  }

  exportAssistantData(input: AssistantExportRequest, expectedWorkspace?: WorkspaceIdentity): Promise<AssistantExportResponse> {
    return this.json(`${ROOT}/export`, 'POST', { ...input, expected_workspace: expectedWorkspace });
  }

  fetchProfile(locale?: Locale): Promise<AssistantProfileResponse> {
    const query = locale ? `?${new URLSearchParams({ lang: locale })}` : '';
    return this.json(`${ROOT}/profile${query}`);
  }

  /** One short, billed reply in an unsaved persona. */
  previewProfile(profile: AssistantProfile, locale: Locale): Promise<{ text: string; provider: string; model: string }> {
    return this.json(`${ROOT}/profile/preview`, 'POST', { profile, locale });
  }

  putProfile(profile: AssistantProfile): Promise<AssistantProfileResponse> {
    return this.json(`${ROOT}/profile`, 'PUT', { profile });
  }

  /** Known conflicts and missing cards are results. Transport failures reject. */
  confirmCard(cardId: string): Promise<ConfirmCardResult> {
    return this.cardRequest(cardId, 'confirm');
  }

  async refreshCard(cardId: string): Promise<RefreshCardResult> {
    const result = await this.cardRequest<unknown>(cardId, 'refresh');
    return result.ok ? { ok: true, data: cardView(result.data) } : result;
  }

  dismissCard(cardId: string): Promise<DismissCardResult> {
    return this.cardRequest(cardId, 'dismiss');
  }

  stopChat(sessionId: string): Promise<ChatStopResponse> {
    return this.json(`${ROOT}/chat/${encodeURIComponent(sessionId)}/stop`, 'POST');
  }

  compactSession(sessionId: string, expectedWorkspace?: WorkspaceIdentity): Promise<AssistantCompactResult> {
    const body = expectedWorkspace ? { expected_workspace: expectedWorkspace } : undefined;
    return this.json(`${ROOT}/chat/${encodeURIComponent(sessionId)}/compact`, 'POST', body);
  }

  fetchSessionTelemetry(sessionId: string, expectedWorkspace?: WorkspaceIdentity): Promise<AssistantSessionTelemetry> {
    return this.json(workspaceRequestPath(`${ROOT}/chat/${encodeURIComponent(sessionId)}/telemetry`, expectedWorkspace));
  }

  fetchQuota(provider: string, refresh = false): Promise<AssistantQuota> {
    const query = new URLSearchParams({ provider });
    if (refresh) query.set('refresh', '1');
    return this.json(`${ROOT}/quota?${query}`);
  }

  startChat(request: ChatRequest, onEvent: (event: ChatEvent) => void): AssistantChat {
    const controller = new AbortController();
    let sessionId: string | undefined;
    let closed = false;
    let stopping: Promise<ChatStopResponse | null> | undefined;

    const finished = this.streamChat(request, controller.signal, (event) => {
      sessionId ??= event.session_id;
      if (event.type === 'done' || event.type === 'error') closed = true;
      onEvent(event);
    }).catch((error: unknown) => {
      // HTTP errors can already be on their way when a user clicks Stop.
      if (!controller.signal.aborted || error instanceof ApiError) throw error;
    }).finally(() => {
      closed = true;
    });

    return {
      finished,
      stop: () => {
        if (stopping) return stopping;
        // Only the first event proves acceptance. The requested ID may belong to a competing turn.
        stopping = !closed && sessionId ? this.stopChat(sessionId) : Promise.resolve(null);
        controller.abort();
        return stopping;
      },
    };
  }

  private async streamChat(
    request: ChatRequest, signal: AbortSignal, onEvent: (event: ChatEvent) => void,
  ): Promise<void> {
    const response = await this.fetchImpl(`${ROOT}/chat`, {
      method: 'POST', headers: { ...JSON_HEADERS, Accept: 'text/event-stream' },
      body: JSON.stringify(request), signal,
    });
    await requireOk(response);
    if (signal.aborted) {
      void response.body?.cancel().catch(() => {});
      return;
    }
    const contentType = response.headers.get('Content-Type')?.split(';', 1)[0].trim().toLowerCase();
    if (contentType !== 'text/event-stream' || !response.body) {
      void response.body?.cancel().catch(() => {});
      throw new ApiError(502, 'The assistant did not return an event stream');
    }
    await readChatEvents(response.body, signal, onEvent);
  }

  private async json<T>(path: string, method: 'GET' | 'PUT' | 'POST' | 'PATCH' | 'DELETE' = 'GET', body?: object): Promise<T> {
    const init: RequestInit = body === undefined
      ? { method }
      : { method, headers: JSON_HEADERS, body: JSON.stringify(body) };
    const response = await this.fetchImpl(path, init);
    await requireOk(response);
    try {
      return await response.json() as T;
    } catch {
      throw new ApiError(502, `Invalid JSON response from ${path}`);
    }
  }

  private async cardRequest<T>(cardId: string, operation: 'confirm' | 'refresh' | 'dismiss'): Promise<CardResult<T>> {
    try {
      const data = await this.json<T>(`${ROOT}/cards/${encodeURIComponent(cardId)}/${operation}`, 'POST');
      return { ok: true, data };
    } catch (cause) {
      const error = cardError(cause);
      if (error) return error;
      throw cause;
    }
  }
}

export const assistantApi = new AssistantApiClient();

// Port of src/vibebaton/case_export.py::_SECRET_RE. Keep the token alternatives,
// scoped case folding and redaction boundaries in sync with Python on ES2022.
const PYTHON_WORD = String.raw`\p{L}\p{N}_`;
const PYTHON_SPACE = String.raw`\p{Z}\u0009-\u000D\u001C-\u001F\u0085`;
const WEBHOOK_PATH_END = `${PYTHON_SPACE}?#<>"'\``;
const REDACTED_RE = String.raw`\[REDACTED\]`;
const CASE_EXTRAS: Record<string, string> = { i: 'İı', k: 'K', s: 'ſ' };

/** Expand Python's scoped (?i:...) for the literal prefixes, preserving their punctuation. */
function foldPrefix(prefix: string): string {
  return prefix.replace(/\\.|[A-Za-z]/g, (letter) => {
    if (letter.length > 1) return letter;
    const lower = letter.toLowerCase();
    return `[${lower}${letter.toUpperCase()}${CASE_EXTRAS[lower] ?? ''}]`;
  });
}

const WEBHOOK_PREFIX = foldPrefix(
  String.raw`open\.(?:feishu\.cn|larksuite\.com)/open-apis/bot/v2/hook/`
  + String.raw`|hooks\.slack\.com/services/|(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/`,
);
const QUERY_PREFIX = foldPrefix('token|key|access_token|api_key|secret');
const SECRET_RE = new RegExp(
  String.raw`sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{16,}|gh[ousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}`
  + String.raw`|AIza[0-9A-Za-z_-]{20,}|(?:xox[bap]|xapp)-[A-Za-z0-9-]{10,}`
  + String.raw`|(?<bearer>(?<![${PYTHON_WORD}])${foldPrefix('Bearer')}[${PYTHON_SPACE}]+)[A-Za-z0-9._~+/=-]{8,}`
  + String.raw`|(?<webhook>(?<![${PYTHON_WORD}.-])(?:${WEBHOOK_PREFIX}))`
  + String.raw`(?!${REDACTED_RE}(?=$|[${WEBHOOK_PATH_END}]))[^${WEBHOOK_PATH_END}]+`
  + String.raw`|(?<query>[?&](?:${QUERY_PREFIX})=)`
  + String.raw`(?!${REDACTED_RE}(?=$|[&${PYTHON_SPACE}]))[^&${PYTHON_SPACE}]+`,
  'u',
);

export function detectSecret(text: string): boolean {
  return SECRET_RE.test(text);
}
