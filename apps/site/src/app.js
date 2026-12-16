/* TakeFork static landing page — sample replay, mode switching, tabs, copy,
   filmstrip and full-frame inspection. No network calls, no storage, no keys. */
(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const proof = $('#proof');
  if (!proof) return;

  const num = (name, fallback) => {
    const v = Number(proof.dataset[name]);
    return Number.isFinite(v) ? v : fallback;
  };

  const ANCHOR_A = num('anchorA', 8000);
  const ANCHOR_B = num('anchorB', 26000);
  const OFFSET_MS = num('offsetMs', 2000);
  const DURATION_MS = num('durationMs', 36000);
  const DEMO_START_MS = num('demoStartMs', 18000);
  const DEMO_END_MS = num('demoEndMs', 32000);
  const EVIDENCE_START_MS = num('evidenceStartMs', 3000);
  const EVIDENCE_END_MS = num('evidenceEndMs', 13000);
  const SRC = proof.dataset.src || '';
  const DEMO_SRC = proof.dataset.demoSrc || '';
  const EVIDENCE_SRC = proof.dataset.evidenceSrc || '';
  const POSTER_A = proof.dataset.posterA || '';
  const POSTER_B = proof.dataset.posterB || '';

  // Shared action-relative range: intersection of both attempts' relative ranges.
  const SHARED_MIN = Math.max(-ANCHOR_A, -ANCHOR_B);
  const SHARED_MAX = Math.min(DURATION_MS - ANCHOR_A, DURATION_MS - ANCHOR_B);
  const SHARED_SPAN = Math.max(1, SHARED_MAX - SHARED_MIN);
  const DELTA_MS = ANCHOR_B - ANCHOR_A;

  const clampOffset = (ms) => Math.max(SHARED_MIN, Math.min(SHARED_MAX, Math.round(Number(ms) || 0)));

  function formatClock(seconds) {
    const safe = Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
    const total = Math.floor(safe + 0.0005);
    const mm = String(Math.floor(total / 60)).padStart(2, '0');
    const ss = String(total % 60).padStart(2, '0');
    return `${mm}:${ss}`;
  }
  const formatClockMs = (ms) => formatClock(ms / 1000);
  function formatSignedSeconds(ms) {
    const sign = ms >= 0 ? '+' : '−';
    return `${sign}${(Math.abs(ms) / 1000).toFixed(1)}s`;
  }

  // ---------- DOM references ----------
  const heroBtn = $('#compare-primary');
  const modeBtns = $$('[data-mode-btn]');
  const compareViews = $$('.compare-grid, [data-view="compare"]');
  const singleViews = $$('.single-stage, [data-view="single"]');
  const compareGrid = $('.compare-grid');
  const singleStage = $('.single-stage');
  const frameA = $('[data-frame="a"]');
  const frameB = $('[data-frame="b"]');
  const singleFrame = $('[data-frame="single"]');
  const clockA = $('[data-clock="a"]');
  const clockB = $('[data-clock="b"]');
  const transport = $('#transport');
  const transportLabel = $('#transport-label');
  const statusEl = $('#proof-status');
  const liveEl = $('#proof-live');
  const fallbackEl = $('#proof-fallback');
  const cutState = $('#cut-state');
  const cutStateText = $('#cut-state-text');
  const showCut = $('#show-cut');
  const readReport = $('#read-report');
  const sharedScrubber = $('#shared-scrubber');
  const sharedTrack = $('#shared-track');
  const clipScrubber = $('#clip-scrubber');
  const clipTrack = $('#clip-track');
  const singleLabel = $('#single-label');
  const singleFile = $('#single-file');
  const singleSourceLabel = $('#single-source-label');
  const singleCaption = $('#single-caption');
  const singlePoster = $('#single-poster');
  const singleClock = $('#single-clock');
  const singleDuration = $('#single-duration');

  // ---------- State ----------
  const state = {
    mode: 'compare', // 'compare' | 'demo' | 'bug'
    phase: 'idle', // idle | loading | playing | paused | frozen | cut-ready | ended | error | unavailable
    cut: false,
    offsetMs: OFFSET_MS,
    autoPausedThisRun: false,
    autoPauseEligible: false,
    runId: 0,
  };

  let compareLoaded = false;
  let compareLoading = null;
  let singleLoadedMode = null;
  let compareRaf = 0;
  let singleRaf = 0;
  let announceTimer = 0;

  // ---------- Video elements (created only with JavaScript) ----------
  function makeVideo(poster, label) {
    const v = document.createElement('video');
    v.className = 'clip-video';
    v.muted = true;
    v.defaultMuted = true;
    v.setAttribute('muted', '');
    v.playsInline = true;
    v.setAttribute('playsinline', '');
    v.preload = 'none';
    v.poster = poster || '';
    v.dataset.poster = poster || '';
    v.setAttribute('aria-label', label);
    v.tabIndex = -1;
    return v;
  }
  const videoA = makeVideo(POSTER_A, 'Attempt A source recording, muted. Source 00:07 to 00:10 shows the failed submit.');
  const videoB = makeVideo(POSTER_B, 'Attempt B source recording, muted. Source 00:25 to 00:28 shows the successful submit.');
  frameA.appendChild(videoA);
  frameB.appendChild(videoB);

  const singleVideo = makeVideo('', 'Sample exported clip, muted');
  singleFrame.appendChild(singleVideo);

  // ---------- Small helpers ----------
  function setTrackPos(track, pct) {
    const clamped = Math.max(0, Math.min(100, pct));
    track.style.setProperty('--pos', `${clamped.toFixed(4)}%`);
  }
  function announce(text) {
    if (!liveEl) return;
    liveEl.textContent = '';
    clearTimeout(announceTimer);
    announceTimer = setTimeout(() => {
      liveEl.textContent = text;
    }, 30);
  }
  function singleConfig(mode) {
    if (mode === 'demo') {
      const dur = DEMO_END_MS - DEMO_START_MS;
      return {
        src: DEMO_SRC,
        poster: POSTER_B,
        label: 'Clean demo',
        file: `demo.mp4 · ${Math.round(dur / 1000)}s`,
        source: `Output · B · source ${formatClockMs(DEMO_START_MS)}–${formatClockMs(DEMO_END_MS)}`,
        caption: '',
        durationMs: dur,
        alt: "Clean demo poster: attempt B at the end of the 14-second demo clip (source 00:28), showing “You're on the list.”",
        name: 'Clean demo',
      };
    }
    const dur = EVIDENCE_END_MS - EVIDENCE_START_MS;
    return {
      src: EVIDENCE_SRC,
      poster: POSTER_A,
      label: 'Bug clip',
      file: `evidence/attempt-a.mp4 · ${Math.round(dur / 1000)}s`,
      source: `Output · A · source ${formatClockMs(EVIDENCE_START_MS)}–${formatClockMs(EVIDENCE_END_MS)}`,
      caption: "Couldn't join",
      durationMs: dur,
      alt: "Bug clip poster: attempt A at source 00:10, showing “Couldn't join. Try again.”",
      name: 'Bug clip',
    };
  }

  // ---------- Readout rendering ----------
  function applySharedPosition(offsetMs) {
    const off = clampOffset(offsetMs);
    sharedScrubber.value = String(off);
    setTrackPos(sharedTrack, ((off - SHARED_MIN) / SHARED_SPAN) * 100);
    const aS = Math.max(0, (ANCHOR_A + off) / 1000);
    const bS = Math.max(0, (ANCHOR_B + off) / 1000);
    sharedScrubber.setAttribute(
      'aria-valuetext',
      `Shared ${off >= 0 ? '+' : '−'}${(Math.abs(off) / 1000).toFixed(1)} seconds: A ${formatClock(aS)}, B ${formatClock(bS)}`,
    );
  }
  function renderCompareFromOffset(offsetMs) {
    const off = clampOffset(offsetMs);
    state.offsetMs = off;
    clockA.textContent = formatClock((ANCHOR_A + off) / 1000);
    clockB.textContent = formatClock((ANCHOR_B + off) / 1000);
    clockA.dateTime = `PT${Math.max(0, (ANCHOR_A + off) / 1000).toFixed(1)}S`;
    clockB.dateTime = `PT${Math.max(0, (ANCHOR_B + off) / 1000).toFixed(1)}S`;
    applySharedPosition(off);
  }
  function renderCompareFromVideos() {
    const aSec = Number.isFinite(videoA.currentTime) ? videoA.currentTime : (ANCHOR_A + state.offsetMs) / 1000;
    const bSec = Number.isFinite(videoB.currentTime) ? videoB.currentTime : (ANCHOR_B + state.offsetMs) / 1000;
    const off = clampOffset(aSec * 1000 - ANCHOR_A);
    state.offsetMs = off;
    clockA.textContent = formatClock(aSec);
    clockB.textContent = formatClock(bSec);
    clockA.dateTime = `PT${Math.max(0, aSec).toFixed(1)}S`;
    clockB.dateTime = `PT${Math.max(0, bSec).toFixed(1)}S`;
    applySharedPosition(off);
  }
  function renderSingleTimes(tSec, durSec) {
    const t = Math.max(0, Math.min(durSec, Number.isFinite(tSec) ? tSec : 0));
    singleClock.textContent = formatClock(t);
    singleDuration.textContent = formatClock(durSec);
    clipScrubber.max = String(durSec);
    clipScrubber.value = String(t);
    setTrackPos(clipTrack, durSec > 0 ? (t / durSec) * 100 : 0);
    clipScrubber.setAttribute('aria-valuetext', `${formatClock(t)} of ${formatClock(durSec)}`);
  }
  function renderSingleFromTime(tSec) {
    const cfg = singleConfig(state.mode);
    renderSingleTimes(tSec, cfg.durationMs / 1000);
  }
  function renderSingleFromVideo() {
    const cfg = singleConfig(state.mode);
    const dur = cfg.durationMs / 1000;
    const t = Number.isFinite(singleVideo.currentTime) ? singleVideo.currentTime : 0;
    state.offsetMs = Math.round(Math.max(0, Math.min(dur, t)) * 1000);
    renderSingleTimes(t, dur);
  }

  function captionsShown() {
    if (state.mode === 'bug') return true;
    if (state.mode === 'demo') return false;
    if (state.phase === 'idle' || state.phase === 'error' || state.phase === 'unavailable') return true;
    return state.offsetMs >= OFFSET_MS;
  }
  function isHighlighted() {
    if (state.mode !== 'compare') return false;
    if (state.phase === 'frozen') return true;
    return state.phase === 'paused' && state.offsetMs >= OFFSET_MS;
  }
  function transportMeta() {
    const p = state.phase;
    if (p === 'loading') return { label: 'Loading…', state: 'play' };
    if (state.mode === 'compare') {
      if (p === 'playing') return { label: 'Pause', state: 'pause' };
      if (p === 'frozen' || p === 'paused') return { label: 'Continue', state: 'play' };
      if (p === 'ended') return { label: 'Replay both', state: 'play' };
      if (p === 'error' || p === 'unavailable') return { label: 'Try again', state: 'play' };
      return { label: 'Play both', state: 'play' };
    }
    if (p === 'playing') return { label: 'Pause', state: 'pause' };
    if (p === 'paused') return { label: 'Continue', state: 'play' };
    if (p === 'ended') return { label: 'Replay clip', state: 'play' };
    if (p === 'error' || p === 'unavailable') return { label: 'Try again', state: 'play' };
    return { label: 'Play', state: 'play' };
  }
  function cutStateLabel() {
    switch (state.phase) {
      case 'cut-ready':
        return 'Cut take · paused at the same submit action (shared 0s)';
      case 'frozen':
        return 'Cut take · paused at the first difference (shared +2s)';
      case 'playing':
        return 'Cut take · playing both attempts from the same submit action';
      case 'paused':
        return 'Cut take · failed take shown beside the clean take';
      case 'ended':
        return 'Cut take · reached the end of the shared range';
      default:
        return 'Cut take · failed A beside clean B';
    }
  }
  function statusMessage() {
    if (state.mode === 'compare') {
      switch (state.phase) {
        case 'idle':
          return 'Posters show both outcomes. Press play to replay from the same click.';
        case 'loading':
          return 'Loading the sample clips…';
        case 'playing':
          if (state.cut) return 'Cut take: playing both attempts from the same submit action.';
          if (state.autoPausedThisRun) return 'Playing both attempts past the first difference.';
          return 'Playing from one second before each submit.';
        case 'paused':
          return `Paused at shared ${formatSignedSeconds(state.offsetMs)}. Press Continue to keep both in sync.`;
        case 'frozen':
          return 'First difference at shared +2s. Continue to play past it, or use Replay both.';
        case 'cut-ready':
          return 'Cut take open: failed A on the left, clean B on the right, paused at the same submit action.';
        case 'ended':
          return 'End of the shared range (A 00:18, B 00:36). Replay both to run it again.';
        case 'error':
          return "Video couldn't load here. The posters, transcript and downloads still show both outcomes.";
        case 'unavailable':
          return 'The comparison clip is not available in this build yet. Posters, transcript and downloads still show both outcomes.';
        default:
          return '';
      }
    }
    const name = state.mode === 'demo' ? 'Clean demo' : 'Bug clip';
    switch (state.phase) {
      case 'loading':
        return `Loading ${name.toLowerCase()}…`;
      case 'playing':
        return state.mode === 'demo'
          ? 'Playing Clean demo · demo.mp4 · 14s · muted.'
          : 'Playing Bug clip · evidence/attempt-a.mp4 · 10s · muted.';
      case 'paused':
        return `Paused at ${formatClockMs(state.offsetMs)}. Press Continue to play.`;
      case 'ended':
        return state.mode === 'demo'
          ? 'Clean demo finished. Use Show the cut take to reveal the failed attempt beside it.'
          : 'Bug clip finished. Read the sample report for the timestamped details.';
      case 'error':
        return `${name} video couldn't load here. The poster frame and downloads remain available.`;
      case 'unavailable':
        return `${name} video is not available in this build yet. The poster frame and downloads remain available.`;
      default:
        return '';
    }
  }

  function updateUI() {
    proof.dataset.mode = state.mode;
    proof.dataset.phase = state.phase;
    proof.dataset.cut = String(state.cut);
    proof.dataset.captions = captionsShown() ? 'shown' : 'hidden';
    proof.dataset.highlight = String(isHighlighted());

    modeBtns.forEach((btn) => {
      btn.setAttribute('aria-pressed', String(btn.dataset.modeBtn === state.mode));
    });

    showCut.hidden = state.mode !== 'demo';
    readReport.hidden = state.mode !== 'bug';
    cutState.hidden = !state.cut;
    if (state.cut) cutStateText.textContent = cutStateLabel();

    const meta = transportMeta();
    transportLabel.textContent = meta.label;
    transport.dataset.transportState = meta.state;

    statusEl.textContent = statusMessage();
  }

  function setCut(enabled) {
    state.cut = Boolean(enabled);
    proof.dataset.cut = String(state.cut);
    cutState.hidden = !state.cut;
    if (state.cut) cutStateText.textContent = cutStateLabel();
  }

  function pauseAllVideos() {
    [videoA, videoB, singleVideo].forEach((v) => {
      try {
        v.pause();
      } catch {
        /* ignore */
      }
    });
  }
  function stopCompareRaf() {
    if (compareRaf) {
      cancelAnimationFrame(compareRaf);
      compareRaf = 0;
    }
  }
  function stopSingleRaf() {
    if (singleRaf) {
      cancelAnimationFrame(singleRaf);
      singleRaf = 0;
    }
  }
  function markCompareVideo(show) {
    [frameA, frameB].forEach((frame) => frame.classList.toggle('has-video', Boolean(show)));
  }

  // ---------- Mode / view switching ----------
  function applyMode(mode) {
    state.mode = mode;
    proof.dataset.mode = mode;
    const isCompare = mode === 'compare';
    compareViews.forEach((el) => {
      el.hidden = !isCompare;
    });
    singleViews.forEach((el) => {
      el.hidden = isCompare;
    });
    if (isCompare) {
      return;
    }
    const cfg = singleConfig(mode);
    singleLabel.textContent = cfg.label;
    singleFile.textContent = cfg.file;
    singleSourceLabel.textContent = cfg.source;
    singlePoster.src = cfg.poster || '';
    singlePoster.alt = cfg.alt;
    singleCaption.hidden = mode !== 'bug';
    singleCaption.textContent = "Couldn't join";
    singleVideo.poster = cfg.poster || '';
    singleVideo.dataset.poster = cfg.poster || '';
    singleVideo.dataset.loadedMode = '';
    singleFrame.classList.remove('has-video');
    clipScrubber.max = String(cfg.durationMs / 1000);
    clipScrubber.value = '0';
    setTrackPos(clipTrack, 0);
    singleClock.textContent = '00:00';
    singleDuration.textContent = formatClock(cfg.durationMs / 1000);
  }

  // ---------- Media loading helpers ----------
  function setVideoSource(video, src, poster) {
    const changed = video.dataset.loadedSrc !== src;
    if (poster !== undefined) {
      video.poster = poster || '';
      video.dataset.poster = poster || '';
    }
    if (changed) {
      video.dataset.loadedSrc = src;
      video.src = src;
      video.load();
    }
    return changed;
  }
  function resetVideoForRetry(video) {
    try {
      video.pause();
      video.removeAttribute('src');
      video.poster = video.dataset.poster || '';
      video.load();
    } catch {
      /* ignore */
    }
    delete video.dataset.loadedSrc;
  }
  function waitReady(video) {
    return new Promise((resolve, reject) => {
      if (video.error) {
        reject(video.error);
        return;
      }
      let settled = false;
      const cleanup = () => {
        video.removeEventListener('loadeddata', onOk);
        video.removeEventListener('canplay', onOk);
        video.removeEventListener('error', onErr);
        clearTimeout(timer);
      };
      const onOk = () => {
        if (settled) return;
        settled = true;
        cleanup();
        resolve();
      };
      const onErr = () => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(video.error || new Error('media error'));
      };
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(new Error('media timeout'));
      }, 10000);
      video.addEventListener('loadeddata', onOk);
      video.addEventListener('canplay', onOk);
      video.addEventListener('error', onErr);
    });
  }
  async function ensureReady(video, changed) {
    if (!changed && video.readyState >= 2 && !video.error) return;
    await waitReady(video);
  }
  function seekVideo(video, timeSec) {
    return new Promise((resolve) => {
      if (!video.dataset.loadedSrc) {
        resolve();
        return;
      }
      const target = Math.max(0, timeSec);
      if (!video.seeking && Math.abs(video.currentTime - target) < 0.008) {
        resolve();
        return;
      }
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        video.removeEventListener('seeked', finish);
        clearTimeout(timer);
        resolve();
      };
      const timer = setTimeout(finish, 2500);
      video.addEventListener('seeked', finish);
      try {
        video.currentTime = target;
      } catch {
        finish();
      }
    });
  }
  async function seekPair(offsetMs) {
    const off = clampOffset(offsetMs);
    await Promise.all([
      seekVideo(videoA, (ANCHOR_A + off) / 1000),
      seekVideo(videoB, (ANCHOR_B + off) / 1000),
    ]);
  }
  async function loadCompare() {
    if (compareLoaded) return;
    if (!SRC) {
      const err = new Error('unavailable');
      err.code = 'unavailable';
      throw err;
    }
    if (!compareLoading) {
      compareLoading = (async () => {
        try {
          const changedA = setVideoSource(videoA, SRC, POSTER_A);
          const changedB = setVideoSource(videoB, SRC, POSTER_B);
          await Promise.all([ensureReady(videoA, changedA), ensureReady(videoB, changedB)]);
          compareLoaded = true;
        } catch (err) {
          resetVideoForRetry(videoA);
          resetVideoForRetry(videoB);
          compareLoaded = false;
          compareLoading = null;
          throw err;
        }
      })();
    }
    try {
      await compareLoading;
    } catch (err) {
      compareLoading = null;
      throw err;
    }
    compareLoading = null;
  }
  async function loadSingle(mode) {
    const cfg = singleConfig(mode);
    if (!cfg.src) {
      const err = new Error('unavailable');
      err.code = 'unavailable';
      throw err;
    }
    const changed = setVideoSource(singleVideo, cfg.src, cfg.poster) || singleLoadedMode !== mode;
    try {
      await ensureReady(singleVideo, changed);
      singleLoadedMode = mode;
    } catch (err) {
      resetVideoForRetry(singleVideo);
      singleLoadedMode = null;
      throw err;
    }
  }

  // ---------- Failure handling ----------
  function failCompare(err) {
    state.runId += 1;
    stopCompareRaf();
    stopSingleRaf();
    pauseAllVideos();
    const unavailable = Boolean(err && err.code === 'unavailable');
    state.phase = unavailable ? 'unavailable' : 'error';
    if (!unavailable) {
      resetVideoForRetry(videoA);
      resetVideoForRetry(videoB);
      compareLoaded = false;
      compareLoading = null;
    }
    markCompareVideo(false);
    setCut(false);
    fallbackEl.hidden = false;
    fallbackEl.textContent = unavailable
      ? 'The comparison clip is not available in this build yet (sample assets pending sync). The poster frames, transcript and download links below still show both outcomes.'
      : "Video couldn't load here. The poster frames, transcript and download links below still show both outcomes.";
    updateUI();
    announce(fallbackEl.textContent);
  }
  function failSingle(err, mode) {
    state.runId += 1;
    stopSingleRaf();
    stopCompareRaf();
    pauseAllVideos();
    const unavailable = Boolean(err && err.code === 'unavailable');
    state.phase = unavailable ? 'unavailable' : 'error';
    if (!unavailable) {
      resetVideoForRetry(singleVideo);
      singleLoadedMode = null;
    }
    singleFrame.classList.remove('has-video');
    fallbackEl.hidden = false;
    const cfg = singleConfig(mode);
    fallbackEl.textContent = unavailable
      ? `The ${cfg.name.toLowerCase()} video is not available in this build yet (sample assets pending sync). The poster frame and download links below remain available.`
      : `${cfg.name} video couldn't load here. The poster frame, transcript and download links below remain available.`;
    updateUI();
    announce(fallbackEl.textContent);
  }

  videoA.addEventListener('error', () => {
    if (state.mode !== 'compare') return;
    if (!videoA.getAttribute('src')) return;
    if (state.phase === 'error' || state.phase === 'unavailable') return;
    if (['loading', 'playing', 'paused', 'frozen', 'cut-ready'].includes(state.phase)) {
      failCompare(new Error('media error'));
    }
  });
  videoB.addEventListener('error', () => {
    if (state.mode !== 'compare') return;
    if (!videoB.getAttribute('src')) return;
    if (state.phase === 'error' || state.phase === 'unavailable') return;
    if (['loading', 'playing', 'paused', 'frozen', 'cut-ready'].includes(state.phase)) {
      failCompare(new Error('media error'));
    }
  });
  [videoA, videoB].forEach((video) => {
    video.addEventListener('seeked', () => {
      if (state.mode !== 'compare' || state.phase === 'playing' || state.phase === 'loading') return;
      if (!videoA.dataset.loadedSrc) return;
      if (['paused', 'frozen', 'cut-ready'].includes(state.phase)) renderCompareFromVideos();
    });
  });
  singleVideo.addEventListener('error', () => {
    if (state.mode === 'compare') return;
    if (!singleVideo.getAttribute('src')) return;
    if (state.phase === 'error' || state.phase === 'unavailable') return;
    if (['loading', 'playing', 'paused'].includes(state.phase)) {
      failSingle(new Error('media error'), state.mode);
    }
  });
  singleVideo.addEventListener('seeked', () => {
    if (state.mode === 'compare' || state.phase === 'loading' || state.phase === 'playing') return;
    if (!singleVideo.dataset.loadedSrc) return;
    renderSingleFromVideo();
  });
  singleVideo.addEventListener('ended', () => {
    if (state.mode === 'compare') return;
    if (state.phase !== 'playing') return;
    stopSingleRaf();
    state.phase = 'ended';
    const cfg = singleConfig(state.mode);
    state.offsetMs = cfg.durationMs;
    renderSingleTimes(cfg.durationMs / 1000, cfg.durationMs / 1000);
    updateUI();
    announce(state.mode === 'demo' ? 'Clean demo finished.' : 'Bug clip finished. Read the sample report for the timestamped details.');
  });

  // ---------- Compare playback engine ----------
  function startCompareRaf() {
    if (compareRaf) cancelAnimationFrame(compareRaf);
    compareRaf = requestAnimationFrame(compareTick);
  }
  function compareTick() {
    compareRaf = 0;
    if (state.mode !== 'compare' || state.phase !== 'playing') return;
    const aMs = videoA.currentTime * 1000;
    const bMs = videoB.currentTime * 1000;

    // Keep the follower within 100 ms of the master clock (contract §4.4.7).
    if (videoA.readyState >= 2 && videoB.readyState >= 2) {
      const driftMs = bMs - (aMs + DELTA_MS);
      if (Math.abs(driftMs) > 100) {
        if (driftMs < 0) {
          try {
            videoB.currentTime = (aMs + DELTA_MS) / 1000;
          } catch {
            /* ignore */
          }
        } else {
          try {
            videoA.currentTime = Math.max(0, (bMs - DELTA_MS) / 1000);
          } catch {
            /* ignore */
          }
        }
      }
    }

    renderCompareFromVideos();

    if (
      state.autoPauseEligible &&
      aMs >= ANCHOR_A + OFFSET_MS - 12 &&
      bMs >= ANCHOR_B + OFFSET_MS - 12
    ) {
      freezeAtDifference();
      return;
    }

    const offA = clampOffset(aMs - ANCHOR_A);
    const offB = clampOffset(bMs - ANCHOR_B);
    const endReached =
      (offA >= SHARED_MAX - 20 && offB >= SHARED_MAX - 20) || (videoA.ended && videoB.ended);
    if (endReached) {
      finishCompare();
      return;
    }
    compareRaf = requestAnimationFrame(compareTick);
  }

  function freezeAtDifference() {
    stopCompareRaf();
    pauseAllVideos();
    videoA.currentTime = (ANCHOR_A + OFFSET_MS) / 1000;
    videoB.currentTime = (ANCHOR_B + OFFSET_MS) / 1000;
    state.offsetMs = OFFSET_MS;
    state.autoPausedThisRun = true;
    state.autoPauseEligible = false;
    state.phase = 'frozen';
    if (heroBtn) heroBtn.textContent = 'Replay both';
    renderCompareFromVideos();
    updateUI();
    announce(
      "Paused at the first difference. A at 00:10 shows “Couldn't join”; B at 00:28 shows “You're on the list.”",
    );
  }

  function finishCompare() {
    stopCompareRaf();
    pauseAllVideos();
    state.autoPauseEligible = false;
    state.phase = 'ended';
    state.offsetMs = SHARED_MAX;
    renderCompareFromOffset(SHARED_MAX);
    updateUI();
    announce('Comparison finished at the end of the shared range.');
  }

  function pauseCompareManual() {
    state.runId += 1;
    stopCompareRaf();
    pauseAllVideos();
    state.phase = 'paused';
    state.autoPauseEligible = false;
    state.offsetMs = clampOffset(videoA.currentTime * 1000 - ANCHOR_A);
    renderCompareFromVideos();
    updateUI();
  }

  async function startCompareReplay({ from = SHARED_MIN } = {}) {
    stopCompareRaf();
    stopSingleRaf();
    pauseAllVideos();
    const run = ++state.runId;
    setCut(false);
    applyMode('compare');
    const startOffset = clampOffset(from);
    state.offsetMs = startOffset;
    state.phase = 'loading';
    state.autoPauseEligible = false;
    fallbackEl.hidden = true;
    fallbackEl.textContent = '';
    renderCompareFromOffset(startOffset);
    updateUI();
    try {
      await loadCompare();
      if (run !== state.runId) return;
      markCompareVideo(true);
      await seekPair(startOffset);
      if (run !== state.runId) return;
      state.autoPausedThisRun = false;
      state.autoPauseEligible = startOffset < OFFSET_MS;
      state.phase = 'playing';
      updateUI();
      renderCompareFromVideos();
      try {
        await Promise.all([videoA.play(), videoB.play()]);
      } catch (err) {
        if (run !== state.runId) return;
        pauseAllVideos();
        state.phase = 'paused';
        updateUI();
        if (err && err.name === 'NotAllowedError') {
          statusEl.textContent = 'Playback was blocked by the browser. Press Continue to start both takes.';
          announce('Playback was blocked by the browser. Press Continue to start both takes.');
        } else {
          failCompare(err);
        }
        return;
      }
      if (run !== state.runId) {
        pauseAllVideos();
        return;
      }
      startCompareRaf();
    } catch (err) {
      if (run !== state.runId) return;
      failCompare(err);
    }
  }

  async function resumeCompare() {
    stopCompareRaf();
    stopSingleRaf();
    const run = ++state.runId;
    const startOffset = clampOffset(state.offsetMs);
    state.offsetMs = startOffset;
    state.phase = 'loading';
    fallbackEl.hidden = true;
    fallbackEl.textContent = '';
    updateUI();
    try {
      await loadCompare();
      if (run !== state.runId) return;
      markCompareVideo(true);
      await seekPair(startOffset);
      if (run !== state.runId) return;
      state.autoPauseEligible = !state.autoPausedThisRun && startOffset < OFFSET_MS;
      state.phase = 'playing';
      updateUI();
      renderCompareFromVideos();
      try {
        await Promise.all([videoA.play(), videoB.play()]);
      } catch (err) {
        if (run !== state.runId) return;
        pauseAllVideos();
        state.phase = 'paused';
        updateUI();
        if (err && err.name === 'NotAllowedError') {
          statusEl.textContent = 'Playback was blocked by the browser. Press Continue to start both takes.';
          announce('Playback was blocked by the browser. Press Continue to start both takes.');
        } else {
          failCompare(err);
        }
        return;
      }
      if (run !== state.runId) {
        pauseAllVideos();
        return;
      }
      startCompareRaf();
    } catch (err) {
      if (run === state.runId) failCompare(err);
    }
  }

  async function openCutTake() {
    stopCompareRaf();
    stopSingleRaf();
    pauseAllVideos();
    const run = ++state.runId;
    applyMode('compare');
    setCut(true);
    state.offsetMs = 0;
    state.phase = 'loading';
    state.autoPauseEligible = false;
    fallbackEl.hidden = true;
    fallbackEl.textContent = '';
    renderCompareFromOffset(0);
    updateUI();
    try {
      await loadCompare();
      if (run !== state.runId) return;
      markCompareVideo(true);
      await seekPair(0);
      if (run !== state.runId) return;
      state.autoPausedThisRun = false;
      state.autoPauseEligible = false;
      state.phase = 'cut-ready';
      renderCompareFromVideos();
      updateUI();
      announce('Cut take opened at the same submit action, paused. Press Play both to continue to the difference.');
    } catch (err) {
      if (run === state.runId) failCompare(err);
    }
  }

  async function handleScrub(targetOffset) {
    stopCompareRaf();
    stopSingleRaf();
    pauseAllVideos();
    const run = ++state.runId;
    const target = clampOffset(targetOffset);
    state.offsetMs = target;
    state.phase = 'paused';
    state.autoPauseEligible = false;
    if (state.cut && target !== 0) setCut(false);
    renderCompareFromOffset(target);
    updateUI();
    try {
      await loadCompare();
      if (run !== state.runId) return;
      markCompareVideo(true);
      await seekPair(target);
      if (run !== state.runId) return;
      renderCompareFromVideos();
      updateUI();
    } catch (err) {
      if (run === state.runId) failCompare(err);
    }
  }

  // ---------- Single-clip playback engine ----------
  function startSingleRaf() {
    if (singleRaf) cancelAnimationFrame(singleRaf);
    singleRaf = requestAnimationFrame(singleTick);
  }
  function singleTick() {
    singleRaf = 0;
    if (state.mode === 'compare' || state.phase !== 'playing') return;
    renderSingleFromVideo();
    if (!singleVideo.ended) singleRaf = requestAnimationFrame(singleTick);
  }

  async function selectSingle(mode, { autoplay = true, startMs = 0, notice = null } = {}) {
    stopCompareRaf();
    stopSingleRaf();
    pauseAllVideos();
    const run = ++state.runId;
    setCut(false);
    applyMode(mode);
    const cfg = singleConfig(mode);
    const targetMs = Math.max(0, Math.min(cfg.durationMs, Math.round(Number(startMs) || 0)));
    state.offsetMs = targetMs;
    state.phase = 'loading';
    state.autoPauseEligible = false;
    fallbackEl.hidden = true;
    fallbackEl.textContent = '';
    renderSingleTimes(targetMs / 1000, cfg.durationMs / 1000);
    updateUI();
    try {
      await loadSingle(mode);
      if (run !== state.runId) return;
      singleFrame.classList.add('has-video');
      await seekVideo(singleVideo, targetMs / 1000);
      if (run !== state.runId) return;
      renderSingleFromVideo();
      if (!autoplay) {
        state.phase = 'paused';
        state.offsetMs = Math.round(singleVideo.currentTime * 1000);
        renderSingleFromVideo();
        updateUI();
        if (notice) {
          statusEl.textContent = notice;
          announce(notice);
        }
        return;
      }
      state.phase = 'playing';
      updateUI();
      try {
        await singleVideo.play();
      } catch (err) {
        if (run !== state.runId) return;
        singleVideo.pause();
        state.phase = 'paused';
        updateUI();
        if (err && err.name === 'NotAllowedError') {
          statusEl.textContent = 'Playback was blocked by the browser. Press Continue to start the clip.';
          announce('Playback was blocked by the browser. Press Continue to start the clip.');
        } else {
          failSingle(err, mode);
        }
        return;
      }
      if (run !== state.runId) {
        singleVideo.pause();
        return;
      }
      startSingleRaf();
    } catch (err) {
      if (run === state.runId) failSingle(err, mode);
    }
  }

  async function resumeSingle({ restart = false } = {}) {
    if (state.mode === 'compare') return;
    stopSingleRaf();
    stopCompareRaf();
    const mode = state.mode;
    const cfg = singleConfig(mode);
    const run = ++state.runId;
    const startMs = restart ? 0 : Math.max(0, Math.min(cfg.durationMs, Math.round(state.offsetMs)));
    state.phase = 'loading';
    fallbackEl.hidden = true;
    fallbackEl.textContent = '';
    updateUI();
    try {
      await loadSingle(mode);
      if (run !== state.runId) return;
      singleFrame.classList.add('has-video');
      await seekVideo(singleVideo, startMs / 1000);
      if (run !== state.runId) return;
      state.offsetMs = Math.round(singleVideo.currentTime * 1000);
      renderSingleFromVideo();
      state.phase = 'playing';
      updateUI();
      try {
        await singleVideo.play();
      } catch (err) {
        if (run !== state.runId) return;
        singleVideo.pause();
        state.phase = 'paused';
        updateUI();
        if (err && err.name === 'NotAllowedError') {
          statusEl.textContent = 'Playback was blocked by the browser. Press Continue to start the clip.';
          announce('Playback was blocked by the browser. Press Continue to start the clip.');
        } else {
          failSingle(err, mode);
        }
        return;
      }
      if (run !== state.runId) {
        singleVideo.pause();
        return;
      }
      startSingleRaf();
    } catch (err) {
      if (run === state.runId) failSingle(err, mode);
    }
  }

  function pauseSingleManual() {
    state.runId += 1;
    stopSingleRaf();
    singleVideo.pause();
    state.phase = 'paused';
    state.offsetMs = Math.round(singleVideo.currentTime * 1000);
    renderSingleFromVideo();
    updateUI();
  }

  // ---------- Control handlers ----------
  if (heroBtn) {
    heroBtn.addEventListener('click', () => {
      // The replay always begins one second before each submit (shared -1s).
      startCompareReplay({ from: -1000 });
    });
  }
  modeBtns.forEach((btn) => {
    btn.addEventListener('click', () => {
      const mode = btn.dataset.modeBtn;
      if (mode === 'compare') {
        startCompareReplay({ from: -1000 });
      } else {
        selectSingle(mode, { autoplay: true });
      }
    });
  });
  showCut.addEventListener('click', () => openCutTake());
  transport.addEventListener('click', () => {
    if (state.mode === 'compare') {
      switch (state.phase) {
        case 'playing':
          pauseCompareManual();
          break;
        case 'frozen':
        case 'paused':
        case 'cut-ready':
          resumeCompare();
          break;
        case 'ended':
          startCompareReplay({ from: -1000 });
          break;
        case 'error':
        case 'unavailable':
          startCompareReplay({ from: -1000 });
          break;
        case 'loading':
          break;
        default:
          startCompareReplay({ from: -1000 });
      }
    } else if (state.phase === 'playing') {
      pauseSingleManual();
    } else if (state.phase === 'ended') {
      resumeSingle({ restart: true });
    } else if (state.phase === 'error' || state.phase === 'unavailable') {
      selectSingle(state.mode, { autoplay: true });
    } else if (state.phase === 'paused') {
      resumeSingle({ restart: false });
    } else if (state.phase === 'loading') {
      // ignore double clicks while loading
    } else {
      selectSingle(state.mode, { autoplay: true });
    }
  });

  sharedScrubber.addEventListener('input', () => {
    if (state.mode !== 'compare') return;
    handleScrub(Number(sharedScrubber.value));
  });
  clipScrubber.addEventListener('input', () => {
    if (state.mode === 'compare') return;
    const mode = state.mode;
    const cfg = singleConfig(mode);
    const t = Math.max(0, Math.min(cfg.durationMs / 1000, Number(clipScrubber.value) || 0));
    if (singleLoadedMode !== mode || !singleVideo.dataset.loadedSrc) {
      selectSingle(mode, { autoplay: false, startMs: Math.round(t * 1000) });
      return;
    }
    stopSingleRaf();
    stopCompareRaf();
    singleVideo.pause();
    const run = ++state.runId;
    state.phase = 'paused';
    state.offsetMs = Math.round(t * 1000);
    renderSingleTimes(t, cfg.durationMs / 1000);
    updateUI();
    seekVideo(singleVideo, t).then(() => {
      if (run !== state.runId || state.mode !== mode || state.phase !== 'paused') return;
      state.offsetMs = Math.round(singleVideo.currentTime * 1000);
      renderSingleFromVideo();
      updateUI();
    });
  });

  // ---------- Progress-driven controls and state sync ----------
  function initQueryJump() {
    $$('[data-jump-time]').forEach((link) => {
      link.addEventListener('click', (event) => {
        const timeMs = Number(link.dataset.jumpTime);
        if (!Number.isFinite(timeMs)) return;
        event.preventDefault();
        const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        proof.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' });
        if (timeMs >= EVIDENCE_START_MS && timeMs <= EVIDENCE_END_MS) {
          const clipMs = Math.min(EVIDENCE_END_MS - EVIDENCE_START_MS, timeMs - EVIDENCE_START_MS);
          selectSingle('bug', {
            autoplay: false,
            startMs: clipMs,
            notice: `Bug clip opened at source ${formatClockMs(timeMs)}, paused on the matching frame. Press Continue to play the 10s clip.`,
          });
        } else {
          const off = clampOffset(timeMs - ANCHOR_A);
          handleScrub(off);
        }
        if (window.history && typeof window.history.replaceState === 'function') {
          try {
            window.history.replaceState(null, '', '#proof');
          } catch {
            /* ignore */
          }
        }
      });
    });
  }

  function initCopyQuery() {
    const button = $('#copy-query');
    const codeEl = $('#query-text');
    const feedback = $('#copy-feedback');
    const labelEl = $('#copy-query-label');
    if (!button || !codeEl || !feedback || !labelEl) return;
    let resetTimer = 0;

    async function writeClipboard(text) {
      if (navigator.clipboard && window.isSecureContext) {
        try {
          await navigator.clipboard.writeText(text);
          return true;
        } catch {
          /* fall through to legacy path */
        }
      }
      try {
        const area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.top = '-1000px';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        const ok = typeof document.execCommand === 'function' && document.execCommand('copy');
        area.remove();
        if (ok) return true;
      } catch {
        /* fall through to selection */
      }
      try {
        const range = document.createRange();
        range.selectNodeContents(codeEl);
        const selection = window.getSelection();
        if (selection) {
          selection.removeAllRanges();
          selection.addRange(range);
        }
      } catch {
        /* ignore */
      }
      return false;
    }

    button.addEventListener('click', async () => {
      const text = codeEl.textContent || '';
      button.disabled = true;
      const ok = await writeClipboard(text);
      button.disabled = false;
      clearTimeout(resetTimer);
      if (ok) {
        button.dataset.copied = 'true';
        labelEl.textContent = 'Copied';
        feedback.classList.remove('is-error');
        feedback.textContent = 'Copied: query copied to clipboard.';
        resetTimer = setTimeout(() => {
          button.dataset.copied = 'false';
          labelEl.textContent = 'Copy query';
        }, 2400);
      } else {
        feedback.classList.add('is-error');
        feedback.textContent = 'Copy unavailable — the query text is selected. Press Ctrl+C (or ⌘C) to copy.';
      }
    });
  }

  function initFilmstrip() {
    const strip = $('#filmstrip');
    const buttons = $$('.chip-btn[data-highlight]');
    if (!strip || !buttons.length) return;
    const rows = $$('.file-row');
    const apply = (which) => {
      strip.dataset.highlight = which;
      buttons.forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.highlight === which)));
      rows.forEach((row) => row.classList.toggle('is-active', row.dataset.fileRow === which));
    };
    buttons.forEach((btn) => btn.addEventListener('click', () => apply(btn.dataset.highlight)));
    apply(strip.dataset.highlight || 'demo');
  }

  function initTabs() {
    const tabs = $$('.tab[role="tab"]');
    if (!tabs.length) return;
    const panels = new Map();
    tabs.forEach((tab) => {
      const panel = document.getElementById(tab.getAttribute('aria-controls'));
      if (panel) panels.set(tab, panel);
    });
    const activate = (active, focus) => {
      tabs.forEach((tab) => {
        const selected = tab === active;
        tab.setAttribute('aria-selected', String(selected));
        tab.tabIndex = selected ? 0 : -1;
        const panel = panels.get(tab);
        if (panel) panel.hidden = !selected;
      });
      if (focus) active.focus();
    };
    tabs.forEach((tab, index) => {
      tab.addEventListener('click', () => activate(tab, false));
      tab.addEventListener('keydown', (event) => {
        let next = null;
        if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = tabs[(index + 1) % tabs.length];
        else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = tabs[(index - 1 + tabs.length) % tabs.length];
        else if (event.key === 'Home') next = tabs[0];
        else if (event.key === 'End') next = tabs[tabs.length - 1];
        if (next) {
          event.preventDefault();
          activate(next, true);
        }
      });
    });
    activate(tabs[0], false);
  }

  function initLightbox() {
    const dialog = $('#lightbox');
    const image = $('#lightbox-img');
    const title = $('#lightbox-title');
    const meta = $('#lightbox-meta');
    const close = $('#lightbox-close');
    if (!dialog || !image || !title || !meta) return;
    const copy = {
      a: {
        title: 'A / Failed · source 00:10',
        meta: "Attempt A at 00:10: “Couldn't join. Try again.” Full-frame poster from the staged waitlist capture.",
      },
      b: {
        title: 'B / Worked · source 00:28',
        meta: "Attempt B at 00:28: “You're on the list.” Full-frame poster from the staged waitlist capture.",
      },
    };
    $$('.expand-link[data-expand]').forEach((link) => {
      link.addEventListener('click', (event) => {
        if (typeof dialog.showModal !== 'function') return; // let the link open the image in a new tab
        event.preventDefault();
        const key = link.dataset.expand;
        const img = key === 'a' ? $('[data-poster="a"]') : $('[data-poster="b"]');
        if (!img) return;
        image.src = img.currentSrc || img.src;
        image.alt = img.alt;
        image.width = img.naturalWidth || Number(img.getAttribute('width')) || 1280;
        image.height = img.naturalHeight || Number(img.getAttribute('height')) || 720;
        title.textContent = copy[key].title;
        meta.textContent = copy[key].meta;
        dialog.showModal();
      });
    });
    if (close) close.addEventListener('click', () => dialog.close());
    dialog.addEventListener('click', (event) => {
      if (event.target === dialog) dialog.close();
    });
  }

  // ---------- Initial paint with JS: keep posters, clocks 00:10/00:28 ----------
  applyMode('compare');
  updateUI();
  initFilmstrip();
  initTabs();
  initCopyQuery();
  initQueryJump();
  initLightbox();
})();
