/**
 * @typedef {'tools' | 'prefetch' | 'cli'} AssistantTier
 * @typedef {{
 *   workspace: string,
 *   runs: { running: string, waiting: string, failed: string, completed: string },
 *   task_id: string,
 *   milestone_id: string,
 * }} FixtureManifest
 * @typedef {'needs_local' | 'not_in_lab' | 'stage_mismatch' | 'no_decision' |
 *   'section_missing' | 'item_missing' | 'timeout' | 'invalid_params' | 'only_latest_failure'} NoteReason
 * @typedef {{
 *   id: string,
 *   buildHash: (manifest: FixtureManifest) => string,
 *   stub?: AssistantTier,
 * } & ({expect: 'highlight'} | {expect: 'note', noteReason?: NoteReason})} LocationCase
 * @typedef {{
 *   question: string,
 *   tier: AssistantTier,
 *   expect: {
 *     accepted: boolean,
 *     autoOpen: boolean,
 *     fallbackRoute?: string | ((manifest: FixtureManifest) => string),
 *   },
 * }} AssistantCase
 * @typedef {{method: string, url: string, body?: unknown}} RecordedRequest
 */

export function generateMatrix() {
  const locales = /** @type {const} */ (['zh', 'en']);
  const themes = /** @type {const} */ (['light', 'dark']);
  const viewports = [
    { width: 1280, height: 860, touch: false },
    { width: 375, height: 812, touch: true },
  ];
  return locales.flatMap(locale => themes.flatMap(theme => viewports.map(viewport => ({
    locale, theme, ...viewport, name: `${locale}-${theme}-${viewport.width}x${viewport.height}`,
  }))));
}

/** @param {RecordedRequest} request */
export function isAllowedLandingRequest({ method, url, body }) {
  if (method === 'GET') return true;
  if (method !== 'PUT' || new URL(url, 'http://localhost').pathname !== '/api/guided/session') return false;
  if (typeof body === 'string') {
    try {
      body = JSON.parse(body);
    } catch {
      return false;
    }
  }
  return body !== null && typeof body === 'object' && !Array.isArray(body)
    && Object.keys(body).every(key => key === 'open_drawer');
}

/** @param {string} hash */
export function hasPositionParams(hash) {
  const query = hash.indexOf('?');
  return query !== -1 && [...new URLSearchParams(hash.slice(query + 1)).keys()].some(key => key !== 'workspace');
}

/** Extract the generator's JSON array without evaluating TypeScript. @param {string} source */
export function extractLocationRegistry(source) {
  const match = /^export const STUDIO_LOCATIONS:[^=\n]+=[ \t]*(\[[\s\S]*?^\]);/m.exec(source);
  if (!match) throw new Error('Missing STUDIO_LOCATIONS JSON in locations.gen.ts');
  return /** @type {{id: string, kind: string, route: object | null}[]} */ (JSON.parse(match[1]));
}
