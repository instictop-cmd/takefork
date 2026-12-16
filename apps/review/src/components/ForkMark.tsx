interface ForkMarkProps {
  size?: number;
  /** brand: graphite stem + vermilion right branch; mono: currentColor; inverse: bone stem + light vermilion. */
  tone?: 'brand' | 'mono' | 'inverse';
  title?: string;
  className?: string;
}

/**
 * The recurring TakeFork mark: one stroke splitting into two.
 * Decorative by default; pass `title` when it is the only label.
 */
export function ForkMark({ size = 32, tone = 'brand', title, className }: ForkMarkProps) {
  const stem = tone === 'inverse' ? '#F7F5EF' : tone === 'mono' ? 'currentColor' : '#191A18';
  const right = tone === 'inverse' ? '#F08A7A' : tone === 'mono' ? 'currentColor' : '#BD3626';
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      role={title ? 'img' : undefined}
      aria-label={title}
      aria-hidden={title ? undefined : true}
      focusable="false"
    >
      <path d="M16 29V17.5" stroke={stem} strokeWidth="3.2" strokeLinecap="round" />
      <path d="M16 17.5C16 11.5 9.5 11 7 5" stroke={stem} strokeWidth="3.2" strokeLinecap="round" />
      <path d="M16 17.5C16 11.5 22.5 11 25 5" stroke={right} strokeWidth="3.2" strokeLinecap="round" />
      <circle cx="7" cy="5" r="2.5" fill={stem} />
      <circle cx="25" cy="5" r="2.5" fill={right} />
    </svg>
  );
}

/** Large editorial split-stroke illustration used on the start screen. */
export function ForkDiagram({ className }: { className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 360 260"
      fill="none"
      role="img"
      aria-label="One source recording splitting into a clean demo, a bug clip, and a report with manifest."
    >
      <line x1="28" y1="130" x2="150" y2="130" stroke="#191A18" strokeWidth="2.5" strokeLinecap="round" />
      <circle cx="28" cy="130" r="7" fill="#191A18" />
      <path d="M150 130C178 130 178 56 214 56" stroke="#176247" strokeWidth="2.5" strokeLinecap="round" />
      <path d="M150 130C178 130 178 204 214 204" stroke="#BD3626" strokeWidth="2.5" strokeLinecap="round" />
      <circle cx="214" cy="56" r="7" fill="#176247" />
      <circle cx="214" cy="204" r="7" fill="#BD3626" />
      <line x1="222" y1="56" x2="344" y2="56" stroke="#176247" strokeWidth="1.5" strokeDasharray="2 6" />
      <line x1="222" y1="204" x2="344" y2="204" stroke="#BD3626" strokeWidth="1.5" strokeDasharray="2 6" />
      <line x1="152" y1="130" x2="344" y2="130" stroke="#191A18" strokeWidth="1" strokeDasharray="2 6" opacity="0.55" />
      <circle cx="152" cy="130" r="3.5" fill="#191A18" />
    </svg>
  );
}
