import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import type { TimeRange } from '../api/types';
import { clamp } from '../utils/time';

interface UseSourcePlayerOptions {
  sourceUrl: string;
  durationMs: number;
  clip: TimeRange | null;
}

export interface SourcePlayerApi {
  videoRef: RefObject<HTMLVideoElement | null>;
  playheadMs: number;
  playing: boolean;
  ready: boolean;
  error: boolean;
  blocked: boolean;
  retry: () => void;
  play: () => void;
  pause: () => void;
  toggle: () => void;
  seek: (ms: number, opts?: { pause?: boolean }) => void;
  clearBlocked: () => void;
  handlers: {
    onLoadedMetadata: () => void;
    onPlay: () => void;
    onPause: () => void;
    onEnded: () => void;
    onError: () => void;
    onSeeked: () => void;
    onTimeUpdate: () => void;
  };
}

/**
 * Drives a single muted source <video> element clamped to an optional clip range.
 * Seeking before metadata arrives is queued and applied on loadedmetadata.
 * Clip playback starts at the range start and stops (does not loop) at the end.
 */
export function useSourcePlayer({ sourceUrl, durationMs, clip }: UseSourcePlayerOptions): SourcePlayerApi {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [playheadMs, setPlayheadMsState] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState(false);
  const [blocked, setBlocked] = useState(false);

  const playheadRef = useRef(0);
  const playingRef = useRef(false);
  const clipRef = useRef<TimeRange | null>(clip);
  const durationRef = useRef(durationMs);
  const pendingSeekRef = useRef<number | null>(null);
  const rafRef = useRef<number | null>(null);
  const lastUiRef = useRef(0);

  clipRef.current = clip;
  durationRef.current = durationMs;

  useEffect(() => {
    setError(false);
    setReady(false);
    setBlocked(false);
    setPlaying(false);
    playingRef.current = false;
    playheadRef.current = 0;
    setPlayheadMsState(0);
    pendingSeekRef.current = null;
    if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    rafRef.current = null;
  }, [sourceUrl]);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    };
  }, []);

  const stopLoop = useCallback(() => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  const commitPlayhead = useCallback((ms: number, force = false) => {
    playheadRef.current = ms;
    const now = performance.now();
    if (force || now - lastUiRef.current > 30) {
      lastUiRef.current = now;
      setPlayheadMsState(ms);
    }
  }, []);

  const startLoop = useCallback(() => {
    stopLoop();
    const tick = () => {
      if (!playingRef.current) return;
      const video = videoRef.current;
      if (!video) return;
      const t = Math.max(0, Math.round(video.currentTime * 1000));
      const activeClip = clipRef.current;
      if (activeClip && t >= activeClip.end_ms - 6) {
        const endT = Math.min(activeClip.end_ms, durationRef.current);
        try {
          video.pause();
        } catch {
          // ignore
        }
        try {
          video.currentTime = Math.min(video.duration && Number.isFinite(video.duration) ? video.duration : endT / 1000, endT / 1000);
        } catch {
          // ignore
        }
        playingRef.current = false;
        setPlaying(false);
        commitPlayhead(endT, true);
        return;
      }
      commitPlayhead(t);
      rafRef.current = requestAnimationFrame(tick);
    };
    rafRef.current = requestAnimationFrame(tick);
  }, [commitPlayhead, stopLoop]);

  const pause = useCallback(() => {
    const video = videoRef.current;
    playingRef.current = false;
    if (video && !video.paused) {
      try {
        video.pause();
      } catch {
        // ignore
      }
    }
    setPlaying(false);
    stopLoop();
  }, [stopLoop]);

  const seek = useCallback(
    (ms: number, opts?: { pause?: boolean }) => {
      const target = Math.round(clamp(ms, 0, durationRef.current));
      if (opts?.pause) pause();
      commitPlayhead(target, true);
      const video = videoRef.current;
      if (!video || video.readyState < 1) {
        pendingSeekRef.current = target;
        return;
      }
      pendingSeekRef.current = null;
      try {
        const maxSec = durationRef.current / 1000;
        const t = clamp(target / 1000, 0, Math.max(0, maxSec));
        if (Math.abs(video.currentTime - t) > 0.005) {
          video.currentTime = t;
        }
      } catch {
        pendingSeekRef.current = target;
      }
    },
    [commitPlayhead, pause],
  );

  const play = useCallback(() => {
    const video = videoRef.current;
    if (!video || error) return;
    setBlocked(false);
    const activeClip = clipRef.current;
    if (activeClip) {
      const cur = playheadRef.current;
      if (cur < activeClip.start_ms || cur >= activeClip.end_ms - 15) {
        seek(activeClip.start_ms);
      }
    } else if (durationRef.current > 0 && playheadRef.current >= durationRef.current - 15) {
      seek(0);
    }
    try {
      const result = video.play();
      if (result && typeof result.catch === 'function') {
        result
          .then(() => {
            playingRef.current = true;
            setPlaying(true);
          })
          .catch(() => {
            playingRef.current = false;
            setPlaying(false);
            setBlocked(true);
          });
      }
    } catch {
      setBlocked(true);
    }
  }, [error, seek]);

  const toggle = useCallback(() => {
    if (playingRef.current) pause();
    else play();
  }, [pause, play]);

  const retry = useCallback(() => {
    const video = videoRef.current;
    setError(false);
    setReady(false);
    pendingSeekRef.current = playheadRef.current;
    if (video) {
      try {
        video.load();
      } catch {
        // ignore
      }
    }
  }, []);

  const clearBlocked = useCallback(() => setBlocked(false), []);

  const handlers = {
    onLoadedMetadata: () => {
      setReady(true);
      const video = videoRef.current;
      if (!video) return;
      if (pendingSeekRef.current !== null) {
        const target = pendingSeekRef.current;
        pendingSeekRef.current = null;
        try {
          video.currentTime = Math.min(target / 1000, Number.isFinite(video.duration) ? video.duration : target / 1000);
        } catch {
          // ignore
        }
        commitPlayhead(target, true);
      }
    },
    onPlay: () => {
      playingRef.current = true;
      setPlaying(true);
      setBlocked(false);
      startLoop();
    },
    onPause: () => {
      playingRef.current = false;
      setPlaying(false);
      stopLoop();
    },
    onEnded: () => {
      playingRef.current = false;
      setPlaying(false);
      stopLoop();
      const video = videoRef.current;
      if (video) commitPlayhead(Math.min(durationRef.current, Math.round(video.currentTime * 1000)), true);
    },
    onError: () => {
      playingRef.current = false;
      setPlaying(false);
      stopLoop();
      setError(true);
    },
    onSeeked: () => {
      const video = videoRef.current;
      if (!video || playingRef.current) return;
      const t = Math.max(0, Math.round(video.currentTime * 1000));
      if (Math.abs(t - playheadRef.current) > 40) commitPlayhead(t, true);
    },
    onTimeUpdate: () => {
      const video = videoRef.current;
      if (!video || playingRef.current) return;
      const t = Math.max(0, Math.round(video.currentTime * 1000));
      if (Math.abs(t - playheadRef.current) > 40) commitPlayhead(t, true);
    },
  };

  return {
    videoRef,
    playheadMs,
    playing,
    ready,
    error,
    blocked,
    retry,
    play,
    pause,
    toggle,
    seek,
    clearBlocked,
    handlers,
  };
}
