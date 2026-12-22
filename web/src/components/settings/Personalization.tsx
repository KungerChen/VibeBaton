import { lazy, Suspense, useEffect, useId, useState } from 'react';
import { useI18n } from '../../i18n';
import { setExpressionStyle, useExpressionStyle, type ExpressionStyle } from '../../lib/expressionStyle';
import { notifyLandingData } from '../../lib/locationLanding';
import { assistantApi, type AssistantApiClient } from '../assistant/api';
import { assistantStore } from '../assistant/assistantStore';
import { DEFAULT_MEMORY_INJECT_CHARS, type AssistantProfile, type MemoryOverview } from '../assistant/types';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import { Term } from '../term/Term';
import { resetKnownTerms, setTermLensOn, useTermLensStore } from '../term/termStore';
import { Button } from '../ui/button';
import { Input, Textarea } from '../ui/input';
import { Switch } from '../ui/switch';
import { ChoiceCards } from './ChoiceCards';
import { SETTINGS_COPY } from './copy';
import { SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';

const MemoryDrawer = lazy(() => import('../assistant/MemoryDrawer').then(({ MemoryDrawer: Drawer }) => ({ default: Drawer })));
type Toast = (message: string, kind?: 'ok' | 'err') => void;
type Client = Pick<AssistantApiClient, 'fetchProfile' | 'putProfile' | 'getConfig' | 'updateConfig' | 'fetchMemory'>;

const FIELDS = { call_me: 24, about_me: 500, instructions: 2000 } as const;
type Field = keyof typeof FIELDS;

function Instructions({ client, onToast }: { client: Client; onToast: Toast }) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].instructions;
  const id = useId();
  const [profile, setProfile] = useState<AssistantProfile | null>(null);
  const [edits, setEdits] = useState<Partial<Record<Field, string>>>({});
  const [readOnly, setReadOnly] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setFailed(false);
    client.fetchProfile(locale).then((result) => {
      if (!active) return;
      setProfile(result.profile);
      setReadOnly(!result.path_available);
    }, () => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [client, locale, attempt]);
  useEffect(() => { notifyLandingData(); }, [profile, failed]);

  const value = (field: Field) => edits[field] ?? profile?.[field] ?? '';
  const keys = Object.keys(FIELDS) as Field[];
  useSettingsForm({
    dirty: keys.some((field) => value(field).trim() !== (profile?.[field] ?? '')),
    blocked: keys.some((field) => [...value(field).trim()].length > FIELDS[field]),
    save: async () => {
      if (!profile) return false;
      try {
        const saved = await client.putProfile({ ...profile, ...Object.fromEntries(keys.map((field) => [field, value(field).trim()])) });
        setProfile(saved.profile);
        setEdits({});
        assistantStore.setProfile(saved.profile);
        onToast(copy.saved, 'ok');
        return true;
      } catch (error) {
        onToast(error instanceof Error ? error.message : String(error), 'err');
        return false;
      }
    },
    discard: () => setEdits({}),
  });
  const field = (name: Field, label: string, placeholder: string) => {
    const length = [...value(name).trim()].length;
    const long = length > FIELDS[name];
    const props = {
      id: `${id}-${name}`, value: value(name), placeholder, readOnly, 'data-instruction': name, 'aria-invalid': long || undefined,
      onChange: ({ currentTarget: { value: typed } }: { currentTarget: { value: string } }) => setEdits((current) => ({ ...current, [name]: typed })),
    };
    return <SettingsRow label={label} htmlFor={props.id} stacked={name !== 'call_me'}
      description={(name === 'instructions' || long) && <span className={long ? 'settings-field-error' : undefined} role={long ? 'alert' : undefined}>
        {long && `${copy.tooLong} `}{length} / {FIELDS[name]}</span>}>
      {name === 'call_me' ? <Input {...props} /> : <Textarea {...props} rows={name === 'instructions' ? 5 : 2} />}
    </SettingsRow>;
  };
  return <SettingsGroup id="settings-instructions" title={copy.title} note={copy.hint} loading={!profile && !failed}>
    {!profile ? <SettingsLoadState failed={failed} onRetry={() => setAttempt((count) => count + 1)} /> : <>
      {readOnly && <p className="settings-placeholder">{ASSISTANT_STRINGS[locale].errors.PROFILE_PATH_UNAVAILABLE}</p>}
      {field('call_me', copy.callMe, copy.callMePlaceholder)}
      {field('about_me', copy.about, copy.aboutPlaceholder)}
      {field('instructions', copy.text, copy.textPlaceholder)}
    </>}
  </SettingsGroup>;
}

