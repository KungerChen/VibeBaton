import type { Locale } from '../../../i18n/messages';

/** Canonical template headings, in order, with their accepted aliases. */
export const SECTION_HEADINGS = {
  Goals: {
    en: ['Goal', 'Objectives', 'Objective'],
    zh: ['目标', '项目目标'],
  },
  Constraints: {
    en: ['Constraint', 'Hard constraints', 'Hard constraint'],
    zh: ['约束', '硬约束', '限制'],
  },
  'Non-Goals': {
    en: ['Non-goal', 'Non goals', 'Non goal', 'Out of scope'],
    zh: ['非目标', '不在范围内', '不做什么'],
  },
  'Architecture & Deliverables': {
    en: ['Architecture and deliverables', 'Architecture', 'Deliverables'],
    zh: ['架构与交付物', '架构与交付', '架构和交付物', '架构', '交付物'],
  },
  'Verification & Acceptance Criteria': {
    en: ['Verification and acceptance criteria', 'Verification', 'Acceptance criteria', 'Acceptance'],
    zh: ['验证与验收标准', '验证与验收', '验收标准', '验收条件', '验证', '验收'],
  },
} as const satisfies Record<string, Record<Locale, readonly string[]>>;

type SectionHeading = keyof typeof SECTION_HEADINGS;
const HEADINGS = Object.keys(SECTION_HEADINGS) as SectionHeading[];

const SECTION_BODIES = {
  Goals: {
    en: '[Fill in: who performs which action and what changes they can observe afterward]',
    zh: '【这里填：谁要完成什么操作，完成后能观察到什么变化】',
  },
  Constraints: {
    en: '[Fill in: behavior to preserve, compatibility requirements, or resource limits]',
    zh: '【这里填：必须保留的行为、兼容条件或资源上限】',
  },
  'Non-Goals': {
    en: '[Fill in: work explicitly excluded from this RFC]',
    zh: '【这里填：本次明确排除的工作】',
  },
  'Architecture & Deliverables': {
    en: '[Fill in: files, interfaces, or APIs to deliver and dependencies between phases]',
    zh: '【这里填：要交付的文件、界面或接口，以及分期依赖】',
  },
  'Verification & Acceptance Criteria': {
    en: '1. [Fill in: the input, the action to take, and the expected result]\n\n'
      + '[Fill in: verification commands and working directory. Put the completed commands in a bash code block.]',
    zh: '1. 【这里填：给定什么输入，执行什么操作，预期出现什么结果】\n\n'
      + '【这里填：验收命令及运行目录，填好后放入 bash 代码块】',
  },
} satisfies Record<SectionHeading, Record<Locale, string>>;

function renderSections(headings: readonly SectionHeading[], locale: Locale): string {
  return headings.map((heading) => `## ${heading}\n${SECTION_BODIES[heading][locale]}`).join('\n\n') + '\n';
}

export const RFC_TEMPLATE: Readonly<Record<Locale, string>> = {
  en: renderSections(HEADINGS, 'en'),
  zh: renderSections(HEADINGS, 'zh'),
};

function normalizeHeading(label: string): string {
  return label.replace(/^\p{Nd}+[.)、]\s*/u, '').replace(/[:：]$/, '').trim().replace(/\s+/g, ' ').toLowerCase();
}

const HEADING_BY_ALIAS = new Map(HEADINGS.flatMap((heading) => {
  const { en, zh } = SECTION_HEADINGS[heading];
  return [heading, ...en, ...zh].map((alias) => [normalizeHeading(alias), heading] as const);
}));

