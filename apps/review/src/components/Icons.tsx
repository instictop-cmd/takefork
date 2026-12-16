export type IconName =
  | 'play'
  | 'pause'
  | 'upload'
  | 'folder'
  | 'shield'
  | 'download'
  | 'close'
  | 'arrow-left'
  | 'arrow-right'
  | 'chevron-down'
  | 'key'
  | 'scissors'
  | 'merge'
  | 'pin'
  | 'flag'
  | 'undo'
  | 'film'
  | 'alert'
  | 'check'
  | 'external'
  | 'swap'
  | 'skip'
  | 'eye'
  | 'keyboard'
  | 'trash'
  | 'plus'
  | 'minus'
  | 'target'
  | 'refresh'
  | 'info'
  | 'lock'
  | 'clock'
  | 'home'
  | 'edit'
  | 'columns'
  | 'history'
  | 'spark'
  | 'scroll';

interface IconProps {
  name: IconName;
  size?: number;
  strokeWidth?: number;
  className?: string;
}

/** Inline stroke icons; decorative (labels live on the controls). No emoji anywhere. */
export function Icon({ name, size = 20, strokeWidth = 1.7, className }: IconProps) {
  const common = {
    width: size,
    height: size,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
    'aria-hidden': true,
    focusable: false,
    className,
  };
  switch (name) {
    case 'play':
      return (
        <svg {...common}>
          <path d="M7 4.8v14.4L19.5 12 7 4.8Z" fill="currentColor" stroke="none" />
        </svg>
      );
    case 'pause':
      return (
        <svg {...common}>
          <rect x="6" y="5" width="4.2" height="14" rx="1" fill="currentColor" stroke="none" />
          <rect x="13.8" y="5" width="4.2" height="14" rx="1" fill="currentColor" stroke="none" />
        </svg>
      );
    case 'upload':
      return (
        <svg {...common}>
          <path d="M12 16V4" />
          <path d="m7 9 5-5 5 5" />
          <path d="M4 16v2.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V16" />
        </svg>
      );
    case 'folder':
      return (
        <svg {...common}>
          <path d="M3.5 7.5A1.5 1.5 0 0 1 5 6h4.2l2 2.2H19a1.5 1.5 0 0 1 1.5 1.5v8.3A1.5 1.5 0 0 1 19 19.5H5A1.5 1.5 0 0 1 3.5 18V7.5Z" />
        </svg>
      );
    case 'shield':
      return (
        <svg {...common}>
          <path d="M12 3.2 5 6v5.4c0 4.2 2.8 7.8 7 9.4 4.2-1.6 7-5.2 7-9.4V6l-7-2.8Z" />
          <path d="m9 12.2 2.1 2.1L15.2 10" />
        </svg>
      );
    case 'download':
      return (
        <svg {...common}>
          <path d="M12 4v11" />
          <path d="m7 11 5 5 5-5" />
          <path d="M4.5 19.5h15" />
        </svg>
      );
    case 'close':
      return (
        <svg {...common}>
          <path d="M6 6l12 12M18 6 6 18" />
        </svg>
      );
    case 'arrow-left':
      return (
        <svg {...common}>
          <path d="M19 12H5" />
          <path d="m11 6-6 6 6 6" />
        </svg>
      );
    case 'arrow-right':
      return (
        <svg {...common}>
          <path d="M5 12h14" />
          <path d="m13 6 6 6-6 6" />
        </svg>
      );
    case 'chevron-down':
      return (
        <svg {...common}>
          <path d="m6 9 6 6 6-6" />
        </svg>
      );
    case 'key':
      return (
        <svg {...common}>
          <circle cx="8" cy="15" r="3.6" />
          <path d="m10.6 12.4 8-8" />
          <path d="m15.6 7.4 2.4 2.4M18 5l2 2" />
        </svg>
      );
    case 'scissors':
      return (
        <svg {...common}>
          <circle cx="6.5" cy="7" r="2.6" />
          <circle cx="6.5" cy="17" r="2.6" />
          <path d="M8.8 8.5 20 17.5M8.8 15.5 20 6.5" />
        </svg>
      );
    case 'merge':
      return (
        <svg {...common}>
          <path d="M5 4v4c0 4 3 5 7 6s7 2 7 6" />
          <path d="M19 4v4c0 3-1.5 4.4-4 5.4" />
          <path d="m16 18 3 3 3-3" />
        </svg>
      );
    case 'pin':
      return (
        <svg {...common}>
          <path d="M9 3.5h6l-.7 5.2 3 2.8v1.5H6.7v-1.5l3-2.8L9 3.5Z" />
          <path d="M12 13v7.5" />
        </svg>
      );
    case 'flag':
      return (
        <svg {...common}>
          <path d="M5.5 21V4" />
          <path d="M5.5 4.5h11l-2.3 4 2.3 4h-11" />
        </svg>
      );
    case 'undo':
      return (
        <svg {...common}>
          <path d="M8.5 5 4.5 9l4 4" />
          <path d="M4.5 9h9.3a5.2 5.2 0 0 1 0 10.4H8" />
        </svg>
      );
    case 'film':
      return (
        <svg {...common}>
          <rect x="3.5" y="5" width="17" height="14" rx="1.8" />
          <path d="M7.5 5v14M16.5 5v14M3.5 9.5h4M3.5 14.5h4M16.5 9.5h4M16.5 14.5h4" />
        </svg>
      );
    case 'alert':
      return (
        <svg {...common}>
          <path d="M12 4.2 21 19.5H3L12 4.2Z" />
          <path d="M12 10v4.2" />
          <circle cx="12" cy="16.7" r="0.8" fill="currentColor" stroke="none" />
        </svg>
      );
    case 'check':
      return (
        <svg {...common}>
          <path d="m5 12.5 4.5 4.5L19 7" />
        </svg>
      );
    case 'external':
      return (
        <svg {...common}>
          <path d="M13.5 5H19v5.5" />
          <path d="M19 5 10.5 13.5" />
          <path d="M18 14.5V18a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 4 18V7a1.5 1.5 0 0 1 1.5-1.5H9" />
        </svg>
      );
    case 'swap':
      return (
        <svg {...common}>
          <path d="M4 8h14" />
          <path d="m14.5 4.5 3.5 3.5-3.5 3.5" />
          <path d="M20 16H6" />
          <path d="M9.5 12.5 6 16l3.5 3.5" />
        </svg>
      );
    case 'skip':
      return (
        <svg {...common}>
          <path d="M5 5.5 14 12l-9 6.5v-13Z" />
          <path d="M18.5 5.5v13" />
        </svg>
      );
    case 'eye':
      return (
        <svg {...common}>
          <path d="M2.8 12S6.2 5.8 12 5.8 21.2 12 21.2 12 17.8 18.2 12 18.2 2.8 12 2.8 12Z" />
          <circle cx="12" cy="12" r="3" />
        </svg>
      );
    case 'keyboard':
      return (
        <svg {...common}>
          <rect x="2.8" y="6" width="18.4" height="12" rx="2" />
          <path d="M6.5 10h.01M10 10h.01M13.5 10h.01M17 10h.01M8 14h8" />
        </svg>
      );
    case 'trash':
      return (
        <svg {...common}>
          <path d="M4.5 7h15" />
          <path d="M9 7V4.8h6V7" />
          <path d="M6.5 7l.9 12.2h9.2L17.5 7" />
          <path d="M10.2 10.8v5M13.8 10.8v5" />
        </svg>
      );
    case 'plus':
      return (
        <svg {...common}>
          <path d="M12 5v14M5 12h14" />
        </svg>
      );
    case 'minus':
      return (
        <svg {...common}>
          <path d="M5 12h14" />
        </svg>
      );
    case 'target':
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="7.5" />
          <circle cx="12" cy="12" r="2.6" />
          <path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3" />
        </svg>
      );
    case 'refresh':
      return (
        <svg {...common}>
          <path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3" />
          <path d="M19.8 4.5v4.2h-4.2" />
        </svg>
      );
    case 'info':
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="8.8" />
          <path d="M12 11v5.5" />
          <circle cx="12" cy="7.8" r="0.9" fill="currentColor" stroke="none" />
        </svg>
      );
    case 'lock':
      return (
        <svg {...common}>
          <rect x="5" y="10.5" width="14" height="9.5" rx="1.8" />
          <path d="M8 10.5V7.8a4 4 0 0 1 8 0v2.7" />
        </svg>
      );
    case 'clock':
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="8.8" />
          <path d="M12 7.5V12l3 2" />
        </svg>
      );
    case 'home':
      return (
        <svg {...common}>
          <path d="M4 11.5 12 4l8 7.5" />
          <path d="M6 10.5V20h12v-9.5" />
        </svg>
      );
    case 'edit':
      return (
        <svg {...common}>
          <path d="M4.5 19.5h4l10-10-4-4-10 10v4Z" />
          <path d="m13 7 4 4" />
        </svg>
      );
    case 'columns':
      return (
        <svg {...common}>
          <rect x="3.5" y="5" width="17" height="14" rx="1.8" />
          <path d="M12 5v14" />
        </svg>
      );
    case 'history':
      return (
        <svg {...common}>
          <path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3" />
          <path d="M4.2 4.5v4.2h4.2" />
          <path d="M12 8v4.3l2.8 1.7" />
        </svg>
      );
    case 'spark':
      return (
        <svg {...common}>
          <path d="M12 3.5 13.9 9l5.6 2-5.6 2L12 18.5 10.1 13 4.5 11l5.6-2L12 3.5Z" />
        </svg>
      );
    case 'scroll':
      return (
        <svg {...common}>
          <path d="M6.5 3.5h9L18 6v14.5H6.5v-17Z" />
          <path d="M15 3.5V6.5h3" />
          <path d="M9 10h6.5M9 13.2h6.5M9 16.4h4" />
        </svg>
      );
    default:
      return null;
  }
}
