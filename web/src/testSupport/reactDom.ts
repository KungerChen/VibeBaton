export class TestNode {
  childNodes: TestNode[] = [];
  parentNode: TestNode | null = null;
  nodeValue: string | null = null;
  constructor(public nodeType: number, public nodeName: string, public ownerDocument: TestDocument) {}
  appendChild(node: TestNode) {
    node.parentNode?.removeChild(node);
    this.childNodes.push(node);
    node.parentNode = this;
    return node;
  }
  removeChild(node: TestNode) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
    return node;
  }
  insertBefore(node: TestNode, before: TestNode) {
    node.parentNode?.removeChild(node);
    this.childNodes.splice(this.childNodes.indexOf(before), 0, node);
    node.parentNode = this;
    return node;
  }
  get firstChild() { return this.childNodes[0] ?? null; }
  get textContent(): string {
    return this.nodeValue ?? this.childNodes.map((child) => child.textContent).join('');
  }
  set textContent(value: string) {
    this.childNodes = [];
    this.nodeValue = this.nodeType === 3 ? value : null;
    if (this.nodeType !== 3 && value) {
      this.appendChild(this.ownerDocument.createTextNode(value));
    }
  }
  addEventListener() {}
  removeEventListener() {}
}

export class TestElement extends TestNode {
  tagName: string;
  namespaceURI = 'http://www.w3.org/1999/xhtml';
  style: Record<string, string> = {};
  dataset: Record<string, string> = {};
  attributes: Record<string, string> = {};
  value = '';
  checked = false;
  selected = false;
  disabled = false;
  multiple = false;
  open = false;
  constructor(tag: string, document: TestDocument) {
    super(1, tag.toUpperCase(), document);
    this.tagName = this.nodeName;
  }
  setAttribute(name: string, value: string) { this.attributes[name] = String(value); }
  removeAttribute(name: string) { delete this.attributes[name]; }
  setAttributeNS(_namespace: string, name: string, value: string) { this.setAttribute(name, value); }
  showModal() { this.open = true; }
  close() { this.open = false; }
  closest(selector: string): TestElement | null {
    if (selector === '[hidden]') {
      let cur: TestNode | null = this;
      while (cur instanceof TestElement) {
        if ('hidden' in cur.attributes) return cur;
        cur = cur.parentNode;
      }
      return null;
    }
    return null;
  }
  get options(): TestElement[] {
    return this.childNodes.flatMap((child) =>
      child instanceof TestElement ? (child.tagName === 'OPTION' ? [child] : child.options) : [],
    );
  }
  focus() { this.ownerDocument.activeElement = this; }
}

export class TestDocument {
  nodeType = 9;
  documentElement = new TestElement('html', this);
  body = new TestElement('body', this);
  activeElement: TestElement | null = this.body;
  createElement(tag: string) { return new TestElement(tag, this); }
  createElementNS(_namespace: string, tag: string) { return this.createElement(tag); }
  createTextNode(value: string) {
    const node = new TestNode(3, '#text', this);
    node.nodeValue = value;
    return node;
  }
  addEventListener() {}
  removeEventListener() {}
}

export function propsOf(node: TestNode): Record<string, unknown> {
  const key = Object.keys(node).find((name) => name.startsWith('__reactProps$'));
  return key ? (node as unknown as Record<string, Record<string, unknown>>)[key] : {};
}

export function collectElements(node: TestNode, predicate: (el: TestElement) => boolean): TestElement[] {
  const found: TestElement[] = [];
  if (node instanceof TestElement && predicate(node)) found.push(node);
  for (const child of node.childNodes) {
    found.push(...collectElements(child, predicate));
  }
  return found;
}

export function findAncestor(node: TestNode, predicate: (el: TestElement) => boolean): TestElement | null {
  let cur = node.parentNode;
  while (cur) {
    if (cur instanceof TestElement && predicate(cur)) return cur;
    cur = cur.parentNode;
  }
  return null;
}

export function resolveControlLabelText(control: TestElement, rootNode: TestElement): string {
  const parts: string[] = [];
  const ariaLabel = control.attributes['aria-label'] ?? (propsOf(control)['aria-label'] as string | undefined);
  if (ariaLabel) parts.push(ariaLabel);

  const labelledBy = control.attributes['aria-labelledby'] ?? (propsOf(control)['aria-labelledby'] as string | undefined);
  if (labelledBy) {
    for (const id of labelledBy.split(/\s+/)) {
      const target = collectElements(rootNode, (el) => el.attributes.id === id)[0];
      if (target) parts.push(target.textContent);
    }
  }

  const wrappingLabel = findAncestor(control, (el) => el.tagName === 'LABEL');
  if (wrappingLabel) parts.push(wrappingLabel.textContent);

  const id = control.attributes.id ?? (propsOf(control).id as string | undefined);
  if (id) {
    for (const label of collectElements(rootNode, (el) => el.tagName === 'LABEL' && (el.attributes.for === id || propsOf(el).htmlFor === id))) {
      parts.push(label.textContent);
    }
  }

  const fieldset = findAncestor(control, (el) => el.tagName === 'FIELDSET');
  if (fieldset) {
    const legend = collectElements(fieldset, (el) => el.tagName === 'LEGEND')[0];
    if (legend) parts.push(legend.textContent);
  }

  return parts.join(' ').trim();
}

