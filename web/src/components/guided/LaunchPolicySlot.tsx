import { lazy, Suspense, useId, useState, type ComponentType } from 'react';
import type { ReviewSeparationPolicy, ReviewSeparationPreview } from '../../api/client';
import { type Locale, MESSAGES } from '../../i18n/messages';
import { translateRole } from '../../i18n/presets';
import type { LaunchPolicySummary } from '../../lib/launchPolicy';
import type { OrderListProps } from '../ui/OrderList';
import { Segmented } from '../ui/Segmented';
import { Switch } from '../ui/switch';
import {
  policyLabel,
  REVIEW_SEPARATION_DISMISSED_KEY,
  shouldOfferDefaultUpgrade,
} from './reviewSeparation';
import './LaunchPolicySlot.css';

const REVIEW_SEPARATION_LOCATION = 'blueprint.launch-confirm.review-separation';
const REVIEW_SEPARATION_POLICIES: readonly ReviewSeparationPolicy[] = ['relaxed', 'default', 'strict'];

export interface LaunchPolicySlotProps {
  locale: Locale;
  summary: LaunchPolicySummary;
  subscriptionOnly: boolean;
  onToggle(checked: boolean): void;
  disabled?: boolean;
  reviewSeparation?: ReviewSeparationPolicy;
  onReviewSeparationChange?: (policy: ReviewSeparationPolicy) => void;
  legacyProject?: boolean;
  onConverge?: () => void;
  convergeDisabledReason?: string | null;
  preview?: ReviewSeparationPreview | null;
  /** 该角色的备用顺序怎么保存，不能调整时返回 false。 */
  reorder?: (role: string) => Pick<OrderListProps, 'onChange' | 'onToast' | 'onStale'> | false;
}

const OrderList = lazy<ComponentType<OrderListProps>>(() => import('../ui/OrderList')
  .catch(() => ({ default: ({ children }) => children })));

function readDismissedKey(): string | null {
  try {
    return typeof window === 'undefined'
      ? null
      : window.localStorage?.getItem(REVIEW_SEPARATION_DISMISSED_KEY) ?? null;
  } catch {
    return null;
  }
}

function persistDismissal(): void {
  try {
    if (typeof window !== 'undefined') window.localStorage?.setItem(REVIEW_SEPARATION_DISMISSED_KEY, '1');
  } catch {
    // Storage may be unavailable.
  }
}