/** One choice stands for the three writing settings the summary and the failure diagnosis take. */
const SIGNOFF_STYLES = {
  standard: { tone: 'direct', clarity: 'plain', structure: 'bullets' },
  brief: { tone: 'direct', clarity: 'plain', structure: 'compact' },
  detailed: { tone: 'direct', clarity: 'balanced', structure: 'detailed' },
  audit: { tone: 'strict', clarity: 'technical', structure: 'detailed' },
} as const satisfies Record<string, ExpressionStyle>;
type SignoffStyle = keyof typeof SIGNOFF_STYLES;

function SignoffPreview({ style }: { style: ExpressionStyle }) {
  const { locale, messages } = useI18n();
  const outcome = messages.guided.m3.signOff.outcome;
  const zh = locale === 'zh';
  const technical = style.clarity === 'technical';
  const done = [
    { id: 'M1-T1', title: zh ? '定义导出字段' : 'Define export fields', note: zh ? '覆盖金额、税额和折扣。' : 'Covers amount, tax and discount.', file: 'src/invoice/schema.py' },
    { id: 'M2-T1', title: zh ? '导出 PDF' : 'Export PDF', note: zh ? '页脚合计与明细一致。' : 'Footer total matches the lines.', file: 'src/invoice/pdf.py' },
  ];
  const open = { id: '#4', title: zh ? '打印样式需要人工确认' : 'Print layout needs a manual check' };
  const intro = style.tone === 'strict' ? outcome.strict : style.tone === 'friendly' ? outcome.friendly(1) : outcome.direct(2, 1);
  if (style.structure === 'compact') return <p>{intro}{zh ? '' : ' '}{outcome.incomplete}{zh ? '：' : ': '}{open.title}</p>;
  return <>
    <p>{intro}</p>
    <strong>{outcome.completed}</strong>
    <ul>{done.map((item) => <li key={item.id}>
      {technical && `[${item.id}] `}{item.title}
      {style.structure === 'detailed' && <small>{item.note}</small>}
      {style.clarity !== 'plain' && <small>{outcome.files} <code>{technical ? item.file : item.file.split('/').at(-1)}</code></small>}
      {technical && <small>{outcome.commands} <code>python -m unittest</code></small>}
    </li>)}</ul>
    <strong>{outcome.incomplete}</strong>
    <ul><li>{technical && `${open.id} `}{open.title}</li></ul>
  </>;
}

function SignoffStyleSettings() {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].signoff;
  const style = useExpressionStyle();
  const names = Object.keys(SIGNOFF_STYLES) as SignoffStyle[];
  const current = names.find((name) => {
    const preset = SIGNOFF_STYLES[name];
    return preset.tone === style.tone && preset.clarity === style.clarity && preset.structure === style.structure;
  });
  return <SettingsGroup id="settings-expression" title={copy.title} note={copy.help}>
    <div className="settings-item settings-choice">
      <ChoiceCards label={copy.title} value={current ?? 'legacy'} onChange={(name) => { if (name !== 'legacy') setExpressionStyle(SIGNOFF_STYLES[name]); }}
        options={[...names.map((value) => ({ value, label: copy.styles[value][0], detail: copy.styles[value][1] })),
          // A mix saved before these styles existed stays as it is until another one is chosen.
          ...(current ? [] : [{ value: 'legacy' as const, label: copy.legacy, detail: copy.legacyHelp }])]} />
      <figure className="settings-preview" data-signoff-preview><figcaption>{copy.preview}</figcaption><SignoffPreview style={style} /></figure>
    </div>
  </SettingsGroup>;
}

