import { useMemo, useRef, useState } from 'react';
import { useI18n } from '../../i18n';
import { readFonts, saveFonts, TEXT_SIZES, type Fonts, type TextSize } from '../../lib/fonts';
import { useTheme } from '../../theme';
import { setTypewriterOn, useTypewriterPref } from '../guided/typewriterStore';
import { Input, Select } from '../ui/input';
import { highlightCode } from '../ui/markdown/highlight';
import '../ui/MarkdownView.css';
import { Segmented } from '../ui/Segmented';
import { Switch } from '../ui/switch';
import { SETTINGS_COPY } from './copy';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

const CHOICES = {
  ui: ['Microsoft YaHei UI', 'PingFang SC', 'Noto Sans SC', 'Source Han Sans SC', 'HarmonyOS Sans SC', 'Segoe UI', 'Inter', 'Arial'],
  code: ['Cascadia Code', 'Cascadia Mono', 'JetBrains Mono', 'Fira Code', 'Source Code Pro', 'Consolas', 'Menlo', 'Courier New'],
};

/** Browsers do not list fonts, but text in a missing one measures exactly like its fallback. */
function installed(name: string): boolean {
  const context = document.createElement('canvas').getContext?.('2d');
  if (!context) return true;
  return ['monospace', 'serif'].some((fallback) => {
    context.font = `32px ${fallback}`;
    const plain = context.measureText('mmMwWLi10永').width;
    context.font = `32px "${name}", ${fallback}`;
    return context.measureText('mmMwWLi10永').width !== plain;
  });
}

function FontRow({ kind, fonts, change }: { kind: 'ui' | 'code'; fonts: Fonts; change(patch: Partial<Fonts>): void }) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].fonts;
  const options = useMemo(() => CHOICES[kind].filter(installed), [kind]);
  const value = fonts[kind];
  const [other, setOther] = useState(() => value !== '' && !options.includes(value));
  const [draft, setDraft] = useState(value);
  const missing = other && draft.trim() !== '' && !installed(draft.trim());
  return <SettingsRow label={copy[kind]} description={<>
    {other ? copy.customHint : kind === 'code' && copy.codeHelp}{missing && <span role="alert" className="settings-field-error"> {copy.notFound}</span>}
    {kind === 'ui' && <span className="settings-font-sample" data-font-sample="ui">{copy.sample}</span>}</>}>
    <Select aria-label={copy[kind]} data-font={kind} value={other ? '+' : value} onChange={(event) => {
      const next = event.currentTarget.value;
      setOther(next === '+');
      if (next !== '+') change({ [kind]: next });
    }}>
      <option value="">{copy.system}</option>
      {options.map((name) => <option key={name} value={name}>{name}</option>)}
      <option value="+">{copy.custom}</option>
    </Select>
    {other && <Input aria-label={copy.customLabel} placeholder={copy.customLabel} value={draft} spellCheck={false}
      onChange={(event) => {
        const name = event.currentTarget.value;
        setDraft(name);
        if (installed(name.trim())) change({ [kind]: name.trim() });
      }} />}
  </SettingsRow>;
}

export function Appearance() {
  const { locale, messages } = useI18n();
  const settings = messages.settings;
  const copy = SETTINGS_COPY[locale];
  const { theme, setTheme, followsSystem, followSystem, motionPreference, setMotionPreference } = useTheme();
  const typewriter = useTypewriterPref();
  const origin = useRef<HTMLElement | null>(null);
  const [fonts, setFonts] = useState(readFonts);
  function change(patch: Partial<Fonts>) {
    const next = { ...fonts, ...patch };
    setFonts(next);
    saveFonts(next);
  }
  return <>
    <SettingsGroup id="settings-appearance" title={copy.theme.title}>
      <SettingsRow label={settings.theme} description={copy.theme.help}>
        <span onClickCapture={(event) => { origin.current = event.target as HTMLElement; }} onKeyDownCapture={() => { origin.current = null; }}>
          <Segmented aria-label={settings.theme} value={followsSystem ? 'system' : theme} onChange={(value) => {
            const from = origin.current ?? document.activeElement as HTMLElement | null;
            origin.current = null;
            if (value === 'system') followSystem();
            else setTheme(value, from);
          }} options={(['system', 'light', 'dark'] as const).map((value) => ({ value, label: value === 'system' ? copy.theme.system : settings[value] }))} />
        </span>
      </SettingsRow>
      <FontRow kind="ui" fonts={fonts} change={change} />
      <FontRow kind="code" fonts={fonts} change={change} />
      <div className="settings-item settings-choice settings-code-sample markdown-view" data-font-sample="code">
        <pre><code>{highlightCode(copy.fonts.codeSample, 'python')}</code></pre>
      </div>
      <SettingsRow label={copy.fonts.size}>
        <Segmented aria-label={copy.fonts.size} value={fonts.size} onChange={(size) => change({ size })}
          options={(Object.keys(TEXT_SIZES) as TextSize[]).map((value) => ({ value, label: copy.fonts.sizes[value] }))} />
      </SettingsRow>
    </SettingsGroup>
    <SettingsGroup id="settings-motion" title={copy.motion.title}>
      <SettingsRow label={copy.motion.motion} description={settings.layout.motionHelp}>
        <Segmented aria-label={copy.motion.motion} value={motionPreference} onChange={setMotionPreference}
          options={(['system', 'full', 'reduced'] as const).map((value) => ({ value, label: settings[value] }))} />
      </SettingsRow>
      <SettingsRow label={copy.motion.typing} description={settings.layout.typewriterHelp}>
        <Switch aria-label={copy.motion.typing} checked={typewriter} onCheckedChange={setTypewriterOn} />
      </SettingsRow>
    </SettingsGroup>
  </>;
}
