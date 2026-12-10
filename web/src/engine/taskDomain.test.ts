import { describe, expect, test } from 'vitest';
import { taskDomain } from './taskDomain';

describe('taskDomain', () => {
  test('reads direct domain or spec_json domain and normalizes legal values', () => {
    expect(taskDomain({ domain: 'frontend' })).toBe('frontend');
    expect(taskDomain({ domain: ' COPY ' })).toBe('copy');
    expect(taskDomain({ spec_json: JSON.stringify({ id: 'M1-T1', domain: 'frontend' }) })).toBe('frontend');
    expect(taskDomain({ spec_json: JSON.stringify({ id: 'M1-T1', domain: 'backend' }) })).toBe('backend');
  });

  test('returns null for missing, illegal, or malformed spec_json', () => {
    expect(taskDomain({})).toBeNull();
    expect(taskDomain({ domain: 'front-end' })).toBeNull();
    expect(taskDomain({ domain: 123 })).toBeNull();
    expect(taskDomain({ spec_json: JSON.stringify({ id: 'M1-T1', domain: 'mobile' }) })).toBeNull();
    expect(taskDomain({ spec_json: JSON.stringify({ id: 'M1-T1' }) })).toBeNull();
    expect(taskDomain({ spec_json: '{not-valid-json' })).toBeNull();
  });
});
