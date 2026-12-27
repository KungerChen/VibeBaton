import { useCallback, useRef, useState } from 'react';
import { ExternalLink, FolderOpen } from 'lucide-react';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Button } from '../ui/button';

type OpenOptions = { path?: string; reveal?: boolean };

/**
 * The state behind a page's open and reveal buttons; call it once per page so that they share it.
 * `open` does nothing while another open is under way, and a failure sets `openFailed` until the next one.
 */
export function useOpenPath(onOpenPath?: (options: OpenOptions) => Promise<unknown>) {
  const [opening, setOpening] = useState(false);
  const [openFailed, setOpenFailed] = useState(false);
  // A second click can arrive before the disabled buttons render.
  const busy = useRef(false);
  const open = useCallback(async (options: OpenOptions) => {
    if (!onOpenPath || busy.current) return;
    busy.current = true;
    setOpening(true);
    setOpenFailed(false);
    try { await onOpenPath(options); } catch { setOpenFailed(true); }
    busy.current = false;
    setOpening(false);
  }, [onOpenPath]);
  return { opening, openFailed, open };
}

/** One changed file's open and reveal buttons. The page shows `openFailed` itself, once for all files. */
export function SignOffFileActions({ path, locale, opener, className }: {
  path: string; locale: Locale; opener: Pick<ReturnType<typeof useOpenPath>, 'opening' | 'open'>; className?: string;
}) {
  const copy = MESSAGES[locale].guided.signOff;
  return (
    <div className={className}>
      {([['open', ExternalLink, copy.openFile], ['reveal', FolderOpen, copy.revealFile]] as const).map(([action, Icon, label]) => (
        <Button key={action} variant="ghost" size="xs" data-action={action} disabled={opener.opening}
          onClick={() => void opener.open({ path, reveal: action === 'reveal' })}>
          <Icon size={12} aria-hidden="true" />
          {label}
        </Button>
      ))}
    </div>
  );
}
