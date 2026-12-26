/** Interface font, code font and text size, kept in this browser. */
const KEY = 'vibebaton.fonts';
export const TEXT_SIZES = { small: 0.9375, standard: 1, large: 1.125 } as const;
/** The size tokens of index.css, in rem. */
const SIZE_TOKENS = { '--fs-stage': 1.25, '--fs-title': 0.9375, '--fs-body': 0.8125, '--fs-meta': 0.75, '--fs-badge': 0.75 };
export type TextSize = keyof typeof TEXT_SIZES;
export interface Fonts { ui: string; code: string; size: TextSize }
const DEFAULTS: Fonts = { ui: '', code: '', size: 'standard' };
/** A font name goes into CSS, so quotes and punctuation that could end the value are dropped. */
const clean = (name: unknown) => typeof name === 'string' ? name.replace(/["'\\;{}<>]/g, '').slice(0, 60) : '';

export function readFonts(): Fonts {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? '{}') as Partial<Fonts>;
    return { ui: clean(saved.ui), code: clean(saved.code), size: saved.size && saved.size in TEXT_SIZES ? saved.size : 'standard' };
  } catch {
    return DEFAULTS;
  }
}

export function applyFonts(fonts = readFonts()): void {
  const { style } = document.documentElement;
  const set = (name: string, value: string) => value ? style.setProperty(name, value) : style.removeProperty(name);
  set('--font-ui', fonts.ui && `"${fonts.ui}"`);
  set('--font-code', fonts.code && `"${fonts.code}"`);
  for (const [token, rem] of Object.entries(SIZE_TOKENS)) {
    // Nothing goes below 12px.
    set(token, fonts.size === 'standard' ? '' : `${Math.max(0.75, rem * TEXT_SIZES[fonts.size])}rem`);
  }
}

export function saveFonts(fonts: Fonts): void {
  const next = { ...fonts, ui: clean(fonts.ui), code: clean(fonts.code) };
  try { localStorage.setItem(KEY, JSON.stringify(next)); } catch { /* Applies to this page only. */ }
  applyFonts(next);
}
