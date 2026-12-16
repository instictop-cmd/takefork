"""Deterministic Markdown report builder for reviewed exports.

``build_report(task, success_cue, review, manifest)`` produces a polished,
stable Markdown report for a TakeFork export.  It contains no volatile
timestamps, absolute paths, secrets or raw model scores, and every user or
fixture string is escaped for Markdown.

Required content (PRD section 4.7):

* title, provenance (sample replay vs live vs manual corrections), task and
  expected result (success cue);
* observed results with source action / outcome timestamps;
* output clip table with relative, URL-safe Markdown links;
* comparison reference: left/right attempts, shared offset, source clocks at
  the difference, captions, first observed difference, match evidence and
  uncertainty;
* analysis coverage including unscanned spans;
* manual corrections listed separately from model outputs;
* an exact standalone line ``Cause unknown.``.

The builder never infers backend exceptions, user intent or HTTP status.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from takefork.core.models import (
    AnalysisStatus,
    Attempt,
    Mode,
    Origin,
    OutputSpec,
    Pair,
    PortableManifest,
    ReviewState,
    ReviewStatus,
    TimeRange,
)

from .errors import InvalidMediaRequestError
from .manifest import manifest_from_review, validate_output_relpath
from .spans import subtract_spans

# Characters that could start Markdown/HTML constructs when escaped with '\'.
_MD_SPECIAL = set("\\`*_{}[]<>|")


def md_escape(value: object) -> str:
    """Escape text for inline Markdown (tables, list items, paragraphs)."""
    text = "" if value is None else str(value)
    text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    out: list[str] = []
    for char in text:
        if char in _MD_SPECIAL:
            out.append("\\" + char)
        else:
            out.append(char)
    return "".join(out)


def _safe_id_text(value: object) -> str:
    text = "" if value is None else str(value)
    if text and all(ch.isalnum() or ch in "._-" for ch in text):
        return f"`{text}`"
    return md_escape(text)


def format_timecode(ms: int) -> str:
    """Format milliseconds as ``MM:SS.mmm`` (or ``H:MM:SS.mmm`` past an hour)."""
    value = int(ms)
    sign = "-" if value < 0 else ""
    value = abs(value)
    hours, remainder = divmod(value, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    if hours:
        return f"{sign}{hours}:{minutes:02d}:{seconds:02d}.{millis:03d}"
    return f"{sign}{minutes:02d}:{seconds:02d}.{millis:03d}"


def format_ms(value: int) -> str:
    """Format a timestamp with both timecode and raw milliseconds."""
    return f"{format_timecode(value)} ({int(value)} ms)"


def format_range(start_ms: int, end_ms: int) -> str:
    """Format a half-open source range with timecodes and raw milliseconds."""
    return (
        f"{format_timecode(start_ms)}–{format_timecode(end_ms)} "
        f"({int(start_ms)}–{int(end_ms)} ms)"
    )


def format_offset(offset_ms: int) -> str:
    """Format an action-relative shared offset, e.g. ``+2.000 s (2000 ms)``."""
    value = int(offset_ms)
    sign = "+" if value >= 0 else "-"
    seconds = abs(value) / 1000.0
    return f"{sign}{seconds:.3f} s ({value} ms)"


def _format_offset_short(offset_ms: int) -> str:
    value = int(offset_ms)
    sign = "+" if value >= 0 else "-"
    return f"{sign}{abs(value) / 1000.0:.3f} s"


def _safe_href(relpath: str) -> str:
    """Percent-encode a relative path for a Markdown link target."""
    return "/".join(quote(part, safe="-._~") for part in relpath.split("/"))


def markdown_link(relpath: str, label: str | None = None) -> str:
    """Return a safe relative Markdown link with escaped label text.

    Traversal or absolute paths are rejected; ``|``, brackets, spaces and
    other URL-reserved characters are percent-encoded in the target and
    Markdown-escaped in the label.
    """
    safe_path = validate_output_relpath(relpath)
    text = md_escape(safe_path if label is None else label)
    return f"[{text}]({_safe_href(safe_path)})"


def _span_list_text(spans: list[TimeRange]) -> str:
    if not spans:
        return "None"
    ordered = sorted(spans, key=lambda span: (span.start_ms, span.end_ms))
    return "; ".join(format_range(span.start_ms, span.end_ms) for span in ordered)


def _looks_like_review(value: object) -> bool:
    return isinstance(value, ReviewState) or (
        not isinstance(value, (str, bytes, int, float, bool, Path))
        and hasattr(value, "attempts")
        and hasattr(value, "project")
    )


def _sample_default_task_cue() -> tuple[str | None, str | None]:
    """Best-effort canonical task/cue when a compatibility caller omits them."""
    try:
        from takefork import paths

        meta_path = paths.sample_data_dir() / "sample_meta.json"
        with open(meta_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            task = data.get("task")
            cue = data.get("success_cue")
            return (
                task.strip() if isinstance(task, str) and task.strip() else None,
                cue.strip() if isinstance(cue, str) and cue.strip() else None,
            )
    except Exception:  # noqa: BLE001 - optional fallback only
        pass
    return None, None


def _mode_label(review: ReviewState) -> str:
    if review.mode == Mode.SAMPLE or review.origin == Origin.SAMPLE_HAND_LABELED:
        return "Sample replay (hand-labeled fixture; no provider calls)"
    if review.origin == Origin.LIVE_GEMINI:
        return "Live analysis (Gemini Decisions model outputs)"
    return "Manual review (live recording; user-supplied decisions)"


def _origin_label(review: ReviewState) -> str:
    if review.origin == Origin.SAMPLE_HAND_LABELED:
        return "`sample_hand_labeled` — hand-labeled sample values; no model was called"
    if review.origin == Origin.LIVE_GEMINI:
        return "`live_gemini` — observations from real Gemini Decisions calls"
    return "`manual` — user-supplied review decisions"


def _attempt_source_label(attempt: Attempt) -> str:
    if attempt.manual or attempt.origin == Origin.MANUAL:
        return "Manual correction"
    if attempt.origin == Origin.SAMPLE_HAND_LABELED:
        return "Hand-labeled sample"
    return "Gemini model output"


def _attempt_status_label(attempt: Attempt) -> str:
    status = attempt.review_status
    if isinstance(status, ReviewStatus):
        status_text = status.value
    else:
        status_text = str(status)
    if status_text == ReviewStatus.NEEDS_REVIEW.value and attempt.review_reason:
        return f"needs review — {md_escape(attempt.review_reason)}"
    return md_escape(status_text)


def _attempt_anchor_text(attempt: Attempt | None) -> str:
    if attempt is None:
        return "attempt not found"
    if attempt.anchor_ms is None:
        return "Not marked"
    return format_ms(attempt.anchor_ms)


def _attempt_outcome_text(attempt: Attempt | None) -> str:
    if attempt is None:
        return "attempt not found"
    if attempt.outcome_ms is None:
        return "Not recorded"
    return format_ms(attempt.outcome_ms)


def _outcome_value(attempt: Attempt | None) -> str:
    if attempt is None:
        return "unknown"
    outcome = attempt.outcome
    return outcome.value if hasattr(outcome, "value") else str(outcome)


def _selected_pair(review: ReviewState) -> Pair | None:
    if review.recommended_pair_id is not None:
        for pair in review.pairs:
            if pair.id == review.recommended_pair_id:
                return pair
    if review.pairs:
        return review.pairs[0]
    return None


def _label_by_filename(review: ReviewState) -> dict[str, str]:
    labels: dict[str, str] = {}
    specs: list[OutputSpec] = []
    if review.demo is not None:
        specs.append(review.demo)
    specs.extend(review.evidence)
    for spec in specs:
        if spec.filename and spec.label:
            labels.setdefault(spec.filename, spec.label)
    return labels


def build_report(
    task: str | None = None,
    success_cue: str | None = None,
    review: ReviewState | None = None,
    manifest: PortableManifest | None = None,
    **context: object,
) -> str:
    """Build the deterministic Markdown report for an export.

    Documented call::

        build_report(task, success_cue, review, manifest)

    For integration with CLI helpers that pass ``build_report(review, **ctx)``,
    a ``ReviewState`` passed as the first positional argument is recognized and
    ``task``/``success_cue`` fall back to context values, canonical sample
    metadata (for sample replay) or safe generic labels.  When ``manifest`` is
    omitted it is derived from ``review``; if the context carries an explicit
    ``outputs`` list (even empty for a report-only export) it is used to build
    the manifest so unexported clips are not linked.  Extra context keys are
    ignored except ``outputs``, ``manifest_filename`` and ``include_manifest``.
    """
    # Compatibility: build_report(review, **context)
    if _looks_like_review(task) and review is None:
        review = task  # type: ignore[assignment]
        task = None
    if review is None:
        raise InvalidMediaRequestError("review is required to build a report.")
    if not isinstance(review, ReviewState):
        try:
            review = ReviewState.model_validate(review)
        except Exception as exc:  # noqa: BLE001
            raise InvalidMediaRequestError("review must be a ReviewState.") from exc
    if manifest is not None and not isinstance(manifest, PortableManifest):
        try:
            manifest = PortableManifest.model_validate(manifest)
        except Exception as exc:  # noqa: BLE001
            raise InvalidMediaRequestError("manifest must be a PortableManifest.") from exc

    if task is None and isinstance(context.get("task"), str):
        task = context["task"]  # type: ignore[assignment]
    if success_cue is None and isinstance(context.get("success_cue"), str):
        success_cue = context["success_cue"]  # type: ignore[assignment]

    if task is None or success_cue is None:
        is_sample = review.mode == Mode.SAMPLE or review.origin == Origin.SAMPLE_HAND_LABELED
        default_task: str | None = None
        default_cue: str | None = None
        if is_sample:
            default_task, default_cue = _sample_default_task_cue()
        if task is None:
            task = default_task or review.project.title or "Recorded task"
        if success_cue is None:
            success_cue = default_cue or "Visible success confirmation"

    if manifest is None:
        if "outputs" in context and context.get("outputs") is not None:
            context_outputs = context.get("outputs")
            if isinstance(context_outputs, (list, tuple)):
                # An explicit list (even empty for a report-only export) describes
                # exactly what was exported; avoid linking unexported clips.
                manifest = manifest_from_review(review, outputs=list(context_outputs))
            else:
                manifest = manifest_from_review(review)
        else:
            manifest = manifest_from_review(review)

    attempts_by_id = {attempt.id: attempt for attempt in review.attempts}
    pair = _selected_pair(review)
    labels = _label_by_filename(review)
    title = (review.project.title or "TakeFork report").strip() or "TakeFork report"
    mode_label = _mode_label(review)
    is_sample = review.mode == Mode.SAMPLE or review.origin == Origin.SAMPLE_HAND_LABELED

    lines: list[str] = []
    lines.append(f"# {md_escape(title)} — TakeFork report")
    lines.append("")
    lines.append(
        "TakeFork compares repeated attempts in one screen recording, exports a clean demo "
        "and evidence of what went differently, and links each statement to source timestamps."
    )
    lines.append("")
    duration_text = format_ms(review.project.duration_ms) if review.project.duration_ms else "Not reported"
    lines.append(
        f"**{md_escape(mode_label)}** · Origin: {_origin_label(review)} · "
        f"Revision: {int(revision_value(review))} · Recording: {duration_text}"
    )
    lines.append("")

    # ------------------------------------------------------------------
    # Task and expected result
    # ------------------------------------------------------------------
    lines.append("## Task and expected result")
    lines.append("")
    lines.append(f"- **Task:** {md_escape(task)}")
    lines.append(f"- **Expected result (success cue):** {md_escape(success_cue)}")
    lines.append(f"- **Mode:** {md_escape(mode_label)}")
    lines.append(f"- **Origin:** {_origin_label(review)}")
    lines.append("")

    # ------------------------------------------------------------------
    # Observed result
    # ------------------------------------------------------------------
    lines.append("## Observed result")
    lines.append("")
    if review.attempts:
        lines.append("| Attempt | Outcome | Source range | Action anchor | Outcome observed | Review status |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for attempt in review.attempts:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _safe_id_text(attempt.id),
                        md_escape(_outcome_value(attempt)),
                        format_range(attempt.start_ms, attempt.end_ms),
                        _attempt_anchor_text(attempt),
                        _attempt_outcome_text(attempt),
                        _attempt_status_label(attempt),
                    ]
                )
                + " |"
            )
        lines.append("")
        if review.demo is not None:
            lines.append(
                f"- **Selected clean demo:** attempt {_safe_id_text(review.demo.attempt_id)} → "
                f"{md_escape(review.demo.filename)} — "
                f"{format_range(review.demo.start_ms, review.demo.end_ms)}"
            )
        else:
            lines.append("- **Selected clean demo:** None selected.")
        if review.evidence:
            for spec in review.evidence:
                if not spec.enabled:
                    continue
                lines.append(
                    f"- **Evidence clip ({md_escape(spec.label or 'evidence')}):** attempt "
                    f"{_safe_id_text(spec.attempt_id)} → {md_escape(spec.filename)} — "
                    f"{format_range(spec.start_ms, spec.end_ms)}"
                )
        else:
            lines.append("- **Evidence clips:** None selected.")

        notes: list[str] = []
        for attempt in review.attempts:
            extras: list[str] = []
            if attempt.evidence_label:
                extras.append(f"label \"{md_escape(attempt.evidence_label)}\"")
            if attempt.explanation:
                extras.append(md_escape(attempt.explanation))
            if attempt.explanation or attempt.evidence_label:
                prefix = (
                    f"- **Attempt {_safe_id_text(attempt.id)} "
                    f"({md_escape(_outcome_value(attempt))}, "
                    f"{md_escape(_attempt_source_label(attempt))}):** "
                )
                notes.append(prefix + " — ".join(extras))
        if notes:
            lines.append("")
            lines.extend(notes)
    else:
        lines.append("No attempts were identified in the analysed footage.")
        lines.append("")
    lines.append("")

    # ------------------------------------------------------------------
    # Comparison
    # ------------------------------------------------------------------
    lines.append("## Comparison")
    lines.append("")
    if pair is None:
        lines.append("No side-by-side comparison pair was recorded for this review.")
        lines.append("")
    else:
        left_attempt = attempts_by_id.get(pair.left)
        right_attempt = attempts_by_id.get(pair.right)
        left_clocks = _clocks_at_offset(left_attempt, pair)
        right_clocks = _clocks_at_offset(right_attempt, pair)
        pair_state = "confirmed" if pair.confirmed else "proposed, not confirmed"
        if not pair.resolved:
            pair_state += "; first difference unresolved"
        lines.append(
            f"- **Pair:** {_safe_id_text(pair.id)} ({md_escape(pair_state)}; "
            f"origin {_safe_id_text(pair.origin.value if hasattr(pair.origin, 'value') else pair.origin)})"
        )
        lines.append(
            f"- **Left:** attempt {_safe_id_text(pair.left)} — outcome "
            f"**{md_escape(_outcome_value(left_attempt))}**, action anchor "
            f"{_attempt_anchor_text(left_attempt)}"
        )
        lines.append(
            f"- **Right:** attempt {_safe_id_text(pair.right)} — outcome "
            f"**{md_escape(_outcome_value(right_attempt))}**, action anchor "
            f"{_attempt_anchor_text(right_attempt)}"
        )
        lines.append(
            f"- **Shared offset:** {format_offset(pair.offset_ms)} after each action anchor"
        )
        lines.append(
            f"- **Source clocks at the difference:** left {left_clocks}; right {right_clocks}"
        )
        caption_left = (
            f'"{md_escape(pair.caption_left)}"' if pair.caption_left else "Not provided"
        )
        caption_right = (
            f'"{md_escape(pair.caption_right)}"' if pair.caption_right else "Not provided"
        )
        lines.append(f"- **Captions:** left {caption_left}; right {caption_right}")
        lines.append(
            f"- **First observed difference:** {_first_difference_text(pair, left_attempt, right_attempt)}"
        )
        if pair.match_similarity is not None:
            lines.append(f"- **Match similarity:** {pair.match_similarity:.2f}")
        else:
            lines.append("- **Match similarity:** Not reported")
        lines.append(
            f"- **Pair state:** {'confirmed' if pair.confirmed else 'proposed (needs confirmation)'}"
            + ("" if pair.resolved else "; first differing state unresolved")
        )
        if pair.match_evidence:
            lines.append("- **Match evidence:**")
            for item in pair.match_evidence:
                lines.append(f"  - {md_escape(item)}")
        else:
            lines.append("- **Match evidence:** Not recorded")
        lines.append("")

    # ------------------------------------------------------------------
    # Output clips
    # ------------------------------------------------------------------
    lines.append("## Output clips")
    lines.append("")
    if manifest.outputs:
        lines.append("| File | Clip | Source attempt | Source range |")
        lines.append("| --- | --- | --- | --- |")
        for output in manifest.outputs:
            link = markdown_link(output.file)
            label = labels.get(output.file) or (
                "Clean demo"
                if output.file == "demo.mp4"
                else "Evidence"
                if output.file.startswith("evidence/")
                else "Output"
            )
            range_text = format_range(int(output.range_ms[0]), int(output.range_ms[1]))
            lines.append(
                "| "
                + " | ".join(
                    [
                        link,
                        md_escape(label),
                        _safe_id_text(output.source),
                        range_text,
                    ]
                )
                + " |"
            )
        lines.append("")
        lines.append(
            "Clips are silent H.264 MP4 files rendered from the original recording; "
            "audio, subtitle and data tracks are omitted."
        )
        if any(output.file.startswith("evidence/") for output in manifest.outputs):
            lines.append("")
            lines.append(
                "Evidence clips can contain private on-screen information. Review them before sharing."
            )
    else:
        lines.append("No output clips are listed for this export.")
    manifest_filename = context.get("manifest_filename")
    include_manifest = context.get("include_manifest")
    if isinstance(manifest_filename, str) and manifest_filename.strip():
        safe_manifest = validate_output_relpath(manifest_filename)
        lines.append("")
        lines.append(f"Portable manifest: {markdown_link(safe_manifest)}")
    elif include_manifest is True:
        lines.append("")
        lines.append(f"Portable manifest: {markdown_link('manifest.json')}")
    lines.append("")

    # ------------------------------------------------------------------
    # Analysis coverage
    # ------------------------------------------------------------------
    lines.append("## Analysis coverage")
    lines.append("")
    analysis = review.analysis
    status_value = (
        analysis.status.value if hasattr(analysis.status, "value") else str(analysis.status)
    )
    lines.append(f"- **Analysis status:** {md_escape(status_value)}")
    if is_sample:
        lines.append(
            "- **Analysis source:** Sample replay uses hand-labeled fixture values; no provider "
            "requests were made."
        )
    else:
        if analysis.run_id:
            lines.append(f"- **Run:** {_safe_id_text(analysis.run_id)}")
        if analysis.model:
            lines.append(f"- **Model:** {md_escape(analysis.model)}")
        usage = analysis.usage
        if usage is not None:
            input_tokens = (
                f"{usage.input_tokens}" if usage.input_tokens is not None else "unavailable"
            )
            output_tokens = (
                f"{usage.output_tokens}" if usage.output_tokens is not None else "unavailable"
            )
            lines.append(
                f"- **Provider usage:** {int(usage.requests)} requests "
                f"({int(usage.retries)} retries); input tokens {input_tokens}; "
                f"output tokens {output_tokens}"
            )
        else:
            lines.append("- **Provider usage:** Not reported")
    lines.append(f"- **Included spans:** {_span_list_text(review.included_spans) if review.included_spans else 'Not reported'}")
    lines.append(f"- **Excluded spans:** {_span_list_text(review.excluded_spans)}")
    unscanned_spans = list(review.unscanned_spans) or list(analysis.unscanned_spans)
    scanned_spans = list(analysis.scanned_spans)
    if not scanned_spans and review.included_spans:
        if unscanned_spans:
            scanned_spans = subtract_spans(review.included_spans, unscanned_spans)
        elif analysis.status in (AnalysisStatus.COMPLETE, AnalysisStatus.PARTIAL):
            scanned_spans = list(review.included_spans)
    lines.append(
        "- **Scanned spans:** "
        + (_span_list_text(scanned_spans) if scanned_spans else "Not reported")
    )
    lines.append(f"- **Unscanned spans:** {_span_list_text(unscanned_spans)}")
    if analysis.skipped_intervals:
        lines.append(f"- **Skipped intervals:** {_span_list_text(list(analysis.skipped_intervals))}")
    if analysis.error:
        lines.append(f"- **Recorded analysis note:** {md_escape(analysis.error)}")
    lines.append("")

    # ------------------------------------------------------------------
    # Manual corrections
    # ------------------------------------------------------------------
    lines.append("## Manual corrections")
    lines.append("")
    effective_edits = [edit for edit in review.edits if not edit.undone]
    manual_attempts = [
        attempt
        for attempt in review.attempts
        if attempt.manual or attempt.origin == Origin.MANUAL
    ]
    manual_outputs: list[tuple[str, OutputSpec]] = []
    if review.demo is not None and review.demo.origin == Origin.MANUAL:
        manual_outputs.append(("demo", review.demo))
    for spec in review.evidence:
        if spec.origin == Origin.MANUAL:
            manual_outputs.append(("evidence", spec))
    if effective_edits or manual_attempts or manual_outputs:
        lines.append(
            "Listed separately from model or fixture outputs: these values were set or selected "
            "by the user during review."
        )
        lines.append("")
        if effective_edits:
            lines.append("### Edit history")
            lines.append("")
            for edit in effective_edits:
                actor = f" (actor: {md_escape(edit.actor)})" if edit.actor else ""
                lines.append(
                    f"- Revision {int(edit.revision)}: {md_escape(edit.summary)}{actor}"
                )
            lines.append("")
        if manual_attempts:
            lines.append("### Manually corrected attempts")
            lines.append("")
            for attempt in manual_attempts:
                lines.append(
                    f"- Attempt {_safe_id_text(attempt.id)}: outcome "
                    f"**{md_escape(_outcome_value(attempt))}**, source range "
                    f"{format_range(attempt.start_ms, attempt.end_ms)}"
                    + (
                        f", action anchor {format_ms(attempt.anchor_ms)}"
                        if attempt.anchor_ms is not None
                        else ""
                    )
                    + (
                        f", outcome observed {format_ms(attempt.outcome_ms)}"
                        if attempt.outcome_ms is not None
                        else ""
                    )
                    + "."
                )
            lines.append("")
        if manual_outputs:
            lines.append("### Manually selected outputs")
            lines.append("")
            for kind, spec in manual_outputs:
                lines.append(
                    f"- {md_escape(spec.filename)} ({md_escape(spec.label or kind)}): attempt "
                    f"{_safe_id_text(spec.attempt_id)}, source range "
                    f"{format_range(spec.start_ms, spec.end_ms)}."
                )
            lines.append("")
        # Trim a trailing blank line left by sub-sections (keep structure tidy).
        if lines and lines[-1] == "":
            lines.pop()
    else:
        if is_sample:
            lines.append(
                "No manual corrections were recorded. Observed values are the hand-labeled "
                "sample fixture; no model was called."
            )
        else:
            lines.append("No manual corrections were recorded.")
    lines.append("")

    # ------------------------------------------------------------------
    # Uncertainty
    # ------------------------------------------------------------------
    lines.append("## Uncertainty")
    lines.append("")
    lines.append(
        "- Timestamps refer to visible frames in the recording at millisecond precision; "
        "events between sampled frames or outside included spans may not be observed."
    )
    if is_sample:
        lines.append(
            "- This report replays hand-labeled sample values for a staged recording; it is not "
            "a live model analysis."
        )
    else:
        lines.append(
            "- Model outputs are sampled visual judgments and can be wrong; scores rank "
            "candidates and do not certify correctness."
        )
    if unscanned_spans:
        lines.append(
            f"- Unscanned source time was not observed by the model: {_span_list_text(unscanned_spans)}."
        )
    if analysis.skipped_intervals:
        lines.append(
            f"- Skipped intervals were not substituted with assumed results: "
            f"{_span_list_text(list(analysis.skipped_intervals))}."
        )
    for attempt in review.attempts:
        if attempt.uncertainty:
            lines.append(
                f"- Attempt {_safe_id_text(attempt.id)} uncertainty: {md_escape(attempt.uncertainty)}"
            )
        if attempt.review_status == ReviewStatus.NEEDS_REVIEW:
            reason = (
                f" — {md_escape(attempt.review_reason)}" if attempt.review_reason else ""
            )
            lines.append(
                f"- Attempt {_safe_id_text(attempt.id)} is marked needs review{reason}."
            )
    if pair is None:
        lines.append("- No comparison pair is available, so no paired difference is claimed.")
    else:
        if not pair.confirmed:
            lines.append("- The comparison pair is proposed but not confirmed.")
        if not pair.resolved:
            lines.append(
                "- The first differing outcome state between the paired attempts is unresolved; "
                "the alignment needs review."
            )
        if (
            pair.difference_start_ms is not None
            and pair.difference_end_ms is not None
            and pair.difference_end_ms > pair.difference_start_ms
        ):
            lines.append(
                f"- The first observed difference is bounded between shared "
                f"{format_offset(pair.difference_start_ms)} and "
                f"{format_offset(pair.difference_end_ms)} because sampling is coarse."
            )
        if pair.match_similarity is None:
            lines.append("- Match similarity for the comparison pair was not reported.")
    lines.append("")

    # ------------------------------------------------------------------
    # Cause
    # ------------------------------------------------------------------
    lines.append("## Cause")
    lines.append("")
    lines.append("Cause unknown.")
    lines.append("")
    lines.append(
        "This report records visible states and timing only; it does not establish an "
        "application, backend or user cause."
    )
    lines.append("")
    return "\n".join(lines)


def revision_value(review: ReviewState) -> int:
    return int(review.revision)


def _clocks_at_offset(attempt: Attempt | None, pair: Pair) -> str:
    if attempt is None:
        return "attempt not found"
    if attempt.anchor_ms is None:
        return "action anchor not available"
    source_ms = int(attempt.anchor_ms) + int(pair.offset_ms)
    return format_ms(source_ms)


def _first_difference_text(
    pair: Pair,
    left_attempt: Attempt | None,
    right_attempt: Attempt | None,
) -> str:
    if not pair.resolved:
        return "Not resolved; alignment needs review."
    diff_start = pair.difference_start_ms
    diff_end = pair.difference_end_ms
    if diff_start is not None and diff_end is not None and diff_end > diff_start:
        window = (
            f"between shared {format_offset(diff_start)} and {format_offset(diff_end)} "
            "(coarse sampling window)"
        )
    else:
        window = f"shared {format_offset(pair.offset_ms)}"
    left_outcome = _outcome_value(left_attempt)
    right_outcome = _outcome_value(right_attempt)
    if left_outcome != right_outcome:
        detail = f"outcomes differ (left {md_escape(left_outcome)}, right {md_escape(right_outcome)})"
    elif left_outcome != "unknown" and left_outcome == right_outcome:
        detail = f"first differing observed state at shared {format_offset(pair.offset_ms)}"
    else:
        detail = f"observed states differ at shared {format_offset(pair.offset_ms)}"
    return f"{window} — {detail}; source clocks left {_clocks_at_offset(left_attempt, pair)}, right {_clocks_at_offset(right_attempt, pair)}"


# Common alternative name used by some callers/imports.
build_report_markdown = build_report

__all__ = [
    "md_escape",
    "format_timecode",
    "format_ms",
    "format_range",
    "format_offset",
    "markdown_link",
    "build_report",
    "build_report_markdown",
]
