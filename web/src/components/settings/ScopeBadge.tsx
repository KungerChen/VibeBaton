import { FolderGit2, Monitor } from 'lucide-react';
import { createContext, useContext } from 'react';
import { useI18n } from '../../i18n';
import { Tooltip } from '../ui/Tooltip';

type Scope = 'device' | 'project';
/** What the open settings page is about. Only a group that differs from it needs a visible label. */
const SettingsScopeContext = createContext<Scope | null>(null);
export const SettingsScopeProvider = SettingsScopeContext.Provider;

export function ScopeBadge({ scope, id }: { scope: Scope; id?: string }) {
  const { messages } = useI18n();
  const page = useContext(SettingsScopeContext);
  const Icon = scope === 'device' ? Monitor : FolderGit2;
  const name = scope === 'device' ? messages.settings.device : messages.settings.projectDefault;
  if (page) return <span id={id} className={page === scope ? 'sr-only' : 'settings-scope-label'} data-scope={scope}>{name}</span>;
  return <Tooltip content={name}>
    <span id={id} className="settings-scope-badge relative ms-1 inline-flex text-muted-foreground" data-scope={scope} tabIndex={0}>
      <Icon size={16} aria-hidden="true" /><span className="sr-only">{name}</span>
    </span>
  </Tooltip>;
}
