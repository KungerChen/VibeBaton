import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { Switch } from '../ui/switch';
import { ApiError, type BatonApiClient, type LineupProfilesResponse, type SavedLineupProfile } from '../../api/client';
import { useI18n } from '../../i18n';
import type { LineupDraft } from '../guided/GuidedBrainstormStep';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { SETTINGS_COPY } from './copy';
import { ScopeBadge } from './ScopeBadge';
import { SceneModeSettings } from './SceneModeSettings';
import { SettingsGroup, SettingsLoadState, SettingsRow, useMounted } from './SettingsLayout';
import { readProjectCache, refreshProjectCache, writeProjectCache } from './projectCache';

/** A deleted lineup the user can still bring back: where its row was, and whether the server cleared a last-used link to it. */
interface DeletedLineup {
  profile: SavedLineupProfile;
  index: number;
  lastUsedAt?: number;
}

export function ProjectLineups({ client, budget, draft, onSaved, onToast }: {
  client: BatonApiClient; budget?: ReactNode; draft: LineupDraft | null; onSaved?(): void;
  onToast?(message: string, kind?: 'ok' | 'err'): void;
}) {
  const { locale, messages: { settings, guided: { setup, m3 } } } = useI18n();
  const project = readProjectCache(client);
  const [lineups, setLineups] = useState(() => project.lineupProfiles);
  const { profiles, last_used: lastUsed } = lineups ?? {};
  const hasLastUsedLineup = !!lastUsed && Object.keys(lastUsed.roles).length > 0;
  const scopeId = useId();
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState('');
  const mounted = useMounted();
  const [loadFailed, setLoadFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [deleted, setDeleted] = useState<DeletedLineup[]>([]);
  const undoButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    let active = true;
    setLoadFailed(false);
    void refreshProjectCache(client, 'lineupProfiles', () => client.getLineupProfiles()).then(() => {
      if (active) setLineups(readProjectCache(client).lineupProfiles);
    }, () => { if (active && !readProjectCache(client).lineupProfiles) setLoadFailed(true); });
    return () => { active = false; };
  }, [client, attempt]);

  // The delete button is gone, so hand focus to the undo that replaced it.
  const deletedCount = deleted.length;
  const previousCount = useRef(0);
  useEffect(() => {
    if (deletedCount > previousCount.current) undoButton.current?.focus?.();
    previousCount.current = deletedCount;
  }, [deletedCount]);

  const rows: { profile: SavedLineupProfile; deleted?: DeletedLineup }[] = (profiles ?? []).map((profile) => ({ profile }));
  for (const item of [...deleted].sort((a, b) => a.index - b.index)) rows.splice(item.index, 0, { profile: item.profile, deleted: item });

  function applyLineups(result: LineupProfilesResponse) {
    if (!writeProjectCache(client, project, 'lineupProfiles', result)) return;
    setLineups(result);
    onSaved?.();
  }

  async function currentLineupSeed(): Promise<LineupDraft> {
    if (draft && Object.keys(draft.roles).length > 0) return draft;
    const { roles } = await client.getRolesConfig();
    return {
      roles: Object.fromEntries(Object.entries(roles).map(([role, entry]) => [role, entry.provider])),
      model_overrides: Object.fromEntries(Object.entries(roles).filter(([, entry]) => entry.model)
        .map(([role, entry]) => [role, entry.provider + ':' + entry.model])),
    };
  }

  async function run(write: () => Promise<void>, restoring = false) {
    setBusy(true);
    setFailed('');
    try { await write(); }
    catch (cause) {
      const code = cause instanceof ApiError ? cause.code : undefined;
      const stale = code === 'LINEUP_PROFILE_STALE' || (!restoring && code === 'LINEUP_NAME_TAKEN');
      const text = stale ? SETTINGS_COPY[locale].workflow.lineupChanged
        : code === 'LINEUP_NAME_TAKEN' ? settings.layout.lineupNameTaken : settings.failed;
      if (stale && mounted.current && writeProjectCache(client, project, 'lineupProfiles', undefined)) {
        setLineups(undefined);
        setAttempt(count => count + 1);
      }
      setFailed(text);
      if (stale || !mounted.current) onToast?.(text, 'err');
    }
    finally { setBusy(false); }
  }
  function saveNew() {
    return run(async () => {
      const label = name.trim();
      const key = label.toLowerCase();
      const known = profiles?.find(p => p.name.toLowerCase() === key);
      const target = known ? { id: known.id, updated_at: known.updated_at } : { create_only: true };
      applyLineups(await client.saveLineupProfile({ ...await currentLineupSeed(), name: label, ...target }));
      setName(current => current === name ? '' : current);
      setDeleted(current => current.filter(item => item.profile.name.toLowerCase() !== key));
    });
  }
  function remove(profile: SavedLineupProfile, index: number) {
    return run(async () => {
      applyLineups(await client.deleteLineupProfile(profile.id, profile.updated_at));
      const lastUsedAt = lastUsed?.profile_id === profile.id ? lastUsed.updated_at : undefined;
      setDeleted((current) => [...current, { profile, index, lastUsedAt }]);
    });
  }
  function restore(item: DeletedLineup) {
    return run(async () => {
      const { name: savedName, roles, model_overrides, panelists } = item.profile;
      const saved = await client.saveLineupProfile({
        name: savedName, roles, model_overrides, create_only: true, ...(panelists?.length ? { panelists } : {}),
      });
      setDeleted((current) => current.filter((other) => other !== item));
      applyLineups(saved);
      // Restore only the link that deletion cleared. Another window may have chosen a custom lineup.
      if (item.lastUsedAt !== undefined && saved.last_used?.updated_at === item.lastUsedAt && !saved.last_used.profile_id) {
        applyLineups(await client.saveLastUsedLineup({ ...saved.last_used, profile_id: saved.profile.id, profile_name: savedName }));
      }
    }, true);
  }
  async function toggleAutoTeam(nextAuto: boolean) {
    if (!lastUsed || Object.keys(lastUsed.roles).length === 0) return;
    await run(async () => {
      const result = await client.saveLastUsedLineup({ ...lastUsed, panel_auto_team: nextAuto });
      applyLineups(result);
      onToast?.(settings.layout.saved, 'ok');
    });
  }

  const panelAutoTeam = lastUsed?.panel_auto_team !== false;

  return <><SettingsGroup id="settings-automatic" title={SETTINGS_COPY[locale].workflow.automatic} scope="project">
    {budget}
    {lineups && <SettingsRow label={settings.layout.autoTeam}
      description={hasLastUsedLineup ? settings.layout.autoTeamHelp : m3.lineup.firstUse.autoTeamHint}>
      <Switch aria-describedby={scopeId} aria-label={settings.layout.autoTeam}
        checked={panelAutoTeam} disabled={busy || !hasLastUsedLineup} onCheckedChange={(on) => void toggleAutoTeam(on)} />
    </SettingsRow>}
    <SceneModeSettings client={client} onSaved={onSaved} onToast={onToast} describedBy={scopeId} />
  </SettingsGroup>
  <SettingsGroup id="settings-lineups" title={<>{setup.savedProfilesTitle}<ScopeBadge id={scopeId} scope="device" /></>}>
    {!lineups && <SettingsLoadState failed={loadFailed} onRetry={() => setAttempt((count) => count + 1)} />}
    {lineups && rows.length === 0 && <p className="settings-placeholder">{settings.noProfiles}</p>}
    {rows.map(({ profile, deleted: item }, index) => item
      ? <SettingsRow key={profile.id} label={<span role="status" className="settings-lineup-deleted">{settings.layout.lineupDeleted(profile.name)}</span>}>
        <Button ref={item === deleted.at(-1) ? undoButton : undefined} size="sm" variant="outline" disabled={busy}
          data-lineup-undo={profile.id} onClick={() => void restore(item)}>{settings.layout.undo}</Button>
      </SettingsRow>
      : <SettingsRow key={profile.id} label={profile.name}>
        <Button size="sm" variant="ghost" aria-describedby={scopeId} disabled={busy} aria-label={setup.deleteProfileAria(profile.name)}
          onClick={() => void remove(profile, index)}>{settings.remove}</Button>
      </SettingsRow>)}
    <form className="settings-item settings-lineup-save" onSubmit={(event) => { event.preventDefault(); if (name.trim() && !busy) void saveNew(); }}>
      <Input aria-describedby={scopeId} aria-label={setup.saveProfilePlaceholder} placeholder={setup.saveProfilePlaceholder} value={name} onChange={(event) => setName(event.target.value)} />
      <Button type="submit" size="sm" variant="outline" aria-describedby={scopeId} disabled={busy || !name.trim()}>{draft ? settings.saveCurrent : settings.saveDefaults}</Button>
    </form>
    {failed && <p className="settings-placeholder" role="alert">{failed}</p>}
  </SettingsGroup></>;
}