const LINE_BREAK = /\r\n|[\n\r]/;
const ATX_HEADING = /^ {0,3}(#{1,6})(?!#)[ \t]*(.*)$/;
const BOLD_HEADING = /^[ \t]{0,3}(?:[-*+][ \t]+)?(\*\*|__)(.+?)\1(.*)$/;
const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;

interface DraftHeading {
  heading: SectionHeading;
  label: string;
  level: number;
  populated: boolean;
}

function scanHeadings(markdown: string) {
  const headings: DraftHeading[] = [];
  let active: DraftHeading | undefined;
  let openFence: string | undefined;

  for (const line of markdown.split(LINE_BREAK)) {
    const [, delimiter, info] = FENCE.exec(line) ?? [];
    if (openFence) {
      if (delimiter?.startsWith(openFence) && !info.trim()) {
        openFence = undefined;
      } else if (active && line.trim()) {
        active.populated = true;
      }
      continue;
    }
    if (delimiter && !(delimiter.startsWith('`') && info.includes('`'))) {
      openFence = delimiter;
      continue;
    }

    const atx = ATX_HEADING.exec(line);
    const bold = atx ? null : BOLD_HEADING.exec(line);
    const title = atx?.[2] ?? bold?.[2];
    if (title !== undefined) {
      const label = title.replace(/[ \t]+#+[ \t]*$/, '').trim().replace(/^[*_]+|[*_]+$/g, '').trim();
      const heading = HEADING_BY_ALIAS.get(normalizeHeading(label));
      const level = atx?.[1].length ?? 2;
      if (heading) {
        const inlineBody = bold?.[3].replace(/^[ \t:：—–-]+/, '').trim();
        active = { heading, label, level, populated: !!inlineBody };
        headings.push(active);
      } else if (atx && active && level <= active.level) {
        active = undefined;
      } else if (bold && active) {
        active.populated = true;
      }
    } else if (active && line.trim()) {
      active.populated = true;
    }
  }

  return { headings, openFence };
}

function appendBlock(text: string, block: string, newline = '\n'): string {
  if (!text) return block;
  const blankLine = newline + newline;
  const separator = text.endsWith(blankLine) ? '' : text.endsWith(newline) ? newline : blankLine;
  return text + separator + block;
}

export interface AppendMissingSectionsResult {
  text: string;
  /** Canonical headings added in template order. */
  appended: string[];
  /** Existing heading labels with no body, in document order. */
  emptyHeadings: string[];
}

export function appendMissingSections(markdown: string, locale: Locale): AppendMissingSectionsResult {
  const { headings, openFence } = scanHeadings(markdown);
  const present = new Set(headings.map(({ heading }) => heading));
  const appended = HEADINGS.filter((heading) => !present.has(heading));
  const emptyHeadings = headings.filter(({ populated }) => !populated).map(({ label }) => label);
  if (!appended.length) return { text: markdown, appended, emptyHeadings };

  const newline = LINE_BREAK.exec(markdown)?.[0] ?? '\n';
  // Keep appended headings outside any code example left open at the end of the draft.
  const prefix = openFence ? `${markdown}${markdown.endsWith(newline) ? '' : newline}${openFence}` : markdown;
  const block = renderSections(appended, locale).replaceAll('\n', newline);
  return { text: appendBlock(prefix, block, newline), appended, emptyHeadings };
}

const FORMAT_PROMPT_COPY = {
  en: {
    sections: 'Organize the draft as a Markdown RFC with exactly these five sections in order.',
    rules: 'Preserve the scope, constraints, and exclusions stated in the draft. Leave unknowns as [Fill in: ...] placeholders. Never invent requirements or acceptance commands.',
    hintsTitle: 'Candidate verification commands',
    hintsRule: 'Use these commands as reference only. Keep executable acceptance commands limited to those stated in the draft.',
    source: 'Source',
    draftTitle: 'Current draft',
  },
  zh: {
    sections: '将草稿整理成 Markdown RFC，按顺序包含以下五个章节。',
    rules: '保留草稿中已写明的范围、约束和排除项。未知内容用【这里填：…】占位。禁止编造需求或验收命令。',
    hintsTitle: '候选验收命令',
    hintsRule: '以下命令仅供参考。可执行验收命令仅保留草稿中已经写明的命令。',
    source: '来源',
    draftTitle: '当前草稿',
  },
};

export interface FormatPromptOptions {
  draft: string;
  locale: Locale;
  hints: readonly { command: string; source: string }[] | null;
}

export function buildFormatPrompt({ draft, locale, hints }: FormatPromptOptions): string {
  const copy = FORMAT_PROMPT_COPY[locale];
  const headings = HEADINGS.map((heading) => `## ${heading}`).join('\n');
  const blocks = [copy.sections, headings, copy.rules];

  if (hints?.length) {
    const commands = hints.map(({ command, source }) => `- ${command} (${copy.source}: ${source})`);
    blocks.push([`## ${copy.hintsTitle}`, copy.hintsRule, ...commands].join('\n'));
  }

  blocks.push(`## ${copy.draftTitle}\n\n${draft}`);
  return blocks.join('\n\n');
}

export interface DraftActionsState {
  checking: boolean;
  checkFailed: boolean;
  draftEmpty: boolean;
  safeForOvernight?: boolean | null;
}

export function shouldShowDraftActions({ checking, checkFailed, draftEmpty, safeForOvernight }: DraftActionsState): boolean {
  return !checking && !checkFailed && safeForOvernight !== true && (draftEmpty || safeForOvernight === false);
}

export interface DraftComposerState {
  composer: string;
  /** The last draft carried to this composer, or null before the first carry. */
  carriedDraft: string | null;
}

export function mergeDraftIntoComposer({ composer, draft, carriedDraft }: DraftComposerState & { draft: string }): DraftComposerState {
  if (!draft.trim() || draft === carriedDraft) return { composer, carriedDraft };
  const newline = LINE_BREAK.exec(composer)?.[0] ?? '\n';
  return { composer: appendBlock(composer, draft, newline), carriedDraft: draft };
}
