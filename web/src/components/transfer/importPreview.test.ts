import { act, createElement } from 'react';
import type { ChangeEvent, ComponentProps, MouseEvent } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { flagship_4tier } from '../../data/presets/flagship_4tier';
import goldenCase from '../../engine/__fixtures__/goldenCase.json';
import { detectTransferInput } from '../../engine/caseReplay';
import { buildShareUrl } from '../../engine/shareUrl';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type TestElement, type TestNode } from '../../testSupport/reactDom';
import type { ButtonProps } from '../ui/button';
import { ImportTransferModal, type ImportTransferModalProps } from './ImportTransferModal';
import { buildImportPreview, localizeGraphError } from './importPreview';

const recipeJson = JSON.stringify(flagship_4tier);
const caseJson = JSON.stringify(goldenCase);

describe('buildImportPreview', () => {
  test('previews the golden run case with its replay metrics and redaction health', () => {
    const result = detectTransferInput(caseJson);
    expect(buildImportPreview(result, 'en')).toEqual({
      typeBadge: 'case',
      name: 'Sanitized Run Case',
      nodeCount: 4,
      edgeCount: 3,
      validationOk: true,
      validationErrors: [],
      redactionClean: true,
      durationLabel: '9.0s',
      taskSummary: '1/1',
      warnings: [],
    });
    expect(buildImportPreview(result, 'zh').durationLabel).toBe('9.0秒');
  });

  test('keeps a case with a redaction warning eligible for replay', () => {
    const result = detectTransferInput(JSON.stringify({
      ...goldenCase,
      redaction_report: { ...goldenCase.redaction_report, clean: false },
    }));
    expect(buildImportPreview(result, 'en')).toMatchObject({
      typeBadge: 'case',
      validationOk: true,
      redactionClean: false,
    });
  });

  test('reads input and case errors and the unreachable-node warning in the UI language', () => {
    const zh = MESSAGES.zh.transfer.importModal.errors;
    expect(buildImportPreview(detectTransferInput('hello', 'zh'), 'zh').validationErrors).toEqual([zh.notTransfer]);
    // Cut short, with a full stop behind it, and empty: the decoder says something else each time, in English.
    const link = 'http://127.0.0.1/#recipe=';
    for (const rest of ['eyJpZCI6ImEiLCJub2Rl', 'eyJpZCI6ImEifQ。', '']) {
      expect(buildImportPreview(detectTransferInput(link + rest, 'zh'), 'zh').validationErrors).toEqual([zh.brokenLink]);
    }
    expect(buildImportPreview(detectTransferInput('{"schema_version":"baton-case/v1"}', 'zh'), 'zh').validationErrors)
      .toEqual([zh.caseFields]);
    expect(detectTransferInput('{"schema_version":"baton-case/v2"}', 'zh')).toEqual({ kind: 'invalid', errors: [zh.caseSchema] });
    expect(detectTransferInput(JSON.stringify({ ...goldenCase, trace: [] }), 'zh'))
      .toEqual({ kind: 'invalid', errors: [zh.caseTraceEmpty] });
    expect(zh.notTransfer).not.toBe(MESSAGES.en.transfer.importModal.errors.notTransfer);
    // English stays the default for callers that pass no locale.
    expect(detectTransferInput('hello')).toEqual({ kind: 'invalid', errors: ['Enter a recipe, replay case, or recipe share link.'] });

    const withOrphan = {
      ...flagship_4tier,
      nodes: [...flagship_4tier.nodes, { id: 'orphan', type: 'merge_node', label: 'Orphan', config: { max_loops: 1 } }],
      edges: [...flagship_4tier.edges, { id: 'orphan-loop', source: 'orphan', target: 'orphan' }],
    };
    const result = detectTransferInput(JSON.stringify(withOrphan), 'zh');
    expect(result.kind).toBe('recipe');
    expect(buildImportPreview(result, 'zh').warnings).toEqual([zh.unreachableNode('orphan')]);
    expect(buildImportPreview(result, 'en').warnings).toEqual(["Unreachable node 'orphan'"]);
  });

  test('graph validation errors read in the UI language and keep the validator wording in English', () => {
    const en = MESSAGES.en.transfer.importModal.errors.graph;
    const zh = MESSAGES.zh.transfer.importModal.errors.graph;
    const samples: Array<[string, string]> = [
      [en.notObject('nodes[0].config'), zh.notObject('nodes[0].config')],
      [en.missingField('nodes[1]', 'id'), zh.missingField('nodes[1]', 'id')],
      [en.wrongType('nodes[1]', 'label', 'string'), zh.wrongType('nodes[1]', 'label', 'string')],
      [en.unknownNodeType('robot_node', 'nodes[2]'), zh.unknownNodeType('robot_node', 'nodes[2]')],
      [en.badPosition('nodes[0]'), zh.badPosition('nodes[0]')],
      [en.handlesNotStrings('edges[0]'), zh.handlesNotStrings('edges[0]')],
      [en.maxLoopsNotInteger('edges[3]'), zh.maxLoopsNotInteger('edges[3]')],
      [en.noNodes, zh.noNodes],
      [en.duplicateNode('a'), zh.duplicateNode('a')],
      [en.duplicateEdge('e1'), zh.duplicateEdge('e1')],
      [en.danglingSource('e1', 'ghost'), zh.danglingSource('e1', 'ghost')],
      [en.danglingTarget('e1', 'ghost'), zh.danglingTarget('e1', 'ghost')],
      [en.noEntry, zh.noEntry],
      [en.unboundedCycle('a -> b -> a'), zh.unboundedCycle('a -> b -> a')],
    ];
    for (const [english, chinese] of samples) {
      expect(localizeGraphError(english, 'en')).toBe(english);
      expect(localizeGraphError(english, 'zh')).toBe(chinese);
    }
    // Errors from elsewhere pass through untouched.
    expect(localizeGraphError('Something else', 'zh')).toBe('Something else');

    // The real validator's errors reach the Chinese preview translated.
    const dangling = { ...flagship_4tier, edges: [...flagship_4tier.edges, { id: 'ghost-edge', source: 'ghost', target: flagship_4tier.nodes[0].id }] };
    const zhErrors = buildImportPreview(detectTransferInput(JSON.stringify(dangling), 'zh'), 'zh').validationErrors;
    expect(zhErrors).toContain(zh.danglingSource('ghost-edge', 'ghost'));
    expect(zhErrors.join(' ')).not.toMatch(/dangling|must|Duplicate/);
    const enErrors = buildImportPreview(detectTransferInput(JSON.stringify(dangling), 'en'), 'en').validationErrors;
    expect(enErrors).toContain("Edge 'ghost-edge' has dangling source 'ghost'");
  });

  test('previews a flagship recipe JSON', () => {
    expect(buildImportPreview(detectTransferInput(recipeJson), 'en')).toEqual({
      typeBadge: 'recipe',
      name: 'Flagship 4-Tier Factory',
      nodeCount: 10,
      edgeCount: 13,
      validationOk: true,
      validationErrors: [],
      warnings: [],
    });
  });

  test('shows detector errors for invalid inputs', () => {
    const result = detectTransferInput(JSON.stringify({ ...goldenCase, trace: [] }));
    expect(result.kind).toBe('invalid');
    if (result.kind !== 'invalid') throw new Error('Expected an invalid result');
    expect(result.errors.length).toBeGreaterThan(0);
    expect(buildImportPreview(result, 'en')).toMatchObject({
      validationOk: false,
      validationErrors: result.errors,
    });
  });

  test('detects a #recipe= share URL as the same recipe', () => {
    const url = buildShareUrl(flagship_4tier, 'https://vibebaton.example/studio');
    const result = detectTransferInput(url);
    expect(result.kind).toBe('recipe');
    expect(buildImportPreview(result, 'en')).toEqual(buildImportPreview(detectTransferInput(recipeJson), 'en'));
  });
});

