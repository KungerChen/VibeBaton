import { expect, test } from 'vitest';
import fixture from '../../../tests/fixtures/studio_location_cases.json';
import { ALL_GLOSSARY_TERM_IDS } from '../data/glossary/manifest';
import { LOCATION_TERM_IDS, STUDIO_LOCATIONS } from './locations.gen';

test('the generated term ids match the glossary manifest', () => {
  expect(new Set(LOCATION_TERM_IDS)).toEqual(new Set(ALL_GLOSSARY_TERM_IDS));
  expect(LOCATION_TERM_IDS).toEqual(ALL_GLOSSARY_TERM_IDS);
});

test('every Studio location has bilingual labels', () => {
  for (const { id, label_zh, label_en } of STUDIO_LOCATIONS) {
    expect(label_zh.trim(), id).not.toBe('');
    expect(label_en, id).toMatch(/^[A-Z][\x20-\x7E]*$/);
  }
});

test('the shared route cases carry expectations for both parsers', () => {
  expect(fixture.cases.length).toBeGreaterThan(0);
  expect(new Set(fixture.cases.map(({ id }) => id)).size).toBe(fixture.cases.length);
  for (const testCase of fixture.cases) {
    expect(testCase, testCase.id).toHaveProperty('py');
    expect(testCase, testCase.id).toHaveProperty('ts');
  }
});
