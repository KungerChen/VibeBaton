import type { ReactNode } from 'react';
import type { AssistantProfile, BuiltinAvatarId } from './types';

const ART = {
  default: <>
    <path d="M20 11.5a7.5 7.5 0 0 1-7.5 7.5H5l1.7-3.1A7.5 7.5 0 1 1 20 11.5Z" />
    <path d="M9 12.5a3.5 3.5 0 0 0 6 0" />
  </>,
  robot: <>
    <rect x="5" y="8" width="14" height="11" rx="3" />
    <path d="M12 8V4m-2 0h4M2.5 12v3m19-3v3M9 12.5h.01m6 0h.01M10 16h4" />
  </>,
  spark: <>
    <path d="M11 3c.8 4.8 2.2 6.2 7 7-4.8.8-6.2 2.2-7 7-.8-4.8-2.2-6.2-7-7 4.8-.8 6.2-2.2 7-7Z" />
    <path d="M18 15v6m-3-3h6" />
  </>,
  compass: <>
    <circle cx="12" cy="12" r="8.5" />
    <path d="m15.8 8.2-2.1 5.5-5.5 2.1 2.1-5.5 5.5-2.1Z" />
  </>,
  book: <path d="M12 19V7m0 12a9 9 0 0 0-8.5-1.5V5.7A9 9 0 0 1 12 7a9 9 0 0 1 8.5-1.3v11.8A9 9 0 0 0 12 19Z" />,
} satisfies Record<BuiltinAvatarId, ReactNode>;

export interface PersonaAvatarProps extends Pick<AssistantProfile, 'avatar' | 'name'> {
  size?: number;
}

/** The shared avatar for the panel title and settings preview. Size is in CSS pixels. */
export function PersonaAvatar({ avatar, name, size = 28 }: PersonaAvatarProps) {
  return (
    <span
      role="img"
      aria-label={name}
      className="inline-flex shrink-0 items-center justify-center rounded-full bg-[var(--selected-bg)] text-sm font-semibold leading-none text-[color:var(--selected-fg)]"
      style={{ width: size, height: size }}
    >
      {typeof avatar === 'string' ? (
        <svg
          aria-hidden="true"
          focusable="false"
          width="72%"
          height="72%"
          viewBox="0 0 24 24"
          fill="none"
          stroke="var(--selected-fg)"
          strokeWidth="1.6"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          {ART[avatar]}
        </svg>
      ) : (
        <span aria-hidden="true">{avatar.value}</span>
      )}
    </span>
  );
}
