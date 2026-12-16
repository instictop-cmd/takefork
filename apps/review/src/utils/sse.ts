export interface SseMessage {
  event: string;
  id: string | null;
  data: string;
}

/**
 * Incremental Server-Sent Events parser (WHATWG event-stream rules):
 * `event:`, `id:`, multi-line `data:` joined with "\n", comments starting with
 * ":" ignored, blank line dispatches. Handles CRLF, LF and CR boundaries,
 * including boundaries split across network chunks.
 */
export function createSseParser(onMessage: (message: SseMessage) => void) {
  let buffer = '';

  function nextBoundary(buf: string): { index: number; length: number } | null {
    let best: { index: number; length: number } | null = null;
    const candidates: Array<[string, number]> = [
      ['\r\n\r\n', 4],
      ['\n\n', 2],
      ['\r\r', 2],
    ];
    for (const [token, length] of candidates) {
      const idx = buf.indexOf(token);
      if (idx !== -1 && (best === null || idx < best.index)) {
        best = { index: idx, length };
      }
    }
    return best;
  }

  function dispatch(block: string) {
    if (!block) return;
    let event = 'message';
    let id: string | null = null;
    let hasId = false;
    const dataLines: string[] = [];
    const lines = block.split(/\r\n|\n|\r/);
    for (const line of lines) {
      if (line === '') continue;
      if (line.startsWith(':')) continue;
      const colon = line.indexOf(':');
      const field = colon === -1 ? line : line.slice(0, colon);
      let value = colon === -1 ? '' : line.slice(colon + 1);
      if (value.startsWith(' ')) value = value.slice(1);
      if (field === 'event') {
        event = value || 'message';
      } else if (field === 'data') {
        dataLines.push(value);
      } else if (field === 'id') {
        if (!value.includes('\0')) {
          id = value;
          hasId = true;
        }
      }
      // `retry` and unknown fields are ignored.
    }
    if (dataLines.length === 0 && !hasId && event === 'message') return;
    onMessage({ event, id: hasId ? id : null, data: dataLines.join('\n') });
  }

  return {
    push(chunk: string) {
      buffer += chunk;
      for (;;) {
        const boundary = nextBoundary(buffer);
        if (!boundary) break;
        const block = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary.length);
        dispatch(block);
      }
    },
    /** Flush a trailing event that was not terminated by a blank line. */
    flush() {
      if (buffer.trim().length > 0) {
        dispatch(buffer);
      }
      buffer = '';
    },
    reset() {
      buffer = '';
    },
  };
}

/** Parse a single SSE text payload (used by tests). */
export function parseSseText(text: string): SseMessage[] {
  const messages: SseMessage[] = [];
  const parser = createSseParser((m) => messages.push(m));
  parser.push(text);
  parser.flush();
  return messages;
}
