import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type RefObject,
} from 'react';
import { frameUrl } from '../api/client';
import type { Attempt, EditAction, EditActionKind, ReviewState } from '../api/types';
import { Icon } from '../components/Icons';
import { Notice } from '../components/Notice';
import type { ToastKind } from '../components/Toasts';
import { sortChronological } from '../utils/attempts';
import {
  anchorOf,
  captionsFor,
  clampRel,
  computePairOffset,
  defaultCompareIds,
  hasAnchor,
  pairDifferenceRange,
  relativeBounds,
  sourceMsAt,
  type RelBounds,
} from '../utils/compare';
import {
  attemptName,
  attemptShort,
  compareOutcomeWord,
  formatPercent,
  originLabel,
  outcomeTone,
  outcomeWord,
} from '../utils/format';
import { clamp, formatClock, formatOffset, formatSpan } from '../utils/time';

export interface CompareSeed {
  leftId: string;
  rightId: string;
  pairId: string | null;
}

export interface CompareControl {
  togglePlay: () => void;
}

interface CompareViewProps {
  projectId: string;
  review: ReviewState;
  attempts: Attempt[];
  seed: CompareSeed | null;
  patch: (action: EditAction) => Promise<ReviewState | null>;
  busyKind: EditActionKind | null;
  onOpenSource: (attemptId: string, sourceMs: number) => void;
  onManual: () => void;
  notify: (kind: ToastKind, text: string) => void;
  controlRef: RefObject<CompareControl | null>;
}

interface CompSnapshot {
  left: Attempt | null;
  right: Attempt | null;
  anchorL: number;
  anchorR: number;
  bounds: RelBounds;
  relMax: number;
  diffRel: number;
  autoPauseAt: number | null;
  captions: { left: string; right: string };
  durationMs: number;
  showStatic: boolean;
}

interface Announcement {
  text: string;
  n: number;
}

function seekVideoEl(video: HTMLVideoElement | null, ms: number): Promise<void> {
  return new Promise((resolve) => {
    if (!video || video.readyState < 1) {
      resolve();
      return;
    }
    const sec = ms / 1000;
    const maxSec = Number.isFinite(video.duration) ? Math.max(0, video.duration - 0.001) : sec;
    const target = clamp(sec, 0, maxSec);
    if (!video.seeking && Math.abs(video.currentTime - target) < 0.03) {
      resolve();
      return;
    }
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      video.removeEventListener('seeked', finish);
      window.clearTimeout(timer);
      resolve();
    };
    const timer = window.setTimeout(finish, 800);
    video.addEventListener('seeked', finish);
    try {
      video.currentTime = target;
    } catch {
      finish();
    }
  });
}

function initialSelection(
  review: ReviewState,
  seed: CompareSeed | null,
): { basePairId: string | null; localSel: { leftId: string; rightId: string } | null } {
  if (seed) {
    const pair = seed.pairId ? review.pairs.find((p) => p.id === seed.pairId) : undefined;
    if (pair && pair.left === seed.leftId && pair.right === seed.rightId) {
      return { basePairId: pair.id, localSel: null };
    }
    return { basePairId: null, localSel: { leftId: seed.leftId, rightId: seed.rightId } };
  }
  const pid =
    (review.recommended_pair_id && review.pairs.some((p) => p.id === review.recommended_pair_id)
      ? review.recommended_pair_id
      : review.pairs[0]?.id) ?? null;
  return { basePairId: pid, localSel: null };
}

const EMPTY_BOUNDS: RelBounds = { relStart: 0, relEnd: 0, overlaps: false };

function trimPeriod(text: string): string {
  return text.replace(/[.!?]+$/, '');
}

