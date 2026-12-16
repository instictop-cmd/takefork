import type { ReactNode } from 'react';
import { Icon, type IconName } from './Icons';

export type NoticeTone = 'info' | 'warning' | 'error' | 'success';

interface NoticeProps {
  tone?: NoticeTone;
  title?: string;
  children?: ReactNode;
  action?: ReactNode;
  onDismiss?: () => void;
  icon?: IconName;
  className?: string;
  /** Use role="alert" for errors that appear after an action. */
  assertive?: boolean;
}

export function Notice({ tone = 'info', title, children, action, onDismiss, icon, className, assertive }: NoticeProps) {
  const defaultIcon: IconName = tone === 'error' || tone === 'warning' ? 'alert' : tone === 'success' ? 'check' : 'info';
  return (
    <div
      className={`notice notice-${tone}${className ? ` ${className}` : ''}`}
      role={assertive || tone === 'error' ? 'alert' : 'status'}
    >
      <span className="notice-icon" aria-hidden="true">
        <Icon name={icon ?? defaultIcon} size={18} />
      </span>
      <div className="notice-content">
        {title ? <p className="notice-title">{title}</p> : null}
        {children ? <div className="notice-body">{children}</div> : null}
        {action ? <div className="notice-action">{action}</div> : null}
      </div>
      {onDismiss ? (
        <button type="button" className="icon-btn notice-dismiss" onClick={onDismiss} aria-label="Dismiss message">
          <Icon name="close" size={16} />
        </button>
      ) : null}
    </div>
  );
}
