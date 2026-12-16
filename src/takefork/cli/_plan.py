"""Plan disclosure, consent helpers and job-progress rendering (stderr only)."""

from __future__ import annotations

from typing import Any

from takefork.cli import _io
from takefork.cli._errors import redact_secrets
from takefork.cli.durations import format_range, format_ranges, format_timecode
from takefork.core.models import ConsentDisclosure


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _safe(value: Any) -> str:
    return redact_secrets(_text(value))


def _key_description(plan_key: Any, fallback_status: Any) -> str:
    status = plan_key if plan_key is not None else fallback_status
    if status is None:
        return "unknown"
    available = _get(status, "available")
    if available is None:
        return "unknown"
    if available:
        source = _get(status, "source")
        if source:
            return f"available ({source})"
        return "available"
    return "unavailable"


def _preview_times(previews: Any) -> list[int]:
    if isinstance(previews, dict):
        previews = previews.get("previews") or []
    times: list[int] = []
    for preview in previews or []:
        pts = _get(preview, "pts_ms")
        if pts is not None:
            times.append(int(pts))
    return times


def print_plan_summary(
    plan: Any,
    *,
    project_id: str | None = None,
    source_duration_ms: int | None = None,
    key_status: Any = None,
) -> None:
    """Print the full pre-send plan, disclosure and key status to stderr.

    Never prints preview image bytes, API keys or raw private file paths.
    """
    _io.err_line("Live analysis plan")
    pid = project_id or _get(plan, "project_id")
    if pid:
        _io.err_line(f"  Project: {pid}")
    if source_duration_ms is not None:
        _io.err_line(f"  Source duration: {format_timecode(int(source_duration_ms))}")
    task = _get(plan, "task")
    if task:
        _io.err_line(f"  Task: {_safe(task)}")
    cue = _get(plan, "success_cue")
    if cue:
        _io.err_line(f"  Success cue: {_safe(cue)}")

    model = _get(plan, "model", "gemini-decision-2")
    provider = _get(plan, "provider", "Google Gemini")
    endpoint = _get(_get(plan, "disclosure"), "endpoint")
    model_line = f"  Model: {model} ({provider})"
    if endpoint:
        model_line += f" -> {endpoint}"
    _io.err_line(model_line)

    key_text = _key_description(_get(plan, "key"), key_status)
    _io.err_line(f"  Key: {key_text}")

    planned_requests = _get(plan, "planned_requests", 0)
    hard_cap = _get(plan, "hard_cap")
    reserve = _get(plan, "refinement_reserve", 0)
    estimate = _get(plan, "refinement_estimate", 0)
    concurrency = _get(plan, "concurrency")
    requested_cap = _get(plan, "max_requests")
    parts = [f"  Requests: {planned_requests} planned"]
    cap_bits = []
    if hard_cap is not None:
        cap_bits.append(f"hard cap {hard_cap}")
    if requested_cap is not None and requested_cap != hard_cap:
        cap_bits.append(f"requested ceiling {requested_cap}")
    cap_bits.append(f"refinement reserve {reserve}")
    if estimate:
        cap_bits.append(f"refinement estimate {estimate}")
    if concurrency:
        cap_bits.append(f"concurrency {concurrency}")
    parts.append(f"({', '.join(cap_bits)})")
    _io.err_line(" ".join(parts))

    total_candidates = _get(plan, "total_candidates", 0)
    planned_windows = _get(plan, "planned_windows", 0)
    _io.err_line(
        f"  Frames/windows: {total_candidates} candidate frame(s) in {planned_windows} window(s)"
    )
    _io.err_line(f"  Included spans: {format_ranges(_get(plan, 'included_spans'))}")
    _io.err_line(f"  Excluded spans: {format_ranges(_get(plan, 'excluded_spans'))}")
    _io.err_line(f"  Unscanned spans: {format_ranges(_get(plan, 'unscanned_spans'))}")

    detectors = list(_get(plan, "detectors") or [])
    if detectors:
        _io.err_line(f"  Detectors ({len(detectors)}):")
        for detector in detectors:
            det_id = _get(detector, "id", "?")
            threshold = _get(detector, "threshold")
            kind = "built-in" if _get(detector, "builtin") else "custom"
            threshold_text = (
                f"threshold {float(threshold):.2f}" if threshold is not None else "no threshold"
            )
            _io.err_line(f"    - {det_id} [{kind}, {threshold_text}]")
            question = _get(detector, "question")
            if question:
                _io.err_line(f"      {_safe(question)}")
    else:
        pack_version = _get(plan, "detector_pack_version")
        if pack_version:
            _io.err_line(f"  Detectors: default pack {pack_version}")

    previews = _get(plan, "previews")
    times = _preview_times(previews)
    if times:
        joined = ", ".join(format_timecode(pts) for pts in times)
        _io.err_line(
            f"  Preview frames ({len(times)}): {joined} "
            "(JPEG preview data is omitted from the terminal)"
        )
    else:
        _io.err_line("  Preview frames: none provided")

    disclosure = _get(plan, "disclosure") or ConsentDisclosure()
    leaves = _get(disclosure, "leaves_device") or []
    if leaves:
        _io.err_line("  What leaves this device:")
        for item in leaves:
            _io.err_line(f"    - {item}")
    consent_copy = _get(disclosure, "consent_copy")
    if consent_copy:
        _io.err_line(f"  Consent: {consent_copy}")
    billing_note = _get(disclosure, "billing_note")
    if billing_note:
        _io.err_line(f"  Billing: {billing_note}")
    free_tier_note = _get(disclosure, "free_tier_note")
    if free_tier_note:
        _io.err_line(f"  Terms: {free_tier_note}")
    terms_url = _get(disclosure, "terms_url")
    if terms_url:
        _io.err_line(f"  Gemini API terms: {terms_url}")

    warning = _get(plan, "warning")
    if warning:
        _io.err_line(f"WARNING: {_safe(warning)}")


