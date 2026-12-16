"""Analysis job status normalization and summary rendering (JSON + human)."""

from __future__ import annotations

from typing import Any

from takefork.cli import _io
from takefork.cli._errors import EXIT_UNAVAILABLE, map_code_to_exit
from takefork.cli.durations import (
    format_range,
    format_ranges,
    format_timecode,
)

_COMPLETE = {"done", "complete", "completed", "succeeded", "success", "finished", "ok"}
_PARTIAL = {"partial", "partially_completed", "incomplete"}
_CANCELLED = {"cancelled", "canceled"}
_FAILED = {"failed", "error", "errored"}
_ACTIVE = {"running", "queued", "planned", "pending", "paused", "starting"}

_ATTEMPT_KEYS = (
    "id",
    "start_ms",
    "end_ms",
    "anchor_ms",
    "outcome",
    "outcome_ms",
    "review_status",
    "review_reason",
    "rank",
    "rank_score",
    "recommended",
    "origin",
    "manual",
    "evidence_label",
    "evidence_range",
    "task_tag",
    "explanation",
    "uncertainty",
)
_PAIR_KEYS = (
    "id",
    "left",
    "right",
    "offset_ms",
    "difference_start_ms",
    "difference_end_ms",
    "match_similarity",
    "confirmed",
    "origin",
    "caption_left",
    "caption_right",
    "resolved",
    "explanation",
)
_OUTPUT_KEYS = (
    "id",
    "kind",
    "attempt_id",
    "start_ms",
    "end_ms",
    "filename",
    "label",
    "enabled",
    "origin",
)
_ANALYSIS_KEYS = (
    "run_id",
    "status",
    "model",
    "adapter_version",
    "sampler_version",
    "policy_version",
    "detector_pack_version",
    "usage",
    "scanned_spans",
    "unscanned_spans",
    "skipped_intervals",
    "error",
    "summary",
)
_OBSERVATION_KEYS = (
    "run_id",
    "pts_ms",
    "frame_label",
    "question_id",
    "probability",
    "confidence",
    "error",
    "origin",
    "request_id",
    "window_id",
)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def normalize_status(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "value") and not isinstance(value, type):
        value = value.value
    return str(value).strip().lower()


def _pick(obj: Any, keys: tuple[str, ...]) -> dict[str, Any] | None:
    if obj is None:
        return None
    return {key: _io.jsonable(_get(obj, key)) for key in keys}


def _usage_dict(usage: Any) -> dict[str, Any] | None:
    if usage is None:
        return None
    return {
        "requests": _get(usage, "requests", 0) or 0,
        "retries": _get(usage, "retries", 0) or 0,
        "input_tokens": _get(usage, "input_tokens"),
        "output_tokens": _get(usage, "output_tokens"),
        "usage_unavailable_count": _get(usage, "usage_unavailable_count", 0) or 0,
    }


def determine_status(record: Any, review: Any = None, *, user_cancelled: bool = False) -> str:
    """Map job/analysis statuses to complete|partial|cancelled|failed."""
    if user_cancelled:
        return "cancelled"
    job_raw = normalize_status(_get(record, "status"))
    analysis_raw = normalize_status(_get(_get(review, "analysis"), "status"))
    has_error = (
        _get(record, "error") is not None or _get(_get(review, "analysis"), "error") is not None
    )

    if job_raw in _CANCELLED:
        return "cancelled"
    if job_raw in _FAILED:
        return "failed"
    if job_raw in _PARTIAL:
        return "partial"
    if job_raw in _ACTIVE:
        if analysis_raw in _PARTIAL:
            return "partial"
        if analysis_raw in _FAILED or has_error:
            return "failed"
        return "partial"
    if job_raw in _COMPLETE:
        if analysis_raw in _CANCELLED:
            return "cancelled"
        if analysis_raw in _FAILED:
            return "failed"
        if analysis_raw in _PARTIAL:
            return "partial"
        return "complete"

    # No job status: fall back to the analysis status and error fields.
    if analysis_raw in _CANCELLED:
        return "cancelled"
    if analysis_raw in _FAILED:
        return "failed"
    if analysis_raw in _PARTIAL or (analysis_raw in _ACTIVE and has_error):
        return "partial"
    if analysis_raw in _ACTIVE or analysis_raw in {"not_started", "planned"}:
        return "failed"
    if has_error:
        return "failed"
    return "complete"


