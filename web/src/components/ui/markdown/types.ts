export type TableAlign = 'left' | 'center' | 'right';

export type AlertKind = 'note' | 'tip' | 'important' | 'warning' | 'caution';

export type MarkdownBlock =
  | { kind: 'heading'; level: 1 | 2 | 3 | 4 | 5 | 6; text: string }
  | { kind: 'paragraph'; text: string }
  | {
      kind: 'list';
      ordered: boolean;
      items: string[];
      start?: number;
      checks?: (boolean | null)[];
      children?: (MarkdownBlock[] | null)[];
    }
  | { kind: 'table'; headers: string[]; alignments: TableAlign[]; rows: string[][] }
  | { kind: 'code'; language: string; code: string; open?: true }
  | { kind: 'math'; tex: string; open?: true }
  | { kind: 'blockquote'; text: string; blocks?: MarkdownBlock[]; alert?: AlertKind }
  | { kind: 'hr' };

export type InlineToken =
  | { kind: 'text'; value: string }
  | { kind: 'code'; value: string }
  | { kind: 'bold'; value: string }
  | { kind: 'italic'; value: string }
  | { kind: 'strike'; value: string }
  | { kind: 'math'; value: string }
  | { kind: 'br' }
  | { kind: 'link'; label: string; href: string; title?: string };

export interface LinkDefinition {
  href: string;
  title?: string;
}

export interface TableMetadata {
  explicitAlignments: boolean[];
}

export interface ParseContext {
  definitions: Map<string, LinkDefinition>;
  tableMeta: WeakMap<object, TableMetadata>;
  preserveParagraphLines: boolean;
}
