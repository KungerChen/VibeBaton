import { useId } from 'react';
import { type Locale, MESSAGES } from '../../i18n/messages';
import { translateRole } from '../../i18n/presets';
import type { LaunchPolicySummary } from '../../lib/launchPolicy';
import { Switch } from '../ui/switch';
import './LaunchPolicySlot.css';

export interface LaunchPolicySlotProps {
  locale: Locale;
  summary: LaunchPolicySummary;
  subscriptionOnly: boolean;
  onToggle(checked: boolean): void;
  disabled?: boolean;
}

/** 受控的渠道费用锁控件：只展示 summary 与订阅开关，状态由父级持有。 */
export function LaunchPolicySlot({
  locale,
  summary,
  subscriptionOnly,
  onToggle,
  disabled = false,
}: LaunchPolicySlotProps) {
  const copy = MESSAGES[locale].guided.m3.launchPolicy;
  const titleId = useId();
  const descriptionId = useId();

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

      <section className="launch-policy__fallbacks" aria-label={copy.fallbackAria}>
        <h4 className="launch-policy__subheading">{copy.fallbackTitle}</h4>
        {summary.roles.length > 0 ? (
          <ul className="launch-policy__role-list" role="list">
            {summary.roles.map((entry) => (
              <li className="launch-policy__role" key={entry.role} data-launch-policy-role={entry.role}>
                <span className="launch-policy__role-name">{translateRole(entry.role, locale)}</span>
                <span className="launch-policy__chain">
                  {entry.primary ? <span className="launch-policy__primary">{entry.primary}</span> : null}
                  {entry.fallback.map((target, index) => (
                    <span className="launch-policy__fallback" key={`${target}-${index}`}>
                      <span className="launch-policy__arrow" aria-hidden="true"> → </span>
                      {target}
                    </span>
                  ))}
                </span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="launch-policy__empty">{copy.empty}</p>
        )}
      </section>
    </section>
  );
}
