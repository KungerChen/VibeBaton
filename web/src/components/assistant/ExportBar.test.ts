import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type { Locale } from '../../i18n/messages';
import { TestDocument, collectElements, propsOf, type TestElement } from '../../testSupport/reactDom';
import { ExportBar, type ExportBarProps } from './ExportBar';
import { ASSISTANT_STRINGS } from './strings';
import type { AssistantExportResponse } from './types';

const RESPONSE: AssistantExportResponse = {
  filename: 'assistant-export.md',
  content: '# Assistant export',
};

let root: Root | undefined;
let testDocument: TestDocument | undefined;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  testDocument = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mountExportBar(props: Partial<ExportBarProps> = {}) {
  const document = new TestDocument();
  testDocument = document;
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', {
    document,
    HTMLIFrameElement: class HTMLIFrameElement {},
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    matchMedia: () => ({ matches: false }),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => {
    root!.render(createElement(ExportBar, { locale: 'en', ...props }));
  });
  return container;
}

function stubClient(result: AssistantExportResponse = RESPONSE) {
  const exportAssistantData = vi.fn(async () => result);
  const client: NonNullable<ExportBarProps['client']> = { exportAssistantData };
  return { client, exportAssistantData };
}

function failingClient(error: ApiError) {
  const exportAssistantData = vi.fn(async () => { throw error; });
  const client: NonNullable<ExportBarProps['client']> = { exportAssistantData };
  return { client, exportAssistantData };
}

function selects(container: TestElement): TestElement[] {
  return collectElements(container, (element) => element.tagName === 'SELECT');
}

function downloadButton(container: TestElement, locale: Locale = 'en'): TestElement {
  const label = ASSISTANT_STRINGS[locale].export.download;
  const button = collectElements(container, (element) => element.tagName === 'BUTTON' && element.textContent === label)[0];
  if (!button) throw new Error('Download button not found');
  return button;
}

function redactionSwitch(container: TestElement): TestElement {
  const control = collectElements(container, (element) => element.attributes.role === 'switch')[0];
  if (!control) throw new Error('Redaction switch not found');
  return control;
}

async function choose(container: TestElement, index: number, value: string) {
  const control = selects(container)[index];
  await act(async () => {
    (propsOf(control).onChange as (event: { currentTarget: { value: string } }) => void)({
      currentTarget: { value },
    });
  });
}

async function toggleRedaction(container: TestElement) {
  await act(async () => {
    (propsOf(redactionSwitch(container)).onClick as () => void)();
  });
}

async function pressDownload(container: TestElement) {
  const button = downloadButton(container);
  await act(async () => {
    await (propsOf(button).onClick as () => Promise<void>)();
  });
}

function interceptDownload(document: TestDocument) {
  const anchor = Object.assign(document.createElement('a'), {
    href: '',
    download: '',
    click: vi.fn(),
    remove: vi.fn(() => document.body.removeChild(anchor)),
  });
  const createElement = document.createElement.bind(document);
  vi.spyOn(document, 'createElement').mockImplementation((tag) => tag === 'a' ? anchor : createElement(tag));
  const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:assistant-export');
  const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  return { anchor, createObjectURL, revokeObjectURL };
}

async function blobText(createObjectURL: ReturnType<typeof interceptDownload>['createObjectURL']) {
  const blob = createObjectURL.mock.calls[0][0];
  if (!(blob instanceof Blob)) throw new Error('Expected the download URL to wrap a Blob');
  return { blob, text: new TextDecoder().decode(await blob.arrayBuffer()) };
}