function LensSettings() {
  const { locale, messages } = useI18n();
  const copy = messages.settings;
  const { on, knownTermIds } = useTermLensStore();
  const count = locale === 'zh' ? `（${knownTermIds.length}）` : ` (${knownTermIds.length})`;
  return <SettingsGroup id="settings-reading" title={SETTINGS_COPY[locale].lens.title}>
    <SettingsRow label={copy.lens} description={copy.layout.lensHelp}>
      <Switch aria-label={copy.lens} checked={on} onCheckedChange={setTermLensOn} />
    </SettingsRow>
    {/* Known words only matter while the lens marks terms. */}
    {on && <SettingsRow label={copy.layout.knownWords + count} description={<>{copy.knownWordsMarked}{locale === 'en' ? ' ' : ''}{copy.knownWordsHelp}{locale === 'en' && ' '}<Term id="local-storage">{copy.browserStorage}</Term>{locale === 'zh' ? '。' : '.'}</>}>
      <Button size="sm" variant="outline" disabled={!knownTermIds.length} onClick={resetKnownTerms}>{copy.resetWords}</Button>
    </SettingsRow>}
  </SettingsGroup>;
}

function MemorySettings({ client, onToast }: { client: Client; onToast: Toast }) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].memory;
  const [limit, setLimit] = useState<number | null>(null);
  const [memory, setMemory] = useState<MemoryOverview | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    let active = true;
    setFailed(false);
    Promise.all([client.getConfig(), client.fetchMemory()]).then(([config, overview]) => {
      if (!active) return;
      setLimit(config.advanced.memoryInjectChars ?? DEFAULT_MEMORY_INJECT_CHARS);
      setMemory(overview);
    }, () => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [client, attempt]);
  useEffect(() => { notifyLandingData(); }, [memory, failed]);
  async function toggle(on: boolean) {
    setSaving(true);
    try {
      const saved = await client.updateConfig({ advanced: { memoryInjectChars: on ? DEFAULT_MEMORY_INJECT_CHARS : 0 } });
      setLimit(saved.advanced.memoryInjectChars ?? 0);
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
    } finally { setSaving(false); }
  }
  const count = memory?.items.length ?? 0;
  return <SettingsGroup id="settings-memory" title={copy.title} loading={!memory && !failed}>
    {!memory || limit === null ? <SettingsLoadState failed={failed} onRetry={() => setAttempt((value) => value + 1)} /> : <>
      <SettingsRow label={copy.use} description={copy.useHelp}>
        <Switch aria-label={copy.use} data-use-memory checked={limit > 0} disabled={saving} onCheckedChange={(on) => void toggle(on)} />
      </SettingsRow>
      <SettingsRow label={copy.manage} description={count ? copy.count.replace('{count}', String(count)) : copy.none}>
        <Button size="sm" variant="outline" data-manage-memory onClick={() => setOpen(true)}>{copy.open}</Button>
      </SettingsRow>
      {open && <Suspense fallback={null}><MemoryDrawer open locale={locale} workspace={memory.workspace}
        onClose={() => { setOpen(false); setAttempt((value) => value + 1); }} /></Suspense>}
    </>}
  </SettingsGroup>;
}

export function Personalization({ local, onToast, client = assistantApi }: { local: boolean; onToast: Toast; client?: Client }) {
  return <>
    {local && <Instructions client={client} onToast={onToast} />}
    <SignoffStyleSettings />
    <LensSettings />
    {local && <MemorySettings client={client} onToast={onToast} />}
  </>;
}
