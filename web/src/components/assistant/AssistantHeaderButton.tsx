import { useEffect } from 'react';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { Tooltip } from '../ui/Tooltip';
import { assistantShortcutLabel } from './shortcut';
import { assistantStore, useAssistantStore } from './assistantStore';
import { PersonaAvatar } from './PersonaAvatar';
import { ASSISTANT_STRINGS } from './strings';

/** The assistant's place in the top bar: always in the same spot and never over the page. */
export function AssistantHeaderButton() {
  const { locale } = useI18n();
  const copy = ASSISTANT_STRINGS[locale];
  const { open, profile } = useAssistantStore();
  useEffect(() => { if (!profile) void assistantStore.refreshProfile(locale).catch(() => {}); }, []);
  const name = profile?.name.trim() || copy.title;
  const label = open ? copy.close : copy.open;
  return <Tooltip content={`${label} (${assistantShortcutLabel()})`}>
    <Button variant={open ? 'selected' : 'outline'} size="sm" className="header-bar__assistant" data-assistant-header="true" aria-label={label} aria-expanded={open}
      onClick={assistantStore.toggle}>
      <PersonaAvatar avatar={profile?.avatar ?? 'default'} name="" size={20} />
      <span className="header-bar__assistant-name">{name}</span>
    </Button>
  </Tooltip>;
}
