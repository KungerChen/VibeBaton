import { act, createElement } from 'react';
import { afterEach, expect, test, vi } from 'vitest';
import { BatonApiClient } from '../../api/client';
import { flagship_4tier } from '../../data/presets/flagship_4tier';
import { MESSAGES } from '../../i18n/messages';
import { mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { ExportCaseModal } from './ExportCaseModal';
import { ExportRecipeModal } from './ExportRecipeModal';

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test.each(['case', 'recipe', 'link'] as const)('ignores a delayed copy after a change to the %s export', async mode => {
  let finish!: () => void;
  const writeText = vi.fn().mockReturnValueOnce(new Promise<void>(resolve => { finish = resolve; }));
  vi.stubGlobal('navigator', { clipboard: { writeText } });
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
  const onToast = vi.fn();
  const common = { open: true, onClose: vi.fn(), onToast };
  const recipe = (name: string) => createElement(ExportRecipeModal, {
    ...common, graph: { ...flagship_4tier, name }, buildShareUrl: () => 'example',
  });
  const client = new BatonApiClient();
  client.mode = 'demo';
  const { container, render } = await mount(mode === 'case'
    ? createElement(ExportCaseModal, { ...common, client, runId: 'sample', defaultTitle: 'Before' })
    : recipe('Before'), { setup: ({ win }) => { Object.assign(win, { setTimeout, clearTimeout }); } });
  const labels = MESSAGES.en.transfer;
  const jsonLabel = (mode === 'case' ? labels.exportCaseModal : labels.exportRecipeModal).copyJson;
  const click = (label: string) => act(async () => {
    const button = container.find('button', el => el.textContent === label)!;
    (propsOf(button).onClick as () => void)();
  });
  await act(async () => vi.advanceTimersByTimeAsync(300));
  await click(jsonLabel);
  expect(writeText).toHaveBeenCalledTimes(1);
  if (mode === 'case') {
    const field = container.find('input') as TestElement;
    const change = propsOf(field).onChange as (e: { currentTarget: { value: string } }) => void;
    await act(async () => change({ currentTarget: { value: 'After' } }));
    await act(async () => vi.advanceTimersByTimeAsync(300));
  } else if (mode === 'recipe') await render(recipe('After'));
  else await click(labels.exportRecipeModal.copyLink);
  await act(async () => finish());
  expect(onToast).toHaveBeenCalledTimes(mode === 'link' ? 1 : 0);
  await click(jsonLabel);
  expect(JSON.parse(writeText.mock.calls.at(-1)![0])[mode === 'case' ? 'title' : 'name']).toBe(mode === 'link' ? 'Before' : 'After');
});
