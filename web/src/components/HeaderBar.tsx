import './HeaderBar.css';
import './ui/ui.css';
import { BookOpen, BookText, FlaskConical, Search, Settings, ToggleLeft, ToggleRight } from 'lucide-react';
import { paletteShortcutLabel } from './palette/shortcut';
import { toggleTermLens, useTermLensStore } from './term/termStore';
import { useI18n } from '../i18n';
import { translatePresetText } from '../i18n/presets';
import type { HeaderBarProps } from './types';
import { Badge } from './ui/badge';
import { BrandMark } from './ui/BrandMark';
import { Button } from './ui/button';
import { IconButton } from './ui/IconButton';
import { OverflowMenu, type OverflowMenuItem } from './ui/OverflowMenu';
import { Tooltip } from './ui/Tooltip';

export type HeaderBarStudioProps = HeaderBarProps;

export function HeaderBar({
  graphName,
  replayActive = false,
  onOpenGuide,
  inLab,
  inbox,
  assistant,
  onOpenLab,
  onBackToWorkbench,
  onOpenSettings,
  onOpenPalette,
  onOpenGlossary,
}: HeaderBarStudioProps) {
  const { locale, messages } = useI18n();
  const { on } = useTermLensStore();
  const LensIcon = on ? ToggleRight : ToggleLeft;
  const localizedGraphName = translatePresetText(graphName, locale);
  // 宽时逐个显示为图标按钮，窄时收进溢出菜单，由 HeaderBar.css 的容器查询切换。
  const secondary: OverflowMenuItem[] = [];
  if (inLab && onOpenGuide) {
    secondary.push({ id: 'guide', label: messages.header.guideButton, icon: <BookOpen size={16} aria-hidden="true" />, onSelect: onOpenGuide });
  }
  if (onOpenGlossary) {
    secondary.push({ id: 'glossary', label: messages.glossary.open, icon: <BookText size={16} aria-hidden="true" />, onSelect: onOpenGlossary });
  }
  if (!inLab && onOpenLab) {
    secondary.push({ id: 'lab', label: messages.header.lab, icon: <FlaskConical size={16} aria-hidden="true" />, onSelect: onOpenLab });
  }

  return (
    <header className="header-bar border-b border-border bg-card">
      <div className="header-bar__brand flex shrink-0 items-center gap-2 text-text-strong">
        <span className="header-bar__logo flex h-7 w-7 shrink-0 items-center justify-center rounded-lg shadow-xs">
          <BrandMark size={28} />
        </span>
        <span className="header-bar__wordmark text-lg font-semibold tracking-tight">VibeBaton</span>
      </div>

      <span className="header-bar__sep hidden sm:inline text-border-strong select-none" aria-hidden="true">
        /
      </span>

      <span
        className="header-bar__graph-name truncate rounded-md border border-border/70 bg-muted/70 px-2.5 py-0.5 text-xs font-medium text-muted-foreground"
        title={localizedGraphName}
      >
        {localizedGraphName}
      </span>

      {replayActive && (
        <Badge
          variant="outline"
          className="header-bar__mode shrink-0 px-2 py-0.5 text-2xs"
        >
          {messages.header.modeReplay}
        </Badge>
      )}

      <div className="header-bar__right" data-tour-id="header-controls">
        {!inLab && inbox}
        {assistant}
        {inLab && onBackToWorkbench && (
          <Button variant="outline" size="sm" className="header-bar__back-workbench" onClick={onBackToWorkbench}>
            {messages.header.backToWorkbench}
          </Button>
        )}
        {secondary.map(({ id, label, icon, onSelect }) => (
          <Tooltip key={id} content={label}>
            <IconButton variant="ghost" size="icon-sm" className="header-bar__secondary" aria-label={label} onClick={onSelect}>
              {icon}
            </IconButton>
          </Tooltip>
        ))}
        <Tooltip content={`${messages.settings.lens} (Alt+T)`}>
          <IconButton variant="ghost" size="icon-sm" role="switch" aria-checked={on} data-term-lens-toggle="true"
            aria-label={messages.settings.lens} aria-keyshortcuts="Alt+T" onClick={toggleTermLens}>
            <LensIcon size={18} aria-hidden="true" />
          </IconButton>
        </Tooltip>
        {onOpenPalette && (
          <Tooltip content={`${messages.palette.open} (${paletteShortcutLabel()})`}>
            <IconButton variant="ghost" size="icon-sm" data-palette-trigger="true" aria-label={messages.palette.open}
              aria-haspopup="dialog" aria-keyshortcuts="Control+K Meta+K" onClick={onOpenPalette}>
              <Search size={16} aria-hidden="true" />
            </IconButton>
          </Tooltip>
        )}
        <Tooltip content={messages.settings.title}>
          <IconButton variant="ghost" size="icon-sm" className="header-bar__settings-btn" data-settings-trigger="true"
            aria-label={messages.settings.title} onClick={onOpenSettings}>
            <Settings size={16} aria-hidden="true" />
          </IconButton>
        </Tooltip>
        <OverflowMenu label={messages.header.more} items={secondary} className="header-bar__more" />
      </div>
    </header>
  );
}
