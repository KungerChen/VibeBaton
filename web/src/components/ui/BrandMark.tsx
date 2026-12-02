export interface BrandMarkProps {
  size?: number;
  className?: string;
}

/** Flat relay-baton brand mark matching the VibeBaton browser favicon. */
export function BrandMark({ size = 18, className }: BrandMarkProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 32 32"
      width={size}
      height={size}
      aria-hidden="true"
      className={className}
    >
      <rect width="32" height="32" rx="7" fill="#1c1c1a" />
      <rect x=".5" y=".5" width="31" height="31" rx="6.5" fill="none" stroke="#ffffff" strokeOpacity=".12" />
      <g transform="rotate(-32 16 16)">
        <rect x="5" y="13" width="22" height="6" rx="3" fill="#cf8a50" />
        <rect x="5" y="13" width="9" height="6" rx="3" fill="#f1f0eb" />
      </g>
    </svg>
  );
}
