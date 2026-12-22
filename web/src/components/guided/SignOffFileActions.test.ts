import { act, createElement } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import { SignOffFileActions, useOpenPath } from './SignOffFileActions';

type OpenPath = NonNullable<Parameters<typeof useOpenPath>[0]>;

describe('SignOffFileActions', () => {
  let opener: ReturnType<typeof useOpenPath>;

  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
  });

  async function mountActions(onOpenPath?: OpenPath) {
    function Page() {
      opener = useOpenPath(onOpenPath);
      return createElement('div', null, ['a.ts', 'b.ts'].map((path) =>
        createElement(SignOffFileActions, { key: path, path, locale: 'en', opener, className: 'actions' })));
    }
    const { container } = await mount(createElement(Page));
    const buttons = () => collectElements(container, (el) => el.tagName === 'BUTTON');
    const click = (index: number) => (propsOf(buttons()[index]).onClick as () => void)();
    return { container, buttons, click };
  }

  function deferred() {
    let resolve!: () => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise<void>((ok, fail) => { resolve = ok; reject = fail; });
    return { promise, resolve, reject };
  }

  test('each file has an open and a reveal button that pass its path', async () => {
    const onOpenPath = vi.fn<OpenPath>(async () => undefined);
    const { container, buttons, click } = await mountActions(onOpenPath);
    const copy = MESSAGES.en.guided.signOff;
    expect(buttons().map((el) => [el.attributes['data-action'], el.textContent])).toEqual([
      ['open', copy.openFile], ['reveal', copy.revealFile], ['open', copy.openFile], ['reveal', copy.revealFile],
    ]);
    expect(collectElements(container, (el) => el.attributes.class === 'actions')).toHaveLength(2);
    await act(async () => click(0));
    await act(async () => click(3));
    expect(onOpenPath.mock.calls).toEqual([[{ path: 'a.ts', reveal: false }], [{ path: 'b.ts', reveal: true }]]);
  });

  test('one open at a time: a second is refused, even before the buttons render disabled', async () => {
    const first = deferred();
    const onOpenPath = vi.fn<OpenPath>(() => first.promise);
    const { buttons, click } = await mountActions(onOpenPath);
    await act(async () => { click(0); click(0); click(3); });
    expect(onOpenPath).toHaveBeenCalledOnce();
    expect(opener.opening).toBe(true);
    expect(buttons().every((el) => propsOf(el).disabled === true)).toBe(true);
    await act(async () => { await opener.open({}); });
    expect(onOpenPath).toHaveBeenCalledOnce();

    await act(async () => first.resolve());
    expect([opener.opening, opener.openFailed]).toEqual([false, false]);
    await act(async () => { await opener.open({}); });
    expect(onOpenPath).toHaveBeenLastCalledWith({});
  });

  test('a failure sets openFailed until the next open starts', async () => {
    const second = deferred();
    const onOpenPath = vi.fn<OpenPath>().mockRejectedValueOnce(new Error('missing')).mockReturnValueOnce(second.promise);
    const { click } = await mountActions(onOpenPath);
    await act(async () => click(0));
    expect([opener.opening, opener.openFailed]).toEqual([false, true]);
    await act(async () => click(0));
    expect([opener.opening, opener.openFailed]).toEqual([true, false]);
    await act(async () => second.reject(new Error('missing')));
    expect([opener.opening, opener.openFailed]).toEqual([false, true]);
  });

  test('does nothing without a host that can open paths', async () => {
    const { click } = await mountActions();
    await act(async () => click(0));
    expect([opener.opening, opener.openFailed]).toEqual([false, false]);
  });
});
