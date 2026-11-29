import { useI18n } from '../../i18n';

export function ScopeBadge({ scope, id }: { scope: 'device' | 'project'; id?: string }) {
  const { messages } = useI18n();
  return <span id={id} className="settings-scope-badge" data-scope={scope}>
    {scope === 'device' ? messages.settings.device : messages.settings.projectDefault}
  </span>;
}
