import type { WorkspaceIdentity } from '../../lib/workspaceEvents';
import type { ReviewSeparationConflict, ReviewSeparationPolicy, ReviewSeparationPreview } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import type { ModelPickerOption } from '../ui/ModelPicker';

export interface ReviewSettings {
  policy: ReviewSeparationPolicy;
  workspace: WorkspaceIdentity;
  legacyProject: boolean;
  roles: string[];
  saving?: boolean;
}

export const REVIEW_SEPARATION_DISMISSED_KEY = 'vibebaton.reviewSeparation.defaultUpgrade.dismissed';

export function policyLabel(locale: Locale, policy: ReviewSeparationPolicy): string {
  return MESSAGES[locale].launch.reviewSeparation[policy];
}

export function describeConflict(locale: Locale, conflict: ReviewSeparationConflict): string {
  return `${conflict.node_id}: ${MESSAGES[locale].nodeModel.reviewSeparation[conflict.kind]}`;
}

/** 仅禁用服务端明确标记的同节点选项，跨节点对调仍可分步完成。 */
export function disabledReasonFor(
  preview: ReviewSeparationPreview | null | undefined, nodeId: string,
  modelKey: (option: ModelPickerOption) => string = option => option.id,
): (option: ModelPickerOption) => string | null {
  const reasons = preview?.active ? preview.disabled_reasons[nodeId] : undefined;
  return option => {
    const key = modelKey(option);
    return reasons && Object.hasOwn(reasons, key) ? reasons[key] : null;
  };
}

/** 由调用方读取当前项目的 localStorage 值。 */
export function shouldOfferDefaultUpgrade(projectIsLegacy: boolean, dismissedKey: string | null): boolean {
  return projectIsLegacy && dismissedKey === null;
}

/** 阵容按审核节点 ID 映射到模型键。没有可用替代时保留原值，供下一次预检提示。 */
export function converge(
  lineup: Readonly<Record<string, string>>, preview: ReviewSeparationPreview,
): Record<string, string> {
  const result = { ...lineup };
  if (preview.active) {
    for (const { node_id: id } of preview.conflicts) {
      if (!Object.hasOwn(lineup, id)) continue;
      const replacement = preview.alternatives[id]?.find(key =>
        key && key !== lineup[id] && !preview.disabled_reasons[id]?.[key]);
      if (replacement) result[id] = replacement;
    }
  }
  return result;
}
