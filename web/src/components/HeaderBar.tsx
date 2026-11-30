import './HeaderBar.css';
import './ui/ui.css';
import { BookOpen, BookText, Search, Settings, ToggleLeft, ToggleRight } from 'lucide-react';
import { paletteShortcutLabel } from './palette/shortcut';
import { toggleTermLens, useTermLensStore } from './term/termStore';
import { useI18n } from '../i18n';
import { translatePresetText } from '../i18n/presets';
import type { HeaderBarProps } from './types';
import { Badge } from './ui/badge';
import { BrandMark } from './ui/BrandMark';
import { Button } from './ui/button';

export type HeaderBarStudioProps = HeaderBarProps;

export function HeaderBar({
  graphName,
  replayActive = false,
  onOpenGuide,
  inLab,
  inbox,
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

  return (
    <header className="header-bar border-b border-border bg-card">
      <div className="header-bar__brand flex shrink-0 items-center gap-2 text-text-strong">
        <span className="header-bar__logo flex h-7 w-7 shrink-0 items-center justify-center rounded-lg shadow-xs">
          <BrandMark size={28} />
        </span>
        <span className="text-lg font-semibold tracking-tight">VibeBaton</span>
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
        {inLab && onBackToWorkbench && (
          <>
            <Button variant="outline" size="sm" className="header-bar__back-workbench" onClick={onBackToWorkbench}>
              {messages.header.backToWorkbench}
            </Button>
            <span className="header-bar__divider" aria-hidden="true" />
          </>
        )}
        {inLab && onOpenGuide && (
          <>
            <Button
              variant="ghost"
              size="sm"
              className="header-bar__guide-btn"
              onClick={onOpenGuide}
            >
              <BookOpen size={14} aria-hidden="true" />
              <span>{messages.header.guideButton}</span>
            </Button>
            <span className="header-bar__divider" aria-hidden="true" />
          </>
        )}

        {onOpenGlossary && (
          <>
            <Button
              variant="ghost"
              size="sm"
              className="header-bar__glossary-btn"
              onClick={onOpenGlossary}
            >
              <BookText size={14} aria-hidden="true" />
              <span>{messages.glossary.open}</span>
            </Button>
            <span className="header-bar__divider" aria-hidden="true" />
          </>
        )}

        {onOpenPalette && (
          <Button variant="outline" size="sm" className="header-bar__palette-btn" data-palette-trigger="true"
            aria-label={messages.palette.open} aria-haspopup="dialog" aria-keyshortcuts="Control+K Meta+K"
            title={`${messages.palette.open} (${paletteShortcutLabel()})`} onClick={onOpenPalette}>
            <Search size={14} aria-hidden="true" />
            <span className="header-bar__palette-label">{messages.palette.open}</span>
            <kbd className="header-bar__palette-kbd">{paletteShortcutLabel()}</kbd>
          </Button>
        )}
        <Button variant="outline" size="sm" role="switch" aria-checked={on} data-term-lens-toggle="true"
          title={messages.settings.lens + ' (Alt+T)'} aria-keyshortcuts="Alt+T" onClick={toggleTermLens}>
          <LensIcon size={18} aria-hidden="true" />{messages.settings.lens}
        </Button>
        {!inLab && onOpenLab && (
          <Button variant="ghost" size="sm" className="header-bar__lab-btn" onClick={onOpenLab}>
            {messages.header.lab}
          </Button>
        )}
        <Button variant="outline" size="sm" className="header-bar__settings-btn" data-settings-trigger="true" onClick={onOpenSettings}>
          <Settings size={14} aria-hidden="true" />{messages.settings.title}
        </Button>
      </div>
    </header>
  );
}