def extract_error(record: Any, review: Any = None) -> tuple[str | None, str | None]:
    error = _get(record, "error")
    if error is None:
        error = _get(_get(review, "analysis"), "error")
    if error is None:
        return None, None
    if isinstance(error, str):
        return None, error or None
    if isinstance(error, dict):
        code = error.get("code")
        message = error.get("message") or error.get("detail") or error.get("msg")
        return (str(code) if code is not None else None), (
            str(message) if message is not None else (str(code) if code is not None else None)
        )
    code = _get(error, "code")
    message = _get(error, "message") or _get(error, "detail") or _get(error, "msg")
    if message is None:
        message = str(error)
    return (str(code) if code is not None else None), str(message)


def failed_exit_code(error_code: str | None, error_message: str | None) -> int:
    mapped = map_code_to_exit(error_code)
    if mapped is not None:
        return mapped
    text = (error_message or "").lower()
    if any(
        token in text
        for token in (
            "api key",
            "credential",
            "unauthor",
            "forbidden",
            "401",
            "403",
            "quota",
            "unavailable",
            "connection",
            "timeout",
        )
    ):
        return EXIT_UNAVAILABLE
    return EXIT_UNAVAILABLE


def _analysis_dict(analysis: Any, *, record: Any, model: str | None) -> dict[str, Any]:
    base = _pick(analysis, _ANALYSIS_KEYS) or {}
    for key in _ANALYSIS_KEYS:
        base.setdefault(key, None)
    if base.get("status") is not None:
        base["status"] = normalize_status(base["status"])
        if not base["status"]:
            base["status"] = None
    for key in ("scanned_spans", "unscanned_spans", "skipped_intervals"):
        if base.get(key) is None:
            base[key] = []
    if not base["skipped_intervals"] and record is not None:
        record_skipped = _get(record, "skipped_intervals")
        if record_skipped:
            base["skipped_intervals"] = [_io.jsonable(item) for item in record_skipped]
    if base.get("usage") is None:
        base["usage"] = _usage_dict(_get(record, "usage"))
    if base.get("model") is None and model:
        base["model"] = model
    if base.get("run_id") is None:
        base["run_id"] = _get(record, "run_id")
    return base


def extract_observations(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, dict):
        items = value.get("observations")
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        items = getattr(value, "observations", None)
    if not items:
        return []
    result = [{key: _io.jsonable(_get(item, key)) for key in _OBSERVATION_KEYS} for item in items]
    result.sort(
        key=lambda row: (
            row.get("pts_ms") if row.get("pts_ms") is not None else 0,
            str(row.get("question_id") or ""),
        )
    )
    return result


def build_summary(
    *,
    project_id: str,
    job_id: str | None,
    plan_hash: str | None,
    record: Any,
    review: Any,
    model: str | None = None,
    observations: Any = None,
    verify_live: bool = False,
    user_cancelled: bool = False,
) -> dict[str, Any]:
    status = determine_status(record, review, user_cancelled=user_cancelled)
    analysis_obj = _get(review, "analysis")
    analysis = _analysis_dict(analysis_obj, record=record, model=model)
    error_code, error_message = extract_error(record, review)
    if user_cancelled and not error_message:
        error_message = "Cancelled by user."
    usage = _usage_dict(_get(record, "usage"))
    if usage is None and analysis.get("usage") is not None:
        usage = analysis["usage"]

    attempts = [_pick(attempt, _ATTEMPT_KEYS) or {} for attempt in (_get(review, "attempts") or [])]
    pairs = [_pick(pair, _PAIR_KEYS) or {} for pair in (_get(review, "pairs") or [])]
    demo_obj = _get(review, "demo")
    demo = None
    if demo_obj is not None and _get(demo_obj, "enabled", True) is not False:
        demo = _pick(demo_obj, _OUTPUT_KEYS)
    evidence = [
        _pick(item, _OUTPUT_KEYS) or {}
        for item in (_get(review, "evidence") or [])
        if _get(item, "enabled", True) is not False
    ]
    recommended_pair_id = _get(review, "recommended_pair_id")
    pair = None
    if recommended_pair_id is not None:
        for candidate in pairs:
            if candidate.get("id") == recommended_pair_id:
                pair = candidate
                break
    if pair is None and pairs:
        pair = pairs[0]

    included_spans = [_io.jsonable(item) for item in (_get(review, "included_spans") or [])]
    excluded_spans = [_io.jsonable(item) for item in (_get(review, "excluded_spans") or [])]
    unscanned_spans = [
        _io.jsonable(item)
        for item in (_get(review, "unscanned_spans") or analysis.get("unscanned_spans") or [])
    ]
    summary: dict[str, Any] = {
        "project_id": project_id,
        "job_id": job_id,
        "run_id": analysis.get("run_id"),
        "plan_hash": plan_hash,
        "status": status,
        "model": model or analysis.get("model"),
        "analysis": analysis,
        "attempts": attempts,
        "pairs": pairs,
        "pair": pair,
        "recommended_pair_id": recommended_pair_id,
        "demo": demo,
        "evidence": evidence,
        "included_spans": included_spans,
        "excluded_spans": excluded_spans,
        "unscanned_spans": unscanned_spans,
        "usage": usage,
        "error": error_message,
        "error_code": error_code,
    }
    if verify_live:
        obs = extract_observations(observations)
        summary["observations"] = obs
        summary["coverage"] = {
            "scanned_spans": analysis.get("scanned_spans") or [],
            "unscanned_spans": unscanned_spans,
            "skipped_intervals": analysis.get("skipped_intervals") or [],
        }
        summary["source_origin"] = _io.jsonable(_get(review, "origin"))
    return summary


