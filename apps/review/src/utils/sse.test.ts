import { describe, expect, it } from 'vitest';
import { createSseParser, parseSseText } from './sse';

describe('SSE parser', () => {
  it('parses event, id and multi-line data', () => {
    const messages = parseSseText(
      'event: job\nid: 7\ndata: {"seq":7,\ndata: "stage":"scoring"}\n\n',
    );
    expect(messages).toEqual([{ event: 'job', id: '7', data: '{"seq":7,\n"stage":"scoring"}' }]);
  });

  it('ignores comments and handles CRLF + CR boundaries', () => {
    const messages = parseSseText(': keep-alive\r\n\r\nevent: job\r\nid: 1\r\ndata: {"seq":1}\r\n\r\n');
    expect(messages).toEqual([{ event: 'job', id: '1', data: '{"seq":1}' }]);
  });

  it('handles delimiters split across network chunks', () => {
    const got: unknown[] = [];
    const parser = createSseParser((m) => got.push(m));
    parser.push('event: job\r\ndata: {"seq":1}\r');
    parser.push('\n\r');
    parser.push('\nid: 2\ndata: {"seq":2}\n');
    parser.push('\n');
    expect(got).toEqual([
      { event: 'job', id: null, data: '{"seq":1}' },
      { event: 'message', id: '2', data: '{"seq":2}' },
    ]);
  });

  it('strips at most one leading space from field values', () => {
    const messages = parseSseText('data:  two spaces\ndata:one\n\n');
    expect(messages[0].data).toBe(' two spaces\none');
  });

  it('flushes a trailing event without a final blank line', () => {
    const messages = parseSseText('event: job\ndata: {"seq":3}');
    expect(messages).toEqual([{ event: 'job', id: null, data: '{"seq":3}' }]);
  });
});