describe('ImportTransferModal', () => {
  const copy = MESSAGES.en.transfer.importModal;
  let container: TestElement;

  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
  });

  async function mountModal(canvasDirty = false) {
    const callbacks = {
      onClose: vi.fn<ImportTransferModalProps['onClose']>(),
      onApplyRecipe: vi.fn<ImportTransferModalProps['onApplyRecipe']>(),
      onLoadCase: vi.fn<ImportTransferModalProps['onLoadCase']>(),
    };
    const mounted = await mount(createElement(ImportTransferModal, {
      open: true,
      canvasDirty,
      ...callbacks,
    }));
    container = mounted.container;
    return callbacks;
  }

  function button(label: string) {
    const match = collectElements(container, (element) => element.tagName === 'BUTTON'
      && element.textContent === label)[0];
    if (!match) throw new Error(`Expected button: ${label}`);
    return propsOf(match) as ButtonProps;
  }

  async function paste(value: string) {
    const [field] = collectElements(container, (element) => element.tagName === 'TEXTAREA');
    const onChange = field
      ? propsOf(field).onChange as ((event: ChangeEvent<HTMLTextAreaElement>) => void)
      : undefined;
    if (!onChange) throw new Error('Expected a paste field');
    await act(async () => onChange({ currentTarget: { value } } as ChangeEvent<HTMLTextAreaElement>));
  }

  test('says once why an input is not accepted', async () => {
    await mountModal();
    await paste('hello');
    const said = container.querySelectorAll('.transfer-import-preview')[0].textContent;
    expect(said).toContain(copy.errors.notTransfer);
    expect(said).not.toContain(copy.invalid);
  });

  async function confirm(label: string) {
    const { disabled, onClick } = button(label);
    expect(disabled).toBe(false);
    await act(async () => onClick?.({} as MouseEvent<HTMLButtonElement>));
  }

  const zone = () => container.querySelectorAll('.transfer-import-drop')[0];
  const field = () => container.querySelectorAll('.transfer-import-textarea')[0];
  const carrying = (...files: File[]) => ({
    files, types: ['Files'], items: files.map(({ type }) => ({ kind: 'file', type })), dropEffect: 'move',
  });

  /** Dispatches a bubbling drag event and tells whether the page took it from the browser. */
  async function drag(type: string, target: TestNode, dataTransfer: object) {
    const event = Object.assign(new Event(type, { bubbles: true, cancelable: true }), { dataTransfer });
    await act(async () => { target.dispatchEvent(event); });
    return event.defaultPrevented;
  }

  /** Lands on the paste field: the whole body takes files, not only the dashed button. */
  async function drop(...files: File[]) {
    const dataTransfer = carrying(...files);
    expect(await drag('dragover', field(), dataTransfer)).toBe(true);
    expect(dataTransfer.dropEffect).toBe('copy');
    expect(await drag('drop', field(), dataTransfer)).toBe(true);
  }

  test('disables confirmation when valid pasted text becomes invalid', async () => {
    const { onApplyRecipe, onLoadCase } = await mountModal(true);
    await paste(recipeJson);
    expect(button(copy.applyRecipe).disabled).toBe(false);

    await paste('{');
    expect(button(copy.applyRecipe).disabled).toBe(true);
    expect(container.textContent).toContain(copy.validationFail);
    expect(container.textContent).toContain(copy.overwriteWarning);
    expect(onApplyRecipe).not.toHaveBeenCalled();
    expect(onLoadCase).not.toHaveBeenCalled();
  });

  test('previews a picked case and loads it only on confirm', async () => {
    const { onApplyRecipe, onLoadCase, onClose } = await mountModal();
    const picker = collectElements(container, (element) =>
      element.tagName === 'INPUT' && propsOf(element).type === 'file')[0];
    const props = picker ? propsOf(picker) as ComponentProps<'input'> : undefined;
    expect(props).toMatchObject({ type: 'file', hidden: true, accept: '.json,.baton.json,.baton-case.json' });
    const file = new File([caseJson], 'golden.baton-case.json');
    const input = { files: [file], value: file.name };
    await act(async () => props?.onChange?.({ currentTarget: input } as unknown as ChangeEvent<HTMLInputElement>));
    expect(input.value).toBe('');

    expect(container.textContent).toContain(goldenCase.title);
    expect(container.textContent).toContain(copy.redactionClean);
    expect(container.textContent).not.toContain(copy.overwriteWarning);
    expect(onLoadCase).not.toHaveBeenCalled();
    const detected = detectTransferInput(caseJson);
    if (detected.kind !== 'case') throw new Error('Expected a case');
    await confirm(copy.loadCase);
    expect(onLoadCase).toHaveBeenCalledExactlyOnceWith(detected.bundle);
    expect(onApplyRecipe).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledOnce();
  });

  test('previews the first dropped file and applies the recipe on confirm', async () => {
    const { onApplyRecipe, onLoadCase, onClose } = await mountModal();
    await drop(new File([recipeJson], 'first.baton.json'), new File([caseJson], 'second.baton-case.json'));
    expect(container.textContent).toContain(copy.detectRecipe);
    expect(container.textContent).toContain('Files not read: 1');
    expect(onApplyRecipe).not.toHaveBeenCalled();
    await confirm(copy.applyRecipe);
    expect(onApplyRecipe).toHaveBeenCalledExactlyOnceWith(flagship_4tier);
    expect(onLoadCase).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledOnce();
  });

  test('ignores an earlier file read that finishes after a newer paste', async () => {
    await mountModal();
    await paste(recipeJson);
    let finishRead!: (value: string) => void;
    const file = new File([caseJson], 'slow.baton-case.json');
    vi.spyOn(file, 'text').mockReturnValue(new Promise((resolve) => { finishRead = resolve; }));
    await drop(file);
    expect(button(copy.applyRecipe).disabled).toBe(true);
    await paste(recipeJson);
    await act(async () => finishRead(caseJson));
    expect(button(copy.applyRecipe).disabled).toBe(false);
  });

  test('marks the drop button while a file is over any part of the body', async () => {
    await mountModal();
    const recipe = carrying(new File([recipeJson], 'first.baton.json', { type: 'application/json' }));
    await drag('dragenter', zone(), recipe);
    await drag('dragover', zone(), recipe);
    expect(zone().attributes['data-drag']).toBe('over');
    // The browser enters the next element before it leaves the last one.
    await drag('dragenter', field(), recipe);
    await drag('dragleave', zone(), recipe);
    expect(zone().attributes['data-drag']).toBe('over');
    await drag('dragleave', field(), recipe);
    expect(zone().attributes['data-drag']).toBeUndefined();
  });

  test('refuses media before the drop, after it and from the picker, without reading it', async () => {
    await mountModal();
    const image = new File([recipeJson], 'shot.png', { type: 'image/png' });
    const read = vi.spyOn(image, 'text');
    const refusal = () => container.querySelectorAll('.transfer-import-errors')[0]?.textContent;
    await drag('dragover', field(), carrying(image));
    expect(zone().attributes['data-drag']).toBe('reject');
    expect(zone().textContent).toBe('JSON files only');
    await drag('drop', field(), carrying(image, new File([recipeJson], 'first.baton.json')));
    expect(zone().textContent).toBe(copy.dropHint);
    expect(refusal()).toBe('JSON files only');
    expect(container.textContent).toContain('Files not read: 1');

    await paste(recipeJson);
    expect(refusal()).toBeUndefined();
    expect(container.textContent).not.toContain('Files not read');
    const { onChange } = propsOf(container.find('input')!) as ComponentProps<'input'>;
    await act(async () => onChange?.({ currentTarget: { files: [image], value: '' } } as unknown as ChangeEvent<HTMLInputElement>));
    expect(refusal()).toBe('JSON files only');
    expect(read).not.toHaveBeenCalled();
  });

  test('blocks files dropped beside the body while open, and leaves dragged text to the browser', async () => {
    await mountModal();
    const dialog = container.find('dialog')!;
    const recipe = carrying(new File([recipeJson], 'first.baton.json'));
    expect(await drag('dragover', dialog, recipe)).toBe(true);
    expect(recipe.dropEffect).toBe('none');
    expect(await drag('drop', dialog, recipe)).toBe(true);
    expect(container.textContent).not.toContain(copy.validationOk);

    const text = { files: [], types: ['text/plain'], items: [{ kind: 'string', type: 'text/plain' }] };
    for (const target of [dialog, field()]) {
      expect(await drag('dragover', target, text)).toBe(false);
      expect(await drag('drop', target, text)).toBe(false);
    }

    unmountAll();
    expect(await drag('dragover', container, recipe)).toBe(false);
  });
});
