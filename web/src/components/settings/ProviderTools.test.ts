import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test } from 'vitest';
import type { CliDriver, CliScanEntry, CliScanStatus } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { GuidedDriverRow } from '../guided/GuidedSetupStep';
import { ProviderTools } from './ProviderTools';

function driver(id: string, name: string): CliDriver {
  return {
    id, name, tier: 'official', binary: id, summary_en: '', summary_zh: '', prereq: [],
    install_cmd: [], login_cmd: [], official_url: '', command_template: [], version_cmd: [],
    provider_ids: [id], env_keys: [], auth_check_cmd: null,
  };
}

function entry(id: string, status: CliScanStatus, authVerified?: boolean): CliScanEntry {
  return {
    id, status, binary_path: null, version: null, prereq_missing: [], reason_en: '', reason_zh: '',
    ...(authVerified === undefined ? {} : { auth_verified: authVerified }),
  };
}

function render(locale: Locale, rows: { driver: CliDriver; entry: CliScanEntry }[]): string {
  return renderToStaticMarkup(createElement(ProviderTools, {
    locale, showDrivers: true, readyCount: rows.filter((row) => row.entry.status === 'ready').length,
    total: rows.length, isBusy: false, scanning: false,
    onScan: () => {}, onCollapse: () => {}, providersOnly: true, driverFilter: 'all', setDriverFilter: () => {},
    envKeys: [], present: null,
    children: rows.map(({ driver: row, entry: scan }) => createElement(GuidedDriverRow, {
      key: row.id, locale, driver: row, entry: scan, busy: false, login: null, onInstall: () => {}, onLogin: () => {},
    })),
  }));
}

describe('ProviderTools login verification badge', () => {
  test('marks ready tools whose sign-in was not verified, including older scans without the field', () => {
    const html = render('en', [
      { driver: driver('claude', 'Claude Code'), entry: entry('claude', 'ready') },
      { driver: driver('codex', 'Codex'), entry: entry('codex', 'ready', true) },
      { driver: driver('gemini', 'Gemini CLI'), entry: entry('gemini', 'ready', false) },
      { driver: driver('dsh', 'DeepSeek Harness'), entry: entry('dsh', 'installed_unauthenticated', false) },
    ]);
    const label = MESSAGES.en.guided.setup.loginUnverified;
    expect(html.match(new RegExp(label, 'g'))).toHaveLength(2);
    expect(html).toContain(`Claude Code: ${label}`);
    expect(html).toContain(`Gemini CLI: ${label}`);
    expect(html).not.toContain(`Codex: ${label}`);
    expect(html).not.toContain(`DeepSeek Harness: ${label}`);
    expect(html).toContain('data-state="unknown"');
  });

  test('uses the Chinese badge copy', () => {
    const html = render('zh', [
      { driver: driver('claude', 'Claude Code'), entry: entry('claude', 'ready') },
    ]);
    expect(html).toContain(`Claude Code：${MESSAGES.zh.guided.setup.loginUnverified}`);
    expect(html).not.toContain(MESSAGES.en.guided.setup.loginUnverified);
  });

  test('a ready tool that still needs a key gets no unverified-login badge; an empty key list changes nothing', () => {
    const html = render('en', [
      { driver: driver('dsh', 'DeepSeek Harness'), entry: { ...entry('dsh', 'ready'), keys_needed: ['DEEPSEEK_API_KEY'] } },
      { driver: driver('claude', 'Claude Code'), entry: { ...entry('claude', 'ready'), keys_needed: [] } },
    ]);
    const label = MESSAGES.en.guided.setup.loginUnverified;
    expect(html).not.toContain(`DeepSeek Harness: ${label}`);
    expect(html).toContain(`Claude Code: ${label}`);
    expect(html).toContain(MESSAGES.en.guided.setup.keysMissing);
  });

  test('shows no badge when every ready tool is verified', () => {
    const html = render('en', [
      { driver: driver('claude', 'Claude Code'), entry: entry('claude', 'ready', true) },
      { driver: driver('codex', 'Codex'), entry: entry('codex', 'ready', true) },
    ]);
    expect(html).not.toContain(MESSAGES.en.guided.setup.loginUnverified);
    expect(html).not.toContain('role="status"');
  });

  test('renders optional check latest models button without adding a status region', () => {
    const html = renderToStaticMarkup(createElement(ProviderTools, {
      locale: 'en', showDrivers: true, readyCount: 1, total: 1, isBusy: false, scanning: false,
      onScan: () => {}, onSyncModels: () => {}, syncingModels: false, onCollapse: () => {},
      providersOnly: true, driverFilter: 'all', setDriverFilter: () => {}, envKeys: [], present: null,
      children: createElement(GuidedDriverRow, {
        locale: 'en', driver: driver('codex', 'Codex'), entry: entry('codex', 'ready', true),
        busy: false, login: null, onInstall: () => {}, onLogin: () => {},
      }),
    }));
    expect(html).toContain(MESSAGES.en.guided.setup.syncModels);
    expect(html).not.toContain('role="status"');
  });
});
