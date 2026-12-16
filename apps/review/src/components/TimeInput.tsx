import { useEffect, useId, useRef, useState } from 'react';
import { formatClock, formatSeconds, parseTimeInput } from '../utils/time';

export interface TimeInputState {
  valid: boolean;
  raw: string;
  empty: boolean;
}

interface TimeInputProps {
  valueMs: number | null;
  onChange: (ms: number | null, state: TimeInputState) => void;
  id?: string;
  ariaLabel?: string;
  ariaDescribedBy?: string;
  minMs?: number;
  maxMs?: number;
  allowEmpty?: boolean;
  placeholder?: string;
  disabled?: boolean;
  className?: string;
  /** Show the mm:ss.s preview next to the field (default true). */
  showPreview?: boolean;
  invalid?: boolean;
}

/**
 * Text field that accepts seconds ("18.5") or clock input ("0:18.5").
 * Keeps the raw text while editing and reports parsed integer ms plus validity.
 */
export function TimeInput({
  valueMs,
  onChange,
  id,
  ariaLabel,
  ariaDescribedBy,
  minMs = 0,
  maxMs,
  allowEmpty = false,
  placeholder = 'e.g. 18.5 or 0:18.5',
  disabled,
  className,
  showPreview = true,
  invalid,
}: TimeInputProps) {
  const autoId = useId();
  const inputId = id ?? `time-${autoId}`;
  const inputRef = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(valueMs !== null ? formatSeconds(valueMs) : '');
  const lastEmittedRef = useRef<number | null>(valueMs);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  // Sync from the parent when the value changes externally (not while the user types).
  useEffect(() => {
    if (document.activeElement === inputRef.current) {
      lastEmittedRef.current = valueMs;
      return;
    }
    const parsed = parseTimeInput(text);
    if (parsed !== valueMs) {
      setText(valueMs !== null && Number.isFinite(valueMs) ? formatSeconds(valueMs) : '');
      lastEmittedRef.current = valueMs;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [valueMs]);

  const evaluate = (raw: string): { ms: number | null; state: TimeInputState } => {
    const trimmed = raw.trim();
    if (trimmed === '') {
      return { ms: null, state: { valid: allowEmpty, raw, empty: true } };
    }
    const ms = parseTimeInput(trimmed);
    if (ms === null) return { ms: null, state: { valid: false, raw, empty: false } };
    if (minMs !== undefined && ms < minMs) return { ms, state: { valid: false, raw, empty: false } };
    if (maxMs !== undefined && ms > maxMs) return { ms, state: { valid: false, raw, empty: false } };
    return { ms, state: { valid: true, raw, empty: false } };
  };

  const parsed = evaluate(text);
  const previewMs = parsed.state.valid ? parsed.ms : null;
  const validity = parsed.state.valid;

  return (
    <span className={`time-field${className ? ` ${className}` : ''}`}>
      <input
        ref={inputRef}
        id={inputId}
        type="text"
        className={`input time-input mono${invalid || (text.trim() !== '' && !validity) ? ' input-invalid' : ''}`}
        inputMode="decimal"
        autoComplete="off"
        spellCheck={false}
        value={text}
        placeholder={placeholder}
        disabled={disabled}
        aria-label={ariaLabel}
        aria-describedby={ariaDescribedBy}
        aria-invalid={invalid || (text.trim() !== '' && !validity) ? true : undefined}
        onChange={(event) => {
          const raw = event.target.value;
          setText(raw);
          const result = evaluate(raw);
          lastEmittedRef.current = result.ms;
          onChangeRef.current(result.ms, result.state);
        }}
        onBlur={() => {
          if (parsed.state.valid && parsed.ms !== null) {
            setText(formatSeconds(parsed.ms));
          }
        }}
      />
      {showPreview ? (
        <span className="time-preview mono" aria-hidden="true">
          {previewMs !== null ? formatClock(previewMs) : text.trim() === '' ? '—' : 'invalid'}
        </span>
      ) : null}
    </span>
  );
}