/** 受控的渠道费用锁与审核分离策略控件，状态由父级持有。 */
export function LaunchPolicySlot({
  locale,
  summary,
  subscriptionOnly,
  onToggle,
  disabled = false,
  reviewSeparation,
  onReviewSeparationChange,
  legacyProject = false,
  onConverge,
  convergeDisabledReason,
  preview,
  reorder,
}: LaunchPolicySlotProps) {
  const copy = MESSAGES[locale].guided.m3.launchPolicy;
  const reviewCopy = MESSAGES[locale].launch.reviewSeparation;
  const [dismissedKey, setDismissedKey] = useState<string | null>(readDismissedKey);
  const titleId = useId();
  const descriptionId = useId();
  const reviewTitleId = useId();
  const showUpgradeNotice = reviewSeparation === 'relaxed'
    && shouldOfferDefaultUpgrade(legacyProject, dismissedKey);
  const hasConflicts = (preview?.conflicts.length ?? 0) > 0;
  const dismissUpgrade = () => {
    persistDismissal();
    setDismissedKey('1');
  };

  return (
    <section
      className="launch-policy"
      data-launch-policy="subscription-only"
      data-blocked={summary.blocked ? 'true' : undefined}
      aria-labelledby={titleId}
    >
      <div className="launch-policy__control">
        <div className="launch-policy__heading">
          <h3 className="launch-policy__title" id={titleId}>{copy.title}</h3>
          <p className="launch-policy__description" id={descriptionId}>{copy.description}</p>
        </div>
        <Switch
          checked={subscriptionOnly}
          disabled={disabled}
          onCheckedChange={onToggle}
          aria-labelledby={titleId}
          aria-describedby={descriptionId}
        />
      </div>

      {summary.blocked ? (
        <div className="launch-policy__blocked" role="alert">
          <p className="launch-policy__blocked-title">{copy.blockedTitle}</p>
          <p className="launch-policy__blocked-body">{copy.blockedBody}</p>
          {summary.meteredProviders.length > 0 ? (
            <ul className="launch-policy__blocked-list" role="list">
              {summary.meteredProviders.map((provider) => (
                <li key={provider}><code>{provider}</code></li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {reviewSeparation || hasConflicts ? (
        <section
          className="launch-policy__review-separation"
          data-location-id={REVIEW_SEPARATION_LOCATION}
          data-review-separation={REVIEW_SEPARATION_LOCATION}
          aria-labelledby={reviewSeparation ? reviewTitleId : undefined}
        >
          {reviewSeparation ? (
            <>
              <div className="launch-policy__heading">
                <h4 className="launch-policy__subheading" id={reviewTitleId}>{reviewCopy.title}</h4>
                <p className="launch-policy__description">
                  {{
                    relaxed: reviewCopy.relaxedHint,
                    default: reviewCopy.defaultHint,
                    strict: reviewCopy.strictHint,
                  }[reviewSeparation]}
                </p>
              </div>
              <Segmented
                aria-label={reviewCopy.title}
                className="launch-policy__segmented"
                options={REVIEW_SEPARATION_POLICIES.map((policy) => ({
                  value: policy,
                  label: policyLabel(locale, policy),
                  disabled,
                }))}
                value={reviewSeparation}
                onChange={(policy) => onReviewSeparationChange?.(policy)}
              />
              {preview && !preview.active ? (
                <p className="launch-policy__inactive">{reviewCopy.inactive}</p>
              ) : null}

              {showUpgradeNotice ? (
                <div className="launch-policy__upgrade">
                  <p className="launch-policy__upgrade-text">{reviewCopy.upgrade}</p>
                  <div className="launch-policy__actions">
                    <button
                      type="button"
                      className="launch-policy__action"
                      disabled={disabled}
                      onClick={() => {
                        dismissUpgrade();
                        onReviewSeparationChange?.('default');
                      }}
                    >
                      {reviewCopy.useDefault}
                    </button>
                    <button
                      type="button"
                      className="launch-policy__link"
                      disabled={disabled}
                      onClick={dismissUpgrade}
                    >
                      {reviewCopy.dismiss}
                    </button>
                  </div>
                </div>
              ) : null}
            </>
          ) : null}

          {hasConflicts ? (
            <div className="launch-policy__conflicts">
              <p className="launch-policy__conflicts-text">{reviewCopy.unresolved}</p>
              <div className="launch-policy__actions">
                <button
                  type="button"
                  className="launch-policy__action"
                  disabled={Boolean(convergeDisabledReason)}
                  title={convergeDisabledReason ?? undefined}
                  onClick={() => onConverge?.()}
                >
                  {reviewCopy.converge}
                </button>
                {convergeDisabledReason ? (
                  <p className="launch-policy__reason">{convergeDisabledReason}</p>
                ) : null}
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      <section className="launch-policy__fallbacks" aria-label={copy.fallbackAria}>
        <h4 className="launch-policy__subheading">{copy.fallbackTitle}</h4>
        {summary.roles.length > 0 ? (
          <ul className="launch-policy__role-list" role="list">
            {summary.roles.map((entry) => {
              const fallback = entry.fallback.map((target, index) => (
                <span className="launch-policy__fallback" key={`${target}-${index}`}>
                  <span className="launch-policy__arrow" aria-hidden="true"> → </span>
                  {target}
                </span>
              ));
              const order = fallback.length > 1 && typeof PointerEvent !== 'undefined' && reorder?.(entry.role);
              return (
                <li className="launch-policy__role" key={entry.role} data-launch-policy-role={entry.role}>
                  <span className="launch-policy__role-name">{translateRole(entry.role, locale)}</span>
                  <div className="launch-policy__chain">
                    {entry.primary ? <span className="launch-policy__primary">{entry.primary}</span> : null}
                    {order ? (
                      <Suspense fallback={fallback}>
                        <OrderList {...order} label={`${translateRole(entry.role, locale)} ${copy.fallbackTitle}`}
                          items={entry.fallback}>{fallback}</OrderList>
                      </Suspense>
                    ) : fallback}
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="launch-policy__empty">{copy.empty}</p>
        )}
      </section>
    </section>
  );
}
