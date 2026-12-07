import { Term } from '../term/Term';
import { useId, type ReactNode } from 'react';
import { useI18n } from '../../i18n';
import { useTheme } from '../../theme';
import { DEFAULT_EXPRESSION_STYLE, setExpressionStyle, useExpressionStyle } from '../../lib/expressionStyle';
import { Button } from '../ui/button';
import { Select } from '../ui/input';
import { Switch } from '../ui/switch';
import { setTypewriterOn, useTypewriterPref } from '../guided/typewriterStore';
import { useTermLensStore, setTermLensOn, resetKnownTerms } from '../term/termStore';
import { ScopeBadge } from './ScopeBadge';

function Preference({ title, children }: { title: string; children: ReactNode }) {
  return <fieldset className="settings-pref"><legend>{title} <ScopeBadge scope="device" /></legend>
    <div className="settings-row">{children}</div>
  </fieldset>;
}

const expressionFields = ['tone', 'clarity', 'structure'] as const;

function ExpressionPreferences() {
  const { messages } = useI18n();
  const copy = messages.settings.expression;
  const style = useExpressionStyle();
  const id = useId();
  return (
    <fieldset className="settings-pref settings-pref--expression">
      <legend>{copy.title} <ScopeBadge scope="device" /></legend>
      <div className="settings-expression-list">
        {expressionFields.map((field) => {
          const { title, help, options } = copy[field];
          const control = id + '-' + field;
          return <div key={field} className="settings-expression-list__row">
            <div>
              <label htmlFor={control}>{title}</label>
              <p id={control + '-help'}>{help}</p>
            </div>
            <Select id={control} aria-describedby={control + '-help'} data-pref-expression={field}
              className="settings-expression-list__select" value={style[field]} onChange={(event) => {
                setExpressionStyle({ ...style, [field]: event.currentTarget.value });
              }}>
              {Object.entries(options).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </Select>
          </div>;
        })}
      </div>
      {expressionFields.some((field) => style[field] !== DEFAULT_EXPRESSION_STYLE[field]) && (
        <Button size="xs" variant="secondary" data-reset-expression-style onClick={() => setExpressionStyle(DEFAULT_EXPRESSION_STYLE)}>
          {copy.reset}
        </Button>
      )}
    </fieldset>
  );
}

// These device controls share vibebaton.motion, vibebaton.guided.typewriter,
// vibebaton.termLens and vibebaton.termLens.known with the workbench.
export function Preferences() {
  const { locale, setLocale, messages } = useI18n();
  const copy = messages.settings;
  const { theme, setTheme, motionPreference, setMotionPreference, soundEnabled, setSoundEnabled,
    soundVolume, setSoundVolume, previewSound } = useTheme();
  const { on, knownTermIds } = useTermLensStore();
  const typewriter = useTypewriterPref();
  const switchControl = (label: string, checked: boolean, change: (value: boolean) => void) =>
    <Switch aria-label={label} checked={checked} onCheckedChange={change} />;

  return <>
    <Preference title={copy.theme}>{(['light', 'dark'] as const).map((value) =>
      <button key={value} type="button" data-pref-theme={value} aria-pressed={theme === value}
        onClick={(event) => setTheme(value, event.currentTarget)}>{copy[value]}</button>)}</Preference>
    <Preference title={copy.language}>{(['en', 'zh'] as const).map((value) =>
      <button key={value} type="button" data-pref-locale={value} aria-pressed={locale === value}
        onClick={() => setLocale(value)}>{value === 'en' ? 'English' : '中文'}</button>)}</Preference>
    <ExpressionPreferences />
    <Preference title={messages.header.soundTitle}>
      {switchControl(messages.header.soundToggleLabel, soundEnabled, setSoundEnabled)}
      <label>{messages.header.soundVolumeLabel} <input type="range" min="0" max="100" value={Math.round(soundVolume * 100)}
        onChange={(event) => setSoundVolume(event.currentTarget.valueAsNumber / 100)} /> {Math.round(soundVolume * 100)}%</label>
      <button type="button" onClick={previewSound}>{messages.header.soundPreview}</button>
    </Preference>
    <Preference title={copy.motion}>{(['system', 'reduced'] as const).map((value) =>
      <button key={value} type="button" aria-pressed={motionPreference === value} onClick={() => setMotionPreference(value)}>{copy[value]}</button>)}</Preference>
    <Preference title={messages.guided.brainstorm.typewriter}>
      {switchControl(messages.guided.brainstorm.typewriter, typewriter, setTypewriterOn)}
    </Preference>
    <Preference title={copy.lens}>{switchControl(copy.lens, on, setTermLensOn)}</Preference>
    <div className="settings-row">
      <button type="button" disabled={!knownTermIds.length} onClick={resetKnownTerms}>{copy.resetWords}{locale === 'zh' ? `（${knownTermIds.length}）` : ` (${knownTermIds.length})`}</button>
      <ScopeBadge scope="device" />
    </div>
    <p>{copy.knownWordsHelp}{locale === 'en' && ' '}<Term id="local-storage">{copy.browserStorage}</Term>{locale === 'zh' ? '。' : '.'}</p>
  </>;
}
