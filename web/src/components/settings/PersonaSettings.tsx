import './PersonaSettings.css';
import { useEffect, useId, useState, type ReactNode } from 'react';
import { ApiError } from '../../api/client';
import { useI18n } from '../../i18n';
import { notifyLandingData } from '../../lib/locationLanding';
import { assistantApi, type AssistantApiClient } from '../assistant/api';
import { PersonaAvatar } from '../assistant/PersonaAvatar';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import {
  BUILTIN_AVATARS, PERSONALITY_PRESETS,
  type AssistantAvatar, type AssistantProfile, type PersonalityPresetId, type PersonaTrait, type TraitLevel,
} from '../assistant/types';
import { Input, Textarea } from '../ui/input';
import { MarkdownView } from '../ui/MarkdownView';
import { Segmented } from '../ui/Segmented';
import { ChoiceCards } from './ChoiceCards';
import { SETTINGS_COPY } from './copy';
import { ConfirmButton, SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';

export type PersonaSettingsClient = Pick<AssistantApiClient, 'fetchProfile' | 'putProfile' | 'previewProfile'>;

export interface PersonaSettingsProps {
  client?: PersonaSettingsClient;
  /** The model a generated preview would use. */
  model?: string;
  /** Runs after a request that may have been billed. */
  onGenerated?(): void;
  onSaved?(profile: AssistantProfile): void;
  onToast?(message: string, kind?: 'ok' | 'err'): void;
}

const CONTROL = /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u;
const TRAITS: readonly PersonaTrait[] = ['warmth', 'detail', 'lists', 'emoji'];
const isPreset = (value: string): value is PersonalityPresetId => (PERSONALITY_PRESETS as readonly string[]).includes(value);
const graphemes = (value: string) => [...new Intl.Segmenter(undefined, { granularity: 'grapheme' }).segment(value)].length;

/** Text typed for the avatar: one emoji, or up to two characters. */
function textAvatar(value: string): AssistantAvatar {
  return { kind: /\p{Extended_Pictographic}|\p{Regional_Indicator}/u.test(value) ? 'emoji' : 'initials', value };
}

function avatarFits(avatar: AssistantAvatar): boolean {
  if (typeof avatar === 'string') return true;
  return avatar.value.trim() !== '' && (avatar.kind === 'emoji' ? graphemes(avatar.value) === 1 : [...avatar.value].length <= 2 && !CONTROL.test(avatar.value));
}

type Reply = { text: string; model: string; persona: string };

/** Built-in styles show a fixed sample at once. A custom style can only be shown by asking the model, which may be billed. */
function Preview({ draft, reply, persona, generating, error, action }: {
  draft: AssistantProfile; reply: Reply | null; persona: string; generating: boolean; error: string; action: ReactNode;
}) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].persona;
  const custom = !isPreset(draft.personality);
  const { warmth, detail, lists, emoji } = draft.traits ?? {};
  const [lead, reason, next] = copy.samples[isPreset(draft.personality) ? draft.personality : 'concise_engineer'];
  const parts = [reason, detail === 'more' ? copy.extra : '', next].filter((part) => part && !(detail === 'less' && part === reason));
  const note = custom ? reply && (reply.persona === persona ? copy.previewReal.replace('{model}', reply.model) : copy.previewStale) : copy.previewNote;
  return <figure className="settings-preview persona-preview" data-persona-preview>
    <div className="persona-preview__head"><figcaption>{copy.preview}</figcaption>{action}</div>
    <p className="persona-preview__question">{copy.question}</p>
    <div className="persona-preview__reply" data-stale={custom && reply !== null && reply.persona !== persona || undefined}>
      <PersonaAvatar avatar={avatarFits(draft.avatar) ? draft.avatar : 'default'} name={draft.name} size={32} />
      <div aria-live="polite">
        <strong>{draft.name.trim()}</strong>
        {generating ? <p>{copy.generating}</p> : custom ? reply ? <MarkdownView markdown={reply.text} locale={locale} /> : <p className="persona-preview__empty">{copy.previewEmpty}</p> : <>
          <p>{warmth === 'more' && copy.warmLead}{emoji === 'more' && copy.emojiSample}{lead}</p>
          {lists === 'more' ? <ul>{parts.map((part) => <li key={part}>{part}</li>)}</ul>
            : <p>{parts.join(locale === 'zh' ? '' : ' ')}</p>}
        </>}
      </div>
    </div>
    {error && <p role="alert" className="settings-field-error">{error}</p>}
    {note && !generating && <small>{note}</small>}
  </figure>;
}

