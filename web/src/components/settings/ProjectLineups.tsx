import { useEffect, useId, useState } from 'react';
import { Switch } from '../ui/switch';
import type { BatonApiClient, LineupProfilesResponse } from '../../api/client';
import { useI18n } from '../../i18n';
import type { LineupDraft } from '../guided/GuidedBrainstormStep';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { ScopeBadge } from './ScopeBadge';
import { SceneModeSettings } from './SceneModeSettings';
import { SettingsGroup, SettingsRow } from './SettingsLayout';
import { readProjectCache, refreshProjectCache, writeProjectCache } from './projectCache';

export function ProjectLineups({ client, draft, onSaved }: { client: BatonApiClient; draft: LineupDraft | null; onSaved?(): void }) {
  const { messages: { settings, guided: { setup, m3 } } } = useI18n();
  const project = readProjectCache(client);
  const [lineups, setLineups] = useState(() => project.lineupProfiles);
  const { profiles, last_used: lastUsed } = lineups ?? {};
  const hasLastUsedLineup = !!lastUsed && Object.keys(lastUsed.roles).length > 0;
  const scopeId = useId();
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    void refreshProjectCache(client, 'lineupProfiles', () => client.getLineupProfiles()).then(() => {
      if (active) setLineups(readProjectCache(client).lineupProfiles);
    }, () => { if (active && !readProjectCache(client).lineupProfiles) setFailed(true); });
    return () => { active = false; };
  }, [client]);

  function applyLineups(result: LineupProfilesResponse) {
    if (!writeProjectCache(client, project, 'lineupProfiles', result)) return;
    setLineups(result);
    onSaved?.();
  }

  async function currentLineupSeed(): Promise<{ roles: Record<string, string>; model_overrides: Record<string, string> }> {
    if (draft && Object.keys(draft.roles).length > 0) {
      return { roles: draft.roles, model_overrides: draft.model_overrides ?? {} };
    }
    const { roles } = await client.getRolesConfig();
    return {
      roles: Object.fromEntries(Object.entries(roles).map(([role, entry]) => [role, entry.provider])),
      model_overrides: Object.fromEntries(Object.entries(roles).filter(([, entry]) => entry.model)
        .map(([role, entry]) => [role, entry.provider + ':' + entry.model])),
    };
  }

  async function save() {
    if (draft && Object.keys(draft.roles).length > 0) return client.saveLineupProfile({ ...draft, name: name.trim() });
    const seed = await currentLineupSeed();
    return client.saveLineupProfile({ name: name.trim(), ...seed });
  }
  async function change(id?: string) {
    setBusy(true);
    setFailed(false);
    try {
      const result = id ? await client.deleteLineupProfile(id) : await save();
      applyLineups(result);
      if (!id) setName('');
    } catch { setFailed(true); }
    finally { setBusy(false); }
  }
  async function toggleAutoTeam(nextAuto: boolean) {
    if (!lastUsed || Object.keys(lastUsed.roles).length === 0) return;
    setBusy(true);
    setFailed(false);
    try {
      const base = {
        roles: lastUsed.roles,
        model_overrides: lastUsed.model_overrides ?? {},
        profile_id: lastUsed.profile_id ?? null,
        profile_name: lastUsed.profile_name ?? null,
        ...(lastUsed.panelists?.length ? { panelists: lastUsed.panelists } : {}),
      };
      const result = await client.saveLastUsedLineup({ ...base, panel_auto_team: nextAuto });
      applyLineups(result);
    } catch { setFailed(true); }
    finally { setBusy(false); }
  }

  const panelAutoTeam = lastUsed?.panel_auto_team !== false;

  return <SettingsGroup id="settings-lineups" title={<>{setup.savedProfilesTitle}<ScopeBadge id={scopeId} scope="device" /></>}>
    {profiles?.length === 0 && <p className="settings-placeholder">{settings.noProfiles}</p>}
    {profiles?.map((profile) => <SettingsRow key={profile.id} label={profile.name}>
      <Button size="sm" variant="ghost" aria-describedby={scopeId} disabled={busy} aria-label={setup.deleteProfileAria(profile.name)}
        onClick={() => void change(profile.id)}>{settings.remove}</Button>
    </SettingsRow>)}
    <form className="settings-item settings-lineup-save" onSubmit={(event) => { event.preventDefault(); if (name.trim() && !busy) void change(); }}>
      <Input aria-describedby={scopeId} aria-label={setup.saveProfilePlaceholder} placeholder={setup.saveProfilePlaceholder} value={name} onChange={(event) => setName(event.target.value)} />
      <Button type="submit" size="sm" variant="outline" aria-describedby={scopeId} disabled={busy || !name.trim()}>{draft ? settings.saveCurrent : settings.saveDefaults}</Button>
    </form>
    <SettingsRow label={settings.layout.autoTeam}
      description={hasLastUsedLineup ? settings.layout.autoTeamHelp : m3.lineup.firstUse.autoTeamHint}>
      <Switch aria-describedby={scopeId} aria-label={settings.layout.autoTeam}
        checked={panelAutoTeam} disabled={busy || !hasLastUsedLineup} onCheckedChange={(on) => void toggleAutoTeam(on)} />
    </SettingsRow>
    <SceneModeSettings client={client} onSaved={onSaved} describedBy={scopeId} />
    {failed && <p className="settings-placeholder" role="alert">{settings.failed}</p>}
  </SettingsGroup>;
}
