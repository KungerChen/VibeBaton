import './PersonaSettings.css';
import { useEffect, useId, useRef, useState } from 'react';
import { ApiError } from '../../api/client';
import { useI18n } from '../../i18n';
import { assistantApi, type AssistantApiClient } from '../assistant/api';
import { PersonaAvatar } from '../assistant/PersonaAvatar';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import {
  BUILTIN_AVATARS, PERSONALITY_PRESETS,
  type AssistantAvatar, type AssistantProfile, type AssistantProfileResponse, type BuiltinAvatarId,
  type PersonalityPresetId,
} from '../assistant/types';
import { Button } from '../ui/button';
import { Input, Label, Select, Textarea } from '../ui/input';
import { SettingsLoadState } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';
import { ScopeBadge } from './ScopeBadge';

/** The persona endpoints the settings form reads and writes. */
export type PersonaSettingsClient = Pick<AssistantApiClient, 'fetchProfile' | 'putProfile'>;

export interface PersonaSettingsProps {
  /** Defaults to the shared assistant API client. */
  client?: PersonaSettingsClient;
  onSaved?(profile: AssistantProfile): void;
  onToast?(message: string, kind?: 'ok' | 'err'): void;
}

type AvatarKind = 'builtin' | 'emoji' | 'initials';
type PersonalityKind = 'preset' | 'custom';

type RecommendedNameId = keyof typeof ASSISTANT_STRINGS.en.persona.names;
const RECOMMENDED_NAMES = Object.keys(ASSISTANT_STRINGS.en.persona.names) as RecommendedNameId[];

const CONTROL_CHARACTER = /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u;

interface Draft {
  name: string;
  avatarKind: AvatarKind;
  avatar: BuiltinAvatarId;
  emoji: string;
  initials: string;
  personalityKind: PersonalityKind;
  preset: PersonalityPresetId;
  custom: string;
}

function draftFrom(profile: AssistantProfile): Draft {
  const preset = (PERSONALITY_PRESETS as readonly string[]).includes(profile.personality)
    ? profile.personality as PersonalityPresetId
    : null;
  const avatar = profile.avatar;
  return {
    name: profile.name,
    avatarKind: typeof avatar === 'string' ? 'builtin' : avatar.kind,
    avatar: typeof avatar === 'string' ? avatar : 'default',
    emoji: typeof avatar === 'string' ? '' : avatar.kind === 'emoji' ? avatar.value : '',
    initials: typeof avatar === 'string' ? '' : avatar.kind === 'initials' ? avatar.value : '',
    personalityKind: preset ? 'preset' : 'custom',
    preset: preset ?? PERSONALITY_PRESETS[0],
    custom: preset ? '' : profile.personality,
  };
}

function avatarFrom(draft: Draft): AssistantAvatar {
  if (draft.avatarKind === 'builtin') return draft.avatar;
  return draft.avatarKind === 'emoji'
    ? { kind: 'emoji', value: draft.emoji }
    : { kind: 'initials', value: draft.initials };
}

function profileFrom(draft: Draft): AssistantProfile {
  return {
    name: draft.name.trim(),
    avatar: avatarFrom(draft),
    personality: draft.personalityKind === 'preset' ? draft.preset : draft.custom,
  };
}

function graphemes(value: string): string[] {
  return Array.from(new Intl.Segmenter(undefined, { granularity: 'grapheme' }).segment(value),
    (part) => part.segment);
}

function validName(value: string): boolean {
  const trimmed = value.trim();
  return trimmed.length > 0 && [...trimmed].length <= 24 && !CONTROL_CHARACTER.test(value);
}

function validEmoji(value: string): boolean {
  const parts = graphemes(value);
  if (parts.length !== 1) return false;
  // A lone mark, joiner or control character is not a glyph the backend accepts as an emoji.
  if (/^[\s\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}\p{M}]/u.test(parts[0])) return false;
  // The backend splits ZWJ sequences on the joiner, so one without a following glyph is refused there.
  return parts[0].split('\u200d').every((segment) => segment !== '');
}