# ---------------------------------------------------------------------------
# Human rendering (stdout)
# ---------------------------------------------------------------------------


def _format_usage_line(usage: Any) -> str:
    if not usage:
        return "unavailable"
    parts = [f"requests={usage.get('requests', 0)}", f"retries={usage.get('retries', 0)}"]
    tokens_in = usage.get("input_tokens")
    tokens_out = usage.get("output_tokens")
    parts.append(f"tokens_in={tokens_in if tokens_in is not None else 'unavailable'}")
    if tokens_out is not None:
        parts.append(f"tokens_out={tokens_out}")
    if usage.get("usage_unavailable_count"):
        parts.append(f"usage_unavailable={usage['usage_unavailable_count']}")
    return " ".join(parts)


def _format_pvalue(value: Any) -> str:
    if value is None:
        return "unknown"
    try:
        return f"{float(value):.3f}"
    except (TypeError, ValueError):
        return str(value)


def _format_offset(offset_ms: Any) -> str:
    if offset_ms is None:
        return "+0.000s"
    return f"{int(offset_ms) / 1000:+.3f}s"


def _attempt_line(attempt: dict[str, Any]) -> str:
    attempt_id = attempt.get("id", "?")
    outcome = attempt.get("outcome", "unknown")
    span = format_range(
        {"start_ms": attempt.get("start_ms", 0), "end_ms": attempt.get("end_ms", 0)}
    )
    bits = [f"  {attempt_id}  {outcome:<7} {span}"]
    if attempt.get("anchor_ms") is not None:
        bits.append(f"action={format_timecode(int(attempt['anchor_ms']))}")
    if attempt.get("outcome_ms") is not None:
        bits.append(f"outcome={format_timecode(int(attempt['outcome_ms']))}")
    if attempt.get("review_status") and attempt.get("review_status") != "ok":
        bits.append(f"review={attempt['review_status']}")
    if attempt.get("recommended"):
        bits.append("recommended")
    return "  ".join(bits)


