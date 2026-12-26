import './ModeToggle.css';
import type { Ref } from 'react';
import type { Locale } from '../../i18n/messages';
import { PANEL_COPY } from './panelCopy';
import type { ConversationMode } from './types';

export interface ModeToggleProps {
  mode: ConversationMode;
  onChange(mode: ConversationMode): void;
  locale: Locale;
  disabled?: boolean;
  describedBy?: string;
  buttonRef?: Ref<HTMLButtonElement>;
}

export function ModeToggle({ mode, onChange, locale, disabled = false, describedBy, buttonRef }: ModeToggleProps) {
  const temporary = mode === 'temporary';
  const label = PANEL_COPY[locale][temporary ? 'disableTemporary' : 'enableTemporary'];

  return (
    <button
      ref={buttonRef}
      className="assistant-panel__icon"
      type="button"
      data-assistant-mode-toggle="true"
      aria-label={label}
      title={label}
      aria-describedby={describedBy}
      aria-pressed={temporary}
      disabled={disabled}
      onClick={() => { if (!disabled) onChange(temporary ? 'project' : 'temporary'); }}
    >
      <svg viewBox="0 0 16 16" width="16" height="16" fill="none" aria-hidden="true">
        <path d="M8 2.5c3.3 0 5.5 2 5.5 4.8 0 2.7-2.2 4.7-5.5 4.7-.7 0-1.4-.1-2-.3L3.2 13l.6-2.3C3 9.8 2.5 8.6 2.5 7.3 2.5 4.5 4.7 2.5 8 2.5Z"
          stroke="currentColor" strokeWidth="1.4" strokeDasharray="2.3 1.7" strokeLinejoin="round" />
      </svg>
    </button>
  );
}
