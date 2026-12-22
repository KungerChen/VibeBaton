import { FolderGit2, Monitor } from 'lucide-react';
import { useI18n } from '../../i18n';
import { Tooltip } from '../ui/Tooltip';

export function ScopeBadge({ scope, id }: { scope: 'device' | 'project'; id?: string }) {
  const { messages } = useI18n();
  const Icon = scope === 'device' ? Monitor : FolderGit2;
  const name = scope === 'device' ? messages.settings.device : messages.settings.projectDefault;
  return <Tooltip content={name}>
    <span id={id} className="settings-scope-badge relative ms-1 inline-flex text-muted-foreground" data-scope={scope} tabIndex={0}>
      <Icon size={16} aria-hidden="true" /><span className="sr-only">{name}</span>
    </span>
  </Tooltip>;
}
