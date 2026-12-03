import './LeftSidebar.css';
import './ui/ui.css';
import { useEffect, useId, useRef, useState } from 'react';
import { Check, ChevronDown, CircleAlert, Coins, FileArchive, FileJson, Upload } from 'lucide-react';
import { useI18n } from '../i18n';
import { formatProviderDisplay, translatePresetText } from '../i18n/presets';
import { cn } from '../lib/utils';
import { NODE_TYPES, type NodeType } from '../types/graph';
import { NODE_PALETTE_DROP_EVENT, NODE_PALETTE_MIME_TYPE } from './CanvasWorkspace';
import { NODE_ICONS } from './nodes/BatonNode';
import { filterPresets, getPresetBadges, RECIPE_FILTERS, type RecipeFilter } from './recipePlaza';
import {
  transferCards,
  type TransferCardKind,
} from './sidebarTransfer';
import type { LeftSidebarProps } from './types';
import { Badge } from './ui/badge';
import { Button } from './ui/button';
import { Card } from './ui/card';

const TRANSFER_ICONS: Record<TransferCardKind, typeof Upload> = {
  import: Upload,
  'export-recipe': FileJson,
  'export-case': FileArchive,
};

export function LeftSidebar({
  presets,
  currentGraphId,
  onSelectPreset,
  onAddNode,
  onOpenTransfer,
  caseExportAvailable,
  validation,
}: LeftSidebarProps) {
  const { locale, messages } = useI18n();
  const { recipePlaza: plaza, transfer } = messages;
  const sidebarRef = useRef<HTMLElement>(null);
  const sidebarId = useId();
  const listId = `${sidebarId}-presets`;
  const [filter, setFilter] = useState<RecipeFilter>('all');
  const [warningsOpen, setWarningsOpen] = useState(false);
  const visiblePresets = filterPresets(presets, filter);
  const providerList = new Intl.ListFormat(locale);

  useEffect(() => {
    const lab = sidebarRef.current?.closest('.lab-host');
    if (!lab) return;
    const onDrop = (event: Event) => {
      event.preventDefault();
      onAddNode((event as CustomEvent<NodeType>).detail);
    };
    lab.addEventListener(NODE_PALETTE_DROP_EVENT, onDrop);
    return () => lab.removeEventListener(NODE_PALETTE_DROP_EVENT, onDrop);
  }, [onAddNode]);

  return (
    <aside ref={sidebarRef} className="left-sidebar border-e border-border bg-card">
      <section className="left-sidebar__section" data-tour-id="recipe-plaza">
        <div className="flex items-center justify-between gap-2">
          <h2 className="left-sidebar__title">{plaza.title}</h2>
          <output className="text-xs tabular-nums text-muted-foreground" aria-label={plaza.title}>
            {visiblePresets.length.toLocaleString(locale)}
          </output>
        </div>
        <div className="flex flex-wrap gap-1.5" role="group" aria-label={plaza.title}>
          {RECIPE_FILTERS.map((item) => (
            <Button
              key={item}
              variant={item === filter ? 'selected' : 'outline'}
              size="xs"
              className="rounded-full"
              aria-pressed={item === filter}
              aria-controls={listId}
              onClick={() => setFilter(item)}
            >
              {plaza.filters[item]}
            </Button>
          ))}
        </div>
        <div className="left-sidebar__presets" id={listId}>
          {visiblePresets.map((preset) => {
            const active = preset.id === currentGraphId;
            const difficultyLabel = messages.sidebar.difficulty[preset.difficulty] ?? preset.difficulty;
            const presetName = translatePresetText(preset.name, locale);
            const { readiness, cost } = getPresetBadges(preset);
            const missingProviders = readiness?.missingProviders.length
              ? providerList.format([...new Set(readiness.missingProviders.map(formatProviderDisplay))])
              : undefined;

            return (
              <Card
                key={preset.id}
                className={cn(
                  'min-w-0 transition-colors',
                  active
                    ? 'border-primary/50 bg-[var(--accent-soft)] ring-1 ring-primary/25'
                    : 'bg-muted/40 hover:border-[var(--border-strong)] hover:bg-muted/80',
                )}
              >
                <button
                  type="button"
                  aria-pressed={active}
                  aria-description={missingProviders}
                  onClick={() => onSelectPreset(preset.id)}
                  className="left-sidebar__preset cursor-pointer rounded-xl p-2.5 text-start"
                >
                  <span className="flex w-full min-w-0 items-center justify-between gap-2">
                    <span className="truncate text-sm font-semibold text-text-strong" title={presetName}>
                      {presetName}
                    </span>
                    <Badge variant="outline" className="shrink-0 px-1.5 py-0 text-2xs">
                      {difficultyLabel}
                    </Badge>
                  </span>
                  <span className="text-xs tabular-nums text-muted-foreground">
                    {messages.sidebar.presetCounts(preset.node_count, preset.edge_count)}
                  </span>
                  {(readiness || cost) && (
                    <span className="flex flex-wrap gap-1.5">
                      {readiness && (
                        <Badge variant={readiness.variant} title={missingProviders} className="px-1.5">
                          {readiness.label === 'hostReady'
                            ? <Check size={11} aria-hidden="true" />
                            : <CircleAlert size={11} aria-hidden="true" />}
                          {plaza[readiness.label]}
                        </Badge>
                      )}
                      {cost && (
                        <Badge variant={cost.variant} className="px-1.5">
                          <Coins size={11} aria-hidden="true" />
                          {plaza.costTiers[cost.tier]}
                        </Badge>
                      )}
                    </span>
                  )}
                </button>
              </Card>
            );
          })}
        </div>
      </section>

      <section className="left-sidebar__section">
        <h2 className="left-sidebar__title">{messages.sidebar.nodePaletteTitle}</h2>
        <div className="left-sidebar__palette">
          {NODE_TYPES.map((type) => {
            const Icon = NODE_ICONS[type];
            const label = messages.nodeTypes[type];

            return (
              <button
                key={type}
                className="left-sidebar__node rounded-xl border border-border bg-card px-2.5 py-2 text-xs font-medium text-text-strong shadow-xs transition-colors duration-150 ease-[var(--ease)] hover:border-border-strong hover:bg-[var(--panel-hover)] hover:shadow-sm"
                type="button"
                draggable
                onClick={() => onAddNode(type)}
                onDragStart={(event) => {
                  event.dataTransfer.setData(NODE_PALETTE_MIME_TYPE, type);
                  event.dataTransfer.effectAllowed = 'move';
                }}
              >
                <span
                  className="left-sidebar__node-squircle flex h-6 w-6 shrink-0 items-center justify-center rounded-lg"
                  aria-hidden="true"
                >
                  <Icon size={13} />
                </span>
                <span className="truncate" title={label}>{label}</span>
              </button>
            );
          })}
        </div>
      </section>

      <section className="left-sidebar__section">
        <h2 className="left-sidebar__title">{transfer.sectionTitle}</h2>
        <p className="sidebar-transfer-subtitle">{transfer.sectionSubtitle}</p>
        <div className="sidebar-transfer-cards">
          {transferCards(caseExportAvailable, transfer).map((card) => {
            const Icon = TRANSFER_ICONS[card.kind];
            return (
              <button
                key={card.kind}
                type="button"
                className="sidebar-transfer-card"
                aria-label={`${card.title}: ${card.desc}`}
                onClick={() => onOpenTransfer(card.kind)}
              >
                <span className="sidebar-transfer-card-icon" aria-hidden="true">
                  <Icon size={15} />
                </span>
                <span className="sidebar-transfer-card-body">
                  <span className="sidebar-transfer-card-title">{card.title}</span>
                  <span className="sidebar-transfer-card-desc">{card.desc}</span>
                </span>
              </button>
            );
          })}
        </div>
      </section>

      <section className="left-sidebar__section">
        <h2 className="left-sidebar__title">{messages.sidebar.validationTitle}</h2>
        {validation === null ? (
          <Badge variant="outline" className="self-start" role="status">
            {messages.sidebar.notValidated}
          </Badge>
        ) : !validation.valid ? (
          <div className="flex flex-col items-start gap-2 min-w-0">
            <Badge variant="failed" role="status">
              {messages.sidebar.invalidWithErrors(validation.errors.length)}
            </Badge>
            <ul className="m-0 grid gap-1 ps-4 text-xs text-[var(--status-failed)]">
              {validation.errors.map((error, index) => (
                <li key={`${index}-${error}`}>{error}</li>
              ))}
            </ul>
          </div>
        ) : validation.warnings.length === 0 ? (
          <Badge variant="secondary" className="self-start" role="status">
            {messages.sidebar.valid}
          </Badge>
        ) : (
          <div className="flex flex-col items-start gap-2 min-w-0">
            <button
              className="pill left-sidebar__validation-toggle"
              type="button"
              aria-expanded={warningsOpen}
              onClick={() => setWarningsOpen((open) => !open)}
            >
              {messages.sidebar.validWithWarnings(validation.warnings.length)}
              <ChevronDown className="left-sidebar__validation-chevron transition-transform" size={14} aria-hidden="true" />
            </button>
            {warningsOpen && (
              <ul className="m-0 grid gap-1 ps-4 text-xs text-[var(--muted-foreground)]">
                {validation.warnings.map((warning, index) => (
                  <li key={`${index}-${warning}`}>{warning}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </section>
    </aside>
  );
}
