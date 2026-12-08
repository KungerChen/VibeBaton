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
  // The VibeBaton relay baton, drawn like the brand mark: grip end filled, two speed lines behind it.
  baton: <g transform="rotate(-32 12.5 12)">
    <rect x="5" y="9" width="17" height="6" rx="3" />
    <path d="M11.6 9H8a3 3 0 0 0 0 6h3.6Z" fill="var(--selected-fg)" />
    <path d="M.8 9.2h2.4M.2 14.8h2.8" />
  </g>,
  // Vivi, an original anime-style character: ahoge, parted bangs, a baton hair clip.
  vivi: <>
    <path d="M12 4.3c-.5-1.3.2-2.6 1.7-2.8" />
    <path d="M5.2 15.6C4.4 8.6 7.6 4.3 12 4.3s7.6 4.3 6.8 11.3" />
    <path d="M5.2 15.6c.2 1.8.9 3.2 1.9 4.1M18.8 15.6c-.2 1.8-.9 3.2-1.9 4.1" />
    <path d="M7.3 12.4c0 4.1 2.1 7.1 4.7 7.1s4.7-3 4.7-7.1" />
    <path d="M7.3 12.4c2.3-.4 4-2 4.7-4.4.7 2.4 2.4 4 4.7 4.4" />
    <rect x="14.4" y="5.9" width="4" height="1.7" rx=".85" transform="rotate(-32 16.4 6.75)" fill="var(--selected-fg)" stroke="none" />
    <ellipse cx="9.9" cy="14.2" rx="1.05" ry="1.45" fill="var(--selected-fg)" stroke="none" />
    <ellipse cx="14.1" cy="14.2" rx="1.05" ry="1.45" fill="var(--selected-fg)" stroke="none" />
    <circle cx="10.25" cy="13.7" r=".4" fill="var(--selected-bg)" stroke="none" />
    <circle cx="14.45" cy="13.7" r=".4" fill="var(--selected-bg)" stroke="none" />
    <ellipse cx="8.5" cy="16.4" rx=".85" ry=".45" fill="var(--selected-fg)" stroke="none" opacity=".35" />
    <ellipse cx="15.5" cy="16.4" rx=".85" ry=".45" fill="var(--selected-fg)" stroke="none" opacity=".35" />
    <path d="M11.1 17.3c.5.45 1.3.45 1.8 0" strokeWidth="1.1" />
  </>,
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