describe('ExportBar', () => {
  test('defaults to all items as Markdown with redaction on, then downloads the response filename as a Blob', async () => {
    const { client, exportAssistantData } = stubClient();
    const container = await mountExportBar({ client });
    const [scope, format] = selects(container);
    expect(propsOf(scope).value).toBe('all');
    expect(propsOf(format).value).toBe('markdown');
    expect(redactionSwitch(container).attributes['aria-checked']).toBe('true');
    expect(collectElements(container, (element) => element.attributes['data-primary'] === 'true')).toHaveLength(1);

    const { anchor, createObjectURL, revokeObjectURL } = interceptDownload(testDocument!);
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    await pressDownload(container);

    expect(exportAssistantData).toHaveBeenCalledExactlyOnceWith(
      { scope: 'all', format: 'markdown', redacted: true },
      undefined,
    );
    const { blob, text } = await blobText(createObjectURL);
    expect(text).toBe(RESPONSE.content);
    expect(blob.type).toBe('text/markdown;charset=utf-8');
    expect(anchor.href).toBe('blob:assistant-export');
    expect(anchor.download).toBe(RESPONSE.filename);
    expect(anchor.click).toHaveBeenCalledOnce();
    expect(anchor.remove).toHaveBeenCalledOnce();
    vi.runOnlyPendingTimers();
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith('blob:assistant-export');
  });

  test('exports only the checked items as JSON without redaction and binds the workspace', async () => {
    const workspace = { path: '/projects/alpha', generation: 7 };
    const { client, exportAssistantData } = stubClient({
      filename: 'assistant-export.json',
      content: '{"memory":[]}',
    });
    const container = await mountExportBar({
      client,
      selectedMemoryIds: ['memory-2'],
      selectedSessionIds: ['session-9'],
      expectedWorkspace: workspace,
    });
    expect(container.textContent).not.toContain('Ticked:');
    await choose(container, 0, 'selected');
    const statuses = collectElements(container, (element) => element.attributes.role === 'status');
    expect(statuses.map((element) => element.textContent)).toEqual(['Ticked: 1 memories, 1 conversations']);
    await choose(container, 1, 'json');
    await toggleRedaction(container);
    expect(redactionSwitch(container).attributes['aria-checked']).toBe('false');

    const { createObjectURL } = interceptDownload(testDocument!);
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    await pressDownload(container);

    expect(exportAssistantData).toHaveBeenCalledExactlyOnceWith({
      scope: 'selected',
      memory_ids: ['memory-2'],
      session_ids: ['session-9'],
      format: 'json',
      redacted: false,
    }, workspace);
    const { blob, text } = await blobText(createObjectURL);
    expect(text).toBe('{"memory":[]}');
    expect(blob.type).toBe('application/json');
    vi.runOnlyPendingTimers();
  });

  test('disables download and explains the missing selection when the checked scope is empty', async () => {
    const { client, exportAssistantData } = stubClient();
    const container = await mountExportBar({ client });
    await choose(container, 0, 'selected');

    expect(propsOf(downloadButton(container)).disabled).toBe(true);
    expect(container.textContent).toContain(ASSISTANT_STRINGS.en.errors.EMPTY_SELECTION);
    expect(collectElements(container, (element) => element.attributes.role === 'status')).toHaveLength(1);

    await pressDownload(container);
    expect(exportAssistantData).not.toHaveBeenCalled();
  });

  test.each([
    [400, 'EMPTY_SELECTION', ASSISTANT_STRINGS.en.errors.EMPTY_SELECTION],
    [400, 'INVALID_EXPORT', ASSISTANT_STRINGS.en.requestFailed],
    [413, 'EXPORT_TOO_LARGE', ASSISTANT_STRINGS.en.errors.EXPORT_TOO_LARGE],
  ] as const)('shows the export copy for an HTTP %i %s rejection', async (status, code, message) => {
    const { client } = failingClient(new ApiError(status, code, { code }));
    const container = await mountExportBar({ client });
    await pressDownload(container);

    const alert = collectElements(container, (element) => element.attributes.role === 'alert')[0];
    expect(alert?.textContent).toBe(message);
    expect(propsOf(downloadButton(container)).disabled).toBe(false);
  });

  test('keeps every control native, labelled and keyboard reachable', async () => {
    const container = await mountExportBar();
    const controls = collectElements(container, (element) => ['SELECT', 'BUTTON'].includes(element.tagName));
    expect(controls.map((element) => element.tagName)).toEqual(['SELECT', 'SELECT', 'BUTTON', 'BUTTON']);
    for (const control of controls) {
      expect(control.attributes.tabindex).toBeUndefined();
      expect(propsOf(control).disabled).toBeFalsy();
    }

    const [scope, format] = selects(container);
    const labels = collectElements(container, (element) => element.tagName === 'LABEL');
    expect(labels.some((label) => label.attributes.for === scope.attributes.id)).toBe(true);
    expect(labels.some((label) => label.attributes.for === format.attributes.id)).toBe(true);
    const toggle = redactionSwitch(container);
    expect(labels.some((label) => label.attributes.for === toggle.attributes.id)).toBe(true);
    expect(toggle.attributes['aria-labelledby']).toBeDefined();
    expect(collectElements(container, (element) => element.attributes.id === toggle.attributes['aria-labelledby']))
      .toHaveLength(1);
    const hint = collectElements(container, (element) => element.attributes.id === toggle.attributes['aria-describedby']);
    expect(hint.map((element) => element.textContent)).toEqual([ASSISTANT_STRINGS.en.export.redactedHint]);
  });
});
