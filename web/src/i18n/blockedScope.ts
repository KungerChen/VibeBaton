import type { BlockedScope } from '../api/client';
import { MESSAGES, type Locale } from './messages';

function count(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

/** One sentence on how much work a decision holds up; empty when it holds up nothing or no count came. */
export function formatBlockedScope(blocked: BlockedScope | null | undefined, locale: Locale): string {
  const inMilestone = count(blocked?.in_milestone);
  const laterMilestones = count(blocked?.later_milestones);
  const laterTasks = count(blocked?.later_tasks);
  if (inMilestone + laterMilestones + laterTasks === 0) return '';
  return MESSAGES[locale].guided.blockedScope(inMilestone, laterMilestones, laterTasks);
}