def _format_usage(usage: Any) -> str:
    if usage is None:
        return ""
    requests = _get(usage, "requests", 0)
    retries = _get(usage, "retries", 0)
    tokens_in = _get(usage, "input_tokens")
    tokens_out = _get(usage, "output_tokens")
    unavailable = _get(usage, "usage_unavailable_count", 0)
    bits = [f"requests={requests}"]
    if retries:
        bits.append(f"retries={retries}")
    bits.append(f"tokens_in={tokens_in if tokens_in is not None else 'unavailable'}")
    if tokens_out is not None:
        bits.append(f"tokens_out={tokens_out}")
    if unavailable:
        bits.append(f"usage_unavailable={unavailable}")
    return " ".join(bits)


class EventPrinter:
    """Render job events to stderr, coalescing consecutive duplicates."""

    def __init__(self) -> None:
        self._last_signature: Any = None

    def __call__(self, event: Any) -> None:
        stage = _text(_get(event, "stage", "")) or "job"
        status = _text(_get(event, "status", ""))
        processed = _get(event, "processed_windows", 0) or 0
        total = _get(event, "total_windows", 0) or 0
        remaining = _get(event, "remaining_windows")
        if remaining is None:
            remaining = max(0, int(total) - int(processed))
        usage = _get(event, "usage")
        skipped = tuple(
            (_get(item, "start_ms", 0), _get(item, "end_ms", 0))
            for item in (_get(event, "skipped_intervals") or [])
        )
        error = _get(event, "error")
        if error is not None:
            error = _safe(error)
        message = _get(event, "message")
        if message is not None:
            message = _safe(message)
        seq = _get(event, "seq")
        signature = (
            stage,
            status,
            processed,
            total,
            remaining,
            _format_usage(usage),
            skipped,
            error,
            message,
        )
        if signature == self._last_signature:
            return
        self._last_signature = signature

        head = f"[{stage}]"
        if status:
            head += f" {status}"
        bits = [head]
        if total:
            bits.append(f"{processed}/{total} windows ({remaining} remaining)")
        elif processed:
            bits.append(f"{processed} windows")
        usage_text = _format_usage(usage)
        if usage_text:
            bits.append(usage_text)
        if skipped:
            skipped_text = ", ".join(
                format_range({"start_ms": start, "end_ms": end}) for start, end in skipped
            )
            bits.append(f"skipped={skipped_text}")
        line = " | ".join(bits)
        if message:
            line += f" | {message}"
        if error:
            line += f" | error: {error}"
        if seq is not None and stage in {"done", "partial", "cancelled", "failed"}:
            line += f" (seq {seq})"
        _io.err_line(line)