def print_analysis_summary(summary: dict[str, Any], *, verify_live: bool = False) -> None:
    status = summary.get("status", "complete")
    label = "Live verification" if verify_live else "Analysis"
    if status == "complete":
        _io.out_line(f"{label} complete.")
    elif status == "partial":
        _io.out_line(f"{label} partial: some windows were skipped or unscanned.")
    elif status == "cancelled":
        _io.out_line(f"{label} cancelled; partial results were saved.")
    else:
        _io.out_line(f"{label} failed.")

    project_id = summary.get("project_id") or "unknown"
    _io.out_line(f"Project: {project_id}")
    analysis = summary.get("analysis") or {}
    meta_bits = []
    if summary.get("run_id"):
        meta_bits.append(f"run={summary['run_id']}")
    if summary.get("job_id"):
        meta_bits.append(f"job={summary['job_id']}")
    if summary.get("model"):
        meta_bits.append(f"model={summary['model']}")
    if analysis.get("status"):
        meta_bits.append(f"analysis_status={analysis['status']}")
    if meta_bits:
        _io.out_line(" | ".join(meta_bits))

    attempts = summary.get("attempts") or []
    if attempts:
        _io.out_line(f"Attempts ({len(attempts)}):")
        for attempt in attempts:
            _io.out_line(_attempt_line(attempt))
    else:
        _io.out_line("Attempts: none")

    pair = summary.get("pair")
    if pair:
        pair_text = f"Pair: {pair.get('left')} <-> {pair.get('right')} offset {_format_offset(pair.get('offset_ms'))}"
        if pair.get("caption_left") or pair.get("caption_right"):
            pair_text += (
                f' captions: "{pair.get("caption_left") or ""}" / '
                f'"{pair.get("caption_right") or ""}"'
            )
        _io.out_line(pair_text)

    demo = summary.get("demo")
    if demo:
        _io.out_line(
            f"Demo: {demo.get('filename')} "
            f"[attempt {demo.get('attempt_id')}, "
            f"{format_range({'start_ms': demo.get('start_ms', 0), 'end_ms': demo.get('end_ms', 0)})}]"
        )
    else:
        _io.out_line("Demo: none")

    evidence = summary.get("evidence") or []
    if evidence:
        _io.out_line(f"Evidence ({len(evidence)}):")
        for item in evidence:
            _io.out_line(
                f"  {item.get('filename')} "
                f"[attempt {item.get('attempt_id')}, "
                f"{format_range({'start_ms': item.get('start_ms', 0), 'end_ms': item.get('end_ms', 0)})}]"
            )
    else:
        _io.out_line("Evidence: none")

    _io.out_line(f"Usage: {_format_usage_line(summary.get('usage'))}")
    unscanned = summary.get("unscanned_spans") or []
    skipped = analysis.get("skipped_intervals") or []
    _io.out_line(
        f"Unscanned spans: {format_ranges(unscanned)} | Skipped intervals: {format_ranges(skipped)}"
    )

    if verify_live:
        origin = summary.get("source_origin")
        _io.out_line(
            f"Origin: {origin if origin is not None else 'unknown'} "
            "(real provider run; no fixture fallback was used)"
        )
        observations = summary.get("observations") or []
        _io.out_line(f"Observations ({len(observations)}):")
        if observations:
            for obs in observations:
                pts = obs.get("pts_ms")
                pts_text = format_timecode(int(pts)) if pts is not None else "unknown"
                line = (
                    f"  {pts_text}  {obs.get('question_id', '?')}  "
                    f"p={_format_pvalue(obs.get('probability'))}  "
                    f"confidence={_format_pvalue(obs.get('confidence'))}"
                )
                if obs.get("origin"):
                    line += f"  origin={obs['origin']}"
                if obs.get("frame_label"):
                    line += f"  [{obs['frame_label']}]"
                if obs.get("error"):
                    line += f"  error={obs['error']}"
                _io.out_line(line)
        else:
            _io.out_line("  none")
        coverage = summary.get("coverage") or {}
        _io.out_line(
            "Coverage: "
            f"scanned={format_ranges(coverage.get('scanned_spans'))} | "
            f"unscanned={format_ranges(coverage.get('unscanned_spans'))} | "
            f"skipped={format_ranges(coverage.get('skipped_intervals'))}"
        )
        if status == "partial":
            _io.out_line(
                "Partial live result: missing windows were not analysed; "
                "no fixture data was substituted."
            )
        elif status == "complete":
            _io.out_line(
                "Live accuracy remains unverified until checked on labelled recordings; "
                "inspect observations and review before relying on results."
            )

    error_message = summary.get("error")
    if error_message:
        _io.out_line(f"Error: {error_message}")

    if project_id and project_id != "unknown" and status in {"complete", "partial"}:
        _io.out_line("Next steps:")
        _io.out_line(f"  takefork review {project_id}")
        if not verify_live:
            _io.out_line(f'  takefork query {project_id} --where "error >= 0.85" --format json')
        _io.out_line(
            f"  takefork export {project_id} --demo --evidence --report --out ./takefork-output"
        )
