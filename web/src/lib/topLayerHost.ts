/** 直接挂入模态框，避免 backdrop 和 inert。宿主由调用方创建，不能由 React 直接管理其父子关系。 */
export function openDialog(doc: Document): HTMLDialogElement | null {
  const focused = doc.activeElement?.closest?.<HTMLDialogElement>('dialog[open]');
  const dialogs = doc.querySelectorAll?.<HTMLDialogElement>('dialog[open]');
  return focused ?? dialogs?.[dialogs.length - 1] ?? null;
}

export function mountTopLayerHost(host: HTMLElement, home: Node) {
  const doc = host.ownerDocument;
  const order: HTMLDialogElement[] = [];
  function sync(records: MutationRecord[] = []) {
    const dialogs = Array.from(doc.querySelectorAll?.<HTMLDialogElement>('dialog[open]') ?? []);
    // DOM 顺序可能与 showModal 顺序相反，包括已挂载的兄弟对话框。
    for (const record of records) {
      const dialog = record.target as HTMLDialogElement;
      if (record.attributeName !== 'open' || !dialogs.includes(dialog)) continue;
      const index = order.indexOf(dialog);
      if (index >= 0) order.splice(index, 1);
      order.push(dialog);
    }
    for (let i = order.length - 1; i >= 0; i--) {
      if (!dialogs.includes(order[i])) order.splice(i, 1);
    }
    const parent = order.at(-1) ?? openDialog(doc) ?? home;
    if (host.parentNode !== parent) parent.appendChild(host);
  }
  sync();
  const observer = typeof MutationObserver === 'undefined' ? null : new MutationObserver(sync);
  observer?.observe(doc.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['open'] });
  return () => {
    observer?.disconnect();
    host.parentNode?.removeChild(host);
  };
}
