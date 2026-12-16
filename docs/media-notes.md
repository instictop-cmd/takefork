# Media layer notes (Agent B)

Package: `src/takefork/media/`. No network, no API key, argv-only FFmpeg/ffprobe
with `-protocol_whitelist file` and bounded timeouts. Exports always render from
the original recording, never from the review proxy.

## Public API

| Call | Returns | Notes |
|---|---|---|
| `probe_media(path)` | `ProbeResult` | ffprobe metadata + actual first-frame decode + streaming SHA-256. Displayed width/height have rotation applied. `rotation` is clockwise degrees (0/90/180/270) to display raw frames. `playback_direct` is a browser H.264/AAC/MP4 or VP8/VP9/AV1/Opus/WebM heuristic (yuv420p). |
| `media_details(path)` | `MediaDetails` | Cached raw details (dims, SAR, fps, pix_fmt, stream index) used internally. |
| `sample_media(media_path, duration_ms, included_spans, max_requests, concurrency=2)` | `SamplingResult` | Local adaptive pass + budgeted window packing; see below. |
| `pack_windows(candidates, included_spans, duration_ms, max_requests, ...)` | `PackingResult` | Pure window packer for tests; includes `windows`, `unscanned_spans`, `planned_requests`, `refinement_reserve`, `refinement_estimate`, `warning`. |
| `extract_frame_jpeg(media_path, pts_ms, max_width=None, quality=85, *, width=None)` | `bytes` | Nearest-frame JPEG; ties choose the earlier frame; past-the-end clamps to last frame; rotation applied; `width` accepted as alias for service adapters. |
| `extract_frame_jpeg_file(media_path, pts_ms, destination, *, max_width=None, quality=85, overwrite=False)` | `Path` | Atomic file variant. |
| `frame_timeline(path)` / `frame_pts_ms(path)` / `frame_pts_nearest/at_or_before/at_or_after` | timeline / list / int | Decoded frame PTS normalized to integer ms relative to the first displayed frame; native `time_base` retained. Real timestamps for VFR. |
| `make_review_proxy(original, dest, probe=None, *, overwrite=True, max_long_side=1920)` | `Path` | Silent H.264 yuv420p faststart MP4, rotation applied, VFR timing preserved, temp+probe+atomic publish. |
| `needs_review_proxy(probe)` | `bool` | True when `not playback_direct` or `audio_present` (v0.1 previews are silent). |
| `render_clip(original, start_ms, end_ms, destination, *, overwrite=False, probe=None)` | `RenderedClip` | Frame-accurate `[start_ms,end_ms)` silent H.264/yuv420p/faststart MP4 from the original; atomic temp publish; refuses collisions. |
| `manifest_from_review(review, *, outputs=None)` | `PortableManifest` | `outputs=None` derives from enabled `review.demo` + `review.evidence`; an explicit list (including `[]`) is used as-is. Pair is recommended (fallback first). Canonical sample equals `examples/sample/manifest.json`. |
| `build_report(task, success_cue, review, manifest, **context)` | `str` | Deterministic Markdown report; `Cause unknown.` on its own line; safe relative links; no timestamps/absolute paths. |
| `ensure_free_space(path, required_bytes)` | `int` free bytes | Raises `InsufficientSpaceError` when short. |
| `find_ffmpeg()`, `find_ffprobe()`, `require_ffmpeg()`, `require_ffprobe()` | str / None | `TAKEFORK_FFMPEG`/`TAKEFORK_FFPROBE` override discovery. |

`takefork.media` re-exports the public calls. `takefork.media.sampling` also
re-exports `extract_frame_jpeg` (provider pipeline import) and aliases
`plan_sampling`/`sample_and_plan`/`build_sampling`/`run_sampler`/`sample_local`
to `sample_media` for legacy discovery. `takefork.media.manifest` exports
`build_manifest`/`build_portable_manifest`. `takefork.media.export` exports
`render_export_clip`/`render_output`.

Errors (all in `media/errors.py`, with `.code` and sanitized `.message`):
`MediaError`, `DependencyError`, `UnsupportedMediaError`, `CorruptMediaError`,
`SourceNotFoundError`, `InvalidMediaRequestError`, `RenderError`,
`CollisionError`, `InsufficientSpaceError`, `UnsafeOutputPathError`.

## Sampling and packing behaviour

