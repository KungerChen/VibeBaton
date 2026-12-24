import { expect, test } from 'vitest';
import { MESSAGES } from '../../i18n/messages';
import { localizeGuidedError } from './guidedErrors';

test('a request that got no answer in time is described in the reader language', () => {
  const timeout = new Error('Request timed out');
  expect(localizeGuidedError(timeout, 'en')).toBe(MESSAGES.en.guided.errors.requestTimedOut);
  expect(localizeGuidedError(timeout, 'zh')).toBe('请求超时，未收到响应。');
  // Unfamiliar technical messages stay as they are for diagnosis.
  expect(localizeGuidedError(new Error('Request timed out while reading the body'), 'zh'))
    .toBe('Request timed out while reading the body');
});

test('says in both languages why a pay-as-you-go model cannot take over a review', () => {
  const refusal = new Error('custom_http:model-x@high is billed by use, and this run only uses confirmed subscriptions.');
  expect(localizeGuidedError(refusal, 'zh')).toBe('该模型按量计费，本次运行只使用已确认的套餐，请换一个。');
  expect(localizeGuidedError(refusal, 'en')).toBe(MESSAGES.en.guided.errors.subscriptionOnly);
});

test('tells a paired device where starting runs is turned on', () => {
  const refusal = new Error('Starting runs from a paired device is disabled in Desktop Settings.');
  expect(localizeGuidedError(refusal, 'zh')).toContain(MESSAGES.zh.guided.remoteAccess.remoteLaunchLabel);
  expect(localizeGuidedError(refusal, 'en')).toContain(MESSAGES.en.guided.remoteAccess.remoteLaunchLabel);
});
