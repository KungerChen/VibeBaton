import { Term } from '../term/Term';
import { useId, useRef } from 'react';
import { useI18n } from '../../i18n';
import { useTheme } from '../../theme';
import { DEFAULT_EXPRESSION_STYLE, setExpressionStyle, useExpressionStyle } from '../../lib/expressionStyle';
import { Button } from '../ui/button';
import { Select } from '../ui/input';
import { Segmented } from '../ui/Segmented';
import { Switch } from '../ui/switch';
import { setTypewriterOn, useTypewriterPref } from '../guided/typewriterStore';
import { useTermLensStore, setTermLensOn, resetKnownTerms } from '../term/termStore';
import { ScopeBadge } from './ScopeBadge';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

const expressionFields = ['tone', 'clarity', 'structure'] as const;

function ExpressionPreferences() {
  const { messages } = useI18n();
  const copy = messages.settings.expression;
  const style = useExpressionStyle();
  const id = useId();
  const changed = expressionFields.some((field) => style[field] !== DEFAULT_EXPRESSION_STYLE[field]);
  return (
    <SettingsGroup id="settings-expression" title={copy.title}>
      {expressionFields.map((field) => {
        const { title, help, options } = copy[field];
        const control = id + '-' + field;
        return <SettingsRow key={field} label={title} description={help} htmlFor={control}>
          <Select id={control} data-pref-expression={field}
            className="settings-expression-list__select" value={style[field]} onChange={(event) => {
              setExpressionStyle({ ...style, [field]: event.currentTarget.value });
            }}>
            {Object.entries(options).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </Select>
        </SettingsRow>;
      })}
      {changed && (
        <div className="settings-item settings-item--action">
          <Button size="xs" variant="secondary" data-reset-expression-style onClick={() => setExpressionStyle(DEFAULT_EXPRESSION_STYLE)}>
            {copy.reset}
          </Button>
        </div>
      )}
    </SettingsGroup>
  );
}

// These device controls share vibebaton.motion, vibebaton.guided.typewriter,
// vibebaton.termLens and vibebaton.termLens.known with the workbench.
export function Preferences() {
  const { locale, setLocale, messages } = useI18n();
  const copy = messages.settings;
  const layout = copy.layout;
  const { theme, setTheme, motionPreference, setMotionPreference, soundEnabled, setSoundEnabled,
    soundVolume, setSoundVolume, previewSound } = useTheme();
  const { on, knownTermIds } = useTermLensStore();
  const typewriter = useTypewriterPref();
  const themeOrigin = useRef<HTMLElement | null>(null);
  const volume = Math.round(soundVolume * 100);
  const count = locale === 'zh' ? `（${knownTermIds.length}）` : ` (${knownTermIds.length})`;

  return <>
    <p className="settings-hint">{layout.deviceNote} <ScopeBadge scope="device" /></p>
    <SettingsGroup id="settings-appearance" title={layout.appearance}>
      <SettingsRow label={copy.theme} description={layout.themeHelp}>
        <span
          onClickCapture={(event) => { themeOrigin.current = event.target as HTMLElement; }}
          onKeyDownCapture={() => { themeOrigin.current = null; }}>
          <Segmented aria-label={copy.theme} value={theme} onChange={(value) => {
            const origin = themeOrigin.current ?? (typeof document !== 'undefined' ? document.activeElement as HTMLElement | null : null);
            themeOrigin.current = null;
            setTheme(value, origin);
          }}
            options={(['light', 'dark'] as const).map((value) => ({ value, label: copy[value] }))} />
        </span>
      </SettingsRow>
      <SettingsRow label={copy.language} description={layout.languageHelp}>
        <Segmented aria-label={copy.language} value={locale} onChange={setLocale}
          options={(['en', 'zh'] as const).map((value) => ({ value, label: value === 'en' ? 'English' : '中文' }))} />
      </SettingsRow>
      <SettingsRow label={copy.motion} description={layout.motionHelp}>
        <Segmented aria-label={copy.motion} value={motionPreference} onChange={setMotionPreference}
          options={(['system', 'full', 'reduced'] as const).map((value) => ({ value, label: copy[value] }))} />
      </SettingsRow>
    </SettingsGroup>
    <ExpressionPreferences />
    <SettingsGroup id="settings-sound" title={layout.sound}>
      <SettingsRow label={messages.header.soundTitle} description={layout.soundHelp}>
        <Switch aria-label={messages.header.soundToggleLabel} checked={soundEnabled} onCheckedChange={setSoundEnabled} />
      </SettingsRow>
      <SettingsRow label={messages.header.soundVolumeLabel}>
        <input type="range" min="0" max="100" value={volume} aria-label={messages.header.soundVolumeLabel}
          className="settings-volume" onChange={(event) => setSoundVolume(event.currentTarget.valueAsNumber / 100)} />
        <span className="settings-volume__value">{volume}%</span>
        <Button size="sm" variant="outline" onClick={previewSound}>{messages.header.soundPreview}</Button>
      </SettingsRow>
    </SettingsGroup>
    <SettingsGroup id="settings-reading" title={layout.reading}>
      <SettingsRow label={messages.guided.brainstorm.typewriter} description={layout.typewriterHelp}>
        <Switch aria-label={messages.guided.brainstorm.typewriter} checked={typewriter} onCheckedChange={setTypewriterOn} />
      </SettingsRow>
      <SettingsRow label={copy.lens} description={layout.lensHelp}>
        <Switch aria-label={copy.lens} checked={on} onCheckedChange={setTermLensOn} />
      </SettingsRow>
      {/* Known words only matter while the lens marks terms. */}
      {on && <SettingsRow label={layout.knownWords + count} description={<>{copy.knownWordsMarked}{locale === 'en' ? ' ' : ''}{copy.knownWordsHelp}{locale === 'en' && ' '}<Term id="local-storage">{copy.browserStorage}</Term>{locale === 'zh' ? '。' : '.'}</>}>
        <Button size="sm" variant="outline" disabled={!knownTermIds.length} onClick={resetKnownTerms}>{copy.resetWords}</Button>
      </SettingsRow>}
    </SettingsGroup>
  </>;
}