- One FFmpeg decode pass per recording: low-res grayscale probes (long side
  160 px) selected at ~4 Hz (`>=250 ms` apart) with the included spans applied
  inside the FFmpeg `select` expression, then re-checked after PTS
  normalization. Excluded frames are never measured, hashed or returned.
- Frame PTS come from FFmpeg `showinfo` and are normalized relative to the
  first displayed video frame, compensating for container `start_time` and
  delayed video streams.
- Per included span: rolling median of the previous 8 probes (~2 s); normalized
  global (`coarse_change`) and max 8x8-tile (`tile_change`) differences.
  Thresholds: `COARSE_CHANGE_THRESHOLD=0.02`, `TILE_CHANGE_THRESHOLD=0.08`.
- Retention reasons: `initial`, `span_start`, `span_end`, `change`,
  `pre_change`, `periodic`. Every meaningful change keeps the preceding probe;
  periodic coverage keeps selected frames <=2 s apart (`PERIODIC_TARGET_MS=1700`
  with ~250-330 ms probe spacing). Candidates carry `phash` (16-hex DCT pHash
  computed locally with OpenCV), `frame_hash` (SHA-256 of the low-res probe),
  and change metrics.
- Dedupe: a change frame is dropped when within `DEDUPE_NEIGHBORHOOD_MS=2000`
  of a retained frame it has pHash Hamming distance <=24 and 16x16 thumbnail
  mean difference <=0.012. Periodic/boundary frames are always retained, so
  an identical screen returning later still signals a retry. Cursor-only motion
  triggers tile changes but is deduped against recent retained frames.
- Packing: base segments tile each included span in <=6000 ms chunks; windows
  hold <=6 frames. Dense segments split into multiple windows when the budget
  allows, else downsample to six evenly spaced frames (first/last kept).
  `reserve=floor(max_requests*0.2)` (cap 1 reserves 0); `main_budget=cap-reserve`;
  `planned_requests <= main_budget`. When full coverage cannot fit, the earliest
  segments are kept, uncovered included time is in `unscanned_spans`, and
  `warning` explains the shortfall. `refinement_estimate=min(reserve, planned_requests)`.
- `SamplingResult.candidates` holds all locally retained candidates;
  `total_candidate_frames == len(candidates)`. Planned windows are in `windows`.
- `concurrency` defaults to 2; it is accepted for provider planning parity; the
  local pass is a single bounded decode (600 s timeout).

## Export / proxy accuracy

- Export uses a bounded pre-roll seek then `trim` + `setpts=PTS-STARTPTS` in
  the filter graph, matching the half-up millisecond boundary rule, with
  `-fps_mode passthrough` and `-bf 0` so VFR timestamps and final frame
  durations survive re-encoding. Output is re-encoded (never keyframe copy).
- Rotation is autorotated and removed from output metadata; SAR normalized;
  odd dimensions padded by one pixel. Audio/subtitles/data and metadata are
  stripped.
- Final output is probed: codec/container/audio/rotation/dimensions/duration
  (tolerance `max(one source frame, 50 ms)`); VFR tolerance uses the largest
  overlapping frame span. Published via temp file + atomic replace/link; all
  failures clean temp files.
- Proxy uses the same silent H.264 yuv420p faststart settings, `-bf 0`,
  `-fps_mode passthrough`, `-g 60`, CRF 22, optional downscale to 1920 long
  side.

## Known limitations

- Rotation is reported as normalized quarter-turns (nearest 90°) for the
  integer `ProbeResult.rotation`; arbitrary display matrices are approximated
  in metadata while FFmpeg still autorotates frames.
- Duration is the container duration normalized to the first displayed frame
  (Matroska/WebM offsets are corrected); a 15-minute 1080p probe/frame-timeline
  enumeration decodes the full frame list, so heavy callers should reuse cached
  `probe_media`/`frame_timeline` results. Sampling itself decodes once
  (measured ~4.2 s on a synthetic 15-minute low-res clip; 74 media tests run in
  ~13 s).
- pHash/threshold heuristics are local-pass heuristics; unusual UI transitions
  can be deduped or over-retained and remain candidates for review.
- Exports require the range to lie within `ProbeResult.duration_ms`; included
  spans/gap validation before rendering is the service's responsibility.
- Audio is intentionally omitted from all outputs in v0.1.
