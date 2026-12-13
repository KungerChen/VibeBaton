import type { Locale } from '../../i18n/messages';
import { ASSISTANT_STRINGS } from './strings';
import type { ConversationMode } from './types';
import './ModeToggle.css';

const MODES = ['project', 'temporary'] as const satisfies readonly ConversationMode[];

export interface ModeToggleProps {
  mode: ConversationMode;
  onChange(mode: ConversationMode): void;
  locale: Locale;
  disabled?: boolean;
  describedBy?: string;
}

/**
 * The two conversation scopes. A scope belongs to a server session, so the store answers a
 * switch by starting a new conversation rather than changing the current one.
 */
export function ModeToggle({ mode, onChange, locale, disabled = false, describedBy }: ModeToggleProps) {
  const copy = ASSISTANT_STRINGS[locale].conversationMode;
  return (
    <div className="assistant-mode-toggle" role="group" aria-label={copy.label} aria-describedby={describedBy}>
      {MODES.map((option) => (
        <button
          key={option}
          type="button"
          className="assistant-mode-toggle__option"
          aria-pressed={mode === option}
          disabled={disabled}
          onClick={() => {
            if (!disabled && mode !== option) onChange(option);
          }}
        >
          {copy.labels[option]}
        </button>
      ))}
    </div>
  );
}
