import { useEffect, useRef, useState } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { Modal } from '../ui/Modal';
import { Switch } from '../ui/switch';
import { SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';

export interface DesktopSettingsProps {
  client: Pick<BatonApiClient, 'getStudioSettings' | 'updateStudioSettings' | 'restartStudio'>;
  onToast?(message: string, kind?: 'ok' | 'err'): void;
}

/** Host-level Studio launcher options and safe local server restart. */
export function DesktopSettings({ client, onToast }: DesktopSettingsProps) {
  const { messages } = useI18n();
  const desktopCopy = messages.settings.desktop;
  const [showConsole, setShowConsole] = useState(false);
  const [consoleLoaded, setConsoleLoaded] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [savingConsole, setSavingConsole] = useState(false);
  const [confirmRestart, setConfirmRestart] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    if (typeof client.getStudioSettings !== 'function') return;
    let active = true;
    setLoadFailed(false);
    void client.getStudioSettings().then(
      (settings) => {
        if (!active) return;
        setShowConsole(Boolean(settings.show_console_on_launch));
        setConsoleLoaded(true);
      },
      () => { if (active) setLoadFailed(true); },
    );
    return () => { active = false; };
  }, [client, attempt]);

  async function toggleConsole(next: boolean) {
    if (savingConsole) return;
    setSavingConsole(true);
    try {
      const saved = await client.updateStudioSettings({ show_console_on_launch: next });
      if (!mountedRef.current) return;
      setShowConsole(Boolean(saved.show_console_on_launch));
      onToast?.(desktopCopy.consoleSaved, 'ok');
    } catch (error) {
      if (mountedRef.current) onToast?.(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      if (mountedRef.current) setSavingConsole(false);
    }
  }

  async function confirmAndRestart() {
    if (restarting) return;
    setConfirmRestart(false);
    setRestarting(true);
    try {
      await client.restartStudio();
    } catch (error) {
      if (!mountedRef.current) return;
      setRestarting(false);
      onToast?.(error instanceof Error ? error.message : desktopCopy.restartFailed, 'err');
      return;
    }
    const startWait = Date.now();
    const delay = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
    await delay(900);
    while (mountedRef.current && Date.now() - startWait < 45_000) {
      try {
        const res = await fetch('/api/health', { cache: 'no-store' });
        if (res.ok) {
          window.location.reload();
          return;
        }
      } catch {
        // Server is still restarting.
      }
      await delay(400);
    }
    if (mountedRef.current) {
      setRestarting(false);
      onToast?.(desktopCopy.restartFailed, 'err');
    }
  }

  return (
    <>
      <SettingsGroup id="settings-desktop" title={desktopCopy.title} scope="device">
        {loadFailed ? <SettingsLoadState failed onRetry={() => setAttempt((count) => count + 1)} /> : <SettingsRow label={desktopCopy.showConsoleLabel} description={desktopCopy.showConsoleHelp}>
          <Switch
            aria-label={desktopCopy.showConsoleLabel}
            data-pref-show-console="true"
            checked={showConsole}
            disabled={!consoleLoaded || savingConsole || restarting}
            onCheckedChange={(next) => void toggleConsole(next)}
          />
        </SettingsRow>}
        <SettingsRow label={desktopCopy.restartLabel} description={desktopCopy.restartHelp}>
          <Button
            size="sm"
            variant="outline"
            data-studio-restart-trigger="true"
            disabled={restarting}
            onClick={() => setConfirmRestart(true)}
          >
            {desktopCopy.restartButton}
          </Button>
        </SettingsRow>
      </SettingsGroup>
      {confirmRestart && (
        <Modal open nested title={desktopCopy.restartConfirmTitle} onClose={() => { if (!restarting) setConfirmRestart(false); }}>
          <div className="settings-desktop__confirm" data-studio-restart-confirm-dialog="true" data-confirm-open="true">
            <p>{desktopCopy.restartConfirmBody}</p>
            <div className="settings-desktop__actions">
              <Button variant="ghost" disabled={restarting} onClick={() => setConfirmRestart(false)}>
                {desktopCopy.restartCancel}
              </Button>
              <Button variant="default" primary data-studio-restart-confirm="true" disabled={restarting}
                onClick={() => void confirmAndRestart()}>
                {desktopCopy.restartConfirmAction}
              </Button>
            </div>
          </div>
        </Modal>
      )}
      {restarting && (
        <div className="settings-restart-overlay" role="status" aria-live="polite" data-studio-restarting="true">
          <div className="settings-restart-card">
            <strong>{desktopCopy.restartingTitle}</strong>
            <p>{desktopCopy.restartingHint}</p>
          </div>
        </div>
      )}
    </>
  );
}