export function CompareView({
  projectId,
  review,
  attempts,
  seed,
  patch,
  busyKind,
  onOpenSource,
  onManual,
  notify,
  controlRef,
}: CompareViewProps) {
  const duration = Math.max(1, review.project.duration_ms);
  const busy = busyKind !== null;
  const initRef = useRef<{ basePairId: string | null; localSel: { leftId: string; rightId: string } | null } | null>(null);
  if (initRef.current === null) initRef.current = initialSelection(review, seed);
  const [basePairId, setBasePairId] = useState<string | null>(initRef.current.basePairId);
  const [localSel, setLocalSel] = useState<{ leftId: string; rightId: string } | null>(initRef.current.localSel);
  const [relMs, setRelMsState] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [buffering, setBuffering] = useState(false);
  const [attention, setAttention] = useState(false);
  const [staticMode, setStaticMode] = useState(false);
  const [videoError, setVideoError] = useState(false);
  const [readyA, setReadyA] = useState(false);
  const [readyB, setReadyB] = useState(false);
  const [announcement, setAnnouncement] = useState<Announcement>({ text: '', n: 0 });
  const [localNote, setLocalNote] = useState<string | null>(null);

  const usable = useMemo(
    () => sortChronological(attempts.filter((a) => a.review_status !== 'ignored')),
    [attempts],
  );
  const chooserPair = basePairId ? review.pairs.find((p) => p.id === basePairId) ?? null : null;
  const fallback = defaultCompareIds(attempts, review.demo?.attempt_id ?? null);
  const desiredLeftId = localSel?.leftId ?? chooserPair?.left ?? fallback?.leftId ?? null;
  const desiredRightId = localSel?.rightId ?? chooserPair?.right ?? fallback?.rightId ?? null;
  let left = usable.find((a) => a.id === desiredLeftId) ?? null;
  let right = usable.find((a) => a.id === desiredRightId) ?? null;
  if (!left || !right || left.id === right.id) {
    left = fallback ? usable.find((a) => a.id === fallback.leftId) ?? null : null;
    right = fallback ? usable.find((a) => a.id === fallback.rightId) ?? null : null;
  }
  const ready = !!left && !!right && left.id !== right.id;
  const activePair = ready ? review.pairs.find((p) => p.left === left!.id && p.right === right!.id) ?? null : null;
  const anchorL = left ? anchorOf(left) : 0;
  const anchorR = right ? anchorOf(right) : 0;
  const bounds = ready ? relativeBounds(left!, right!, duration) : EMPTY_BOUNDS;
  const relMin = bounds.relStart;
  const relMax = Math.max(bounds.relStart, bounds.relEnd);
  const rawOffsetMs = activePair ? activePair.offset_ms : ready ? computePairOffset(left!, right!, 0) : 0;
  const diffRel = ready ? clampRel(rawOffsetMs, bounds) : 0;
  const offsetWasClamped = ready && diffRel !== rawOffsetMs;
  const diffRange = pairDifferenceRange(activePair, diffRel);
  const captions = ready ? captionsFor(left!, right!, activePair) : { left: '', right: '' };
  const pairUnresolved = activePair ? activePair.resolved === false : false;
  const missingAnchor = ready ? !hasAnchor(left!) || !hasAnchor(right!) : false;
  const showStatic = staticMode || videoError;
  const pairMode = activePair ? 'pair' : 'local';

  const compRef = useRef<CompSnapshot>({
    left: null,
    right: null,
    anchorL: 0,
    anchorR: 0,
    bounds: EMPTY_BOUNDS,
    relMax: 0,
    diffRel: 0,
    autoPauseAt: null,
    captions,
    durationMs: duration,
    showStatic,
  });
  compRef.current = {
    left,
    right,
    anchorL,
    anchorR,
    bounds,
    relMax,
    diffRel,
    autoPauseAt: bounds.overlaps ? diffRel : null,
    captions,
    durationMs: duration,
    showStatic,
  };

  const aRef = useRef<HTMLVideoElement | null>(null);
  const bRef = useRef<HTMLVideoElement | null>(null);
  const relRef = useRef(0);
  const playingRef = useRef(false);
  const wantsPlayRef = useRef(false);
  const autoPausedOnceRef = useRef(false);
  const rafRef = useRef<number | null>(null);
  const lastUiRef = useRef(0);
  const lastTickRelRef = useRef(0);
  const followerSeekAtRef = useRef(0);
  const bufferTimerRef = useRef<number | null>(null);
  const readyARef = useRef(false);
  const readyBRef = useRef(false);
  const staticRef = useRef(showStatic);
  staticRef.current = showStatic;
  const announceSeq = useRef(0);
  const togglePlayRef = useRef<() => void>(() => {});

  function announce(text: string) {
    announceSeq.current += 1;
    setAnnouncement({ text, n: announceSeq.current });
  }

  function clearBufferTimer() {
    if (bufferTimerRef.current !== null) {
      window.clearTimeout(bufferTimerRef.current);
      bufferTimerRef.current = null;
    }
  }

  function stopRaf() {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }

  function setRel(ms: number) {
    relRef.current = ms;
    setRelMsState(ms);
  }

  function pauseBoth() {
    playingRef.current = false;
    wantsPlayRef.current = false;
    clearBufferTimer();
    stopRaf();
    const a = aRef.current;
    const b = bRef.current;
    if (a) {
      try {
        a.pause();
      } catch {
        // ignore
      }
    }
    if (b) {
      try {
        b.pause();
      } catch {
        // ignore
      }
    }
    setPlaying(false);
    setBuffering(false);
  }

  async function seekBothTo(rel: number) {
    const comp = compRef.current;
    if (!comp.left || !comp.right) return;
    const clamped = clampRel(rel, comp.bounds);
    relRef.current = clamped;
    lastTickRelRef.current = clamped;
    lastUiRef.current = performance.now();
    setRelMsState(clamped);
    if (comp.showStatic) return;
    const a = aRef.current;
    const b = bRef.current;
    if (!a || !b) return;
    await Promise.all([seekVideoEl(a, comp.anchorL + clamped), seekVideoEl(b, comp.anchorR + clamped)]);
  }

  function startRaf() {
    stopRaf();
    const tick = () => {
      if (!playingRef.current) return;
      const comp = compRef.current;
      const a = aRef.current;
      const b = bRef.current;
      if (!comp.left || !comp.right || !a || !b) return;
      const now = performance.now();
      let rel = Math.round(a.currentTime * 1000 - comp.anchorL);
      if (rel > comp.relMax) rel = comp.relMax;
      if (rel < comp.bounds.relStart) rel = comp.bounds.relStart;

      // Follower: keep B within 100 ms of the master clock.
      const targetB = (comp.anchorR + rel) / 1000;
      const maxB = Number.isFinite(b.duration) ? Math.max(0, b.duration - 0.001) : targetB;
      const clampedTargetB = clamp(targetB, 0, maxB);
      if (!b.seeking && Math.abs(b.currentTime - clampedTargetB) > 0.1) {
        followerSeekAtRef.current = performance.now();
        try {
          b.currentTime = clampedTargetB;
        } catch {
          // ignore
        }
      }

      if (now - lastUiRef.current >= 30) {
        lastUiRef.current = now;
        relRef.current = rel;
        setRelMsState(rel);
      }

      const prevRel = lastTickRelRef.current;
      lastTickRelRef.current = rel;

      // Auto-pause once when crossing the first observed difference.
      if (
        comp.autoPauseAt !== null &&
        !autoPausedOnceRef.current &&
        prevRel < comp.autoPauseAt &&
        rel >= comp.autoPauseAt
      ) {
        autoPausedOnceRef.current = true;
        pauseAt(comp.autoPauseAt, true);
        return;
      }

      // Stop at the shorter attempt boundary.
      if (rel >= comp.relMax - 10) {
        pauseAt(comp.relMax, false);
        return;
      }

      rafRef.current = requestAnimationFrame(tick);
    };
    rafRef.current = requestAnimationFrame(tick);
  }

  function applyExact(rel: number) {
    const comp = compRef.current;
    const clamped = clampRel(rel, comp.bounds);
    relRef.current = clamped;
    lastTickRelRef.current = clamped;
    lastUiRef.current = performance.now();
    setRelMsState(clamped);
    const a = aRef.current;
    const b = bRef.current;
    if (a) {
      try {
        a.currentTime = (comp.anchorL + clamped) / 1000;
      } catch {
        // ignore
      }
    }
    if (b) {
      try {
        b.currentTime = (comp.anchorR + clamped) / 1000;
      } catch {
        // ignore
      }
    }
  }

  function pauseAt(rel: number, atDifference: boolean) {
    const comp = compRef.current;
    pauseBoth();
    applyExact(rel);
    if (atDifference) {
      setAttention(true);
      announce(
        `First observed difference at ${formatOffset(comp.diffRel)}. A: ${trimPeriod(comp.captions.left)}. B: ${trimPeriod(comp.captions.right)}. Playback paused.`,
      );
    } else {
      announce(`Reached the end of the playable overlap at ${formatOffset(clampRel(rel, comp.bounds))}. Playback paused.`);
    }
  }

  function enterBuffering() {
    wantsPlayRef.current = true;
    playingRef.current = false;
    stopRaf();
    const a = aRef.current;
    const b = bRef.current;
    if (a) {
      try {
        a.pause();
      } catch {
        // ignore
      }
    }
    if (b) {
      try {
        b.pause();
      } catch {
        // ignore
      }
    }
    setPlaying(false);
    setBuffering(true);
    clearBufferTimer();
    bufferTimerRef.current = window.setTimeout(() => {
      if (wantsPlayRef.current) {
        wantsPlayRef.current = false;
        setBuffering(false);
        announce('Playback paused while the video buffers. Press Play both to continue.');
      }
    }, 3500);
  }

  function maybeResume() {
    if (!wantsPlayRef.current || playingRef.current || staticRef.current) return;
    const a = aRef.current;
    const b = bRef.current;
    if (!a || !b) return;
    if (a.readyState >= 3 && b.readyState >= 3) {
      wantsPlayRef.current = false;
      clearBufferTimer();
      setBuffering(false);
      playingRef.current = true;
      setPlaying(true);
      lastTickRelRef.current = relRef.current;
      const pA = a.play();
      const pB = b.play();
      Promise.allSettled([pA, pB]).then((results) => {
        if (results.some((r) => r.status === 'rejected') && playingRef.current) {
          playingRef.current = false;
          setPlaying(false);
          stopRaf();
          announce('Playback could not resume. Press Play both to continue.');
        }
      });
      startRaf();
    }
  }

  function startPlayback() {
    const comp = compRef.current;
    if (!comp.left || !comp.right || staticRef.current || !readyARef.current || !readyBRef.current) return;
    if (videoError) return;
    const a = aRef.current;
    const b = bRef.current;
    if (!a || !b) return;
    clearBufferTimer();
    setBuffering(false);
    wantsPlayRef.current = false;
    setAttention(false);
    setLocalNote(null);
    let rel = clampRel(relRef.current, comp.bounds);
    if (!comp.bounds.overlaps || rel >= comp.relMax - 20) {
      rel = comp.bounds.relStart;
      relRef.current = rel;
      setRelMsState(rel);
    }
    const targetA = (comp.anchorL + rel) / 1000;
    const targetB = (comp.anchorR + rel) / 1000;
    const maxA = Number.isFinite(a.duration) ? Math.max(0, a.duration - 0.001) : targetA;
    const maxB = Number.isFinite(b.duration) ? Math.max(0, b.duration - 0.001) : targetB;
    if (Math.abs(a.currentTime - clamp(targetA, 0, maxA)) > 0.05) {
      try {
        a.currentTime = clamp(targetA, 0, maxA);
      } catch {
        // ignore
      }
    }
    if (Math.abs(b.currentTime - clamp(targetB, 0, maxB)) > 0.05) {
      try {
        b.currentTime = clamp(targetB, 0, maxB);
      } catch {
        // ignore
      }
    }
    lastTickRelRef.current = rel;
    playingRef.current = true;
    setPlaying(true);
    const pA = a.play();
    const pB = b.play();
    Promise.allSettled([pA, pB]).then((results) => {
      if (results.some((r) => r.status === 'rejected') && playingRef.current) {
        playingRef.current = false;
        setPlaying(false);
        stopRaf();
        try {
          a.pause();
        } catch {
          // ignore
        }
        try {
          b.pause();
        } catch {
          // ignore
        }
        announce('The browser blocked playback. Press Play both again.');
      }
    });
    startRaf();
  }

  function togglePlay() {
    if (playingRef.current || wantsPlayRef.current) {
      const comp = compRef.current;
      const a = aRef.current;
      pauseBoth();
      if (a && !staticRef.current && comp.left) {
        const rel = clampRel(Math.round(a.currentTime * 1000 - comp.anchorL), comp.bounds);
        setRel(rel);
      }
      setAttention(false);
    } else {
      startPlayback();
    }
  }
  togglePlayRef.current = togglePlay;

  useEffect(() => {
    if (!controlRef) return;
    controlRef.current = { togglePlay: () => togglePlayRef.current() };
    return () => {
      if (controlRef.current) controlRef.current = null;
    };
  }, [controlRef]);

  // Reset automatic pause state and re-seek whenever the comparison identity or anchors change.
  useEffect(() => {
    if (!left || !right) return;
    pauseBoth();
    autoPausedOnceRef.current = false;
    setAttention(false);
    setLocalNote(null);
    const target = clampRel(relRef.current, compRef.current.bounds);
    setRel(target);
    if (!staticRef.current) {
      void seekBothTo(target);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [left?.id, right?.id, anchorL, anchorR, bounds.relStart, bounds.relEnd, staticMode]);

  // Keep local picks valid as the review changes (ignore/pair removal).
  useEffect(() => {
    if (!localSel) return;
    const leftOk = usable.some((a) => a.id === localSel.leftId);
    const rightOk = usable.some((a) => a.id === localSel.rightId);
    if (!leftOk || !rightOk || localSel.leftId === localSel.rightId) setLocalSel(null);
  }, [usable, localSel]);
  useEffect(() => {
    if (basePairId && !review.pairs.some((p) => p.id === basePairId)) {
      setBasePairId(review.recommended_pair_id ?? review.pairs[0]?.id ?? null);
    }
  }, [basePairId, review.pairs, review.recommended_pair_id]);
  useEffect(() => {
    if (localSel?.leftId && localSel.rightId) {
      setBasePairId(review.pairs.find((p) => p.left === localSel.leftId && p.right === localSel.rightId)?.id ?? null);
    }
  }, [review.pairs, localSel]);

  function handlePick(side: 'left' | 'right', id: string) {
    if (!left || !right || busy || !id) return;
    let nextLeft = side === 'left' ? id : left.id;
    let nextRight = side === 'right' ? id : right.id;
    if (nextLeft === nextRight) {
      if (side === 'left') nextRight = left.id;
      else nextLeft = right.id;
    }
    if (nextLeft === nextRight) return;
    if (nextLeft === left.id && nextRight === right.id) return;
    pauseBoth();
    relRef.current = 0;
    lastTickRelRef.current = 0;
    setRelMsState(0);
    autoPausedOnceRef.current = false;
    setAttention(false);
    setLocalNote(null);
    setLocalSel({ leftId: nextLeft, rightId: nextRight });
  }

  function choosePair(pairId: string) {
    if (busy) return;
    const pair = review.pairs.find((p) => p.id === pairId);
    if (!pair) return;
    pauseBoth();
    autoPausedOnceRef.current = false;
    setAttention(false);
    setLocalNote(null);
    setLocalSel(null);
    setBasePairId(pairId);
    const l = usable.find((a) => a.id === pair.left);
    const r = usable.find((a) => a.id === pair.right);
    const target = l && r ? clampRel(0, relativeBounds(l, r, duration)) : clampRel(0, compRef.current.bounds);
    setRel(target);
    lastTickRelRef.current = target;
    if (!staticRef.current) void seekBothTo(target);
  }

  async function compareTheseTwo() {
    if (!left || !right || busy) return;
    const existing = activePair;
    const offset = existing ? existing.offset_ms : computePairOffset(left, right, 0);
    const result = await patch({
      kind: 'update_pair',
      pair_id: existing?.id ?? null,
      left: left.id,
      right: right.id,
      offset_ms: offset,
      confirmed: true,
    });
    if (!result) return;
    const found = result.pairs.find((p) => p.left === left.id && p.right === right.id);
    const nextBase = found?.id ?? null;
    pauseBoth();
    setLocalSel(null);
    setBasePairId(nextBase);
    autoPausedOnceRef.current = false;
    setAttention(false);
    const b2 = relativeBounds(left, right, duration);
    const target = clampRel(0, b2);
    setRel(target);
    lastTickRelRef.current = target;
    if (!staticRef.current) void seekBothTo(target);
    if (existing && existing.confirmed) notify('info', 'This pair is already confirmed.');
    else notify('success', `Paired ${attemptShort(left.id)} and ${attemptShort(right.id)} at difference ${formatOffset(clampRel(offset, b2))}.`);
  }

  async function swapSides() {
    if (!left || !right || busy) return;
    if (activePair) {
      const newOffset = computePairOffset(right, left, activePair.offset_ms);
      const result = await patch({
        kind: 'update_pair',
        pair_id: activePair.id,
        left: right.id,
        right: left.id,
        offset_ms: newOffset,
        confirmed: true,
      });
      if (!result) return;
      const found = result.pairs.find((p) => p.left === right.id && p.right === left.id);
      setLocalSel(null);
      setBasePairId(found?.id ?? result.recommended_pair_id ?? null);
      autoPausedOnceRef.current = false;
      setAttention(false);
      notify('success', `Swapped sides: A is ${attemptShort(right.id)}, B is ${attemptShort(left.id)}.`);
    } else {
      setLocalSel({ leftId: right.id, rightId: left.id });
      autoPausedOnceRef.current = false;
      setAttention(false);
      notify('info', 'Swapped sides in this local preview. Choose “Compare these two” to save the pair.');
    }
  }

  async function unpair() {
    if (!activePair || !left || !right || busy) return;
    const result = await patch({ kind: 'update_pair', pair_id: activePair.id, unpair: true });
    if (!result) return;
    const keepLeft = left.id;
    const keepRight = right.id;
    setBasePairId(null);
    setLocalSel({ leftId: keepLeft, rightId: keepRight });
    autoPausedOnceRef.current = false;
    setAttention(false);
    notify('info', 'Pair removed. This is a local alignment preview until you pair these two again.');
  }

  async function moveAnchorTo(attempt: Attempt, anchorMs: number) {
    if (busy || attempt.review_status === 'ignored') return;
    const target = Math.round(clamp(anchorMs, attempt.start_ms, attempt.end_ms));
    if (attempt.anchor_ms !== null && target === attempt.anchor_ms) return;
    const result = await patch({ kind: 'move_anchor', attempt_id: attempt.id, anchor_ms: target });
    if (!result) return;
    autoPausedOnceRef.current = false;
    setAttention(false);
    const pairAfter =
      left && right ? result.pairs.find((p) => p.left === left.id && p.right === right.id) ?? null : null;
    if (pairAfter && pairAfter.resolved === false) {
      notify(
        'info',
        `Marker for ${attemptShort(attempt.id)} moved to ${formatClock(target)}. The pair is now unresolved — align manually or choose another pair.`,
      );
    } else {
      notify('success', `Submit marker for ${attemptShort(attempt.id)} set to ${formatClock(target)}.`);
    }
  }

  function jumpToDifference() {
    const comp = compRef.current;
    if (!comp.left || !comp.right) return;
    pauseBoth();
    autoPausedOnceRef.current = true;
    setAttention(true);
    setRel(comp.diffRel);
    lastTickRelRef.current = comp.diffRel;
    if (!staticRef.current) void seekBothTo(comp.diffRel);
    announce(
      `Jumped to the observed difference at ${formatOffset(comp.diffRel)}. A: ${trimPeriod(comp.captions.left)}. B: ${trimPeriod(comp.captions.right)}.`,
    );
  }

  async function replayBoth() {
    const comp = compRef.current;
    if (!comp.left || !comp.right) return;
    pauseBoth();
    autoPausedOnceRef.current = false;
    setAttention(false);
    const startRel = clampRel(Math.max(comp.bounds.relStart, -1000), comp.bounds);
    setRel(startRel);
    lastTickRelRef.current = startRel;
    if (staticRef.current) {
      announce(`Static comparison positioned at ${formatOffset(startRel)}. Scrub forward to the difference at ${formatOffset(comp.diffRel)}.`);
      return;
    }
    const a = aRef.current;
    const b = bRef.current;
    if (!a || !b || !readyARef.current || !readyBRef.current) return;
    await Promise.all([seekVideoEl(a, comp.anchorL + startRel), seekVideoEl(b, comp.anchorR + startRel)]);
    startPlayback();
  }

  function handleScrub(value: number) {
    const comp = compRef.current;
    if (!comp.left || !comp.right) return;
    pauseBoth();
    setAttention(false);
    setLocalNote(null);
    const clamped = clampRel(value, comp.bounds);
    setRel(clamped);
    lastTickRelRef.current = clamped;
    if (!staticRef.current) void seekBothTo(clamped);
  }

  function onStageKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.target !== event.currentTarget) return;
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    event.stopPropagation();
    const delta = (event.shiftKey ? 1000 : 100) * (event.key === 'ArrowLeft' ? -1 : 1);
    handleScrub(relRef.current + delta);
  }

  function toggleStatic() {
    pauseBoth();
    setLocalNote(null);
    setAttention(false);
    autoPausedOnceRef.current = false;
    if (showStatic) {
      setVideoError(false);
      setStaticMode(false);
      readyARef.current = false;
      readyBRef.current = false;
      setReadyA(false);
      setReadyB(false);
    } else {
      setStaticMode(true);
    }
  }

  function handleMeta(which: 'a' | 'b') {
    const comp = compRef.current;
    const video = which === 'a' ? aRef.current : bRef.current;
    if (which === 'a') {
      readyARef.current = true;
      setReadyA(true);
    } else {
      readyBRef.current = true;
      setReadyB(true);
    }
    if (video) {
      const rawSec = ((which === 'a' ? comp.anchorL : comp.anchorR) + relRef.current) / 1000;
      const maxSec = Number.isFinite(video.duration) ? Math.max(0, video.duration - 0.001) : rawSec;
      try {
        video.currentTime = clamp(rawSec, 0, maxSec);
      } catch {
        // ignore
      }
    }
    maybeResume();
  }

  function handleWaiting(which: 'a' | 'b') {
    if (!playingRef.current) return;
    if (which === 'b' && performance.now() - followerSeekAtRef.current < 350) {
      window.setTimeout(() => {
        if (playingRef.current && bRef.current && bRef.current.readyState < 3) enterBuffering();
      }, 450);
      return;
    }
    enterBuffering();
  }

  function handleVideoError() {
    pauseBoth();
    readyARef.current = false;
    readyBRef.current = false;
    setReadyA(false);
    setReadyB(false);
    setVideoError(true);
    announce('Live video is unavailable in this browser. Showing a static two-frame comparison.');
  }

  if (!ready || !left || !right) {
    return (
      <div className="compare-empty card">
        <p className="eyebrow">Compare takes</p>
        <h2 className="compare-empty-title">Comparison needs two attempts</h2>
        <p className="compare-empty-text">
          {attempts.length === 0
            ? 'No attempts were identified in the analysed footage. Play the source and mark two takes manually to compare them.'
            : attempts.length === 1
              ? 'Only one candidate was found. A comparison needs two attempts — mark a second take manually if there is another retry in the recording.'
              : 'Only one non-ignored attempt is available. Restore an ignored attempt or mark another take manually.'}
        </p>
        <div className="compare-empty-actions">
          <button type="button" className="btn btn-primary" onClick={onManual}>
            <Icon name="edit" size={16} />
            Mark a take manually
          </button>
        </div>
      </div>
    );
  }

  const leftSourceMs = Math.round(clamp(sourceMsAt(left, relMs), 0, Math.max(0, duration - 1)));
  const rightSourceMs = Math.round(clamp(sourceMsAt(right, relMs), 0, Math.max(0, duration - 1)));
  const leftPlayhead = Math.round(clamp(sourceMsAt(left, relMs), left.start_ms, left.end_ms));
  const rightPlayhead = Math.round(clamp(sourceMsAt(right, relMs), right.start_ms, right.end_ms));
  const pctOfRel = (ms: number) => {
    const span = Math.max(1, relMax - relMin);
    return clamp(((clampRel(ms, bounds) - relMin) / span) * 100, 0, 100);
  };
  const playButtonDisabled = showStatic || !readyA || !readyB;
  const playButtonLabel = buffering ? 'Cancel wait' : playing ? 'Pause both' : 'Play both';

  return (
    <div className="compare-wrap">
      <p className="sr-only" role="status" aria-live="polite">
        <span key={announcement.n}>{announcement.text}</span>
      </p>
      <div className="compare-main">
        <div className="compare-head">
          <div>
            <p className="eyebrow">Compare takes · one shared playhead</p>
            <h2 className="compare-title">Same action, two source clocks.</h2>
          </div>
          <div className="compare-head-right">
            <span className="compare-offset-badge mono">SHARED OFFSET {formatOffset(relMs)}</span>
            <button
              type="button"
              className={`btn btn-secondary btn-small${showStatic ? ' active-toggle' : ''}`}
              onClick={toggleStatic}
              aria-pressed={showStatic}
            >
              <Icon name={showStatic ? 'film' : 'columns'} size={16} />
              {showStatic ? (videoError ? 'Retry live video' : 'Switch to live video') : 'Static comparison'}
            </button>
          </div>
        </div>

        {pairUnresolved ? (
          <Notice tone="warning" title="Comparison unresolved — align manually or choose another pair" assertive>
            <p>
              The service could not resolve this pair automatically. You can still nudge the submit markers, swap sides,
              unpair, or choose any two attempts in the pair controls.
            </p>
          </Notice>
        ) : null}
        {!bounds.overlaps ? (
          <Notice tone="warning" title="These attempts do not overlap around their submit markers">
            <p>
              Adjust the anchors below or choose another pair. The playhead is pinned to {formatOffset(bounds.relStart)}{' '}
              until an overlap exists.
            </p>
          </Notice>
        ) : null}
        {missingAnchor ? (
          <Notice tone="info" title="A submit marker is missing">
            <p>
              {!hasAnchor(left) ? 'Side A' : 'Side B'} has no submit marker, so its start time is used as a temporary
              alignment point. Use “Set to playhead” under Align submit markers to mark the actual action.
            </p>
          </Notice>
        ) : null}
        {showStatic ? (
          <Notice tone="info" title={videoError ? 'Live side-by-side video failed in this browser' : 'Static comparison is on'}>
            <p>
              {videoError
                ? 'Showing extracted frames at each source clock with the same captions and clocks. Retry live video when convenient, or keep scrubbing the static frames.'
                : 'Showing extracted frames at each side’s source clock. Switch back to live video for synchronized playback.'}
            </p>
          </Notice>
        ) : null}
        {offsetWasClamped ? (
          <p className="fine">
            The pair offset {formatOffset(rawOffsetMs)} falls outside the playable overlap and is clamped to{' '}
            {formatOffset(diffRel)}.
          </p>
        ) : null}

        <div className="compare-grid">
          {[left, right].map((attempt, idx) => {
            const side = idx === 0 ? 'A' : 'B';
            const which: 'a' | 'b' = idx === 0 ? 'a' : 'b';
            const sourceMs = idx === 0 ? leftSourceMs : rightSourceMs;
            const caption = idx === 0 ? captions.left : captions.right;
            const word = compareOutcomeWord(attempt.outcome);
            const videoRef = idx === 0 ? aRef : bRef;
            const metaReady = idx === 0 ? readyA : readyB;
            const anchor = idx === 0 ? anchorL : anchorR;
            const posterMs = clamp(anchor, 0, Math.max(0, duration - 1));
            return (
              <article
                key={`${side}-${attempt.id}`}
                className={`compare-panel${attention ? ' attention' : ''}${showStatic ? ' static' : ''}`}
                aria-label={`Side ${side}, ${word}: ${attemptName(attempt.id)}`}
              >
                <header className="compare-panel-head">
                  <span className="compare-panel-label">
                    <span className="compare-letter mono">{side}</span>
                    <span className="compare-slash" aria-hidden="true">
                      /
                    </span>
                    <span className={`compare-word outcome-text-${outcomeTone(attempt.outcome)}`}>{word}</span>
                  </span>
                  <span className="mono micro muted">
                    {attemptName(attempt.id)} · {formatSpan(attempt)}
                  </span>
                </header>
                <div className="compare-frame">
                  {showStatic ? (
                    <img
                      className="compare-img"
                      src={frameUrl(projectId, sourceMs, 960)}
                      alt={`${side} / ${word}: frame from ${attemptName(attempt.id)} at source ${formatClock(sourceMs)}`}
                    />
                  ) : (
                    <video
                      ref={videoRef}
                      className="compare-video"
                      src={review.source_url}
                      muted
                      playsInline
                      preload="metadata"
                      poster={frameUrl(projectId, posterMs, 640)}
                      onLoadedMetadata={() => handleMeta(which)}
                      onWaiting={() => handleWaiting(which)}
                      onStalled={() => handleWaiting(which)}
                      onCanPlay={maybeResume}
                      onSeeked={maybeResume}
                      onError={handleVideoError}
                      onEnded={() => {
                        if (playingRef.current) pauseBoth();
                      }}
                      aria-label={`${side} video for ${attemptName(attempt.id)}`}
                    />
                  )}
                  <div className="compare-frame-top mono" aria-hidden="true">
                    <span>
                      SIDE {side} / {word.toUpperCase()}
                    </span>
                    <span>{attempt.id}</span>
                  </div>
                  {!showStatic && !metaReady ? (
                    <div className="compare-frame-loading mono" aria-hidden="true">
                      Loading {side}…
                    </div>
                  ) : null}
                  {attention || showStatic ? (
                    <div className="compare-caption-overlay">
                      <span className={`caption-bubble caption-${outcomeTone(attempt.outcome)}`}>{caption}</span>
                    </div>
                  ) : null}
                  {buffering && idx === 0 ? (
                    <div className="compare-buffering mono" role="status">
                      Buffering… both sides paused
                    </div>
                  ) : null}
                </div>
                <footer className="compare-panel-foot">
                  <div className="compare-clock-row">
                    <span className="mono micro muted">SOURCE {side}</span>
                    <span className="mono compare-source-time">{formatClock(sourceMs)}</span>
                    <span className="mono micro muted">
                      marker {attempt.anchor_ms !== null ? formatClock(attempt.anchor_ms) : 'not set'}
                    </span>
                  </div>
                  <p className="compare-caption">
                    <span className="mono micro muted">CAPTION</span> “{caption}”
                  </p>
                </footer>
              </article>
            );
          })}
        </div>

        <div className={`compare-diff${attention ? ' active' : ''}`} role="group" aria-label="First observed difference">
          <span className="diff-icon" aria-hidden="true">
            <Icon name="target" size={18} />
          </span>
          <div className="diff-main">
            <p className="diff-title">
              {pairMode === 'pair' ? 'First observed difference' : 'Aligned difference (local preview)'}
              <span className="mono diff-offset">{formatOffset(diffRel)}</span>
              {attention ? <span className="chip chip-vermilion">Paused at difference</span> : null}
            </p>
            <p className="diff-sub">
              {diffRange && diffRange.endMs > diffRange.startMs ? (
                <>
                  Observed between <span className="mono">{formatOffset(diffRange.startMs)}</span> and{' '}
                  <span className="mono">{formatOffset(diffRange.endMs)}</span> relative to the action.{' '}
                </>
              ) : null}
              {pairMode === 'pair' ? (
                <>
                  At this shared offset A is at{' '}
                  <span className="mono">{formatClock(Math.round(anchorL + diffRel))}</span> and B is at{' '}
                  <span className="mono">{formatClock(Math.round(anchorR + diffRel))}</span>.
                </>
              ) : (
                <>
                  At this offset A is at <span className="mono">{formatClock(Math.round(anchorL + diffRel))}</span> and B
                  is at <span className="mono">{formatClock(Math.round(anchorR + diffRel))}</span>. This alignment is
                  not saved as a pair yet.
                </>
              )}
            </p>
          </div>
        </div>

        <div
          className="compare-controls"
          tabIndex={0}
          role="group"
          aria-label="Comparison controls. Space plays or pauses both videos. Left and Right arrows step 0.1 seconds; Shift plus arrow steps one second."
          onKeyDown={onStageKeyDown}
        >
          <button
            type="button"
            className="btn btn-primary"
            onClick={togglePlay}
            disabled={playButtonDisabled && !(buffering || playing)}
            title={
              showStatic
                ? 'Static comparison: scrub or jump to inspect frames.'
                : !readyA || !readyB
                  ? 'Loading both videos…'
                  : undefined
            }
          >
            <Icon name={playing || buffering ? 'pause' : 'play'} size={18} />
            {playButtonLabel}
          </button>
          <button type="button" className="btn btn-secondary" onClick={jumpToDifference}>
            <Icon name="target" size={18} />
            Jump to difference
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void replayBoth()}
            disabled={!showStatic && (!readyA || !readyB)}
            title={!showStatic && (!readyA || !readyB) ? 'Loading both videos…' : undefined}
          >
            <Icon name="refresh" size={18} />
            Replay both
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => onOpenSource(left.id, clamp(leftSourceMs, 0, duration))}
          >
            <Icon name="film" size={18} />
            Open source
          </button>
        </div>

        <div className="compare-scrub">
          <label htmlFor="compare-scrubber" className="sr-only">
            Shared action-relative playhead
          </label>
          <input
            id="compare-scrubber"
            type="range"
            className="scrubber compare-scrubber"
            min={relMin}
            max={Math.max(relMin, relMax)}
            step={20}
            value={clampRel(relMs, bounds)}
            onChange={(event) => handleScrub(Number(event.target.value))}
            aria-valuetext={`${formatOffset(relMs)} relative to the submit action. A at ${formatClock(leftSourceMs)}, B at ${formatClock(rightSourceMs)}`}
          />
          <div className="compare-marker-bar" aria-hidden="true">
            <span className="compare-marker-tick tick-action" style={{ left: `${pctOfRel(0)}%` }} />
            <span className="compare-marker-tick tick-diff" style={{ left: `${pctOfRel(diffRel)}%` }} />
          </div>
          <div className="compare-scale mono" aria-hidden="true">
            <span>{formatOffset(relMin)} start of overlap</span>
            <span>action 0.0s</span>
            <span className="text-vermilion">difference {formatOffset(diffRel)}</span>
            <span>{formatOffset(relMax)} shorter end</span>
          </div>
          <p className="fine compare-scrub-note">
            Shared playhead <strong className="mono">{formatOffset(relMs)}</strong> · A at{' '}
            <span className="mono">{formatClock(leftSourceMs)}</span> · B at{' '}
            <span className="mono">{formatClock(rightSourceMs)}</span>
          </p>
        </div>

        <p className="fine compare-help">
          Space plays or pauses both. With the comparison controls focused, Left/Right step 0.1s and Shift+arrows step
          1s. Playback auto-pauses once when crossing the observed difference; press Play both again to continue past
          it, or Replay both to reset. Leave Compare to edit ranges on the timeline.
        </p>
        {localNote ? (
          <p className="field-error" role="alert">
            {localNote}
          </p>
        ) : null}
      </div>
      <aside className="compare-rail" aria-label="Comparison controls">
        <section className="card compare-card" aria-labelledby="pair-controls-title">
          <p className="eyebrow">Pair controls</p>
          <h3 id="pair-controls-title" className="card-title-sm">
            {pairMode === 'pair'
              ? activePair?.confirmed
                ? 'Paired comparison'
                : 'Proposed pair'
              : 'Local comparison preview'}
          </h3>
          <p className="fine">
            {activePair
              ? `Pair ${activePair.id} · ${originLabel(activePair.origin)} · ${activePair.confirmed ? 'confirmed' : 'not yet confirmed'}.`
              : 'These two attempts are aligned locally from their outcome times. Save the pair so it persists and appears in exports.'}
          </p>

          {review.pairs.length > 0 ? (
            <div className="field">
              <label className="label label-sm" htmlFor="pair-chooser">
                Proposed pairs
              </label>
              <select
                id="pair-chooser"
                className="input select"
                value={activePair?.id ?? ''}
                onChange={(event) => {
                  if (event.target.value) choosePair(event.target.value);
                }}
                disabled={busy}
              >
                {!activePair ? <option value="">Custom selection (not paired)</option> : null}
                {review.pairs.map((p) => (
                  <option key={p.id} value={p.id}>
                    {attemptShort(p.left)} ↔ {attemptShort(p.right)} · difference {formatOffset(p.offset_ms)}
                    {p.resolved === false ? ' · unresolved' : ''}
                    {p.confirmed ? '' : ' · proposed'}
                  </option>
                ))}
              </select>
            </div>
          ) : null}

          <div className="picker-grid">
            <div className="field">
              <label className="label label-sm" htmlFor="compare-left">
                Left side (A)
              </label>
              <select
                id="compare-left"
                className="input select"
                value={left.id}
                onChange={(event) => handlePick('left', event.target.value)}
                disabled={busy || usable.length < 2}
              >
                {usable.map((a) => (
                  <option key={a.id} value={a.id}>
                    {attemptName(a.id)} · {outcomeWord(a.outcome)} · {formatSpan(a)}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label className="label label-sm" htmlFor="compare-right">
                Right side (B)
              </label>
              <select
                id="compare-right"
                className="input select"
                value={right.id}
                onChange={(event) => handlePick('right', event.target.value)}
                disabled={busy || usable.length < 2}
              >
                {usable.map((a) => (
                  <option key={a.id} value={a.id}>
                    {attemptName(a.id)} · {outcomeWord(a.outcome)} · {formatSpan(a)}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="compare-btn-row">
            <button type="button" className="btn btn-secondary btn-small" onClick={() => void swapSides()} disabled={busy}>
              <Icon name="swap" size={16} />
              Swap sides
            </button>
            {!activePair ? (
              <button
                type="button"
                className="btn btn-primary btn-small"
                onClick={() => void compareTheseTwo()}
                disabled={busy}
              >
                <Icon name="columns" size={16} />
                {busyKind === 'update_pair' ? 'Saving…' : 'Compare these two'}
              </button>
            ) : !activePair.confirmed ? (
              <button
                type="button"
                className="btn btn-primary btn-small"
                onClick={() => void compareTheseTwo()}
                disabled={busy}
              >
                <Icon name="check" size={16} />
                {busyKind === 'update_pair' ? 'Saving…' : 'Confirm this pair'}
              </button>
            ) : (
              <span className="chip chip-pine">
                <Icon name="check" size={13} />
                Paired &amp; confirmed
              </span>
            )}
            {activePair ? (
              <button type="button" className="btn btn-danger-outline btn-small" onClick={() => void unpair()} disabled={busy}>
                {busyKind === 'update_pair' ? 'Saving…' : 'Unpair'}
              </button>
            ) : null}
          </div>

          {activePair ? (
            <details className="disclosure pair-why">
              <summary>
                Why these two
                {activePair.match_similarity !== null ? (
                  <span className="disclosure-count mono">{formatPercent(activePair.match_similarity)} match</span>
                ) : null}
                <Icon name="chevron-down" size={16} />
              </summary>
              <div className="pair-why-body">
                {activePair.explanation ? <p>{activePair.explanation}</p> : null}
                {activePair.match_evidence.length > 0 ? (
                  <ul className="plain-list">
                    {activePair.match_evidence.map((item, i) => (
                      <li key={i}>{item}</li>
                    ))}
                  </ul>
                ) : !activePair.explanation ? (
                  <p className="muted small">No match evidence was recorded for this pair.</p>
                ) : null}
                <p className="mono micro muted">
                  Origin {originLabel(activePair.origin)}
                  {activePair.confirmed ? ' · confirmed by user' : ' · proposed'}
                </p>
              </div>
            </details>
          ) : null}
        </section>

        <section className="card compare-card" aria-labelledby="align-title">
          <p className="eyebrow">Align submit markers</p>
          <h3 id="align-title" className="card-title-sm">
            Line up the same click
          </h3>
          <p className="fine">
            Each side maps source time = marker + shared offset. Moving a marker shifts that side’s source clock; the
            service recomputes pair offsets and validity.
          </p>
          <div className="anchor-list">
            {[
              { side: 'A' as const, attempt: left, anchor: anchorL, playhead: leftPlayhead },
              { side: 'B' as const, attempt: right, anchor: anchorR, playhead: rightPlayhead },
            ].map(({ side, attempt, anchor, playhead }) => {
              const back = Math.max(attempt.start_ms, anchor - 100);
              const fwd = Math.min(attempt.end_ms, anchor + 100);
              const atPlayhead = attempt.anchor_ms !== null && Math.round(playhead) === anchor;
              return (
                <div className="anchor-row" key={side}>
                  <div className="anchor-head">
                    <span className="mono anchor-side">{side}</span>
                    <span className="anchor-name">{attemptName(attempt.id)}</span>
                    <span className="mono micro muted">
                      marker {attempt.anchor_ms !== null ? formatClock(attempt.anchor_ms) : 'not set'} · side clock{' '}
                      {formatClock(playhead)}
                    </span>
                  </div>
                  <div className="anchor-buttons">
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      onClick={() => void moveAnchorTo(attempt, anchor - 100)}
                      disabled={busy || back === anchor}
                      aria-label={`Move ${side} submit marker 0.1 seconds earlier`}
                      title={back === anchor ? 'Already at the attempt start.' : undefined}
                    >
                      <Icon name="minus" size={14} />
                      0.1s
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      onClick={() => void moveAnchorTo(attempt, anchor + 100)}
                      disabled={busy || fwd === anchor}
                      aria-label={`Move ${side} submit marker 0.1 seconds later`}
                      title={fwd === anchor ? 'Already at the attempt end.' : undefined}
                    >
                      <Icon name="plus" size={14} />
                      0.1s
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-small anchor-set"
                      onClick={() => void moveAnchorTo(attempt, playhead)}
                      disabled={busy || atPlayhead}
                      title={atPlayhead ? 'The marker is already at the side’s current clock.' : undefined}
                    >
                      <Icon name="target" size={14} />
                      Set to playhead <span className="mono">{formatClock(playhead)}</span>
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
          {busyKind === 'move_anchor' ? (
            <p className="fine" role="status">
              Saving submit marker…
            </p>
          ) : null}
          {activePair && activePair.resolved === false ? (
            <p className="field-error">Comparison unresolved — nudge an anchor, set one to the playhead, or choose another pair.</p>
          ) : null}
          <p className="fine">
            Position the playhead with the shared scrubber, then “Set to playhead” marks the current side clock. Nudges
            move in 0.1s steps and stay inside the attempt.
          </p>
        </section>

        <section className="compare-card compare-notes" aria-labelledby="sync-notes-title">
          <h3 id="sync-notes-title" className="card-title-sm">
            How the two clocks stay together
          </h3>
          <ul className="sync-list">
            <li>
              One shared, action-relative playhead drives both source clocks: A = marker A + offset, B = marker B +
              offset. Side A is the master while playing; side B is re-seeked whenever it drifts more than 100 ms.
            </li>
            <li>If either side buffers, both pause and resume together once both can play.</li>
            <li>
              Playback stops at the shorter attempt boundary and auto-pauses once at the first observed difference (
              <span className="mono">{formatOffset(diffRel)}</span>). Press Play both again to continue past it; Replay
              both resets the auto-pause.
            </li>
            <li>
              If live side-by-side decoding fails, the static comparison shows extracted frames with the same captions,
              clocks and scrubber.
            </li>
          </ul>
        </section>
      </aside>
    </div>
  );
}