function validInitials(value: string): boolean {
  const length = [...value].length;
  return value.trim().length > 0 && length <= 2 && !CONTROL_CHARACTER.test(value);
}

function validPersonality(value: string): boolean {
  return value.trim().length > 0 && [...value].length <= 300
    && !CONTROL_CHARACTER.test(value) && !value.includes('```');
}

function messageOf(cause: unknown): string {
  return cause instanceof Error ? cause.message : String(cause);
}

/** Edit the local-only persona: name, avatar and personality, saved as one file. */
export function PersonaSettings({ client, onSaved, onToast }: PersonaSettingsProps) {
  const { locale, messages } = useI18n();
  const copy = ASSISTANT_STRINGS[locale];
  const persona = copy.persona;
  const api = client ?? assistantApi;
  const id = useId();
  const titleId = `${id}-title`;
  const [draft, setDraft] = useState<Draft | null>(null);
  const [stored, setStored] = useState<Draft | null>(null);
  const [readOnly, setReadOnly] = useState(false);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  // Choosing "Custom name" keeps the picker there while the user types, even before the text differs.
  const [customName, setCustomName] = useState(false);
  const nameInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let current = true;
    setDraft(null);
    setCustomName(false);
    setReadOnly(false);
    setSaved(false);
    setError('');
    void api.fetchProfile(locale).then(
      (result: AssistantProfileResponse) => {
        if (!current) return;
        setDraft(draftFrom(result.profile));
        setStored(draftFrom(result.profile));
        setReadOnly(!result.path_available);
      },
      (cause: unknown) => {
        if (current) setError(messageOf(cause));
      },
    );
    return () => { current = false; };
  }, [api, locale, attempt]);

  function update(patch: Partial<Draft>) {
    setSaved(false);
    setError('');
    setDraft((current) => current ? { ...current, ...patch } : current);
  }

  function choosePersonality(value: string) {
    if (value === 'custom') update({ personalityKind: 'custom' });
    else update({ personalityKind: 'preset', preset: value as PersonalityPresetId });
  }

  function problemIn(current: Draft): string {
    if (!validName(current.name)) return persona.invalidName;
    if (current.avatarKind === 'emoji' && !validEmoji(current.emoji)) return persona.invalidEmoji;
    if (current.avatarKind === 'initials' && !validInitials(current.initials)) return persona.invalidInitials;
    if (current.personalityKind === 'custom' && !validPersonality(current.custom)) {
      return persona.invalidPersonality;
    }
    return '';
  }

  async function save(): Promise<boolean> {
    if (!draft || readOnly || busy) return false;
    const problem = problemIn(draft);
    if (problem) {
      setSaved(false);
      setError(problem);
      return false;
    }
    setBusy(true);
    setError('');
    try {
      const result = await api.putProfile(profileFrom(draft));
      setDraft(draftFrom(result.profile));
      setStored(draftFrom(result.profile));
      setReadOnly(!result.path_available);
      setSaved(true);
      onSaved?.(result.profile);
      onToast?.(persona.saved, 'ok');
      return true;
    } catch (cause) {
      // A 409 means the profile file cannot exist here; the block stays read-only.
      if (cause instanceof ApiError && cause.code === 'PROFILE_PATH_UNAVAILABLE') {
        setReadOnly(true);
        setSaved(false);
        setError('');
      } else {
        setSaved(false);
        setError(messageOf(cause));
        onToast?.(messageOf(cause), 'err');
      }
      return false;
    } finally {
      setBusy(false);
    }
  }

  const sharedSave = useSettingsForm({
    dirty: !readOnly && draft !== null && stored !== null
      && JSON.stringify(profileFrom(draft)) !== JSON.stringify(profileFrom(stored)),
    save,
    discard: () => { setDraft(stored); setCustomName(false); setError(''); },
  });

  const previewName = draft?.name.trim() || persona.names.default;
  const previewAvatar: AssistantAvatar = draft ? avatarFrom(draft) : 'default';
  // The custom tile previews whichever custom value the user has typed.
  const customAvatar: AssistantAvatar | null = draft?.emoji
    ? { kind: 'emoji', value: draft.emoji }
    : draft?.initials ? { kind: 'initials', value: draft.initials } : null;
  const recommended = draft && !customName
    ? RECOMMENDED_NAMES.find((name) => persona.names[name] === draft.name) ?? ''
    : '';

  return <section id="settings-persona" className="settings-group persona-settings" data-persona-settings="true" aria-labelledby={titleId}>
    <div className="settings-group__head">
      <h3 id={titleId}>{persona.title}<ScopeBadge scope="device" /></h3>
      <p className="settings-group__note" data-persona-scope-hint="true">{persona.hint}</p>
    </div>
    {/* The same card as the other settings groups; the heading stays above it. */}
    <div className="settings-card persona-settings__card">
    {readOnly && <p className="persona-settings__hint" data-persona-readonly="true">
      {copy.errors.PROFILE_PATH_UNAVAILABLE}
    </p>}
    {!draft && <SettingsLoadState failed={error !== ''} message={<>{messages.settings.layout.loadFailed} <span data-persona-error="true">{error}</span></>}
      onRetry={() => setAttempt((count) => count + 1)} />}
    {draft && error && <p className="persona-settings__error" role="alert" data-persona-error="true">{error}</p>}

    {draft && <>
      <div className="persona-settings__preview">
        <PersonaAvatar avatar={previewAvatar} name={previewName} size={48} />
        <span className="persona-settings__preview-name" data-persona-preview-name="true">{previewName}</span>
      </div>

      <div className="persona-settings__grid">
        <div className="persona-settings__field">
          <Label htmlFor={`${id}-recommended-name`}>{persona.recommendedName}</Label>
          <Select
            id={`${id}-recommended-name`}
            data-persona-recommended-name="true"
            value={recommended}
            disabled={readOnly || busy}
            onChange={(event) => {
              const chosen = RECOMMENDED_NAMES.find((name) => name === event.currentTarget.value);
              if (chosen) {
                setCustomName(false);
                update({ name: persona.names[chosen] });
                return;
              }
              // Custom: clear the recommended name and put the cursor in the name field.
              setCustomName(true);
              update({ name: '' });
              nameInput.current?.focus();
            }}
          >
            <option value="">{persona.customName}</option>
            {RECOMMENDED_NAMES.map((name) => <option key={name} value={name}>{persona.names[name]}</option>)}
          </Select>
        </div>
        <div className="persona-settings__field">
          <Label htmlFor={`${id}-name`}>{persona.name}</Label>
          <Input
            ref={nameInput}
            id={`${id}-name`}
            data-persona-name="true"
            value={draft.name}
            readOnly={readOnly || busy}
            spellCheck={false}
            aria-invalid={error === persona.invalidName || undefined}
            onChange={(event) => update({ name: event.currentTarget.value })}
          />
        </div>
      </div>

      <fieldset className="persona-settings__group" disabled={readOnly || busy}>
        <legend>{persona.avatar}</legend>
        <div className="persona-settings__avatars" role="radiogroup" aria-label={persona.avatar}>
          {BUILTIN_AVATARS.map((avatar) => <label
            className="persona-settings__avatar"
            key={avatar}
            data-selected={draft.avatarKind === 'builtin' && draft.avatar === avatar ? 'true' : 'false'}
          >
            <input
              type="radio"
              name={`${id}-avatar`}
              value={avatar}
              data-persona-builtin-avatar={avatar}
              checked={draft.avatarKind === 'builtin' && draft.avatar === avatar}
              onChange={() => update({ avatarKind: 'builtin', avatar })}
            />
            <PersonaAvatar avatar={avatar} name={persona.avatars[avatar]} size={32} />
            <span>{persona.avatars[avatar]}</span>
          </label>)}
          <label className="persona-settings__avatar" data-selected={draft.avatarKind !== 'builtin' ? 'true' : 'false'}>
            <input
              type="radio"
              name={`${id}-avatar`}
              value="custom"
              data-persona-custom-avatar="true"
              checked={draft.avatarKind !== 'builtin'}
              // Reopen the custom kind the user filled in last; emoji when neither has a value.
              onChange={() => update({ avatarKind: draft.initials && !draft.emoji ? 'initials' : 'emoji' })}
            />
            {customAvatar
              ? <PersonaAvatar avatar={customAvatar} name={persona.customAvatar} size={32} />
              : <span className="persona-settings__avatar-add" aria-hidden="true">+</span>}
            <span>{persona.customAvatar}</span>
          </label>
        </div>
        {draft.avatarKind !== 'builtin' && <div className="persona-settings__choices">
          {(['emoji', 'initials'] as const).map((kind) => <label className="persona-settings__choice"
            key={kind}>
            <input
              type="radio"
              name={`${id}-avatar-kind`}
              value={kind}
              data-persona-avatar-kind={kind}
              checked={draft.avatarKind === kind}
              onChange={() => update({ avatarKind: kind })}
            />
            <span>{persona.avatarKinds[kind]}</span>
          </label>)}
        </div>}
        {draft.avatarKind === 'emoji' && <div className="persona-settings__field">
          {/* The Emoji / Initials choice above already names this field. */}
          <Label className="sr-only" htmlFor={`${id}-emoji`}>{persona.avatarKinds.emoji}</Label>
          <Input
            id={`${id}-emoji`}
            data-persona-emoji="true"
            aria-invalid={error === persona.invalidEmoji || undefined}
            value={draft.emoji}
            readOnly={readOnly || busy}
            spellCheck={false}
            onChange={(event) => update({ emoji: event.currentTarget.value })}
          />
        </div>}
        {draft.avatarKind === 'initials' && <div className="persona-settings__field">
          {/* The Emoji / Initials choice above already names this field. */}
          <Label className="sr-only" htmlFor={`${id}-initials`}>{persona.avatarKinds.initials}</Label>
          <Input
            id={`${id}-initials`}
            data-persona-initials="true"
            aria-invalid={error === persona.invalidInitials || undefined}
            value={draft.initials}
            readOnly={readOnly || busy}
            spellCheck={false}
            onChange={(event) => update({ initials: event.currentTarget.value })}
          />
        </div>}
      </fieldset>

      <div className="persona-settings__grid">
        <div className="persona-settings__field">
          <Label htmlFor={`${id}-personality`}>{persona.personality}</Label>
          <Select
            id={`${id}-personality`}
            data-persona-personality="true"
            value={draft.personalityKind === 'custom' ? 'custom' : draft.preset}
            disabled={readOnly || busy}
            onChange={(event) => choosePersonality(event.currentTarget.value)}
          >
            {PERSONALITY_PRESETS.map((preset) => <option key={preset} value={preset}>
              {persona.presets[preset]}
            </option>)}
            <option value="custom">{persona.customPersonality}</option>
          </Select>
        </div>
        {draft.personalityKind === 'custom' && <div className="persona-settings__field">
          <Label htmlFor={`${id}-custom-personality`}>{persona.customPersonality}</Label>
          <Textarea
            id={`${id}-custom-personality`}
            rows={3}
            data-persona-custom-personality="true"
            value={draft.custom}
            readOnly={readOnly || busy}
            spellCheck={false}
            aria-invalid={error === persona.invalidPersonality || undefined}
            onChange={(event) => update({ custom: event.currentTarget.value })}
          />
        </div>}
      </div>

      {!sharedSave && <div className="persona-settings__actions">
        <Button data-persona-save="true" disabled={readOnly || busy} onClick={() => void save()}>
          {persona.saveButton}
        </Button>
      </div>}
      {saved && !sharedSave && <p className="persona-settings__saved" role="status" data-persona-saved="true">
        {persona.saved}
      </p>}
    </>}
    </div>
  </section>;
}