/** Who the assistant is and how it writes. What it should know about the user is on the Personalization page. */
export function PersonaSettings({ client = assistantApi, model, onGenerated, onSaved, onToast }: PersonaSettingsProps) {
  const { locale } = useI18n();
  const strings = ASSISTANT_STRINGS[locale];
  const copy = SETTINGS_COPY[locale].persona;
  const id = useId();
  const [stored, setStored] = useState<AssistantProfile | null>(null);
  const [draft, setDraft] = useState<AssistantProfile | null>(null);
  const [readOnly, setReadOnly] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [reply, setReply] = useState<Reply | null>(null);
  const [generating, setGenerating] = useState(false);
  const [previewError, setPreviewError] = useState('');
  useEffect(() => {
    let active = true;
    setFailed(false);
    client.fetchProfile(locale).then((result) => {
      if (!active) return;
      setStored(result.profile);
      setDraft(result.profile);
      setReadOnly(!result.path_available);
    }, () => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [client, locale, attempt]);
  useEffect(() => { notifyLandingData(); }, [draft, failed]);

  const name = draft?.name.trim() ?? '';
  const custom = draft !== null && !isPreset(draft.personality);
  const problems = draft ? {
    name: !name || [...name].length > 24 || CONTROL.test(draft.name),
    avatar: !avatarFits(draft.avatar),
    personality: custom && (!draft.personality.trim() || [...draft.personality].length > 300 || CONTROL.test(draft.personality) || draft.personality.includes('```')),
  } : { name: false, avatar: false, personality: false };
  const own = (profile: AssistantProfile) => JSON.stringify([profile.name.trim(), profile.avatar, profile.personality,
    TRAITS.map((trait) => profile.traits?.[trait] ?? 'default')]);

  useSettingsForm({
    dirty: !readOnly && draft !== null && stored !== null && own(draft) !== own(stored),
    blocked: Object.values(problems).some(Boolean),
    save: async () => {
      if (!draft || busy) return false;
      setBusy(true);
      try {
        const { profile } = await client.putProfile({ name, avatar: draft.avatar, personality: draft.personality, traits: draft.traits ?? {} });
        setStored(profile);
        setDraft(profile);
        onSaved?.(profile);
        onToast?.(strings.persona.saved, 'ok');
        return true;
      } catch (error) {
        if (error instanceof ApiError && error.code === 'PROFILE_PATH_UNAVAILABLE') setReadOnly(true);
        else onToast?.(error instanceof Error ? error.message : String(error), 'err');
        return false;
      } finally { setBusy(false); }
    },
    discard: () => setDraft(stored),
  });

  if (!draft) return <SettingsGroup id="settings-persona" title={copy.title} scope="device" note={copy.hint} loading={!failed}>
    <SettingsLoadState failed={failed} onRetry={() => setAttempt((count) => count + 1)} />
  </SettingsGroup>;
  const update = (patch: Partial<AssistantProfile>) => setDraft((current) => current && { ...current, ...patch });
  const locked = readOnly || busy;
  const text = typeof draft.avatar === 'string' ? null : draft.avatar.value;
  async function generate() {
    if (!draft) return;
    const persona = own(draft);
    setGenerating(true);
    setPreviewError('');
    try {
      const result = await client.previewProfile({ ...draft, name }, locale);
      setReply({ text: result.text, model: result.model, persona });
    } catch (error) {
      setPreviewError(error instanceof Error ? error.message : String(error));
    } finally {
      setGenerating(false);
      onGenerated?.();
    }
  }
  const problem = (message: string) => <span role="alert" className="settings-field-error">{message}</span>;
  return <SettingsGroup id="settings-persona" title={copy.title} scope="device" note={copy.hint}>
    {readOnly && <p className="settings-placeholder">{strings.errors.PROFILE_PATH_UNAVAILABLE}</p>}
    <div className="settings-item persona-identity" data-persona-settings="true">
      <PersonaAvatar avatar={avatarFits(draft.avatar) ? draft.avatar : 'default'} name={name || strings.persona.names.default} size={64} />
      <div className="persona-identity__fields">
        <label className="settings-item__label" htmlFor={`${id}-name`}>{strings.persona.name}</label>
        <Input id={`${id}-name`} data-persona-name="true" value={draft.name} disabled={locked} spellCheck={false} aria-invalid={problems.name || undefined}
          onChange={(event) => update({ name: event.currentTarget.value })} />
        {problems.name && problem(strings.persona.invalidName)}
        <div className="persona-identity__avatars" role="radiogroup" aria-label={strings.persona.avatar}>
          {BUILTIN_AVATARS.map((avatar) => <button key={avatar} type="button" role="radio" className="persona-identity__avatar"
            aria-checked={draft.avatar === avatar} aria-label={strings.persona.avatars[avatar]} title={strings.persona.avatars[avatar]}
            data-persona-builtin-avatar={avatar} disabled={locked} onClick={() => update({ avatar })}>
            <PersonaAvatar avatar={avatar} name="" size={32} />
          </button>)}
          <Input className="persona-identity__text" data-persona-text-avatar="true" aria-label={copy.customAvatar} title={copy.customAvatarHint}
            placeholder={copy.customAvatar} value={text ?? ''} disabled={locked} aria-invalid={problems.avatar || undefined}
            onChange={(event) => update({ avatar: event.currentTarget.value ? textAvatar(event.currentTarget.value) : 'default' })} />
        </div>
        {problems.avatar && problem(copy.customAvatarHint)}
      </div>
    </div>
    <div className="settings-item settings-choice" data-stacked>
      <span className="settings-item__label">{copy.style}</span>
      <ChoiceCards label={copy.style} value={isPreset(draft.personality) ? draft.personality : 'custom'} disabled={locked}
        onChange={(value) => update({ personality: value === 'custom' ? '' : value })}
        options={([...PERSONALITY_PRESETS, 'custom'] as const).map((value) => ({ value, label: copy.styles[value][0], detail: copy.styles[value][1] }))} />
      {custom && <><Textarea rows={3} data-persona-custom-personality="true" aria-label={strings.persona.customPersonality} value={draft.personality}
        disabled={locked} aria-invalid={problems.personality || undefined} onChange={(event) => update({ personality: event.currentTarget.value })} />
        {problems.personality && problem(strings.persona.invalidPersonality)}</>}
      <Preview draft={draft} reply={reply} persona={own(draft)} generating={generating} error={custom ? previewError : ''}
        action={custom && <ConfirmButton data-persona-generate="true" disabled={generating || Object.values(problems).some(Boolean)}
          label={reply ? copy.generateAgain : copy.generate} consequence={copy.generateConfirm.replace('{model}', model ?? copy.noModel)}
          confirmVariant="outline" confirmLabel={copy.generateGo} cancelLabel={copy.cancel} onConfirm={() => void generate()} />} />
    </div>
    {TRAITS.map((trait) => <SettingsRow key={trait} label={copy.traits[trait]}>
      <Segmented<TraitLevel> aria-label={copy.traits[trait]} value={draft.traits?.[trait] ?? 'default'}
        options={(['less', 'default', 'more'] as const).map((value) => ({ value, label: copy.levels[value], disabled: locked }))}
        onChange={(level) => update({ traits: { ...draft.traits, [trait]: level } })} />
    </SettingsRow>)}
  </SettingsGroup>;
}
