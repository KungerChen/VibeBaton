import { useEffect, useId, useState } from 'react';
import type { BatonApiClient, LastUsedLineup, SavedLineupProfile } from '../../api/client';
import { useI18n } from '../../i18n';
import type { LineupDraft } from '../guided/GuidedBrainstormStep';
import { ScopeBadge } from './ScopeBadge';

export function ProjectLineups({ client, draft, onSaved }: { client: BatonApiClient; draft: LineupDraft | null; onSaved?(): void }) {
  const { messages: { settings, guided: { setup, m3 } } } = useI18n();
  const [profiles, setProfiles] = useState<SavedLineupProfile[] | null>(null);
  const [lastUsed, setLastUsed] = useState<LastUsedLineup | null>(null);
  const scopeId = useId();
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    void client.getLineupProfiles().then((result) => {
      if (!active) return;
      setProfiles(result.profiles);
      setLastUsed(result.last_used);
    }, () => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [client]);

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
      setProfiles(result.profiles);
      setLastUsed(result.last_used);
      onSaved?.();
      if (!id) setName('');
    } catch { setFailed(true); }
    finally { setBusy(false); }
  }
  async function toggleAutoTeam(nextAuto: boolean) {
    setBusy(true);
    setFailed(false);
    try {
      const base = lastUsed && Object.keys(lastUsed.roles).length > 0
        ? {
          roles: lastUsed.roles,
          model_overrides: lastUsed.model_overrides ?? {},
          profile_id: lastUsed.profile_id ?? null,
          profile_name: lastUsed.profile_name ?? null,
          ...(lastUsed.panelists?.length ? { panelists: lastUsed.panelists } : {}),
        }
        : await currentLineupSeed();
      const result = await client.saveLastUsedLineup({ ...base, panel_auto_team: nextAuto });
      setProfiles(result.profiles);
      setLastUsed(result.last_used);
      onSaved?.();
    } catch { setFailed(true); }
    finally { setBusy(false); }
  }

  const panelAutoTeam = lastUsed?.panel_auto_team !== false;

  return <section><h3>{setup.savedProfilesTitle} <ScopeBadge id={scopeId} scope="device" /></h3>
    {profiles?.length === 0 && <p>{settings.noProfiles}</p>}
    <ul>{profiles?.map((profile) => <li key={profile.id} className="settings-row">{profile.name}
      <button type="button" aria-describedby={scopeId} disabled={busy} aria-label={setup.deleteProfileAria(profile.name)} onClick={() => void change(profile.id)}>{settings.remove}</button>
    </li>)}</ul>
    <form className="settings-row" onSubmit={(event) => { event.preventDefault(); if (name.trim() && !busy) void change(); }}>
      <input aria-describedby={scopeId} aria-label={setup.saveProfilePlaceholder} placeholder={setup.saveProfilePlaceholder} value={name} onChange={(event) => setName(event.target.value)} />
      <button aria-describedby={scopeId} disabled={busy || !name.trim()}>{draft ? settings.saveCurrent : settings.saveDefaults}</button>
    </form>
    <div className="settings-row">
      <span>{m3.recommendation.panelAutoTeam}</span>
      <button type="button" role="switch" aria-describedby={scopeId} aria-label={m3.recommendation.panelAutoTeam}
        aria-checked={panelAutoTeam} disabled={busy} onClick={() => void toggleAutoTeam(!panelAutoTeam)}>
        {panelAutoTeam ? settings.on : settings.off}
      </button>
    </div>
    <p>{m3.recommendation.panelAutoTeamHint}</p>
    {failed && <p role="alert">{settings.failed}</p>}
  </section>;
}
